package dev.bitwigagent.automation;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.core.BoundedJson;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueInput;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.device.ParameterResolver;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.RequestSnapshot;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import dev.bitwigagent.launcher.LauncherState;
import java.util.*;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Predicate;
import java.util.function.Supplier;

/**
 * Automation points of any automatable parameter ref (version-gated): the arranger lane of a track parameter or of a
 * transport lane, with {@code scope.clip} a clip's own automation clip (the launcher automation clip under a launcher
 * clip, the arranger automation clip at an arranger clip's place), or with {@code scope.automationClip} an arranger
 * automation clip on the lane; {@code automation.clips.insert} creates either. {@code automation.lanes.list} lists the
 * arranger lanes of one track, each with the parameter ref {@code automation.points.get} takes.
 */
public final class AutomationModule implements HostModule {
    static final String GET = "automation.points.get",
            SET = "automation.points.set",
            INSERT = "automation.clips.insert",
            LANES = "automation.lanes.list";
    static final Set<String> METHODS = Set.of(GET, SET, INSERT, LANES);
    static final String UNMAPPED =
            "parameter of a device inside a chain, a Remote Controls page, a modulator, a Grid module, a send outside the"
                    + " observed send window, a device outside the observed device window or a track control other than"
                    + " volume, pan, a send level or a MIDI lane: not mapped in this version";
    static final String UNREAD_BOOLEAN = "boolean values, which automation.points.get does not read";

    /**
     * Which parameter's lane: a track's volume, pan or MIDI parameter, a Grid module parameter, a device's direct
     * parameter or a transport lane; and where on it: the arranger, the launcher automation clip of {@link #clip}, or
     * the arranger automation clip at {@link #automationClip} (with {@link #arrangerClip}: at that clip's place).
     */
    public static final class Target {
        public final Kind kind;
        /** The root device the parameter is on or below; null for a track's own or a transport parameter. */
        public final DeviceSources.Source device;
        /** The parameter ref, as the request gave it. */
        public final JsonObject ref;
        /** The launcher clip whose automation clip is meant; null on the arranger. */
        public final Clip clip;
        /** The arranger automation clip meant, by its place on the lane; null otherwise. */
        public final AutomationLane.Span automationClip;
        /** The arranger clip ref whose place {@link #automationClip} is; null otherwise. */
        public final JsonObject arrangerClip;
        /** The controller Send proxy whose level is the parameter; null for every other kind. */
        public final Object send;

        public enum Kind {
            VOLUME,
            PAN,
            SEND,
            MIDI,
            GRID,
            DEVICE,
            TRANSPORT
        }

        /** A launcher clip: its slot proxy, the name it must still have and its absolute scene. */
        public static final class Clip {
            public final Object slot;
            public final String name;
            public final int scene;

            Clip(Object slot, String name, int scene) {
                this.slot = slot;
                this.name = name;
                this.scene = scene;
            }
        }

        /** The arranger lane of a transport parameter ref. */
        public static Target transport(JsonObject ref) {
            return new Target(Kind.TRANSPORT, null, ref, null, null, null, null);
        }

        Target(
                Kind kind,
                DeviceSources.Source device,
                JsonObject ref,
                Clip clip,
                AutomationLane.Span automationClip,
                JsonObject arrangerClip,
                Object send) {
            this.kind = kind;
            this.device = device;
            this.ref = ref;
            this.clip = clip;
            this.automationClip = automationClip;
            this.arrangerClip = arrangerClip;
            this.send = send;
        }

        /** This arranger clip target at the clip's place, as read on the lane. */
        Target at(AutomationLane.Span place) {
            return new Target(kind, device, ref, null, place, arrangerClip, send);
        }

        public UUID moduleId() {
            return UUID.fromString(ref.getAsJsonObject("owner").get("id").getAsString());
        }

        public String parameterId() {
            return ref.get("id").getAsString();
        }

