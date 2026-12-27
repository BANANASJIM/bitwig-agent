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
import dev.bitwigagent.device.SlicingSettings;
import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.host.TrackRefs;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;

/**
 * Bitwig's Slice to Drum Machine and Slice to Multisample on one audio clip, launcher or arranger, without the dialog,
 * a selection or keyboard focus: the clip is cut into slices and a new instrument track is made with them and a note
 * clip that plays them. A slice to a sliced Sampler makes the track with a Sampler holding the clip's audio event,
 * sliced in Bitwig's default slicing or in the Sampler slicing mode the request maps to ({@link #samplerSlicing}), and a
 * note clip that plays its slices ({@link SamplerNotes}). The native task names the new
 * track by its id; the result waits for that track in the window and reads its note clip back natively. A slice is a
 * track factory: it holds {@link TrackFactories#SLICE} until its track is attributed.
 */
public final class ClipSlicer {
    /** The native slice; every method but {@link #execute} runs on the native document thread. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Slices the audio clip and makes the instrument track; the id of the one top-level track it added, or null
         * when it did not add exactly one.
         */
        String slice(AudioClipWrite.Clip clip, Slice slice, Runnable check, AudioClipWrite.Admit admit);

        /**
         * Makes a Sampler holding the clip's audio event, sliced in Bitwig's default slicing and then, unless {@code
         * slicing} is null, in the slicing mode and setting it names ({@link SlicingSettings#with}), and the
         * instrument track with it, in one Undo step; what it made.
         */
        Sampled sampler(AudioClipWrite.Clip clip, Runnable check, Shape admit, JsonObject slicing);

        /** The slices the Sampler {@code made} holds now, with their keys. */
        List<SamplerNotes.Slice> slices(Sampled made);

