package dev.bitwigagent.launcher;

import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import java.util.List;
import java.util.function.Consumer;

/**
 * The gain of one arranger audio clip: the gain change Bitwig's Gain +6dB/+1dB commands make on each audio event's
 * gain curve, by any whole dB, in one Undo step with no selection, read back natively. Launcher clips go through the
 * commands ({@link ClipCommands#gain}); on an arranger audio clip a command reached the previously selected clip (X9a
 * native E2E, 6.1.7), so it is never sent there.
 */
public final class ClipGain {
    /** The native gain write; {@link #gain} runs on the native document thread. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Reads the gain curve values of the clip's audio events and gives them to {@code admit} (null when the clip is
         * not audio); when it takes them, changes every event's gain by {@code db} in one Undo step. The curves before
         * and after.
         */
        Gained gain(AudioClipWrite.Clip clip, int db, Runnable check, Admit admit);
    }

    /** Runs right before the write with the curves, null for a clip that is not audio; false writes nothing. */
    @FunctionalInterface
    public interface Admit {
        boolean admit(List<double[]> before);
    }

    /** Each audio event's gain curve values before the write and after it. */
    public static final class Gained {
        public final List<double[]> before, after;

        public Gained(List<double[]> before, List<double[]> after) {
            this.before = before;
            this.after = after;
        }
    }

    static final String METHOD = "clips.gain";

    private final AudioClipWrite writes;
    private final PortHandle<Access> port;

    public ClipGain(LauncherState state, ArrangerModule arranger, PortHandle<Access> port) {
        writes = new AudioClipWrite(state, arranger);
        this.port = port;
    }

    /** clips.gain on an arranger clip: every audio event's gain changed by deltaDb, read back natively. */
    public void change(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject target = p.getAsJsonObject("target");
        int db = p.get("deltaDb").getAsInt();
        boolean[] written = new boolean[1];
        writes.run(
                op,
                target,
                METHOD,
                true,
                () -> {},
                port,
                (access, write, dispatch) -> access.gain(write.clip, db, write.check, before -> {
                    AudioClipWrite.requireAudio(before != null, METHOD);
                    if (before.isEmpty())
                        throw Errors.notApplied(
                                Reason.UNSUPPORTED_SCOPE, "The clip has no audio events; nothing was sent.");
                    written[0] = !AudioReadback.close(gained(before, db), before);
                    if (written[0]) dispatch.run();
                    return written[0];
                }),
                (step, write, gained) -> {
                    JsonObject out;
                    if (!written[0]) out = Results.outcome(Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
                    else if (AudioReadback.close(gained(gained.before, db), gained.after)) {
                        write.settle();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = write.unresolved(
                                Reason.READBACK_MISMATCH,
                                "The gain change was sent but the gain curves did not read back moved by " + db
                                        + " dB.");
                    out.addProperty("op", "gain");
                    out.add("ref", target);
                    JsonObject gain = new JsonObject();
                    gain.add("before", AudioReadback.decibels(gained.before));
                    gain.add("after", AudioReadback.decibels(gained.after));
                    out.add("gainDb", gain);
                    step.result.complete(out);
                },
                done);
    }

    private static List<double[]> gained(List<double[]> curves, int db) {
        return AudioReadback.gained(curves, new int[] {db});
    }
}