        public MidiLane midi() {
            return MidiLane.parse(parameterId());
        }
    }

    /**
     * A send a send ref names: its track's window slot, its controller Send proxy, and the snapshot of what located it
     * (track, send window offset, the slot's existence and name), so a send that moves or is replaced is target_changed.
     */
    public interface Send {
        int trackSlot();

        Object proxy();

        RequestSnapshot snapshot();
    }

    /**
     * The native lane of one target; the adapter only reads and writes points, every rule is the caller's. {@code
     * proxy} is the track (and {@code trackId} its id), or the controller Project for a transport lane (id null).
     */
    public interface Access {
        void execute(Runnable work);

        /** The place (start and length) of the clip an arranger clip ref names on the track's main lane. */
        AutomationLane.Span place(Object trackProxy, String trackId, JsonObject clip, Runnable check);

        /** The lane now, with each of {@code displays} resolved on its parameter. */
        Observed read(Object proxy, String trackId, Target target, List<String> displays, Runnable check);

        /**
         * In one transaction: reads the lane, asks {@code plan} what to write and, unless that is empty, runs
         * {@code beforeWrite}, creates the arranger lane when missing, deletes and inserts, then reads the lane again.
         */
        Edited edit(
                Object proxy,
                String trackId,
                Target target,
                List<String> displays,
                Function<Observed, AutomationPlan.Write> plan,
                Runnable check,
                Runnable beforeWrite);

        /**
         * The automation clip of {@code target} (which has a clip or an automation clip scope): reads it and asks
         * {@code create} whether to create it; if so runs {@code beforeWrite} and in one transaction creates the arranger
         * lane when missing and the automation clip, then reads it again.
         */
        Inserted insert(
                Object proxy,
                String trackId,
                Target target,
                Predicate<Observed> create,
                Runnable check,
                Runnable beforeWrite);

        /** The ref ids of the track's MIDI automation lanes, in Bitwig's order (a group's are on its own channel). */
        List<String> midiLanes(Object trackProxy, String trackId, Runnable check);

        /**
         * The track's arranger lanes in Bitwig's order, each matched by identity to the native parameter of one of
         * {@code candidates} or of a direct parameter of one of {@code devices} (root devices of the track).
         */
        Lanes lanes(
                Object trackProxy,
                String trackId,
                List<Target> candidates,
                List<DeviceSources.Source> devices,
                Runnable check);
    }

    /** The lanes of a track as read, with the native version that answered. */
    public static final class Lanes {
        final List<Listed> lanes;
        final JsonObject provenance;

        public Lanes(List<Listed> lanes, JsonObject provenance) {
            this.lanes = lanes;
            this.provenance = provenance;
        }
    }

    /**
     * One lane: the candidate it is the lane of (an index, or -1), or the root device and direct parameter id it is
     * the lane of (both null when it is no candidate's), the parameter's own name (null when unreadable), its points
     * and its arranger automation clips. {@code pointsHash} is null when the lane's values are of a kind {@code
     * automation.points.get} does not read.
     */
    public static final class Listed {
        final int candidate;
        final DeviceSources.Source device;
        final String id, name;
        final int count, clips;
        /** The lane's points as automation.points.get reads them; null when they were not read (see {@link #hash}). */
        final List<AutomationLane.Point> points;
        /** Whether the lane's values are of a kind automation.points.get reads (a boolean parameter's are not). */
        final boolean readable;

        public Listed(
                int candidate,
                DeviceSources.Source device,
                String id,
                String name,
                int count,
                List<AutomationLane.Point> points,
                boolean readable,
                int clips) {
            this.candidate = candidate;
            this.device = device;
            this.id = id;
            this.name = name;
            this.count = count;
            this.points = points;
            this.readable = readable;
            this.clips = clips;
        }

        /** The adapter reads a lane's points only when it holds at most this many and their values are readable. */
        public static boolean readsPoints(int count, boolean readable) {
            return count <= AutomationLane.MAX_LANE && readable;
        }

