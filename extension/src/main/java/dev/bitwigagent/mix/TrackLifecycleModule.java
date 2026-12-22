package dev.bitwigagent.mix;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Positions;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.SelectionLease;
import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.TimeUnit;

/**
 * tracks.insert, tracks.group, tracks.duplicate and tracks.delete: structure changes of the track list, each attributed
 * by observation. tracks.insert with a file drops it between the tracks (Track.before/afterTrackInsertionPoint), where
 * Bitwig makes an instrument track named after the file with a Sampler holding it.
 */
public final class TrackLifecycleModule implements HostModule {
    static final Set<String> METHODS = Set.of("tracks.insert", "tracks.group", "tracks.delete", "tracks.duplicate");
    private static final Set<String> CHANNEL_TYPES = Set.of("Audio", "Instrument", "Hybrid", "Effect");
    /** How long the new group is awaited once the native call has returned. */
    static final long GROUP_OBSERVE_NANOS = TimeUnit.MILLISECONDS.toNanos(3000);
    /** A completed/cancelled RPC does not cancel a void native factory. Never reuse its attribution window. */
    private static final String INSERTION = TrackFactories.INSERTION,
            GROUP = TrackFactories.GROUP,
            DUPLICATE = TrackFactories.DUPLICATE;

    public interface GroupAccess {
        void execute(Runnable work);

        /**
         * Groups the tracks; a non-null name is applied in the same native transaction as the grouping. The result's
         * {@code groupParents} holds the native parent of the new group and of every group in {@code groupIds}
         * (resolved before the edit, since it moves other groups too), by group id.
         */
        JsonObject group(
                List<Object> trackProxies,
                List<String> trackIds,
                List<Object> groupProxies,
                List<String> groupIds,
                String name,
                Runnable check,
                Runnable beforeWrite);
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final Application application;
    private final TransportSafety transportSafety;
    private final SelectionLease selection;
    private final PortHandle<GroupAccess> groupAccess;
    private final Holds holds;
    private final MixModule mix;
    private HostOperation inserting;

    public TrackLifecycleModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackRefs trackRefs,
            Application application,
            TransportSafety transportSafety,
            SelectionLease selection,
            PortHandle<GroupAccess> groupAccess,
            Holds holds,
            MixModule mix) {
        this.scheduler = scheduler;
        this.window = window;
        this.trackRefs = trackRefs;
        this.application = application;
        this.transportSafety = transportSafety;
        this.selection = selection;
        this.groupAccess = groupAccess;
        this.holds = holds;
        this.mix = mix;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        validateParams(method, p);
    }

    /** What the schema cannot say: a group lists each track once; an insertion is a type and name, or a file. */
    static void validateParams(String method, JsonObject p) {
        if (method.equals("tracks.insert")) {
            if (p.has("file") ? p.has("type") || p.has("name") : !p.has("type") || !p.has("name"))
                throw Errors.invalid("tracks.insert takes type and name, or file alone (Bitwig names the track).");
            if (p.has("file")) Params.absoluteFilePath(p, "file");
        }
        if (method.equals("tracks.group")) {
            Set<String> seen = new HashSet<>();
            for (JsonElement target : p.getAsJsonArray("targets"))
                if (!seen.add(target.getAsJsonObject().get("id").getAsString().toLowerCase(Locale.ROOT)))
                    throw Errors.invalid("targets must be distinct.");
        }
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        switch (method) {
            case "tracks.insert":
                insert(op, p);
                return;
            case "tracks.group":
                group(op, p);
                return;
            case "tracks.duplicate":
                duplicate(op, p, mix.target(p.getAsJsonObject("target"), true));
                return;
            default:
                delete(op, mix.target(p.getAsJsonObject("target"), true));
        }
    }

