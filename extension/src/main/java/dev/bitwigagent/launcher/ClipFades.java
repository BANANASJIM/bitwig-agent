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
import java.util.Arrays;
import java.util.Map;
import java.util.function.Consumer;
import java.util.stream.Collectors;

/**
 * The clip-level fade in and fade out of one arranger audio clip, as the arranger clip Inspector's Fade section sets
 * them (Bitwig User Guide, The Inspector Panel on Arranger Clips, Fade Section): a length in beats (0 is no fade), a
 * curve and a level, written in one Undo step without a selection and read back natively. A launcher clip holds the
 * same fields but does not play them (a captured launcher clip with a fade in and a fade out set played at a constant
 * level, 6.1.7), so only arranger clips are taken.
 */
public final class ClipFades {
    /** The native fade writes; {@link #set} runs on the native document thread. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Reads the clip and gives it to {@code admit} (null when it is not an audio clip); when it takes it, writes
         * every field {@code patch} gives in one Undo step. The clip before and its fades after.
         */
        Faded set(AudioClipWrite.Clip clip, Fades patch, Runnable check, Admit admit);
    }

    /** Runs right before the write with the clip, null for a clip that is not audio; false writes nothing. */
    @FunctionalInterface
    public interface Admit {
        boolean admit(Observed before);
    }

    /** Bitwig's fade curves, linear and S-curve, by their host enum names. */
    public enum Shape {
        SLOPE("slope"),
        S_CURVE("sCurve");

        public final String wire;

        Shape(String wire) {
            this.wire = wire;
        }
    }

    /** The shapes by their wire names, which the schema limits a request to. */
    private static final Map<String, Shape> SHAPES =
            Arrays.stream(Shape.values()).collect(Collectors.toMap(s -> s.wire, s -> s));

    /**
     * One fade: its length in beats, its curve and its level, the linear gain at its midpoint (the Inspector shows it in
     * dB); in a patch, a null field is kept.
     */
    public static final class Fade {
        public final Double length, level;
        public final Shape shape;

        public Fade(Double length, Shape shape, Double level) {
            this.length = length;
            this.shape = shape;
            this.level = level;
        }

        /** Bitwig stores a fade length on the note grid, so a length matches on it. */
        boolean matches(Fade state) {
            return (length == null || Note.ticks(length) == Note.ticks(state.length))
                    && (shape == null || shape == state.shape)
                    && (level == null || level.equals(state.level));
        }

        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("length", length);
            out.addProperty("shape", shape.wire);
            out.addProperty("level", level);
            return out;
        }
    }

    /** A clip's fade in and fade out; in a patch, a null fade is kept. */
    public static final class Fades {
        public final Fade in, out;

        public Fades(Fade in, Fade out) {
            this.in = in;
            this.out = out;
        }

        boolean matches(Fades state) {
            return (in == null || in.matches(state.in)) && (out == null || out.matches(state.out));
        }

        JsonObject json() {
            JsonObject json = new JsonObject();
            json.add("in", in.json());
            json.add("out", out.json());
            return json;
        }
    }

    /** An audio clip's fades and its length in beats, which bounds them. */
    public static final class Observed {
        public final Fades fades;
        public final double length;

        public Observed(Fades fades, double length) {
            this.fades = fades;
            this.length = length;
        }
    }

    /** The clip before the write and its fades after it. */
    public static final class Faded {
        public final Observed before;
        public final Fades after;

        public Faded(Observed before, Fades after) {
            this.before = before;
            this.after = after;
        }
    }

    static final String METHOD = "clips.fades.set";
    private static final String[] SIDES = {"in", "out"};

    private final AudioClipWrite writes;
    private final PortHandle<Access> port;

    public ClipFades(LauncherState state, ArrangerModule arranger, PortHandle<Access> port) {
        writes = new AudioClipWrite(state, arranger);
        this.port = port;
    }

    /** The rule the schema cannot say: at least one field, in {@code in} or {@code out}. */
    static void validate(JsonObject p) {
        int fields = 0;
        for (String side : SIDES)
            if (p.has(side)) fields += p.getAsJsonObject(side).size();
        if (fields == 0) throw Errors.invalid("give in or out at least one of length, shape or level");
    }

    /** clips.fades.set: the given fade fields written in one Undo step, read back natively. */
    public void set(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject target = p.getAsJsonObject("target");
        Fades patch = new Fades(fade(p, "in"), fade(p, "out"));
        boolean[] written = new boolean[1];
        writes.run(
                op,
                target,
                METHOD,
                true,
                () -> {},
                port,
                (access, write, dispatch) -> access.set(write.clip, patch, write.check, before -> {
                    AudioClipWrite.requireAudio(before != null, METHOD);
                    written[0] = !patch.matches(before.fades);
                    if (written[0]) {
                        requireFits(patch, before);
                        dispatch.run();
                    }
                    return written[0];
                }),
                (step, write, faded) -> {
                    JsonObject out;
                    if (!written[0]) out = Results.outcome(Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
                    else if (patch.matches(faded.after)) {
                        write.settle();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = write.unresolved(
                                Reason.READBACK_MISMATCH, "The fades were sent but did not read back as requested.");
                    JsonObject fades = new JsonObject();
                    fades.add("before", faded.before.fades.json());
                    fades.add("after", faded.after.json());
                    out.add("fades", fades);
                    out.addProperty("clipLength", faded.before.length);
                    out.add("ref", target);
                    step.result.complete(out);
                },
                done);
    }

    /**
     * Refuses fades longer together than the clip: Bitwig clamps each to the clip's length and shortens the other fade
     * so both fit (observed on 6.1.7: a fade in of 100 beats on an 8-beat clip read back 8, its fade out 1 became 0).
     */
    private static void requireFits(Fades patch, Observed before) {
        double in = length(patch.in, before.fades.in), out = length(patch.out, before.fades.out);
        if (Note.ticks(in) + Note.ticks(out) > Note.ticks(before.length))
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "The fade in (" + in + ") and fade out (" + out + ") together exceed the clip's length ("
                            + before.length + " beats); Bitwig would shorten them. Nothing was sent.");
    }

    private static double length(Fade patch, Fade state) {
        return patch != null && patch.length != null ? patch.length : state.length;
    }

    private static Fade fade(JsonObject p, String side) {
        if (!p.has(side)) return null;
        JsonObject f = p.getAsJsonObject(side);
        return new Fade(
                f.has("length") ? f.get("length").getAsDouble() : null,
                f.has("shape") ? SHAPES.get(f.get("shape").getAsString()) : null,
                f.has("level") ? f.get("level").getAsDouble() : null);
    }
}