        /** Why the lane has no pointsHash, or null when it has one. */
        String unhashed() {
            if (count > AutomationLane.MAX_LANE)
                return "the lane holds more than " + AutomationLane.MAX_LANE
                        + " points, the most automation.points.get reads";
            return readable ? null : UNREAD_BOOLEAN;
        }
    }

    /** What an edit saw: the lane before, the plan's write, and the lane after it (the same lane when nothing was written). */
    public static final class Edited {
        final Observed before, after;
        final AutomationPlan.Write write;
        final boolean created;

        public Edited(Observed before, AutomationPlan.Write write, Observed after, boolean created) {
            this.before = before;
            this.write = write;
            this.after = after;
            this.created = created;
        }
    }

    /** What an insert saw: the automation clip before and after (the same when one was there already). */
    public static final class Inserted {
        final Observed before, after;
        final boolean laneCreated;

        public Inserted(Observed before, Observed after, boolean laneCreated) {
            this.before = before;
            this.after = after;
            this.laneCreated = laneCreated;
        }
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final Project project;
    private final LauncherState launcher;
    private final ParameterResolver resolver;
    private final TransportSafety transportSafety;
    private final PortHandle<Access> access;
    private final Holds holds;
    private final TrackEpochs epochs;
    private final Function<JsonObject, Send> sends;
    private final Function<JsonObject, List<JsonObject>> sendRefs;
    private static final String PENDING = "automation.pending", QUARANTINE = "automation.quarantine";

    public AutomationModule(
            Scheduler scheduler,
            TrackWindow window,
            Project project,
            LauncherState launcher,
            ParameterResolver resolver,
            TransportSafety transportSafety,
            PortHandle<Access> access,
            Holds holds,
            Function<JsonObject, Send> sends,
            Function<JsonObject, List<JsonObject>> sendRefs) {
        this.scheduler = scheduler;
        this.window = window;
        this.project = project;
        this.launcher = launcher;
        this.resolver = resolver;
        this.transportSafety = transportSafety;
        this.access = access;
        this.holds = holds;
        this.epochs = new TrackEpochs(window);
        this.sends = sends;
        this.sendRefs = sendRefs;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        validateParams(method, p);
    }

    static void validateParams(String method, JsonObject p) {
        range(p);
        if (method.equals(SET)) points(p);
    }

    /**
     * Bitwig's tempo lane stores only linear points with curve 0 and no spread: it turns hold, a curve or a spread into
     * them (6.1.4 and 6.1.7), so such a point is refused before anything is written.
     */
    private static void linearOnTempo(JsonObject ref, List<AutomationPlan.Request> requests) {
        if (!ref.get("id").getAsString().equals("tempo")) return;
        for (AutomationPlan.Request r : requests)
            if (Boolean.FALSE.equals(r.linear)
                    || (r.curve != null && r.curve != 0)
                    || (r.spread != null && r.spread != 0))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Bitwig's tempo lane stores only linear points with curve 0 and no spread (it turns hold, a"
                                + " curve or a spread into them); write a step as two points at one beat.");
    }

    /** What the schema cannot say: the range is ordered. Bounds snap to the beat grid; {@code "all"} is ALL. */
    static double[] range(JsonObject p) {
        if (p.has("shift")) {
            if (p.has("range")) throw Errors.invalid("shift carries its own range; omit range");
            double[] shifted = bounds(p.getAsJsonObject("shift").getAsJsonObject("range"));
            if (shifted[0] == shifted[1]) throw Errors.invalid("shift.range.start must be less than shift.range.end");
            return shifted;
        }
        if (!p.has("range")) return null;
        if (p.get("range").isJsonPrimitive()) return AutomationLane.ALL;
        return bounds(p.getAsJsonObject("range"));
    }

