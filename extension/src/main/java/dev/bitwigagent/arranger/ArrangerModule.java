package dev.bitwigagent.arranger;

import com.bitwig.extension.callback.*;
import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.core.BoundedJson;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.NativeTask;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import dev.bitwigagent.launcher.LauncherState;
import dev.bitwigagent.launcher.Note;
import java.util.*;
import java.util.function.Consumer;

/**
 * Arranger timeline clips on a track's main clip lane through exact version-gated native bindings. A listing's bar
 * positions follow the time signature changes on the transport's time signature lane.
 */
public final class ArrangerModule implements HostModule {
    static final Set<String> METHODS = Set.of("arranger.list");
    /** The track types with a main clip lane. */
    public static final Set<String> LANE_TYPES = Set.of("Audio", "Instrument", "Hybrid");

    public interface Access {
        void execute(Runnable work);

        JsonObject list(Object trackProxy, String trackId, Runnable check);

        JsonObject create(
                Object trackProxy,
                String trackId,
                double clipStart,
                double clipLength,
                String name,
                List<Note> notes,
                Runnable check,
                Runnable beforeWrite);

        JsonObject copyFromLauncher(
                Object trackProxy,
                Object slotProxy,
                String trackId,
                String expectedClipName,
                double clipStart,
                Runnable check,
                Runnable beforeWrite);

        /** The clip {@code ref} names, located by start and name; {@code op} is move, resize, rename or delete. */
        JsonObject edit(
                Object trackProxy, JsonObject ref, String op, JsonObject args, Runnable check, Runnable beforeWrite);
    }

    /** One native call on a resolved lane. */
    private interface Call {
        JsonObject run(Access bridge, Object track, String id, Runnable check, Runnable beforeWrite);
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final ProjectState projectState;
    private final TransportSafety transportSafety;
    private final PortHandle<Access> access;
    private final Holds holds;
    private final MarkerModule markers;
    private final Project project;
    private final PortHandle<AutomationModule.Access> lanes;
    private final TrackEpochs epochs;
    private volatile String signature;
    private volatile Double tempo;
    private static final String PENDING = "arranger.pending", QUARANTINE = "arranger.quarantine";

    public ArrangerModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackEpochs epochs,
            TrackRefs trackRefs,
            ProjectState projectState,
            TransportSafety transportSafety,
            PortHandle<Access> access,
            Holds holds,
            MarkerModule markers,
            Transport transport,
            Project project,
            PortHandle<AutomationModule.Access> lanes) {
        this.scheduler = scheduler;
        this.window = window;
        this.epochs = epochs;
        this.trackRefs = trackRefs;
        this.projectState = projectState;
        this.transportSafety = transportSafety;
        this.access = access;
        this.holds = holds;
        this.markers = markers;
        this.project = project;
        this.lanes = lanes;
        transport.tempo().value().addRawValueObserver((DoubleValueChangedCallback) v -> tempo = v);
        transport.timeSignature().addValueObserver((StringValueChangedCallback) v -> signature = (String) v);
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {}

    /** The track window's slots whose tracks have a main clip lane (audio, instrument, hybrid), in order. */
    List<Integer> laneSlots() {
        if (!window.observed()) throw Errors.notApplied(Reason.NOT_READY, "Track bank has not reported its size yet.");
        List<Integer> slots = new ArrayList<>();
        for (int i = 0; i < HostLimits.TRACKS; i++)
            if (window.at(i).exists().get()
                    && LANE_TYPES.contains(window.at(i).trackType().get())) slots.add(i);
        return slots;
    }

    /** The refs of the tracks with a main clip lane, in window order. */
    public List<JsonObject> laneTracks() {
        List<JsonObject> out = new ArrayList<>();
        for (int slot : laneSlots()) out.add(trackRefs.ref(slot));
        return out;
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        List<Integer> slots =
                p.has("target") ? List.of(trackRefs.resolve(p.getAsJsonObject("target"), false)) : laneSlots();
        int[] indexes = slots.stream().mapToInt(Integer::intValue).toArray();
        JsonObject[] refs = new JsonObject[indexes.length];
        for (int i = 0; i < indexes.length; i++) refs[i] = trackRefs.ref(indexes[i]);
        run(
                op,
                indexes,
                -1,
                false,
                (bridge, track, id, check, beforeWrite) -> bridge.list(track, id, check),
                results -> signatures(op, changes -> op.result.complete(timeline(results, refs, changes))));
    }

    /**
     * The time signature lane's points as {beat, bar length in beats}, in lane order, read natively; null when the lane
     * cannot be read (no binding, the transport changed, a display it cannot measure): bars then fall back to the
     * current time signature, as the listing says. Any other failure (deadline, cancel, a bug) fails the listing.
     */
    private void signatures(HostOperation op, Consumer<List<double[]>> then) {
        AutomationModule.Access lane;
        try {
            lane = lanes.get(op);
        } catch (RpcException unavailable) {
            if (!unread(unavailable)) throw unavailable;
            then.accept(null);
            return;
        }
        lane.execute(() -> {
            List<double[]> changes;
            try {
                changes = new ArrayList<>();
                AutomationLane.Observed read = lane.read(
                        project,
                        null,
                        AutomationModule.Target.transport(Refs.parameter(Refs.transport(), "timeSignature", null)),
                        List.of(),
                        () -> scheduler.check(op));
                for (AutomationLane.Point point : read.points)
                    changes.add(new double[] {point.beat, barBeats(read.display.apply(point.value))});
            } catch (RpcException error) {
                if (!unread(error)) {
                    scheduler.fail(op, error);
                    return;
                }
                changes = null;
            } catch (NumberFormatException | ArrayIndexOutOfBoundsException unmeasured) {
                changes = null;
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, error);
                return;
            }
            List<double[]> result = changes;
            scheduler.schedule(op, () -> then.accept(result), 0);
        });
    }

