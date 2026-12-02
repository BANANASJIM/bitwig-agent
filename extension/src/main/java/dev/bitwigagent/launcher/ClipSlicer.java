package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.host.TrackRefs;
import java.util.Map;
import java.util.function.Consumer;

/**
 * Bitwig's Slice to Drum Machine and Slice to Multisample on one audio clip, launcher or arranger, without the dialog,
 * a selection or keyboard focus: the clip is cut into slices and a new instrument track is made with them and a note
 * clip that plays them. The native task names the new track by its id; the result waits for that track in the window
 * and reads its note clip back natively. A slice is a track factory: it holds {@link TrackFactories#SLICE} until its
 * track is attributed.
 */
public final class ClipSlicer {
    /** The native slice; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /**
         * Slices the audio clip in the launcher slot (track UUID and name checked) and makes the instrument track; the
         * id of the one top-level track it added, or null when it did not add exactly one.
         */
        String launcher(Object slot, String trackId, String name, Slice slice, Runnable check, Admit admit);

        /** Slices the arranger audio clip {@code ref} names, as {@link #launcher}. */
        String arranger(Object trackProxy, JsonObject ref, Slice slice, Runnable check, Admit admit);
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
    public static final Map<String, String> MODES = Map.of(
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
    /** The note clip Bitwig makes has no name (X12a probe, 6.1.7). */
    static final String NOTE_CLIP = "";

    private final LauncherState state;
    private final Scheduler scheduler;
    private final TrackRefs trackRefs;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;
    private final PortHandle<NativeNotes.Access> notes;

    public ClipSlicer(
            LauncherState state,
            TrackRefs trackRefs,
            ArrangerModule arranger,
            PortHandle<Access> port,
            PortHandle<NativeNotes.Access> notes) {
        this.state = state;
        this.scheduler = state.scheduler;
        this.trackRefs = trackRefs;
        this.arranger = arranger;
        this.port = port;
        this.notes = notes;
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

    /**
     * Refuses while another track creation is unattributed or in flight, or when the window is full (the new track
     * could not be observed); otherwise holds the factory as in flight until {@code op} dispatches or ends.
     */
    private void claim(HostOperation op) {
        TrackFactories.requireAttributed(state.holds, METHOD);
        if (state.window.full())
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    "The " + HostLimits.TRACKS + "-track window is full: the new track could not be observed; nothing "
                            + "was sent.");
        state.holds.inFlight(TrackFactories.SLICE, "A clips.slice is making its track.");
        op.result.whenComplete((r, e) -> {
            if (!op.dispatched()) state.holds.release(TrackFactories.SLICE);
        });
    }

    /** From the dispatch on, the factory stays held until the new track is attributed or the agent acks it. */
    private void dispatched() {
        state.holds.place(TrackFactories.SLICE, "A prior clips.slice track remains unattributed.");
    }

    private void launcher(HostOperation op, JsonObject ref, Slice slice, Consumer<JsonObject> done) {
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.requireResolved(target.id(), target.scene());
            Access access = port.get(op);
            NativeNotes.Access reader = notes.get(op);
            claim(op);
            String id = target.id(), name = target.slot.api.name().get();
            Runnable check = state.nativeCheck(op, target);
            Object[] hold = new Object[1];
            HostOperation step = op.child();
            step.result.whenComplete((result, error) -> {
                if (hold[0] == null) {
                    if (error == null) done.accept(result);
                    else op.fail(error);
                    return;
                }
                JsonObject out = error == null ? result : Errors.entryResult(error);
                if (Results.outcomeOf(out) == Outcome.UNKNOWN)
                    out.addProperty("next", state.heldNext(out.get("message").getAsString()));
                done.accept(out);
            });
            scheduler.afterNative(
                    step,
                    access::execute,
                    () -> access.launcher(target.slot.api, id, name, slice, check, audio -> {
                        admit(audio);
                        step.markDispatched();
                        dispatched();
                        hold[0] = state.hold(target, METHOD);
                    }),
                    made -> awaitLauncher(step, at, made, reader, check, hold[0]));
        });
    }

    /** Waits for the new track and its clip in the source's scene, then reads that clip's notes natively. */
    private void awaitLauncher(
            HostOperation step,
            LauncherTargets.Loc at,
            String made,
            NativeNotes.Access reader,
            Runnable check,
            Object hold) {
        Runnable unobserved =
                () -> step.result.complete(state.unresolved(new JsonObject(), Reason.NOT_OBSERVED, unobserved()));
        if (made == null) {
            unobserved.run();
            return;
        }
        scheduler.poll(
                step,
                state.until(step),
                () -> {
                    int track = state.window.find(made);
                    return track >= 0
                            && state.slots[track][at.position()]
                                    .api
                                    .hasContent()
                                    .get();
                },
                () -> {
                    int track = state.window.find(made);
                    LauncherState.Slot slot = state.slots[track][at.position()];
                    String name = slot.api.name().get();
                    scheduler.afterNative(
                            step, reader::execute, () -> reader.read(slot.api, made, name, check), clip -> {
                                state.release(hold);
                                state.holds.release(TrackFactories.SLICE);
                                LauncherTargets.Loc where = new LauncherTargets.Loc(
                                        track, at.scene, at.offset, trackRefs.ref(track), at.sceneRef);
                                step.result.complete(
                                        applied(where.trackRef, state.targets.clipRef(where, name), clip.notes.size()));
                            });
                },
                unobserved);
    }

    private void arranger(HostOperation op, JsonObject ref, Slice slice, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        NativeNotes.Access reader = notes.get(op);
        claim(op);
        double start = ref.get("start").getAsDouble();
        HostOperation step = op.child();
        step.result.whenComplete((result, error) -> {
            if (error != null && !s.dispatched()) op.fail(error);
            else done.accept(s.finish(result, error));
        });
        scheduler.afterNative(
                step,
                access::execute,
                () -> access.arranger(s.track, ref, slice, s.check, audio -> {
                    admit(audio);
                    s.beforeWrite.run();
                    dispatched();
                }),
                made -> awaitArranger(step, s, reader, made, start));
    }

    /** Waits for the new track, then reads its note clip at the source clip's start natively. */
    private void awaitArranger(
            HostOperation step, ArrangerModule.Session s, NativeNotes.Access reader, String made, double start) {
        Runnable unobserved = () -> step.result.complete(s.unresolved(Reason.NOT_OBSERVED, unobserved()));
        if (made == null) {
            unobserved.run();
            return;
        }
        scheduler.poll(
                step,
                state.until(step),
                () -> state.window.find(made) >= 0,
                () -> {
                    int track = state.window.find(made);
                    Track api = state.window.at(track);
                    JsonObject trackRef = trackRefs.ref(track), clip = Refs.arrangerClip(trackRef, start, NOTE_CLIP);
                    scheduler.afterNative(
                            step, reader::execute, () -> reader.readArranger(api, clip, s.check), read -> {
                                s.settled();
                                state.holds.release(TrackFactories.SLICE);
                                step.result.complete(applied(trackRef, clip, read.notes.size()));
                            });
                },
                unobserved);
    }

    static void admit(boolean audio) {
        if (!audio) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "clips.slice takes an audio clip.");
    }

    private static JsonObject applied(JsonObject track, JsonObject clip, int slices) {
        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        out.add("track", track);
        out.add("clip", clip);
        out.addProperty("slices", slices);
        return out;
    }

    private static String unobserved() {
        return "The slice was sent but its new track and note clip were not observed; inspect tracks.list before "
                + "anything else. Track creation (tracks.insert, tracks.group, tracks.duplicate, clips.slice) stays "
                + "refused until you ack clips.slice as well.";
    }
}