    private static double[] bounds(JsonObject r) {
        double start = AutomationLane.Point.beat(r.get("start").getAsDouble()),
                end = AutomationLane.Point.beat(r.get("end").getAsDouble());
        if (start > end) throw Errors.invalid("range.start must not exceed range.end");
        return new double[] {start, end};
    }

    /** An arranger automation clip's place, as a scope names it: its start and length on the lane. */
    static AutomationLane.Span span(JsonObject clip) {
        return new AutomationLane.Span(
                clip.get("start").getAsDouble(), clip.get("length").getAsDouble());
    }

    /** A point's spread, normalized like its value. */
    private static double spread(double spread) {
        if (!(spread >= 0 && spread <= 1)) throw Errors.invalid("points[].spread must be from 0 to 1.");
        return spread;
    }

    /** A point's curve, within what Bitwig stores. */
    private static double curve(double curve) {
        if (!(Math.abs(curve) <= HostLimits.LIMITS.maxCurve))
            throw Errors.invalid("points[].curve must be from -" + HostLimits.LIMITS.maxCurve + " to "
                    + HostLimits.LIMITS.maxCurve + ".");
        return curve;
    }

    /**
     * Requested points: beats non-decreasing on the point grid and inside range when one is given; each knows its
     * place among the points at its beat.
     */
    static List<AutomationPlan.Request> points(JsonObject p) {
        double[] range = range(p);
        List<AutomationPlan.Request> out = new ArrayList<>();
        if (!p.has("points")) return out;
        for (JsonElement item : p.getAsJsonArray("points")) {
            JsonObject n = item.getAsJsonObject();
            double beat = AutomationLane.Point.beat(n.get("beat").getAsDouble());
            AutomationPlan.Request before = out.isEmpty() ? null : out.get(out.size() - 1);
            if (before != null && beat < before.beat)
                throw Errors.invalid("point beats must be non-decreasing on the 2^-20 beat grid");
            int ordinal = before != null && beat == before.beat ? before.ordinal + 1 : 0;
            if (!AutomationLane.inRange(beat, range)) throw Errors.invalid("every point must lie inside range");
            ValueInput value = ValueInput.parse("points[].value", n.get("value"));
            boolean display = value.form == ValueInput.Form.DISPLAY;
            out.add(new AutomationPlan.Request(
                    beat,
                    display ? null : value.normalized("points[].value"),
                    display ? value.text : null,
                    n.has("interpolation")
                            ? n.get("interpolation").getAsString().equals("linear")
                            : null,
                    n.has("curve") ? curve(n.get("curve").getAsDouble()) : null,
                    n.has("spread") ? spread(n.get("spread").getAsDouble()) : null,
                    ordinal));
        }
        return out;
    }

