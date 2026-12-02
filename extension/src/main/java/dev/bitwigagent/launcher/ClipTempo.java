package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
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
    public interface Access {
        void execute(Runnable work);

        /**
         * Gives every audio event of {@code clip} the fixed tempo {@code tempo} (keeping its audio end, or its length
         * in beats) in one Undo step; the events' tempos and lengths before and after.
         */
        Stretched stretch(Clip clip, double tempo, boolean keepEnd, Runnable check, ClipSlicer.Admit admit);

        /** Sets the project tempo to the clip's tempo when {@code admit} takes it; the clip's tempo. */
        double project(Clip clip, Runnable check, Elevate admit);
    }

    /** Runs right before the project tempo write with whether the clip is audio and its tempo; false writes nothing. */
    @FunctionalInterface
    public interface Elevate {
        boolean admit(boolean audio, double tempo);
    }

    /** The clip a write names: a launcher slot (track UUID and name checked) or an arranger clip ref. */
    public static final class Clip {
        public final Object proxy;
        public final String trackId, name;
        public final JsonObject arrangerRef;

        private Clip(Object proxy, String trackId, String name, JsonObject arrangerRef) {
            this.proxy = proxy;
            this.trackId = trackId;
            this.name = name;
            this.arrangerRef = arrangerRef;
        }
    }

    /** The clip's audio events in order: each one's tempo (beats per minute) and length (beats). */
    public static final class Events {
        public final double[] tempo, length;

        public Events(double[] tempo, double[] length) {
            this.tempo = tempo;
            this.length = length;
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

    static final String AUTOMATION_NOTE = "Set Project Tempo temporarily overrides tempo automation, as in Bitwig.";

    private final LauncherState state;
    private final Scheduler scheduler;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;
    private final Transport transport;

    public ClipTempo(LauncherState state, ArrangerModule arranger, PortHandle<Access> port, Transport transport) {
        this.state = state;
        this.scheduler = state.scheduler;
        this.arranger = arranger;
        this.port = port;
        this.transport = transport;
        transport.tempo().value().markInterested();
    }

    /** clips.stretch with a tempo in BPM: Set Event Tempo on the target clip. */
    public void stretch(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        double tempo = p.get("tempo").getAsDouble();
        boolean keepEnd = !p.has("keepEnd") || p.get("keepEnd").getAsBoolean();
        Write write = (access, clip, check, dispatch) -> access.stretch(clip, tempo, keepEnd, check, audio -> {
            admit(audio, "clips.stretch with a tempo");
            dispatch.run();
        });
        run(
                op,
                p.getAsJsonObject("target"),
                STRETCH,
                true,
                write,
                (step, result) -> {
                    Stretched stretched = (Stretched) result.value;
                    JsonObject out;
                    if (matches(stretched.after.tempo, tempo)) {
                        result.settle.run();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = result.unresolved(
                                Reason.READBACK_MISMATCH,
                                "Set Event Tempo was sent but the audio events did not read back at " + tempo
                                        + " BPM.");
                    out.addProperty("tempo", tempo);
                    out.addProperty("keepEnd", keepEnd);
                    out.add("eventTempo", compared(stretched.before.tempo, stretched.after.tempo));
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
        boolean[] written = new boolean[1];
        Write write = (access, clip, check, dispatch) -> access.project(clip, check, (audio, tempo) -> {
            admit(audio, "setProjectTempo");
            written[0] = Math.abs(tempo - from) > EPS;
            if (written[0]) dispatch.run();
            return written[0];
        });
        run(
                op,
                ref,
                PROJECT,
                false,
                write,
                (step, result) -> {
                    double to = (Double) result.value;
                    if (!written[0]) {
                        step.result.complete(tempoResult(
                                Results.outcome(Outcome.ALREADY_MATCHED, Verification.API_READBACK), from, to));
                        return;
                    }
                    scheduler.poll(
                            step,
                            scheduler.observeUntil(step),
                            () -> Math.abs(transport.tempo().value().getRaw() - to) <= EPS,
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

    // ---- the shared native step ----

    /** The native part of a write: runs {@code dispatch} right before writing; its value goes to the {@link Then}. */
    private interface Write {
        Object run(Access access, Clip clip, Runnable check, Runnable dispatch);
    }

    /** What a write's native value becomes, on the controller thread. */
    private interface Then {
        void run(HostOperation step, Written result);
    }

    /** A write's native value with the hold it placed: how to lift it and the unknown that keeps it. */
    private static final class Written {
        final Object value;
        final Runnable settle;
        final Unresolved unresolved;

        Written(Object value, Runnable settle, Unresolved unresolved) {
            this.value = value;
            this.settle = settle;
            this.unresolved = unresolved;
        }

        JsonObject unresolved(Reason reason, String message) {
            return unresolved.result(reason, message);
        }
    }

    private interface Unresolved {
        JsonObject result(Reason reason, String message);
    }

    /**
     * Runs {@code write} on the clip {@code ref} names under a child step of {@code op}, then {@code then} gets the
     * native value and {@code done} the step's result. With {@code holds}, the dispatch holds what was written until it
     * reads back: an arranger clip's arranger writes, a launcher clip's slot ({@code method} names the hold). Without,
     * it only marks the request dispatched.
     */
    private void run(
            HostOperation op,
            JsonObject ref,
            String method,
            boolean holds,
            Write write,
            Then then,
            Consumer<JsonObject> done) {
        HostOperation step = op.child();
        if (ArrangerEdits.isArranger(ref)) {
            ArrangerModule.Session s = arranger.open(op, ref, holds);
            Access access = port.get(op);
            step.result.whenComplete((result, error) -> {
                if (error != null) op.fail(error);
                else done.accept(s.finish(result, null));
            });
            Clip clip = new Clip(s.track, s.id, null, ref);
            Runnable dispatch = holds
                    ? s.beforeWrite
                    : () -> {
                        s.check.run();
                        step.markDispatched();
                    };
            scheduler.afterNative(
                    step,
                    access::execute,
                    () -> write.run(access, clip, s.check, dispatch),
                    value -> then.run(step, new Written(value, s::settled, s::unresolved)));
            return;
        }
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.requireResolved(target.id(), target.scene());
            Access access = port.get(op);
            Clip clip = new Clip(
                    target.slot.api, target.id(), target.slot.api.name().get(), null);
            Object[] hold = new Object[1];
            step.result.whenComplete((result, error) -> {
                if (error != null) op.fail(error);
                else {
                    if (hold[0] != null && Results.outcomeOf(result) == Outcome.UNKNOWN)
                        result.addProperty(
                                "next", state.heldNext(result.get("message").getAsString()));
                    done.accept(result);
                }
            });
            scheduler.afterNative(
                    step,
                    access::execute,
                    () -> write.run(access, clip, state.nativeCheck(op, target), () -> {
                        step.markDispatched();
                        if (holds) hold[0] = state.hold(target, method);
                    }),
                    value -> then.run(
                            step,
                            new Written(
                                    value,
                                    () -> state.release(hold[0]),
                                    (reason, message) -> state.unresolved(new JsonObject(), reason, message))));
        });
    }

    static void admit(boolean audio, String what) {
        if (!audio) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, what + " takes an audio clip.");
    }

    static boolean matches(double[] tempos, double tempo) {
        for (double t : tempos) if (Math.abs(t - tempo) > EPS) return false;
        return true;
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