        /** Adds the note clip of {@code notes} on the new track, placed by the source, in its own Undo step. */
        void place(Sampled made, List<Note> notes);
    }

    /** Runs right before the sliced Sampler is made with the clip's kind and audio events: refuses, or dispatches. */
    @FunctionalInterface
    public interface Shape {
        void admit(boolean audio, int events);
    }

    /** What a slice to a sliced Sampler made. */
    public static final class Sampled {
        /** The id of the one top-level track it added; null when it did not add exactly one. */
        final String track;
        /** The Sampler's name. */
        final String device;
        /** The audio event the note clip plays the slices of. */
        final SamplerNotes.Event event;
        /** The slicing asked for and the slicing read back; both null for Bitwig's default slicing. */
        final SlicingSettings asked, slicing;
        /** The native objects the note clip is placed with; only the native port reads them. */
        public final Object handle;
        /** The slices the note clip plays (those on a MIDI key), once they settled. */
        int slices;

        public Sampled(
                String track,
                String device,
                SamplerNotes.Event event,
                SlicingSettings asked,
                SlicingSettings slicing,
                Object handle) {
            this.track = track;
            this.device = device;
            this.event = event;
            this.asked = asked;
            this.slicing = slicing;
            this.handle = handle;
        }
    }

    /** How a read-back note clip on the new track becomes the result: settles the write, or keeps its hold. */
    @FunctionalInterface
    private interface Finish {
        JsonObject finish(AudioClipWrite.Write write, JsonObject track, JsonObject clip, int notes);
    }

    /**
     * What a native slice made: the new track's id (null when not exactly one), how its note clip is reported, and the
     * sliced Sampler whose note clip is still to come (null for the other slices).
     */
    private static final class Made {
        final String track;
        final Finish finish;
        final Sampled sampled;

        Made(String track, Finish finish, Sampled sampled) {
            this.track = track;
            this.finish = finish;
            this.sampled = sampled;
        }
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

    static final String METHOD = "clips.slice", SLICED_SAMPLER = "slicedSampler";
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
    /** How long a sliced Sampler's slice count must stand still before its note clip is planned. */
    static final long SETTLED_NANOS = java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(250);
    /** The note clip Bitwig makes has no name (X12a probe, 6.1.7). */
    static final String NOTE_CLIP = "";

    private final LauncherState state;
    private final Scheduler scheduler;
    private final TrackRefs trackRefs;
    private final AudioClipWrite writes;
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
        writes = new AudioClipWrite(state, arranger);
        this.port = port;
        this.notes = notes;
    }

    static Slice slice(JsonObject p) {
        return new Slice(
                p.get("to").getAsString().equals("drumMachine"),
                MODES.get(by(p)),
                sensitivity(p),
                p.has("maxSlices") ? p.get("maxSlices").getAsInt() : HostLimits.MAX_SLICES);
    }

    /** The request's by (its wire name), or the default. */
    static String by(JsonObject p) {
        return p.has("by") ? p.get("by").getAsString() : DEFAULT_BY;
    }

    /**
     * The Sampler slicing a slice to a sliced Sampler asks for, as devices.sampler.slicing.set takes it, or null for
     * Bitwig's default (Divisions 8): by onset is Onsets (with the request's sensitivity), a note value is Beats of
     * that length and bar a whole note, both on the sample's own detected tempo; divisions is Divisions.
     */
    static JsonObject samplerSlicing(JsonObject p) {
        JsonObject out = new JsonObject();
        if (p.has("divisions")) {
            out.addProperty("mode", "divisions");
            out.add("divisions", p.get("divisions"));
        } else if (!p.has("by")) return null;
        else if (by(p).equals("onset")) {
            out.addProperty("mode", "onsets");
            if (p.has("sensitivity")) out.add("sensitivity", p.get("sensitivity"));
        } else {
            out.addProperty("mode", "beats");
            out.addProperty("beat", by(p).equals("bar") ? "1/1" : by(p));
        }
        return out;
    }

    /** The request's onset sensitivity, or the default. */
    static double sensitivity(JsonObject p) {
        return p.has("sensitivity") ? p.get("sensitivity").getAsDouble() : DEFAULT_SENSITIVITY;
    }

    /** Slices the target clip of {@code p}; {@code done} gets the result. */
    public void run(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject ref = p.getAsJsonObject("target");
        AudioClipWrite.Body<Access, Made> body;
        Access[] used = new Access[1];
        if (p.get("to").getAsString().equals(SLICED_SAMPLER))
            body = (access, write, dispatch) -> {
                used[0] = access;
                Sampled made = access.sampler(
                        write.clip,
                        write.check,
                        (audio, events) -> {
                            admitSampler(audio, events);
                            dispatch.run();
                        },
                        samplerSlicing(p));
                return new Made(made.track, (w, track, clip, notes) -> sampled(w, track, clip, notes, made), made);
            };
        else {
            Slice slice = slice(p);
            body = (access, write, dispatch) -> new Made(
                    access.slice(write.clip, slice, write.check, audio -> {
                        AudioClipWrite.requireAudio(audio, METHOD);
                        dispatch.run();
                    }),
                    ClipSlicer::cut,
                    null);
        }
        boolean onArranger = ArrangerEdits.isArranger(ref);
        NativeNotes.Access[] reader = new NativeNotes.Access[1];
        writes.run(
                op,
                ref,
                METHOD,
                true,
                () -> {
                    reader[0] = notes.get(op);
                    claim(op);
                },
                port,
                body,
                (step, write, made) -> {
                    Runnable await = () -> {
                        if (onArranger)
                            awaitArranger(
                                    step,
                                    write,
                                    reader[0],
                                    made,
                                    ref.get("start").getAsDouble());
                        else awaitLauncher(step, write, reader[0], made);
                    };
                    if (made.sampled == null || made.track == null) await.run();
                    else settle(step, write, used[0], made.sampled, new int[] {-1}, new long[1], await);
                },
                out -> done.accept(onArranger ? withSliceNext(out) : out));
    }

    /**
     * Reads the new Sampler's slices until their count has stood still, above zero, for {@link #SETTLED_NANOS}: Onsets,
     * Beats and Pitch slices of a file Bitwig is still analysing appear moments after the slicing (6.1.10: a fresh file
     * read 0 onset slices at once and 104 three seconds later). Then plans the note clip from them and places it, and
     * runs {@code next}; slices that do not settle before the request's deadline leave the track without its note clip,
     * unknown with the holds kept.
     */
    private void settle(
            HostOperation step,
            AudioClipWrite.Write write,
            Access access,
            Sampled made,
            int[] count,
            long[] since,
            Runnable next) {
        scheduler.afterNative(step, access::execute, () -> access.slices(made), slices -> {
            long now = scheduler.now();
            if (slices.size() != count[0]) {
                count[0] = slices.size();
                since[0] = now;
            }
            if (count[0] > 0 && now - since[0] >= SETTLED_NANOS)
                scheduler.afterNative(
                        step,
                        access::execute,
                        () -> {
                            List<Note> notes = SamplerNotes.notes(made.event, slices);
                            access.place(made, notes);
                            return notes.size();
                        },
                        placed -> {
                            made.slices = placed;
                            next.run();
                        });
            else if (scheduler.expired(scheduler.deadlineUntil(step)))
                step.result.complete(write.unresolved(
                        Reason.NOT_OBSERVED,
                        "The sliced Sampler track was made, but its slices had not settled (" + count[0]
                                + " read) by the deadline, so no note clip was added: Bitwig may still be analysing "
                                + "the audio. Inspect devices.sampler.get and tracks.list before anything else."));
            else
                scheduler.schedule(
                        step, () -> settle(step, write, access, made, count, since, next), Scheduler.POLL_MS);
        });
    }

    /** A sliced Sampler takes an audio clip with one audio event, warped or not. */
    static void admitSampler(boolean audio, int events) {
        AudioClipWrite.requireAudio(audio, METHOD);
        if (events != 1)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    SLICED_SAMPLER + " takes an audio clip with one audio event; this one has " + events + ".");
    }

    /**
     * The sliced Sampler's result once its note clip is read back: applied when the Sampler's slicing reads back as
     * asked and the clip holds one note per slice of the Sampler; otherwise unknown, with the clip's hold kept.
     */
    private static JsonObject sampled(
            AudioClipWrite.Write write, JsonObject track, JsonObject clip, int notes, Sampled made) {
        if (notes != made.slices || made.asked != null && !made.slicing.equals(made.asked))
            return write.unresolved(
                    Reason.READBACK_MISMATCH,
                    "The sliced Sampler track was made but read back with " + made.slices + " slices, " + notes
                            + " notes and other slicing than asked; inspect devices.sampler.get and notes.get before "
                            + "anything else.");
        write.settle();
        JsonObject out = applied(track, clip, notes);
        out.add("device", Refs.device(track, 0, made.device));
        if (made.slicing != null) {
            JsonObject slicing = new JsonObject();
            made.slicing.write(slicing);
            out.add("slicing", slicing);
        }
        return out;
    }

    /**
     * Refuses while another track creation is unattributed or in flight, or when the window is full (the new track
     * could not be observed); otherwise holds the factory as in flight until {@code op} dispatches or ends.
     */
    private void claim(HostOperation op) {
        if (state.window.full())
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    "The " + HostLimits.TRACKS + "-track window is full: the new track could not be observed; nothing "
                            + "was sent.");
        TrackFactories.claim(state.holds, op, METHOD);
    }

    /** Waits for the new track and its clip in the source's scene, then reads that clip's notes natively. */
    private void awaitLauncher(HostOperation step, AudioClipWrite.Write write, NativeNotes.Access reader, Made made) {
        Runnable unobserved = () -> step.result.complete(write.unresolved(Reason.NOT_OBSERVED, unobserved()));
        if (made.track == null) {
            unobserved.run();
            return;
        }
        LauncherTargets.Loc at = write.at;
        scheduler.poll(
                step,
                scheduler.deadlineUntil(step),
                () -> {
                    int track = state.window.find(made.track);
                    return track >= 0
                            && state.slots[track][at.position()]
                                    .api
                                    .hasContent()
                                    .get();
                },
                () -> {
                    int track = state.window.find(made.track);
                    LauncherState.Slot slot = state.slots[track][at.position()];
                    String name = slot.api.name().get();
                    scheduler.afterNative(
                            step, reader::execute, () -> reader.read(slot.api, made.track, name, write.check), clip -> {
                                state.holds.release(TrackFactories.SLICE);
                                LauncherTargets.Loc where = new LauncherTargets.Loc(
                                        track, at.scene, at.offset, trackRefs.ref(track), at.sceneRef);
                                step.result.complete(made.finish.finish(
                                        write, where.trackRef, state.targets.clipRef(where, name), clip.notes.size()));
                            });
                },
                unobserved);
    }

    /** Waits for the new track, then reads its note clip at the source clip's start natively. */
    private void awaitArranger(
            HostOperation step, AudioClipWrite.Write write, NativeNotes.Access reader, Made made, double start) {
        Runnable unobserved = () -> step.result.complete(write.unresolved(Reason.NOT_OBSERVED, unobserved()));
        if (made.track == null) {
            unobserved.run();
            return;
        }
        scheduler.poll(
                step,
                scheduler.deadlineUntil(step),
                () -> state.window.find(made.track) >= 0,
                () -> {
                    int track = state.window.find(made.track);
                    Track api = state.window.at(track);
                    JsonObject trackRef = trackRefs.ref(track), clip = Refs.arrangerClip(trackRef, start, NOTE_CLIP);
                    scheduler.afterNative(
                            step, reader::execute, () -> reader.readArranger(api, clip, write.check), read -> {
                                state.holds.release(TrackFactories.SLICE);
                                step.result.complete(made.finish.finish(write, trackRef, clip, read.notes.size()));
                            });
                },
                unobserved);
    }

    /** An arranger unknown's next names the slice's hold too while it is held. */
    private JsonObject withSliceNext(JsonObject out) {
        if (Results.outcomeOf(out) == Outcome.UNKNOWN)
            out.addProperty(
                    "next", TrackFactories.next(state.holds, out.get("next").getAsString()));
        return out;
    }

    /** A slice's result once its note clip is read back. */
    private static JsonObject cut(AudioClipWrite.Write write, JsonObject track, JsonObject clip, int notes) {
        write.settle();
        return applied(track, clip, notes);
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
                + "anything else.";
    }
}
