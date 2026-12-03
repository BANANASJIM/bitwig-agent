package dev.bitwigagent.launcher;

import com.google.gson.JsonArray;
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
import java.util.Set;
import java.util.function.Consumer;

/**
 * The pitch of one audio clip, launcher or arranger: every point of every audio event's Pitch expression moves by a
 * shift in semitones, as Bitwig's Transpose functions move it ("adjusting ... the pitch expression of each audio
 * event", User Guide, Clip Functions), here also by cents; one Undo step, no selection, read back natively.
 */
public final class ClipPitch {
    /** The native pitch write; {@link #shift} runs on the native document thread. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Reads the clip's audio events and gives them to {@code admit} (null when the clip is not audio); then adds
         * {@code semitones} to every Pitch point of every event, an event without one getting one at 0 first, in one
         * Undo step. The events before and after.
         */
        Shifted shift(AudioClipWrite.Clip clip, double semitones, Runnable check, Admit admit);
    }

    /** Runs right before the write with the clip's events, null for a clip that is not audio; refuses by throwing. */
    @FunctionalInterface
    public interface Admit {
        void admit(List<Event> before);
    }

    /** One audio event: its stretch mode (Bitwig's constant name) and the values of its Pitch points, in semitones. */
    public static final class Event {
        public final String stretchMode;
        public final double[] pitch;

        public Event(String stretchMode, double[] pitch) {
            this.stretchMode = stretchMode;
            this.pitch = pitch;
        }
    }

    /** The events before the write and after it. */
    public static final class Shifted {
        public final List<Event> before, after;

        public Shifted(List<Event> before, List<Event> after) {
            this.before = before;
            this.after = after;
        }
    }

    static final String METHOD = "clips.pitch";
    private static final double CENTS = 100;
    /** Two pitch values within rounding of each other. */
    private static final double EPS = 1e-9;
    /** The stretch modes that store pitch but do not play it (User Guide, Inspecting Audio Clips: Raw, Repitch). */
    private static final Set<String> UNPITCHED = Set.of("RAW", "REPITCH");

    private static final NoteFeatures.Expression PITCH = NoteFeatures.Expression.TRANSPOSE;

    private final AudioClipWrite writes;
    private final PortHandle<Access> port;

    public ClipPitch(LauncherState state, ArrangerModule arranger, PortHandle<Access> port) {
        writes = new AudioClipWrite(state, arranger);
        this.port = port;
    }

    /** The rule the schema cannot say: a nonzero shift. */
    static void validate(JsonObject p) {
        if (shift(p) == 0) throw Errors.invalid("give a nonzero semitones or cents");
    }

    private static double shift(JsonObject p) {
        return (p.has("semitones") ? p.get("semitones").getAsInt() : 0)
                + (p.has("cents") ? p.get("cents").getAsInt() : 0) / CENTS;
    }

    /** clips.pitch: every Pitch point of every audio event moved by the shift in one Undo step, read back natively. */
    public void shift(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject target = p.getAsJsonObject("target");
        double shift = shift(p);
        writes.run(
                op,
                target,
                METHOD,
                true,
                () -> {},
                port,
                (access, write, dispatch) -> access.shift(write.clip, shift, write.check, before -> {
                    AudioClipWrite.requireAudio(before != null, METHOD);
                    if (before.isEmpty())
                        throw Errors.notApplied(
                                Reason.UNSUPPORTED_SCOPE, "The clip has no audio events; nothing was sent.");
                    requireInRange(before, shift);
                    dispatch.run();
                }),
                (step, write, shifted) -> {
                    JsonObject out;
                    if (shifted(shifted, shift)) {
                        write.settle();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = write.unresolved(
                                Reason.READBACK_MISMATCH,
                                "The pitch shift was sent but the Pitch points did not read back moved by " + shift
                                        + " semitones.");
                    out.addProperty("shift", shift);
                    out.add("events", events(shifted));
                    if (shifted.after.stream().anyMatch(e -> UNPITCHED.contains(e.stretchMode)))
                        out.addProperty(
                                "note",
                                "an event with audible false is in a stretch mode (raw or repitch) that stores the pitch"
                                        + " without playing it; choose another stretch mode in the Inspector to hear it");
                    out.add("ref", target);
                    step.result.complete(out);
                },
                done);
    }

    /** Refuses a shift that would take a point outside Bitwig's pitch range, which would clamp it. */
    private static void requireInRange(List<Event> before, double shift) {
        for (Event e : before)
            for (double value : e.pitch.length == 0 ? new double[] {0} : e.pitch)
                if (value + shift < PITCH.min || value + shift > PITCH.max)
                    throw Errors.notApplied(
                            Reason.OUT_OF_BOUNDS,
                            "A Pitch point at " + value + " semitones would leave " + PITCH.min + ".." + PITCH.max
                                    + " (Bitwig would clamp it); nothing was sent.");
    }

    /** Whether every event's points moved by {@code shift}: an event without points has one at the shift. */
    private static boolean shifted(Shifted s, double shift) {
        if (s.before.size() != s.after.size()) return false;
        for (int i = 0; i < s.before.size(); i++) {
            double[] was = s.before.get(i).pitch.length == 0 ? new double[] {0} : s.before.get(i).pitch;
            double[] now = s.after.get(i).pitch;
            if (was.length != now.length) return false;
            for (int j = 0; j < was.length; j++) if (Math.abs(now[j] - (was[j] + shift)) > EPS) return false;
        }
        return true;
    }

    private static JsonArray events(Shifted s) {
        JsonArray out = new JsonArray();
        for (int i = 0; i < s.after.size(); i++) {
            JsonObject event = new JsonObject();
            event.addProperty("stretchMode", wire(s.after.get(i).stretchMode));
            event.addProperty("audible", !UNPITCHED.contains(s.after.get(i).stretchMode));
            JsonObject pitch = new JsonObject();
            pitch.add("before", values(i < s.before.size() ? s.before.get(i).pitch : new double[0]));
            pitch.add("after", values(s.after.get(i).pitch));
            event.add("pitch", pitch);
            out.add(event);
        }
        return out;
    }

    private static JsonArray values(double[] values) {
        JsonArray out = new JsonArray();
        for (double v : values) out.add(v);
        return out;
    }

    /** A host constant name in the wire's lower camel case: ELASTIQUE_PRO is elastiquePro. */
    static String wire(String constant) {
        StringBuilder out = new StringBuilder();
        for (String part : constant.toLowerCase(java.util.Locale.ROOT).split("_"))
            out.append(out.length() == 0 ? part : Character.toUpperCase(part.charAt(0)) + part.substring(1));
        return out.toString();
    }
}