    /** Why a lane read leaves bars at the current time signature: no binding, or the transport changed under it. */
    private static boolean unread(RpcException error) {
        return error.is(Reason.NATIVE_UNAVAILABLE) || error.is(Reason.HOST_MISMATCH) || error.is(Reason.TARGET_CHANGED);
    }

    /** A bar's length in quarter notes for Bitwig's time signature text: "7/8", "3+3+2/8", "4/4,16". */
    static double barBeats(String signature) {
        String[] parts = signature.split("[/,]");
        int numerator = 0;
        for (String group : parts[0].split("\\+")) numerator += Integer.parseInt(group.trim());
        return numerator * 4.0 / Integer.parseInt(parts[1].trim());
    }

    /**
     * The 1-based bar at {@code beat}: with no time signature changes (or none read) at {@code current} bar length
     * (null while the time signature is unobserved), else at each change's bar length from its beat on, the first
     * change's also before it (a lane holds its first value until its first point). A change off a bar line counts the
     * bar before it fractionally; how Bitwig numbers bars there is not yet observed.
     */
    static Double bar(double beat, Double current, List<double[]> changes) {
        if (changes == null || changes.isEmpty()) return current == null ? null : 1 + beat / current;
        double bars = 0, at = 0, length = changes.get(0)[1];
        for (double[] change : changes) {
            if (change[0] >= beat) break;
            bars += (change[0] - at) / length;
            at = change[0];
            length = change[1];
        }
        return 1 + bars + (beat - at) / length;
    }

    /** Every listed lane's rows in track order, each lane sorted by start, with markers, tempo and bar positions. */
    private JsonObject timeline(List<JsonObject> results, JsonObject[] refs, List<double[]> changes) {
        JsonObject out = new JsonObject();
        JsonArray rows = new JsonArray();
        String signature = this.signature;
        Double barBeats = signature == null ? null : barBeats(signature);
        for (int i = 0; i < results.size(); i++) {
            JsonObject lane = shaped(results.get(i), refs[i]);
            List<JsonObject> clips = new ArrayList<>();
            for (JsonElement row : lane.remove("clips").getAsJsonArray()) clips.add(row.getAsJsonObject());
            clips.sort(Comparator.comparingDouble(c -> c.get("start").getAsDouble()));
            for (JsonObject clip : clips) {
                clip.addProperty("bar", bar(clip.get("start").getAsDouble(), barBeats, changes));
                rows.add(clip);
            }
            for (Map.Entry<String, JsonElement> e : lane.entrySet()) out.add(e.getKey(), e.getValue());
        }
        out.add("clips", rows);
        out.addProperty("count", rows.size());
        JsonObject marked = markers.list();
        out.add("markers", marked.get("markers"));
        out.add("markersComplete", marked.get("observationsComplete"));
        out.addProperty("tempo", tempo);
        out.addProperty("timeSignature", signature);
        out.addProperty(
                "barSource",
                changes == null
                        ? "currentTimeSignatureLaneUnread"
                        : changes.isEmpty() ? "currentTimeSignature" : "timeSignatureLane");
        out.add("window", Results.window(window.offset(), HostLimits.TRACKS, window.total()));
        return out;
    }

