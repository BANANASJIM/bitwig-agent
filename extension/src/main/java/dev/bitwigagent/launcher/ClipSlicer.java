package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.TrackRefs;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;

/**
 * Bitwig's Slice to Drum Machine and Slice to Multisample on one audio clip, launcher or arranger, without the dialog,
 * a selection or keyboard focus: the clip is cut into slices and a new instrument track is made with them and a note
 * clip that plays them. Verified by the new track and its note clip being observed.
 */
public final class ClipSlicer {
    /** The native slice; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /**
         * Slices the audio clip in the launcher slot (track UUID and name checked) and makes the instrument track; the
         * number of slices dispatched.
         */
        int launcher(Object slot, String trackId, String name, Slice slice, Runnable check, Admit admit);

        /** Slices the arranger audio clip {@code ref} names, as {@link #launcher}. */
        int arranger(Object trackProxy, JsonObject ref, Slice slice, Runnable check, Admit admit);
    }

    /** Runs right before the dispatch with whether the clip is an audio clip: it refuses, or marks the dispatch. */
    @FunctionalInterface
    public interface Admit {
        void admit(boolean audio);
    }

    /** How to slice: Bitwig's slicing mode (its enum constant's name), the onset sensitivity and the slice limit. */
    public static final class Slice {
        public final boolean drumMachine;
        public final String mode;
        public final double sensitivity;
        public final int max;

        Slice(boolean drumMachine, String mode, double sensitivity, int max) {
            this.drumMachine = drumMachine;
            this.mode = mode;
            this.sensitivity = sensitivity;
            this.max = max;
        }
    }

    static final String METHOD = "clips.slice";
    /** Bitwig's slicing modes by wire name; its dialog's own defaults below. */
    static final Map<String, String> MODES = Map.of(
            "onset", "ONSET",
            "bar", "BAR",
            "1/2", "HALF_NOTE",
            "1/4", "QUARTER_NOTE",
            "1/8", "EIGHTH_NOTE",
            "1/16", "SIXTEENTH_NOTE",
            "1/32", "THIRTY_TWO_NOTE");

    static final String DEFAULT_BY = "1/8";
    static final double DEFAULT_SENSITIVITY = 1;
    static final int MAX_SLICES = 128;

    private final LauncherState state;
    private final Scheduler scheduler;
    private final TrackRefs trackRefs;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;
    private final PortHandle<ArrangerModule.Access> lanes;

    public ClipSlicer(
            LauncherState state,
            TrackRefs trackRefs,
            ArrangerModule arranger,
            PortHandle<Access> port,
            PortHandle<ArrangerModule.Access> lanes) {
        this.state = state;
        this.scheduler = state.scheduler;
        this.trackRefs = trackRefs;
        this.arranger = arranger;
        this.port = port;
        this.lanes = lanes;
    }

    static Slice slice(JsonObject p) {
        return new Slice(
                p.get("to").getAsString().equals("drumMachine"),
                MODES.get(p.has("by") ? p.get("by").getAsString() : DEFAULT_BY),
                p.has("sensitivity") ? p.get("sensitivity").getAsDouble() : DEFAULT_SENSITIVITY,
                p.has("maxSlices") ? p.get("maxSlices").getAsInt() : MAX_SLICES);
    }

    /** Slices the target clip of {@code p}; {@code done} gets the result. */
    public void run(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject ref = p.getAsJsonObject("target");
        Slice slice = slice(p);
        if (ArrangerEdits.isArranger(ref)) arranger(op, ref, slice, done);
        else launcher(op, ref, slice, done);
    }

    private void launcher(HostOperation op, JsonObject ref, Slice slice, Consumer<JsonObject> done) {
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.requireResolved(target.id(), target.scene());
            Access access = port.get(op);
            Set<String> before = state.window.channelIds();
            String id = target.id(), name = target.slot.api.name().get();
            Runnable check = state.nativeCheck(op, target);
            Object[] hold = new Object[1];
            scheduler.afterNative(
                    op,
                    access::execute,
                    () -> access.launcher(target.slot.api, id, name, slice, check, audio -> {
                        admit(audio);
                        op.markDispatched();
                        hold[0] = state.hold(target, METHOD);
                    }),
                    slices -> scheduler.conclude(
                            op,
                            state.until(op),
                            () -> {
                                JsonObject made = launcherMade(before, at, slices);
                                return made == null
                                        ? null
                                        : () -> {
                                            state.release(hold[0]);
                                            done.accept(made);
                                        };
                            },
                            () -> done.accept(state.unresolved(new JsonObject(), Reason.NOT_OBSERVED, unobserved()))));
        });
    }

    /** The result once a new track holds a clip in the source's scene; null until then. */
    private JsonObject launcherMade(Set<String> before, LauncherTargets.Loc at, int slices) {
        int track = state.window.added(before);
        if (track < 0) return null;
        LauncherState.Slot slot = state.slots[track][at.position()];
        if (!slot.api.hasContent().get()) return null;
        LauncherTargets.Loc made =
                new LauncherTargets.Loc(track, at.scene, at.offset, trackRefs.ref(track), at.sceneRef);
        return applied(
                made.trackRef, state.targets.clipRef(made, slot.api.name().get()), slices);
    }

    private void arranger(HostOperation op, JsonObject ref, Slice slice, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        ArrangerModule.Access reader = lanes.get(op);
        Set<String> before = state.window.channelIds();
        double start = ref.get("start").getAsDouble();
        scheduler.afterNative(
                op,
                access::execute,
                () -> access.arranger(s.track, ref, slice, s.check, audio -> {
                    admit(audio);
                    s.beforeWrite.run();
                }),
                slices -> awaitArranger(op, s, reader, before, start, slices, done));
    }

    /** Waits for the new track, then reads its timeline natively for the note clip at the source clip's start. */
    private void awaitArranger(
            HostOperation op,
            ArrangerModule.Session s,
            ArrangerModule.Access reader,
            Set<String> before,
            double start,
            int slices,
            Consumer<JsonObject> done) {
        long until = state.until(op);
        Runnable unobserved = () -> done.accept(s.unresolved(Reason.NOT_OBSERVED, unobserved()));
        scheduler.poll(
                op,
                until,
                () -> state.window.added(before) >= 0,
                () -> {
                    int track = state.window.added(before);
                    Track api = state.window.at(track);
                    String id = api.channelId().get();
                    scheduler.afterNative(op, reader::execute, () -> reader.list(api, id, s.check), rows -> {
                        JsonElement clip = noteClip(rows, start);
                        if (clip == null) {
                            unobserved.run();
                            return;
                        }
                        s.settled();
                        JsonObject trackRef = trackRefs.ref(track);
                        done.accept(applied(
                                trackRef,
                                Refs.arrangerClip(
                                        trackRef,
                                        start,
                                        clip.getAsJsonObject().get("name").getAsString()),
                                slices));
                    });
                },
                unobserved);
    }

    /** The clip row of the new track's timeline that starts at {@code start}; null when there is none. */
    static JsonElement noteClip(JsonObject rows, double start) {
        for (JsonElement row : rows.getAsJsonArray("clips"))
            if (row.getAsJsonObject().get("start").getAsDouble() == start) return row;
        return null;
    }

    static void admit(boolean audio) {
        if (!audio) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "clips.slice takes an audio clip.");
    }

    private static JsonObject applied(JsonObject track, JsonObject clip, int slices) {
        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
        out.add("track", track);
        out.add("clip", clip);
        out.addProperty("slices", slices);
        return out;
    }

    private static String unobserved() {
        return "The slice was sent but its new track and note clip were not observed; inspect tracks.list before "
                + "anything else.";
    }
}