    /**
     * Which lane a parameter ref names, by its owner kind: a track's volume, pan or MIDI lane, a Grid module parameter or a
     * device's direct parameter. A Remote Control maps a device parameter and a modulator parameter has no lane here:
     * both are unsupported_scope before anything is resolved.
     */
    static Target.Kind kind(JsonObject ref) {
        switch (Refs.kind(ref.getAsJsonObject("owner"))) {
            case "track":
                String id = ref.get("id").getAsString();
                if (MidiLane.names(id)) return Target.Kind.MIDI;
                return id.equals("volume") ? Target.Kind.VOLUME : Target.Kind.PAN;
            case "gridModule":
                return Target.Kind.GRID;
            case "send":
                return Target.Kind.SEND;
            case "transport":
                return Target.Kind.TRANSPORT;
            case "device":
                return Target.Kind.DEVICE;
            case "remotePage":
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "automation.points does not take a Remote Control; target the device parameter it maps.",
                        "parameters.list");
            default:
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE, "automation.points does not take a modulator parameter.");
        }
    }

    /** A write into an automation clip needs the clip: a point write never creates it. */
    static AutomationPlan.Write inClip(AutomationPlan.Write write, Observed clip) {
        if (!write.empty && !clip.exists)
            throw Errors.notApplied(
                    Reason.TARGET_NOT_FOUND,
                    "No automation clip of this parameter at that scope; nothing was written.",
                    INSERT);
        return write;
    }

    /**
     * An arranger lane write never reaches behind an arranger automation clip, where Bitwig plays the clip instead of
     * the lane: with a range, the range must stay clear of every clip; without one, every listed point.
     */
    static void outsideClips(Observed lane, List<AutomationPlan.Request> points, double[] range) {
        for (AutomationLane.ArrangerClip read : lane.clips) {
            AutomationLane.Span clip = read.span;
            if (range != null
                    ? clip.covers(range[0], range[1])
                    : points.stream().anyMatch(p -> clip.covers(p.beat, p.beat)))
                throw Errors.notApplied(
                        Reason.OVERLAP,
                        "This write reaches behind " + clip
                                + ", where Bitwig plays the clip instead of the lane; nothing"
                                + " was written. Write into the clip with scope {automationClip: {start, length}}, or keep"
                                + " clear of it.",
                        SET);
        }
    }

    /**
     * Whether an insert creates the automation clip: not when it is there already. An arranger automation clip never
     * overlaps another: Bitwig's Insert Clip would cut the other one.
     */
    static boolean create(Target target, Observed before) {
        if (before.exists) return false;
        if (target.automationClip != null)
            for (AutomationLane.ArrangerClip clip : before.clips)
                if (clip.span.overlaps(target.automationClip))
                    throw Errors.notApplied(
                            Reason.OVERLAP,
                            "The new automation clip would overlap " + clip.span + "; nothing was written.");
        return true;
    }

    /** The read result: the lane as observed. */
    static JsonObject read(Observed lane, double[] range) {
        return AutomationLane.json(new JsonObject(), lane, range);
    }

    /** The write result: verified against the plan when it wrote, already_matched when it had nothing to write. */
    static JsonObject written(Edited edited, double[] range) {
        boolean applied = !edited.write.empty;
        if (applied) AutomationPlan.verify(edited.write, edited.after);
        JsonObject out = AutomationLane.json(
                Results.outcome(applied ? Outcome.APPLIED : Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK),
                edited.after,
                range);
        JsonObject before = new JsonObject();
        before.addProperty("count", edited.before.points.size());
        before.addProperty("pointsHash", AutomationLane.hash(edited.before.points));
        out.add("previous", before);
        out.add("summary", edited.write.summary(applied));
        out.addProperty("laneCreated", edited.created);
        out.addProperty("nativeUndo", applied);
        out.addProperty("undoGroupingVerified", false);
        return out;
    }

    /**
     * The insert result: applied when the automation clip appeared (on the arranger: and the lane holds exactly the
     * clips it held and the new one), already_matched when it was there.
     */
    static JsonObject inserted(Target target, Inserted inserted) {
        boolean applied = !inserted.before.exists;
        if (!inserted.after.exists
                || applied && target.automationClip != null && !added(inserted, target.automationClip))
            throw Errors.unknown(
                    Reason.READBACK_MISMATCH,
                    "The automation clip does not read back as inserted; inspect automation.points.get.");
        JsonObject out = AutomationLane.json(
                Results.outcome(applied ? Outcome.APPLIED : Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK),
                inserted.after,
                null);
        out.addProperty("laneCreated", inserted.laneCreated);
        out.addProperty("nativeUndo", applied);
        out.addProperty("undoGroupingVerified", false);
        return out;
    }

    private static boolean added(Inserted inserted, AutomationLane.Span clip) {
        List<AutomationLane.Span> expected = spans(inserted.before.clips);
        expected.add(clip);
        expected.sort(Comparator.comparingDouble(span -> span.start));
        return spans(inserted.after.clips).equals(expected);
    }

    private static List<AutomationLane.Span> spans(List<AutomationLane.ArrangerClip> clips) {
        List<AutomationLane.Span> out = new ArrayList<>();
        for (AutomationLane.ArrangerClip clip : clips) out.add(clip.span);
        return out;
    }

    // ---- dispatch ---------------------------------------------------------------------------------------------

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        boolean write = !method.equals(GET) && !method.equals(LANES);
        if (holds.held(PENDING))
            throw Errors.notApplied(Reason.BUSY, "Another native automation operation is pending.");
        if (write && holds.held(QUARANTINE))
            throw holds.blocked(
                    QUARANTINE,
                    "An earlier automation write has an unknown outcome; automation writes are refused.",
                    "Inspect automation.points.get");
        if (method.equals(LANES)) {
            lanes(op, p.getAsJsonObject("target"));
            return;
        }
        JsonObject ref = p.getAsJsonObject("target");
        Target.Kind kind = kind(ref);
        JsonObject scope = p.has("scope") ? p.getAsJsonObject("scope") : new JsonObject();
        JsonObject clip = scope.has("clip") ? scope.getAsJsonObject("clip") : null;
        AutomationLane.Span automationClip =
                scope.has("automationClip") ? span(scope.getAsJsonObject("automationClip")) : null;
        if (kind == Target.Kind.TRANSPORT) {
            if (p.has("scope")) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "A transport lane takes no scope.");
            if (method.equals(SET)) linearOnTempo(ref, points(p));
            Runnable check = () -> {
                scheduler.check(op);
                if (write) transportSafety.recheck(op);
            };
            run(op, p, method, Target.transport(ref), project, null, check, () -> {});
            return;
        }
        Send send = kind == Target.Kind.SEND ? sends.apply(ref.getAsJsonObject("owner")) : null;
        ParameterResolver.Resolved resolved = send == null ? resolver.resolve(ref) : null;
        DeviceSources.Source device = resolved == null ? null : resolved.device();
        int index = send != null
                ? send.trackSlot()
                : device == null ? ((ParameterResolver.TrackParameter) resolved).slot : device.track.slot;
        Track track = window.at(index);
        String id = track.channelId().get();
        RequestSnapshot snapshot = send == null ? resolved.snapshot() : send.snapshot();
        Object sendProxy = send == null ? null : send.proxy();
        Runnable check = check(op, index, write, List.of(snapshot));
        Runnable after = unchanged(id, track);
        if (clip == null) {
            run(
                    op,
                    p,
                    method,
                    new Target(kind, device, ref, null, automationClip, null, sendProxy),
                    track,
                    id,
                    check,
                    after);
            return;
        }
        if (!id.equals(clip.getAsJsonObject("track").get("id").getAsString()))
            throw Errors.notApplied(Reason.INVALID_TARGET, "scope.clip must be a clip on the parameter's own track.");
        if (clip.has("lane")) {
            run(op, p, method, new Target(kind, device, ref, null, null, clip, sendProxy), track, id, check, after);
            return;
        }
        launcher.targets.enterClip(op, clip, false, at -> {
            LauncherState.Target slot = launcher.target(at);
            LauncherState.ready(slot.slot);
            Runnable scene = launcher.nativeCheck(op, slot);
            Target target = new Target(
                    kind,
                    device,
                    ref,
                    new Target.Clip(slot.slot.api, slot.slot.api.name().get(), at.scene),
                    null,
                    null,
                    sendProxy);
            run(
                    op,
                    p,
                    method,
                    target,
                    track,
                    id,
                    () -> {
                        check.run();
                        scene.run();
                    },
                    after);
        });
    }

    /** Before every native step: the request is live, the track bank is as queued and nothing {@code seen} changed. */
    private Runnable check(HostOperation op, int index, boolean write, List<RequestSnapshot> seen) {
        long epoch = epochs.get(index);
        return () -> {
            scheduler.check(op);
            if (epochs.get(index) != epoch)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED, "Track bank changed while the automation operation was queued.");
            for (RequestSnapshot snapshot : seen) snapshot.require(op);
            if (write) transportSafety.recheck(op);
        };
    }

    /** Once the result is back on the controller thread: the track is still the one the request named. */
    private Runnable unchanged(String id, Track track) {
        return () -> {
            if (!window.trackMatches(id, track))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Track target changed after native access.");
        };
    }

    private static Target parameter(Target.Kind kind, JsonObject owner, String id, Object send) {
        return new Target(kind, null, Refs.parameter(owner, id, null), null, null, null, send);
    }

    /**
     * The arranger lanes of the track a ref names: one native pass over its lane set, each lane matched to the
     * parameter ref {@code automation.points.get} takes (volume, pan, a send level of the observed window, a MIDI lane,
     * a direct parameter of a root device) or listed with a null target and why.
     */
    private void lanes(HostOperation op, JsonObject trackRef) {
        ParameterResolver.TrackParameter at =
                (ParameterResolver.TrackParameter) resolver.resolve(Refs.parameter(trackRef, "volume", null));
        Track track = window.at(at.slot);
        String id = track.channelId().get();
        List<RequestSnapshot> seen = new ArrayList<>(List.of(at.snapshot()));
        List<Target> fixed = new ArrayList<>(List.of(
                parameter(Target.Kind.VOLUME, trackRef, "volume", null),
                parameter(Target.Kind.PAN, trackRef, "pan", null)));
        for (JsonObject sendRef : sendRefs.apply(trackRef)) {
            Send send = sends.apply(sendRef);
            seen.add(send.snapshot());
            fixed.add(parameter(Target.Kind.SEND, sendRef, "level", send.proxy()));
        }
        List<DeviceSources.Source> devices = resolver.rootDevices(at.slot);
        for (DeviceSources.Source device : devices) seen.add(RequestSnapshot.of(device));
        Access bridge = access.get(op);
        Runnable check = check(op, at.slot, false, seen);
        task(
                op,
                "track " + id,
                bridge,
                check,
                unchanged(id, track),
                () -> {
                    List<Target> candidates = new ArrayList<>(fixed);
                    for (String lane : bridge.midiLanes(track, id, check))
                        candidates.add(parameter(Target.Kind.MIDI, trackRef, lane, null));
                    Lanes read = bridge.lanes(track, id, candidates, devices, check);
                    JsonObject out = Results.readBy(new JsonObject(), Verification.NATIVE_READBACK);
                    out.add("lanes", lanes(candidates, read.lanes));
                    for (Map.Entry<String, JsonElement> field : read.provenance.entrySet())
                        out.add(field.getKey(), field.getValue());
                    return BoundedJson.serialize(
                            out,
                            HostLimits.RESPONSE_CHARS,
                            Reason.OUT_OF_BOUNDS,
                            "Automation lanes exceed the bounded transport size.");
                },
                out -> out.add("ref", trackRef));
    }

    /** The lane rows: the ref each lane maps to, or null with why. */
    static JsonArray lanes(List<Target> candidates, List<Listed> read) {
        JsonArray rows = new JsonArray();
        for (Listed lane : read) {
            JsonObject row = new JsonObject();
            JsonElement target = JsonNull.INSTANCE;
            if (lane.candidate >= 0) target = candidates.get(lane.candidate).ref;
            else if (lane.device != null) target = Refs.parameter(lane.device.ref(), lane.id, lane.name);
            row.add("target", target);
            row.addProperty("name", lane.name);
            row.addProperty("count", lane.count);
            String unhashed = lane.unhashed();
            row.addProperty("pointsHash", unhashed == null ? AutomationLane.hash(lane.points) : null);
            if (unhashed != null) row.addProperty("pointsHashReason", unhashed);
            row.addProperty("automationClips", lane.clips);
            if (target.isJsonNull()) row.addProperty("reason", UNMAPPED);
            rows.add(row);
        }
        return rows;
    }

    /**
     * Runs one native task for a read or write: {@code compute} runs on the document thread and returns the bounded
     * result, {@code check} before every native step and {@code after} then {@code finish} once it is back on the
     * controller thread.
     */
    private void task(
            HostOperation op,
            String what,
            Access bridge,
            Runnable check,
            Runnable after,
            Supplier<String> compute,
            Consumer<JsonObject> finish) {
        holds.inFlight(PENDING, "A native automation operation on " + what + " is running.");
        try {
            bridge.execute(() -> {
                try {
                    check.run();
                    String serialized = compute.get();
                    scheduler.schedule(
                            op,
                            () -> {
                                check.run();
                                after.run();
                                holds.release(PENDING);
                                JsonObject out =
                                        JsonParser.parseString(serialized).getAsJsonObject();
                                finish.accept(out);
                                op.result.complete(out);
                            },
                            0);
                } catch (RuntimeException | Error error) {
                    holds.release(PENDING);
                    op.fail(error);
                }
            });
        } catch (RuntimeException | Error error) {
            holds.release(PENDING);
            throw error;
        }
        op.result.whenComplete((r, e) -> holds.release(PENDING));
    }

    /**
     * Runs the read or write as one native task; {@code check} runs before every native step, {@code after} once the
     * result is back on the controller thread.
     */
    private void run(
            HostOperation op,
            JsonObject p,
            String method,
            Target scoped,
            Object proxy,
            String id,
            Runnable check,
            Runnable after) {
        Access bridge = access.get(op);
        boolean write = !method.equals(GET);
        String what = id == null ? "the transport" : "track " + id;
        Runnable beforeWrite = () -> {
            check.run();
            op.markDispatched();
            holds.place(QUARANTINE, "An automation write on " + what + " has an unknown outcome until read back.");
        };
        double[] range = range(p);
        task(
                op,
                what,
                bridge,
                check,
                () -> {
                    after.run();
                    if (write) holds.release(QUARANTINE);
                },
                () -> {
                    Target target = scoped.arrangerClip == null
                            ? scoped
                            : scoped.at(bridge.place(proxy, id, scoped.arrangerClip, check));
                    JsonObject result;
                    if (method.equals(INSERT))
                        result = inserted(
                                target,
                                bridge.insert(proxy, id, target, before -> create(target, before), check, beforeWrite));
                    else if (write) {
                        List<AutomationPlan.Request> requests = points(p);
                        String expected = p.has("expect")
                                ? p.getAsJsonObject("expect").get("pointsHash").getAsString()
                                : null;
                        JsonObject shift = p.has("shift") ? p.getAsJsonObject("shift") : null;
                        AutomationPlan plan = shift == null
                                ? new AutomationPlan(expected, requests, range)
                                : AutomationPlan.shifting(
                                        expected,
                                        range,
                                        shift.has("offset")
                                                ? shift.get("offset").getAsDouble()
                                                : 0,
                                        shift.has("scale") ? shift.get("scale").getAsDouble() : 1);
                        Function<Observed, AutomationPlan.Write> planned =
                                target.clip == null && target.automationClip == null
                                        ? lane -> {
                                            outsideClips(lane, requests, range);
                                            return plan.apply(lane);
                                        }
                                        : clip -> inClip(plan.apply(clip), clip);
                        result = written(
                                bridge.edit(proxy, id, target, plan.displays(), planned, check, beforeWrite), range);
                    } else result = read(bridge.read(proxy, id, target, List.of(), check), range);
                    return BoundedJson.serialize(
                            result,
                            HostLimits.RESPONSE_CHARS,
                            Reason.OUT_OF_BOUNDS,
                            "Automation response exceeds the bounded transport size; pass a smaller range.");
                },
                out -> {
                    out.add("ref", scoped.ref);
                    if (p.has("scope")) out.add("scope", p.get("scope"));
                });
    }
}