    /** A new arranger MIDI clip with {@code notes} (beats from the clip start); the track is resolved here. */
    public void create(
            HostOperation op,
            JsonObject trackRef,
            double clipStart,
            double clipLength,
            String name,
            List<Note> notes,
            Consumer<JsonObject> done) {
        int index = trackRefs.resolve(trackRef, false);
        if (!"Instrument".equals(window.at(index).trackType().get()))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "clips.insert makes MIDI note clips and needs an instrument track; use clips.copy for audio.");
        JsonObject current = trackRefs.ref(index);
        run(
                op,
                new int[] {index},
                -1,
                true,
                (bridge, track, id, check, beforeWrite) ->
                        bridge.create(track, id, clipStart, clipLength, name, notes, check, beforeWrite),
                results -> done.accept(writeResult(results.get(0), current)));
    }

    /** The launcher clip in {@code source}'s slot, copied onto the same track's timeline. */
    public void copyFromLauncher(
            HostOperation op, LauncherState.Target source, double clipStart, Consumer<JsonObject> done) {
        int index = source.at.track;
        String name = source.slot.api.name().get();
        run(
                op,
                new int[] {index},
                source.at.offset,
                true,
                (bridge, track, id, check, beforeWrite) ->
                        bridge.copyFromLauncher(track, source.slot.api, id, name, clipStart, check, beforeWrite),
                // read at completion: Bitwig may have renamed the track after the clip's file since the request
                results -> done.accept(writeResult(results.get(0), trackRefs.ref(index))));
    }

    /** An edit of the arranger clip {@code ref} names: move, resize, rename or delete. */
    public void edit(HostOperation op, JsonObject ref, String kind, JsonObject args, Consumer<JsonObject> done) {
        int index = trackRefs.resolve(ref.getAsJsonObject("track"), false);
        JsonObject trackRef = trackRefs.ref(index);
        run(
                op,
                new int[] {index},
                -1,
                true,
                (bridge, track, id, check, beforeWrite) -> bridge.edit(track, ref, kind, args, check, beforeWrite),
                results -> done.accept(writeResult(results.get(0), trackRef)));
    }

    private static JsonObject writeResult(JsonObject result, JsonObject trackRef) {
        JsonObject out = shaped(result, trackRef);
        BoundedJson.serialize(
                out,
                HostLimits.RESPONSE_CHARS,
                Reason.OUT_OF_BOUNDS,
                "Arranger response exceeds the bounded transport size.");
        return out;
    }

    /** The access result with arranger clip rows as refs plus values; indexes are no identity. */
    static JsonObject shaped(JsonObject result, JsonObject trackRef) {
        JsonObject out = result.deepCopy();
        out.remove("trackId");
        out.remove("lane");
        if (out.has("clips")) {
            JsonArray rows = new JsonArray();
            for (JsonElement row : out.getAsJsonArray("clips")) rows.add(row(trackRef, row.getAsJsonObject()));
            out.add("clips", rows);
        }
        if (out.has("previous")) out.add("previous", row(trackRef, out.getAsJsonObject("previous")));
        if (out.has("clip") && out.get("clip").isJsonObject()) {
            JsonObject clip = row(trackRef, out.getAsJsonObject("clip"));
            out.add("ref", clip.remove("ref"));
            out.add("clip", clip);
        }
        return out;
    }

    private static JsonObject row(JsonObject trackRef, JsonObject row) {
        JsonObject out = new JsonObject();
        out.add(
                "ref",
                Refs.arrangerClip(
                        trackRef,
                        row.get("start").getAsDouble(),
                        row.get("name").getAsString()));
        for (Map.Entry<String, JsonElement> e : row.entrySet())
            if (!e.getKey().equals("clipIndex")) out.add(e.getKey(), e.getValue());
        return out;
    }

    /**
     * One native arranger operation on the track of an arranger clip ref: opened by {@link #open}, which refuses while
     * another is pending or (for a write) while an earlier write's outcome is unknown.
     */
    public final class Session {
        public final Track track;
        public final String id;
        public final JsonObject trackRef;
        /** Every track the operation is on, the first being {@link #track}, in the order they were opened. */
        public final List<Track> tracks;

        public final List<String> ids;
        public final List<JsonObject> trackRefs;
        /** The request is live, the track window did not move and, for a write, the transport is still safe. */
        public final Runnable check;
        /** Checks and marks dispatch, reserving arranger writes through completion. */
        public final Runnable beforeWrite;

        private final HostOperation owner;
        private volatile boolean dispatched, settled;

        private Session(
                HostOperation owner,
                List<Track> tracks,
                List<String> ids,
                List<JsonObject> trackRefs,
                Runnable check,
                Runnable beforeWrite) {
            this.owner = owner;
            this.tracks = tracks;
            this.ids = ids;
            this.trackRefs = trackRefs;
            track = tracks.isEmpty() ? null : tracks.get(0);
            id = ids.isEmpty() ? null : ids.get(0);
            trackRef = trackRefs.isEmpty() ? null : trackRefs.get(0);
            this.check = check;
            this.beforeWrite = () -> {
                beforeWrite.run();
                dispatched = true;
            };
        }

        /** Whether {@link #beforeWrite} ran: a later failure may have left a change behind. */
        public boolean dispatched() {
            return dispatched;
        }

        /** The unknown result of a failure after the dispatch, with the quarantine's next step. */
        public JsonObject unresolved(Throwable failure) {
            RpcException error = Errors.cause(failure);
            return unresolved(error.reason, error.getMessage());
        }

        /** Records native readback. Result shaping can still fail, so this alone cannot lift quarantine. */
        public void settled() {
            settled = true;
        }

        /** Whether this operation still owns the in-flight quarantine. */
        public boolean held() {
            return dispatched && holds.keys(QUARANTINE, Object.class).contains(owner);
        }

        /** An unknown result: arranger writes stay refused until the agent inspects arranger.list and acks. */
        public JsonObject unresolved(Reason reason, String message) {
            JsonObject out = Results.unknown();
            out.addProperty("reason", reason.wire());
            out.addProperty("message", message);
            out.addProperty("next", next());
            return out;
        }

        /**
         * The answer of a step on this session that ended with {@code result} or {@code error}: a failure after the
         * dispatch is unknown, one before it the step's not_applied result. An unknown carries the quarantine's next
         * step, also one the request's own failure handling built (it names only the read).
         */
        public JsonObject finish(JsonObject result, Throwable error) {
            JsonObject out = error == null ? result : dispatched ? unresolved(error) : Errors.entryResult(error);
            if (dispatched && Results.outcomeOf(out) == Outcome.UNKNOWN) {
                // Quantize and slice explicitly settle an unchanged readback as not_observed without a hold.
                if (settled && error == null && new JsonPrimitive(Reason.NOT_OBSERVED.wire()).equals(out.get("reason")))
                    holds.release(QUARANTINE, owner);
                else out.addProperty("next", next());
            }
            return out;
        }

        /** What an unknown arranger write asks next: inspect arranger.list, then ack the quarantine. */
        public String next() {
            return holds.blocked(QUARANTINE, "", "Inspect arranger.list").next;
        }

        /** The clip ref of the arranger clip that starts at {@code start} on this track and is named {@code name}. */
        public JsonObject clipRef(double start, String name) {
            return Refs.arrangerClip(trackRef, start, name);
        }

        /** An arranger.list row of the track {@code i} opened (clipIndex dropped), as a ref plus values. */
        public JsonObject row(int i, JsonObject row) {
            return ArrangerModule.row(trackRefs.get(i), row);
        }
    }

    /** Opens a native arranger operation on the track {@code clipRef} names, held until {@code op} completes. */
    public Session open(HostOperation op, JsonObject clipRef, boolean write) {
        return open(op, List.of(clipRef.getAsJsonObject("track")), write);
    }

    /**
     * Opens a native arranger operation on the tracks {@code refs} name (resolved now; the first is the session's
     * track), held until {@code op} completes: any of them changing fails its check.
     */
    public Session open(HostOperation op, List<JsonObject> refs, boolean write) {
        return open(op, refs, write, -1);
    }

    /** As above; the scene window must also stay at {@code offset} (launcher slots the operation reads), -1 for any. */
    public Session open(HostOperation op, List<JsonObject> refs, boolean write, int offset) {
        int[] indexes = new int[refs.size()];
        List<Track> tracks = new ArrayList<>();
        List<String> ids = new ArrayList<>();
        List<JsonObject> current = new ArrayList<>();
        for (int i = 0; i < indexes.length; i++) {
            indexes[i] = trackRefs.resolve(refs.get(i), false);
            tracks.add(window.at(indexes[i]));
            ids.add(tracks.get(i).channelId().get());
            current.add(trackRefs.ref(indexes[i]));
        }
        String where = ids.size() == 1 ? "track " + ids.get(0) : ids.size() + " tracks";
        Runnable[] guards = guards(op, indexes, offset, write, where);
        holds.inFlight(PENDING, op, "A native arranger operation on " + where + " is running.");
        op.result.whenComplete((r, e) -> holds.release(PENDING, op));
        return new Session(op, tracks, ids, current, guards[0], guards[1]);
    }

    private Runnable[] guards(HostOperation op, int[] indexes, int offset, boolean write, String where) {
        if (holds.held(PENDING)) throw Errors.notApplied(Reason.BUSY, "Another native arranger operation is pending.");
        if (write)
            holds.requireClear(
                    QUARANTINE,
                    "Another native arranger operation is pending.",
                    "An earlier arranger clip write has an unknown outcome; arranger writes are refused.",
                    "Inspect arranger.list");
        if (write) projectState.requireReady();
        long[] epoch = new long[indexes.length];
        for (int i = 0; i < indexes.length; i++) epoch[i] = epochs.get(indexes[i]);
        if (write) op.inspect = dev.bitwigagent.core.Refs.read("clip:arranger");
        Runnable safety = write ? transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED) : null;
        Runnable check = () -> {
            scheduler.check(op);
            boolean moved = offset >= 0 && window.observedSceneOffset() != offset;
            for (int i = 0; i < indexes.length; i++) moved |= epochs.get(indexes[i]) != epoch[i];
            if (moved)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED,
                        "The track or scene window changed while the arranger operation was queued.");
            if (write) safety.run();
        };
        Runnable beforeWrite = () -> {
            check.run();
            holds.untilResult(
                    QUARANTINE,
                    op,
                    "Verifying an arranger clip write on " + where + ".",
                    "An arranger clip write on " + where + " has an unknown outcome.");
            op.markDispatched();
        };
        return new Runnable[] {check, beforeWrite};
    }

    private void run(
            HostOperation op, int[] indexes, int offset, boolean write, Call call, Consumer<List<JsonObject>> done) {
        Track[] tracks = new Track[indexes.length];
        String[] ids = new String[indexes.length];
        for (int i = 0; i < indexes.length; i++) {
            tracks[i] = window.at(indexes[i]);
            ids[i] = tracks[i].channelId().get();
        }
        String where = ids.length == 1 ? "track " + ids[0] : ids.length + " tracks";
        Runnable[] guards = guards(op, indexes, offset, write, where);
        Runnable check = guards[0], beforeWrite = guards[1];
        Access bridge = access.get(op);
        NativeTask.run(
                scheduler,
                holds,
                op,
                PENDING,
                "A native arranger operation on " + where + " is running.",
                bridge::execute,
                () -> {
                    check.run();
                    List<JsonObject> results = new ArrayList<>();
                    for (int i = 0; i < indexes.length; i++)
                        results.add(Errors.withInspect(
                                call.run(bridge, tracks[i], ids[i], check, beforeWrite), op.inspect));
                    return results;
                },
                results -> {
                    if (!write) check.run();
                    for (int i = 0; i < indexes.length; i++)
                        if (!window.trackMatches(ids[i], tracks[i]))
                            throw Errors.notApplied(Reason.TARGET_CHANGED, "Track target changed after native access.");
                    done.accept(results);
                });
    }
}