    private void requireNoPending(String refused) {
        TrackFactories.requireAttributed(holds, refused);
        if (inserting != null && !inserting.result.isDone())
            throw Errors.notApplied(Reason.BUSY, "Another track insertion or grouping awaits observations.");
        if (!window.observed()) throw Errors.notApplied(Reason.NOT_READY, "Track bank has not reported its size yet.");
    }

    private void insert(HostOperation op, JsonObject p) {
        requireNoPending("track insertion");
        Creation before = capture();
        if (!before.complete)
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Insertion requires a complete observed UUID/type/position baseline inside the track window.");
        if (before.total >= HostLimits.TRACKS)
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    "The " + HostLimits.TRACKS
                            + "-track window is full: the new track could not be observed; nothing changed.");
        if (before.groups && !before.tree.complete)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Track insertion in a grouped project needs every track's parent observed (" + before.tree.reason
                            + "); the insertion position cannot be attributed safely and nothing changed.");
        String file = p.has("file") ? p.get("file").getAsString() : null;
        String type = file != null ? "instrument" : p.get("type").getAsString();
        Place place = place(p.get("position"), type.equals("effect"), before.tree);
        int position = place.index;
        InsertionPoint point = file != null ? between(place, before.tree, file) : null;
        inserting = op;
        scheduler.check(op);
        op.markDispatched();
        holds.place(INSERTION, "A prior tracks.insert factory remains unattributed.");
        if (file != null) point.insertFile(file);
        else if (place.parent != null) createInGroup(place, type, before.tree);
        else
            switch (type) {
                case "audio":
                    application.createAudioTrack(position);
                    break;
                case "instrument":
                    application.createInstrumentTrack(position);
                    break;
                default:
                    application.createEffectTrack(position);
            }
        awaitInsertion(op, p, before, place, type);
    }

    /**
     * Makes the track inside the group the way the public API can: navigate into each group down to it, create at the
     * index among its tracks, navigate out as many levels. The navigation is the arranger's current group, not the
     * project, and its starting level cannot be read: it is taken to be the root, so a user who started inside a group
     * ends at the root.
     */
    private void createInGroup(Place place, String type, TrackTree tree) {
        Deque<TrackTree.Node> path = new ArrayDeque<>();
        for (TrackTree.Node group = tree.byId.get(place.parent); group != null; group = tree.byId.get(group.parentId))
            path.addFirst(group);
        for (TrackTree.Node group : path) application.navigateIntoTrackGroup(window.at(group.slot));
        if (type.equals("audio")) application.createAudioTrack(place.index);
        else application.createInstrumentTrack(place.index);
        for (int level = 0; level < path.size(); level++) application.navigateToParentTrackGroup();
    }

    /**
     * Where a file dropped between the tracks lands: next to the anchor inside a group, else at the main-list index
     * {@code place.index} (-1 appends), before the top-level main track there or after the last one. With no main
     * track there is nothing to drop it next to.
     */
    private InsertionPoint between(Place place, TrackTree tree, String file) {
        Params.readableFile(Path.of(file), "tracks.insert file");
        if (place.point != null) return place.point.get();
        List<TrackTree.Node> main = tree.topLevel(false);
        if (main.isEmpty())
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "A file is dropped next to an existing main track and the project has none: insert one with "
                            + "tracks.insert {type: instrument, name}, then devices.insert the file onto it.");
        if (place.index == -1 || place.index >= main.size())
            return window.at(main.get(main.size() - 1).slot).afterTrackInsertionPoint();
        return window.at(main.get(place.index).slot).beforeTrackInsertionPoint();
    }

    /** Where a new track goes: the root's list ({@code parent} null) or the group {@code parent}, at {@code index}. */
    private static final class Place {
        final String parent;
        final int index;
        final java.util.function.Supplier<InsertionPoint> point;

        Place(String parent, int index, java.util.function.Supplier<InsertionPoint> point) {
            this.parent = parent;
            this.index = index;
            this.point = point;
        }
    }

    /**
     * The index among the top-level tracks of the list the new track goes to (-1 appends), or, for an anchor inside a
     * group, the index among that group's tracks with the anchor's own insertion point.
     */
    private Place place(JsonElement position, boolean effect, TrackTree tree) {
        Place[] inside = {null};
        int index = position == null || position.isJsonPrimitive() && "end".equals(position.getAsString())
                ? -1
                : Positions.index(position, tree.topLevelCount(effect), anchor -> {
                    TrackTree.Node node = tree.byId.get(anchor.get("id").getAsString());
                    trackRefs.resolve(anchor, false);
                    if (node != null && node.master())
                        throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "The master track cannot be an anchor.");
                    if (node != null && !node.topLevel) {
                        inside[0] = inGroup(position.getAsJsonObject().has("before"), node, effect, tree);
                        return 0;
                    }
                    if (node == null)
                        throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "The anchor is not a track in the window.");
                    if ("Effect".equals(node.type) != effect)
                        throw Errors.notApplied(
                                Reason.KIND_MISMATCH,
                                "The anchor must be in the same list as the new track: "
                                        + (effect ? "an effect track" : "a main track") + ".");
                    return tree.topLevelOrdinal(node);
                });
        return inside[0] != null ? inside[0] : new Place(null, index, null);
    }

    /** A place beside {@code anchor}, a track inside a group: the group's main list, listed in the window. */
    private Place inGroup(boolean before, TrackTree.Node anchor, boolean effect, TrackTree tree) {
        if (effect || "Effect".equals(anchor.type))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Effect tracks are inserted at top level; an anchor inside a group takes audio, instrument and "
                            + "file tracks only. Nothing changed.");
        List<TrackTree.Node> siblings = tree.children(anchor.parentId);
        int at = siblings.indexOf(anchor);
        return new Place(
                anchor.parentId,
                before ? at : at + 1,
                () -> before
                        ? window.at(anchor.slot).beforeTrackInsertionPoint()
                        : window.at(anchor.slot).afterTrackInsertionPoint());
    }

    private void group(HostOperation op, JsonObject p) {
        requireNoPending("grouping");
        selection.requireFree();
        Creation before = capture();
        if (!before.complete)
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Grouping requires a complete observed UUID/type/position window of at most " + HostLimits.TRACKS
                            + " tracks.");
        if (before.total >= HostLimits.TRACKS)
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    "The " + HostLimits.TRACKS
                            + "-track window is full: the new group could not be observed; nothing changed.");
        if (!before.tree.complete)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Grouping needs every track's parent observed (" + before.tree.reason + "); nothing changed.");
        List<TrackTree.Node> nodes = new ArrayList<>();
        for (JsonElement item : p.getAsJsonArray("targets")) {
            JsonObject ref = item.getAsJsonObject();
            String id = ref.get("id").getAsString();
            trackRefs.resolve(ref, true);
            TrackTree.Node node = before.tree.byId.get(id);
            if (node.master() || "Effect".equals(node.type))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Only audio, instrument, hybrid and group tracks can be grouped; "
                                + ref.get("name").getAsString() + " is " + node.type + ".");
            nodes.add(node);
        }
        String parent = nodes.get(0).parentId;
        for (TrackTree.Node node : nodes)
            if (!Objects.equals(node.parentId, parent))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "All targets must share one parent (top level or the same group); nothing changed.");
        nodes.sort(Comparator.comparingInt(n -> n.position));
        List<String> siblings = new ArrayList<>();
        for (TrackTree.Node node : before.tree.nodes)
            if (!node.master() && Objects.equals(node.parentId, parent)) siblings.add(node.id);
        int first = siblings.indexOf(nodes.get(0).id);
        for (int i = 0; i < nodes.size(); i++)
            if (first + i >= siblings.size() || !siblings.get(first + i).equals(nodes.get(i).id))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "The targets must be adjacent tracks of one parent, with no other track between them (moving tracks comes later); nothing changed.");
        List<Object> proxies = new ArrayList<>();
        List<String> ordered = new ArrayList<>();
        for (TrackTree.Node node : nodes) {
            proxies.add(window.bank().getItemAt(node.slot));
            ordered.add(node.id);
        }
        List<Object> groupProxies = new ArrayList<>();
        List<String> groupIds = new ArrayList<>();
        for (TrackTree.Node group : before.tree.groups(null)) {
            groupProxies.add(window.bank().getItemAt(group.slot));
            groupIds.add(group.id);
        }
        GroupAccess access = groupAccess.get(op);
        String name = p.has("name") ? p.get("name").getAsString() : null;
        // The native operation selects the new group: hold the selection lease like other selection-moving calls.
        selection.acquire(op);
        inserting = op;
        Runnable check = () -> {
            scheduler.check(op);
            transportSafety.recheck(op);
        };
        access.execute(() -> {
            try {
                JsonObject nativeInfo = access.group(proxies, ordered, groupProxies, groupIds, name, check, () -> {
                    check.run();
                    op.markDispatched();
                    holds.place(GROUP, "A prior tracks.group operation remains unattributed.");
                });
                Map<String, String> reported = TrackTree.reportedParents(nativeInfo);
                long until = Scheduler.earlier(scheduler.deadlineUntil(op), scheduler.now() + GROUP_OBSERVE_NANOS);
                scheduler.schedule(
                        op,
                        () -> {
                            window.rememberGroupParents(reported);
                            awaitGroup(op, p, before, ordered, parent, nativeInfo, until);
                        },
                        0);
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, error);
            }
        });
    }

    private void awaitGroup(
            HostOperation op,
            JsonObject p,
            Creation before,
            List<String> ids,
            String parent,
            JsonObject nativeInfo,
            long until) {
        String[] candidate = {null};
        scheduler.conclude(
                op,
                until,
                () -> groupStep(op, p, before, ids, parent, nativeInfo, candidate),
                () -> unknownGroup(op, p, Reason.NOT_OBSERVED, "group_membership_not_observed"));
    }

    /** The conclusion once the group is attributed (seen on two polls in a row) or cannot be; null to keep polling. */
    private Runnable groupStep(
            HostOperation op,
            JsonObject p,
            Creation before,
            List<String> ids,
            String parent,
            JsonObject nativeInfo,
            String[] candidate) {
        Creation after = capture();
        if (after.offset != before.offset || !after.ids.containsAll(before.ids))
            return () -> unknownGroup(op, p, Reason.TARGET_CHANGED, "track_window_or_existing_targets_changed");
        Set<String> added = new HashSet<>(after.ids);
        added.removeAll(before.ids);
        if (added.size() > 1 || after.total > before.total + 1)
            return () -> unknownGroup(op, p, Reason.SIDE_EFFECT, "ambiguous_added_tracks");
        String found = null;
        if (after.complete && after.tree.complete && added.size() == 1 && after.total == before.total + 1) {
            String id = added.iterator().next();
            TrackTree.Node group = after.tree.byId.get(id);
            boolean ok = group != null && group.group() && Objects.equals(group.parentId, parent);
            for (TrackTree.Node node : before.tree.nodes) {
                if (node.master()) continue;
                TrackTree.Node now = after.tree.byId.get(node.id);
                ok &= now != null && Objects.equals(now.parentId, ids.contains(node.id) ? id : node.parentId);
            }
            for (int i = 1; ok && i < ids.size(); i++)
                ok = after.tree.byId.get(ids.get(i - 1)).position < after.tree.byId.get(ids.get(i)).position;
            if (ok) found = id;
        }
        if (found != null && found.equals(candidate[0])) {
            String group = found;
            return () -> groupAttributed(op, p, ids, parent, nativeInfo, group);
        }
        candidate[0] = found;
        return null;
    }

    private void groupAttributed(
            HostOperation op, JsonObject p, List<String> ids, String parent, JsonObject nativeInfo, String found) {
        holds.release(GROUP);
        JsonObject info = nativeInfo.deepCopy();
        JsonArray children = new JsonArray();
        for (String id : ids) children.add(trackRefs.ref(window.trackSlot(id)));
        info.add("children", children);
        info.add("parent", parent == null ? JsonNull.INSTANCE : trackRefs.ref(window.trackSlot(parent)));
        info.addProperty("selectionSideEffect", "native_operation_selects_the_new_group");
        int slot = window.trackSlot(found);
        if (!p.has("name")) {
            JsonObject result = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
            result.add("ref", trackRefs.ref(slot));
            result.add("group", info);
            op.result.complete(result);
            return;
        }
        String name = p.get("name").getAsString();
        Track group = window.at(slot);
        scheduler.poll(
                op,
                scheduler.observeUntil(op),
                () -> !window.trackMatches(found, group)
                        || name.equals(group.name().get()),
                done -> {
                    boolean current = window.trackMatches(found, group);
                    String observed = current ? group.name().get() : null;
                    boolean named = current && name.equals(observed);
                    Reason reason = !current ? Reason.TARGET_CHANGED : named ? null : Reason.NOT_OBSERVED;
                    JsonObject field = Results.field(
                            new JsonPrimitive(name),
                            observed == null ? JsonNull.INSTANCE : new JsonPrimitive(observed),
                            named ? Outcome.APPLIED : Outcome.UNKNOWN,
                            reason,
                            Verification.API_READBACK);
                    JsonObject result =
                            Results.outcome(named ? Outcome.APPLIED : Outcome.UNKNOWN, Verification.API_READBACK);
                    if (reason != null) result.addProperty("reason", reason.wire());
                    if (current) result.add("ref", trackRefs.ref(window.trackSlot(found)));
                    JsonObject fields = new JsonObject();
                    fields.add("name", field);
                    result.add("fields", fields);
                    result.add("group", info);
                    op.result.complete(result);
                });
    }

    private void unknownGroup(HostOperation op, JsonObject p, Reason reason, String detail) {
        op.result.complete(unattributed(p, reason, detail, GROUP));
    }

    private JsonObject unattributed(JsonObject p, Reason reason, String detail, String hold) {
        JsonObject result = Results.unknown();
        result.addProperty("reason", reason.wire());
        result.addProperty("detail", detail);
        if (!hold.equals(DUPLICATE)) result.addProperty("nameApplied", false);
        result.add("requested", p);
        result.addProperty("next", "Inspect tracks.list, then ack " + hold + "; never retry before that.");
        return result;
    }

    private void delete(HostOperation op, MixModule.Target target) {
        if (!window.observed()) throw Errors.notApplied(Reason.NOT_READY, "Track bank has not reported its size yet.");
        mix.guard(op, target);
        int slot = window.trackSlot(target.id);
        JsonElement type = mix.meta(slot, "type"), index = mix.meta(slot, "index");
        if (type.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, "Track type has not been observed.");
        boolean group = type.getAsString().equals("Group");
        if (!group && !CHANNEL_TYPES.contains(type.getAsString()))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Only Audio, Instrument, Hybrid, Effect and Group tracks can be deleted; this track is "
                            + type.getAsString() + "; nothing changed.");
        Creation before = capture();
        if (!before.complete || !before.ids.contains(target.id))
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Deletion needs the whole project observed in the " + HostLimits.TRACKS
                            + "-track bank window (offset 0, at most " + HostLimits.TRACKS
                            + " tracks including group children and effect tracks, every UUID/type/position read); this project exceeds it or is not fully observed yet. Nothing changed.");
        Set<String> removed = new HashSet<>(Set.of(target.id));
        JsonArray children = new JsonArray();
        if (group) {
            if (!before.tree.complete)
                throw Errors.notApplied(
                        Reason.NOT_READY,
                        "Deleting a group needs every track's parent observed (" + before.tree.reason
                                + ") to know which tracks go with it; nothing changed.");
            TrackTree.Node node = before.tree.byId.get(target.id);
            TrackTree.requireListed(node, "deleted");
            for (TrackTree.Node child : before.tree.descendants(node)) {
                TrackTree.requireListed(child, "deleted");
                removed.add(child.id);
                children.add(trackRefs.ref(child.slot));
            }
        }
        transportSafety.recheck(op);
        mix.guard(op, target);
        op.markDispatched();
        JsonObject deleted = new JsonObject();
        deleted.addProperty("id", target.id);
        deleted.addProperty("name", window.at(slot).name().get());
        deleted.addProperty("type", type.getAsString());
        deleted.add("index", index);
        window.at(slot).deleteObject();
        awaitDeletion(op, removed, deleted, group ? children : null, before);
    }

    private void awaitDeletion(
            HostOperation op, Set<String> removed, JsonObject deleted, JsonArray children, Creation before) {
        // Ids only: a delete shifts every slot below, and each rebinds its metadata (type, index) a flush later.
        scheduler.poll(op, scheduler.deadlineUntil(op), () -> deletedFrom(captureIds(), before, removed), gone -> {
            Creation after = captureIds();
            JsonObject result = Results.outcome(gone ? Outcome.APPLIED : Outcome.UNKNOWN, Verification.API_READBACK);
            if (!gone) result.addProperty("reason", Reason.NOT_OBSERVED.wire());
            result.add("deleted", deleted);
            if (children != null) result.add("deletedChildren", children);
            result.addProperty("trackCountBefore", before.total);
            result.addProperty("trackCountAfter", after.total);
            op.result.complete(result);
        });
    }

    private static boolean deletedFrom(Creation after, Creation before, Set<String> removed) {
        Set<String> others = new HashSet<>(before.ids);
        others.removeAll(removed);
        return after.complete && after.total == before.total - removed.size() && after.ids.equals(others);
    }

    // ---------------------------------------------------------------- duplicate

    /** Duplicate one channel track with Channel.duplicate; the copy is attributed like an insertion. */
    private void duplicate(HostOperation op, JsonObject p, MixModule.Target target) {
        requireNoPending("track duplication");
        mix.guard(op, target);
        Creation before = capture();
        if (!before.complete || !before.tree.complete)
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Duplication needs the whole project observed in the " + HostLimits.TRACKS
                            + "-track window with every parent (" + before.tree.reason + "); nothing changed.");
        if (before.total >= HostLimits.TRACKS)
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    "The " + HostLimits.TRACKS
                            + "-track window is full: the copy could not be observed; nothing changed.");
        TrackTree.Node source = before.tree.byId.get(target.id);
        if (!CHANNEL_TYPES.contains(source.type))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Only Audio, Instrument, Hybrid and Effect tracks can be duplicated; this track is " + source.type
                            + "; nothing changed.");
        int devices = window.devices(source.slot).itemCount().get();
        inserting = op;
        scheduler.check(op);
        op.markDispatched();
        holds.place(DUPLICATE, "A prior tracks.duplicate copy remains unattributed.");
        window.at(source.slot).duplicate();
        String[] candidate = {null};
        scheduler.conclude(
                op,
                scheduler.deadlineUntil(op),
                () -> duplicateStep(op, p, before, source, devices, candidate),
                () -> op.result.complete(unattributed(p, Reason.NOT_OBSERVED, "unique_copy_not_observed", DUPLICATE)));
    }

    /** The conclusion once the copy is attributed (seen on two polls in a row) or cannot be; null to keep polling. */
    private Runnable duplicateStep(
            HostOperation op, JsonObject p, Creation before, TrackTree.Node source, int devices, String[] candidate) {
        Creation after = capture();
        if (after.offset != before.offset || !after.ids.containsAll(before.ids))
            return () -> op.result.complete(
                    unattributed(p, Reason.TARGET_CHANGED, "track_window_or_existing_targets_changed", DUPLICATE));
        Set<String> added = new HashSet<>(after.ids);
        added.removeAll(before.ids);
        if (added.size() > 1 || after.total > before.total + 1)
            return () -> op.result.complete(unattributed(p, Reason.SIDE_EFFECT, "ambiguous_added_tracks", DUPLICATE));
        String found = null;
        if (after.complete && after.tree.complete && added.size() == 1) {
            String id = added.iterator().next();
            TrackTree.Node copy = after.tree.byId.get(id), now = after.tree.byId.get(source.id);
            if (copy != null
                    && now != null
                    && source.type.equals(copy.type)
                    && Objects.equals(source.parentId, copy.parentId)
                    && copy.position == now.position + 1
                    && window.devices(copy.slot).itemCount().get() == devices) found = id;
        }
        if (found != null && found.equals(candidate[0])) {
            String copy = found;
            return () -> {
                holds.release(DUPLICATE);
                JsonObject result = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
                result.add("ref", trackRefs.ref(window.trackSlot(copy)));
                result.add("source", trackRefs.ref(window.trackSlot(source.id)));
                result.addProperty("deviceCount", devices);
                op.result.complete(result);
            };
        }
        candidate[0] = found;
        return null;
    }

    private void awaitInsertion(HostOperation op, JsonObject p, Creation before, Place place, String type) {
        String[] candidate = {null};
        // The whole request deadline: in a large project with the engine running, Bitwig adds the track only after
        // about 1.5 s (6.1.10), well past one observation window. Attribution still concludes on two equal polls.
        scheduler.conclude(
                op,
                scheduler.deadlineUntil(op),
                () -> insertionStep(op, p, before, place, type, candidate),
                () -> unknownInsertion(op, p, Reason.NOT_OBSERVED, "unique_added_track_not_observed"));
    }

    /**
     * The conclusion once the new track is attributed (seen on two polls in a row) or cannot be; null to keep polling.
     * A track made from a file must also carry the file's name, the evidence that the file made it.
     */
    private Runnable insertionStep(
            HostOperation op, JsonObject p, Creation before, Place place, String type, String[] candidate) {
        Creation after = capture();
        if (after.offset != before.offset || !after.ids.containsAll(before.ids))
            return () -> unknownInsertion(op, p, Reason.TARGET_CHANGED, "track_window_or_existing_targets_changed");
        Set<String> added = new HashSet<>(after.ids);
        added.removeAll(before.ids);
        if (added.size() > 1 || after.total > before.total + 1)
            return () -> unknownInsertion(op, p, Reason.SIDE_EFFECT, "ambiguous_added_tracks");
        if (after.complete && after.total == before.total + 1 && added.size() == 1) {
            String id = added.iterator().next();
            Track track = window.at(window.trackSlot(id));
            boolean effect = type.equals("effect");
            if (!before.groups && after.groups)
                return () -> unknownInsertion(op, p, Reason.SIDE_EFFECT, "group_appeared_during_insertion");
            // Application inserts into the root group's main or effect list: in a grouped project the index counts
            // only top-level tracks, so attribution needs the observed parent of the new track. Inside a group the
            // index counts that group's tracks.
            int oldSize;
            Integer observed;
            if (place.parent != null) {
                TrackTree.Node node = after.tree.complete ? after.tree.byId.get(id) : null;
                oldSize = before.tree.children(place.parent).size();
                observed = node != null && place.parent.equals(node.parentId)
                        ? after.tree.children(place.parent).indexOf(node)
                        : null;
            } else if (before.groups) {
                TrackTree.Node node = after.tree.complete ? after.tree.byId.get(id) : null;
                oldSize = before.tree.topLevelCount(effect);
                observed = node != null && node.topLevel ? after.tree.topLevelOrdinal(node) : null;
            } else {
                oldSize = effect ? before.effects : before.main;
                observed = ordinal(track, effect);
            }
            int expected = place.index == -1 ? oldSize : Math.min(place.index, oldSize);
            boolean named = !p.has("file")
                    || Params.stem(p.get("file").getAsString())
                            .equals(track.name().get());
            if (track.trackType().get().equalsIgnoreCase(type) && named && observed != null && observed == expected) {
                if (id.equals(candidate[0])) return () -> insertionAttributed(op, p, before, id, track, type, place);
                candidate[0] = id;
            } else candidate[0] = null;
        } else candidate[0] = null;
        return null;
    }

    private void insertionAttributed(
            HostOperation op, JsonObject p, Creation before, String id, Track track, String type, Place place) {
        holds.release(INSERTION);
        JsonObject info = new JsonObject();
        info.addProperty("identityScope", "observed_addition_not_factory_return_identity");
        info.addProperty("requestedPosition", place.index);
        info.addProperty("observedPosition", track.position().get());
        info.addProperty("type", type);
        info.addProperty(
                "parentScope",
                place.parent != null
                        ? "inside_group"
                        : before.groups ? "top_level_of_grouped_project" : "flat_project");
        if (place.parent != null) info.add("parent", trackRefs.ref(window.trackSlot(place.parent)));
        if (!p.has("file")) {
            mix.rename(op, id, p.get("name").getAsString(), info, "insertion");
            return;
        }
        JsonObject result = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
        result.add("ref", trackRefs.ref(window.trackSlot(id)));
        result.add("insertion", info);
        op.result.complete(result);
    }

    private int ordinal(Track candidate, boolean effect) {
        int ordinal = 0;
        for (int slot = 0; slot < HostLimits.TRACKS; slot++) {
            Track track = window.at(slot);
            if (!track.exists().get() || track.trackType().get().equals("Master")) continue;
            if (track.trackType().get().equals("Effect") == effect
                    && track.position().get() < candidate.position().get()) ordinal++;
        }
        return ordinal;
    }

    /** The window's offset, count and unique track ids, with no per-slot metadata. */
    private Creation captureIds() {
        Creation out = new Creation();
        out.offset = window.offset();
        out.total = window.total();
        boolean unique = true;
        for (int slot = 0; slot < HostLimits.TRACKS; slot++) {
            Track track = window.at(slot);
            if (!track.exists().get()) continue;
            String id = track.channelId().get();
            unique &= id != null && !id.isEmpty() && out.ids.add(id);
        }
        out.complete = unique && out.offset == 0 && out.total <= HostLimits.TRACKS && out.ids.size() == out.total;
        return out;
    }

    private Creation capture() {
        Creation out = captureIds();
        boolean observed = true;
        for (int slot = 0; slot < HostLimits.TRACKS; slot++) {
            if (!window.at(slot).exists().get()) continue;
            JsonElement observedType = mix.meta(slot, "type");
            if (observedType.isJsonNull() || mix.meta(slot, "index").isJsonNull()) {
                observed = false;
                continue;
            }
            String type = observedType.getAsString();
            out.groups |= type.equals("Group");
            if (type.equals("Effect")) out.effects++;
            else if (!type.equals("Master")) out.main++;
        }
        out.complete &= observed;
        out.tree = TrackTree.capture(window);
        out.groups |= out.tree.groups;
        return out;
    }

    private void unknownInsertion(HostOperation op, JsonObject p, Reason reason, String detail) {
        op.result.complete(unattributed(p, reason, detail, INSERTION));
    }

    private static final class Creation {
        final Set<String> ids = new HashSet<>();
        int offset, total, main, effects;
        boolean complete, groups;
        TrackTree tree;
    }
}
