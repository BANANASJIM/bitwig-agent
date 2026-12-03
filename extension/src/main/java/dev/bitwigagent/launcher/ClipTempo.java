package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Batch;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.util.function.Consumer;

/**
 * Bitwig's Set Event Tempo and Set Project Tempo on one audio clip, launcher or arranger, without the dialog, a
 * selection or keyboard focus. Set Event Tempo gives the clip's audio events a fixed tempo and reads each event's tempo
 * back natively; Set Project Tempo sets the project tempo to the clip's tempo and reads the transport tempo back.
 */
public final class ClipTempo {
    /** The native tempo writes; every method but {@link #execute} runs on the native document thread. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Gives every audio event of {@code clip} the fixed tempo {@code tempo} (keeping its audio end, or its length
         * in beats) in one Undo step; the events' tempos and lengths before and after.
         */
        Stretched stretch(AudioClipWrite.Clip clip, double tempo, boolean keepEnd, Runnable check, Shape admit);

        /** Sets the project tempo to the clip's tempo when {@code admit} takes it; the clip's tempo. */
        double project(AudioClipWrite.Clip clip, Runnable check, Elevate admit);
    }

    /** Runs right before Set Event Tempo with the clip's audio events, null when it is not an audio clip. */
    @FunctionalInterface
    public interface Shape {
        void admit(Events events);
    }

    /** Runs right before the project tempo write with whether the clip is audio and its tempo; false writes nothing. */
    @FunctionalInterface
    public interface Elevate {
        boolean admit(boolean audio, double tempo);
    }

    /**
     * The clip's audio events in order: each one's tempo (beats per minute) and length (beats), and whether it plays
     * its audio linearly (a warp map of exactly two anchors), so that its tempo is a fixed tempo.
     */
    public static final class Events {
        public final double[] tempo, length;
        public final boolean[] linear;

        public Events(double[] tempo, double[] length, boolean[] linear) {
            this.tempo = tempo;
            this.length = length;
            this.linear = linear;
        }
    }

    /** The clip's audio events before and after Set Event Tempo. */
    public static final class Stretched {
        public final Events before, after;

        public Stretched(Events before, Events after) {
            this.before = before;
            this.after = after;
        }
    }

    static final String STRETCH = "clips.stretch", PROJECT = "clips.transform";
    /** Event tempos are float in Bitwig's model (140 read back as 139.999995, X12b probe). */
    static final double EPS = 0.01;
    /** The project tempo is a double: only an equal tempo is already matched. */
    static final double SAME_TEMPO = 1e-6;

    static final String AUTOMATION_NOTE = "Set Project Tempo temporarily overrides tempo automation, as in Bitwig.";

    private final Scheduler scheduler;
    private final AudioClipWrite writes;
    private final PortHandle<Access> port;
    private final Transport transport;

    public ClipTempo(LauncherState state, ArrangerModule arranger, PortHandle<Access> port, Transport transport) {
        this.scheduler = state.scheduler;
        writes = new AudioClipWrite(state, arranger);
        this.port = port;
        this.transport = transport;
        transport.tempo().value().markInterested();
        transport.tempo().hasAutomation().markInterested();
        transport.isPlaying().markInterested();
    }

    /** clips.stretch with a tempo in BPM: Set Event Tempo on the target clip. */
    public void stretch(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        double tempo = p.get("tempo").getAsDouble();
        boolean keepEnd = !p.has("keepEnd") || p.get("keepEnd").getAsBoolean();
        writes.run(
                op,
                p.getAsJsonObject("target"),
                STRETCH,
                true,
                () -> {},
                port,
                (access, write, dispatch) -> access.stretch(write.clip, tempo, keepEnd, write.check, events -> {
                    admit(events);
                    dispatch.run();
                }),
                (step, write, stretched) -> {
                    JsonObject out;
                    if (matches(stretched.after, tempo)) {
                        write.settle();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = write.unresolved(
                                Reason.READBACK_MISMATCH,
                                "Set Event Tempo was sent but the audio events did not read back at " + tempo
                                        + " BPM.");
                    out.addProperty("tempo", tempo);
                    out.addProperty("keepEnd", keepEnd);
                    out.add("eventTempo", tempos(stretched.before, stretched.after));
                    out.add("eventLength", compared(stretched.before.length, stretched.after.length));
                    out.add("ref", p.getAsJsonObject("target"));
                    step.result.complete(out);
                },
                done);
    }

    /**
     * clips.transform op setProjectTempo on its one target: the project tempo set to the clip's tempo, read back; the
     * batch result with the one entry.
     */
    public void project(HostOperation op, JsonObject ref, Consumer<JsonObject> done) {
        double from = transport.tempo().value().getRaw();
        // Bitwig's write also overrides tempo automation, so an equal tempo is matched only without any, stopped.
        boolean settled = !transport.isPlaying().get()
                && !transport.tempo().hasAutomation().get();
        boolean[] written = new boolean[1];
        writes.run(
                op,
                ref,
                PROJECT,
                false,
                () -> {},
                port,
                (access, write, dispatch) -> access.project(write.clip, write.check, (audio, tempo) -> {
                    AudioClipWrite.requireAudio(audio, "setProjectTempo");
                    // A clip made from an arranger range has no tempo (-1); Bitwig then leaves the project tempo.
                    if (tempo <= 0)
                        throw Errors.notApplied(
                                Reason.UNSUPPORTED_SCOPE,
                                "setProjectTempo takes a clip with a tempo of its own; this clip has none (a clip "
                                        + "copied from an arranger range has none).");
                    written[0] = !settled || Math.abs(tempo - from) > SAME_TEMPO;
                    if (written[0]) dispatch.run();
                    return written[0];
                }),
                (step, write, to) -> {
                    if (!written[0]) {
                        step.result.complete(tempoResult(
                                Results.outcome(Outcome.ALREADY_MATCHED, Verification.API_READBACK), from, to));
                        return;
                    }
                    scheduler.poll(
                            step,
                            scheduler.observeUntil(step),
                            () -> Math.abs(transport.tempo().value().getRaw() - to) <= SAME_TEMPO,
                            () -> step.result.complete(
                                    tempoResult(Results.outcome(Outcome.APPLIED, Verification.API_READBACK), from, to)),
                            () -> {
                                JsonObject out = Results.unknown();
                                out.addProperty("reason", Reason.NOT_OBSERVED.wire());
                                out.addProperty(
                                        "message",
                                        "The project tempo was sent but did not read back as " + to + " BPM; inspect "
                                                + "transport.get before anything else.");
                                step.result.complete(tempoResult(out, from, to));
                            });
                },
                entry -> {
                    entry.addProperty("op", "setProjectTempo");
                    entry.add("ref", ref);
                    Batch batch = new Batch(1);
                    batch.record(entry);
                    done.accept(batch.result());
                });
    }

    private JsonObject tempoResult(JsonObject out, double from, double to) {
        JsonObject tempo = new JsonObject();
        tempo.addProperty("from", from);
        tempo.addProperty("to", to);
        out.add("tempo", tempo);
        out.addProperty("note", AUTOMATION_NOTE);
        return out;
    }

    /** Refuses a clip Set Event Tempo would not be read back on: not audio, or no audio events. */
    static void admit(Events events) {
        AudioClipWrite.requireAudio(events != null, "clips.stretch with a tempo");
        if (events.tempo.length == 0)
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "The clip has no audio events; nothing was sent.");
    }

    /** Every event plays linearly at {@code tempo}: Set Event Tempo leaves each event at a fixed tempo. */
    static boolean matches(Events events, double tempo) {
        for (int i = 0; i < events.tempo.length; i++)
            if (!events.linear[i] || Math.abs(events.tempo[i] - tempo) > EPS) return false;
        return true;
    }

    /** Each event's fixed tempo before and after; null for a warped event, which has no one tempo. */
    private static JsonObject tempos(Events before, Events after) {
        JsonObject out = new JsonObject();
        out.add("before", fixed(before));
        out.add("after", fixed(after));
        return out;
    }

    private static JsonArray fixed(Events events) {
        JsonArray out = new JsonArray();
        for (int i = 0; i < events.tempo.length; i++)
            if (events.linear[i]) out.add(events.tempo[i]);
            else out.add(JsonNull.INSTANCE);
        return out;
    }

    private static JsonObject compared(double[] before, double[] after) {
        JsonObject out = new JsonObject();
        out.add("before", array(before));
        out.add("after", array(after));
        return out;
    }

    private static JsonArray array(double[] values) {
        JsonArray out = new JsonArray();
        for (double v : values) out.add(v);
        return out;
    }
}
