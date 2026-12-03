package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.NoteOccurrence;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import java.math.BigDecimal;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Objects;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * The operators and expressions of one note, canonical: floats are kept as float32 (the comparison the design uses for
 * them), velocities as MIDI steps, a recurrence mask only up to its length. An operator that is off is null whatever
 * value Bitwig keeps behind its switch, so two notes that play alike compare equal. Values at their default and
 * operators that are off are left out of the record, so a plain note keeps its four fields.
 */
public final class NoteFeatures {
    /** Bitwig's release velocity of a new note: 100/127 ({@code note.create} with no release velocity). */
    public static final int DEFAULT_RELEASE_VELOCITY = 100;

    /** The operator keys of the record, in the order notes.get lists them. */
    public static final List<String> OPERATOR_KEYS =
            List.of("chance", "velocitySpread", "releaseVelocity", "repeat", "recurrence", "occurrence", "muted");
    /** The expression keys, in the order notes.get lists them after the operators. */
    public static final List<String> EXPRESSION_KEYS =
            Arrays.stream(Expression.values()).map(e -> e.wire).collect(Collectors.toUnmodifiableList());
    /** The record's feature keys, in the order notes.get lists them. */
    static final List<String> KEYS =
            Stream.concat(OPERATOR_KEYS.stream(), EXPRESSION_KEYS.stream()).collect(Collectors.toUnmodifiableList());

    /** Whether a note record names any operator or expression, a value or null. */
    public static boolean named(JsonObject note) {
        for (String key : KEYS) if (note.has(key)) return true;
        return false;
    }

    /**
     * A note expression: the value at the note's start, in the units of the public API setters. The setter takes the
     * stored 0..1 value {@code (value - min) / (max - min)} (the API's conversion for timbre, pan and transpose, the
     * identity for pressure and gain); a curve point reads back in natural units, which are the record's units except
     * for gain, whose point reads twice the stored value (gain 0..2, 60 * log10 dB; stored 0.5 = 0 dB is neutral;
     * native E2E on 6.1.7). Formant is not in the record: Bitwig's setter fails on it.
     */
    public enum Expression {
        TIMBRE("timbre", -1, 1, 0, 1),
        PRESSURE("pressure", 0, 1, 0, 1),
        PAN("pan", -1, 1, 0, 1),
        GAIN("gain", 0, 1, 0.5, 2),
        TRANSPOSE("transpose", -96, 96, 0, 1);

        public final String wire;
        final double min, max, point;
        /** The value of a note without a curve for this expression. */
        public final float neutral;

        Expression(String wire, double min, double max, double neutral, double point) {
            this.wire = wire;
            this.min = min;
            this.max = max;
            this.neutral = (float) neutral;
            this.point = point;
        }

        /** The 0..1 value Bitwig's setter takes for {@code value}. */
        public double toStored(double value) {
            return (value - min) / (max - min);
        }

        /** The record's value for a curve point's value. */
        public double fromPoint(double pointValue) {
            return pointValue / point;
        }
    }

    /** Repeats: count (negative counts are Bitwig's rate-based repeats), curve, velocity end and velocity curve. */
    public static final class Repeat {
        public final int count;
        public final float curve, velocityEnd, velocityCurve;

        public Repeat(int count, double curve, double velocityEnd, double velocityCurve) {
            this.count = count;
            this.curve = f32(curve);
            this.velocityEnd = f32(velocityEnd);
            this.velocityCurve = f32(velocityCurve);
        }

        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("count", count);
            out.add("curve", number(curve));
            out.add("velocityEnd", number(velocityEnd));
            out.add("velocityCurve", number(velocityCurve));
            return out;
        }

        @Override
        public boolean equals(Object other) {
            if (!(other instanceof Repeat)) return false;
            Repeat r = (Repeat) other;
            return count == r.count
                    && curve == r.curve
                    && velocityEnd == r.velocityEnd
                    && velocityCurve == r.velocityCurve;
        }

        @Override
        public int hashCode() {
            return Objects.hash(count, curve, velocityEnd, velocityCurve);
        }
    }

    /**
     * Recurrence: a cycle of {@code length} (1..8) loop passes and which of them play. Bitwig keeps both in one int,
     * {@code (length - 1) | (mask << 3)}, with an 8-bit mask. Assumed and not yet checked natively: mask bit i (least
     * significant first) is pass i + 1 of the cycle. Only {@link #pack} and {@link #unpack} depend on that order.
     */
    public static final class Recurrence {
        public final int length, mask;

        /** {@code mask} bits at or above {@code length} are dropped: they play no pass. */
        public Recurrence(int length, int mask) {
            this.length = length;
            this.mask = mask & ((1 << length) - 1);
        }

        /** One pass that plays: every pass plays, Bitwig's value for a new note. */
        public static final Recurrence ALWAYS = new Recurrence(1, 1);

        public static Recurrence unpack(int packed) {
            return new Recurrence((packed & 7) + 1, (packed >> 3) & 0xff);
        }

        public int pack() {
            return (length - 1) | (mask << 3);
        }

        public boolean plays(int pass) {
            return (mask >> pass & 1) != 0;
        }

        static Recurrence of(JsonObject json) {
            int length = json.get("length").getAsInt(), mask = 0;
            JsonArray passes = json.getAsJsonArray("mask");
            for (int i = 0; i < Math.min(length, passes.size()); i++)
                if (passes.get(i).getAsBoolean()) mask |= 1 << i;
            return new Recurrence(length, mask);
        }

        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("length", length);
            JsonArray passes = new JsonArray();
            for (int i = 0; i < length; i++) passes.add(plays(i));
            out.add("mask", passes);
            return out;
        }

        @Override
        public boolean equals(Object other) {
            return other instanceof Recurrence
                    && length == ((Recurrence) other).length
                    && mask == ((Recurrence) other).mask;
        }

        @Override
        public int hashCode() {
            return Objects.hash(length, mask);
        }
    }

    /** The values a reader collects; {@link #build} makes them canonical. */
    public static final class Builder {
        public Double chance;
        public double velocitySpread;
        public int releaseVelocity = DEFAULT_RELEASE_VELOCITY;
        public Repeat repeat;
        public Recurrence recurrence;
        public NoteOccurrence occurrence;
        public boolean muted;
        private final double[] expression = new double[Expression.values().length];

        public Builder() {
            for (Expression e : Expression.values()) expression[e.ordinal()] = e.neutral;
        }

        public Builder expression(Expression e, double value) {
            expression[e.ordinal()] = value;
            return this;
        }

        public NoteFeatures build() {
            return new NoteFeatures(this);
        }
    }

    public static final NoteFeatures NONE = new Builder().build();

    public final Float chance;
    public final float velocitySpread;
    public final int releaseVelocity;
    public final Repeat repeat;
    public final Recurrence recurrence;
    public final NoteOccurrence occurrence;
    public final boolean muted;
    private final float[] expression;

    /**
     * An operator at its neutral value is off whatever its switch says: Bitwig's new notes (API and GUI alike) have
     * chance, repeats, recurrence and occurrence switched on at chance 1, count 0, a one-pass cycle that plays and
     * always (native E2E on 6.1.7), and they play like notes with them off.
     */
    private NoteFeatures(Builder b) {
        chance = b.chance == null || f32(b.chance) == 1f ? null : f32(b.chance);
        velocitySpread = f32(b.velocitySpread);
        releaseVelocity = b.releaseVelocity;
        repeat = b.repeat == null || b.repeat.count == 0 ? null : b.repeat;
        recurrence = b.recurrence == null || b.recurrence.equals(Recurrence.ALWAYS) ? null : b.recurrence;
        occurrence = b.occurrence == NoteOccurrence.ALWAYS ? null : b.occurrence;
        muted = b.muted;
        expression = new float[b.expression.length];
        for (int i = 0; i < expression.length; i++) expression[i] = f32(b.expression[i]);
    }

    /** The float32 a value is compared as; -0 becomes 0, so equal values hash alike. */
    static float f32(double value) {
        return (float) value + 0.0f;
    }

    public float expression(Expression e) {
        return expression[e.ordinal()];
    }

    /** Whether an operator is on or a release velocity or spread is not at its default. */
    public boolean hasOperators() {
        return chance != null
                || velocitySpread != 0
                || releaseVelocity != DEFAULT_RELEASE_VELOCITY
                || repeat != null
                || recurrence != null
                || occurrence != null
                || muted;
    }

    /** The operator keys this note carries (on, or not at its default), in {@link #OPERATOR_KEYS} order. */
    public List<String> operators() {
        JsonObject record = new JsonObject();
        addTo(record);
        return OPERATOR_KEYS.stream().filter(record::has).collect(Collectors.toUnmodifiableList());
    }

    /**
     * The operator keys some note of {@code before} carries and no note of {@code after} does, in {@link
     * #OPERATOR_KEYS} order: what an edit that rewrites notes (Bitwig's Consolidate) printed into fixed notes.
     */
    public static List<String> baked(Iterable<Note> before, Iterable<Note> after) {
        Set<String> kept = new HashSet<>(), lost = new HashSet<>();
        for (Note n : after) kept.addAll(n.features.operators());
        for (Note n : before) lost.addAll(n.features.operators());
        lost.removeAll(kept);
        return OPERATOR_KEYS.stream().filter(lost::contains).collect(Collectors.toUnmodifiableList());
    }

    public boolean hasExpression() {
        for (Expression e : Expression.values()) if (expression(e) != e.neutral) return true;
        return false;
    }

    public Builder toBuilder() {
        Builder b = new Builder();
        b.chance = chance == null ? null : (double) chance;
        b.velocitySpread = velocitySpread;
        b.releaseVelocity = releaseVelocity;
        b.repeat = repeat;
        b.recurrence = recurrence;
        b.occurrence = occurrence;
        b.muted = muted;
        for (Expression e : Expression.values()) b.expression(e, expression(e));
        return b;
    }

    /** The occurrence condition as the record names it: the API constant in lower case ("not_prev_key"). */
    static String wire(NoteOccurrence occurrence) {
        return occurrence.name().toLowerCase(Locale.ROOT);
    }

    /** Adds every value that is not its default to a note's record. */
    void addTo(JsonObject out) {
        if (chance != null) out.add("chance", number(chance));
        if (velocitySpread != 0) out.add("velocitySpread", number(velocitySpread));
        if (releaseVelocity != DEFAULT_RELEASE_VELOCITY) out.addProperty("releaseVelocity", releaseVelocity);
        if (repeat != null) out.add("repeat", repeat.json());
        if (recurrence != null) out.add("recurrence", recurrence.json());
        if (occurrence != null) out.addProperty("occurrence", wire(occurrence));
        if (muted) out.addProperty("muted", true);
        for (Expression e : Expression.values()) if (expression(e) != e.neutral) out.add(e.wire, number(expression(e)));
    }

    /** A float32 as its shortest decimal, so 0.85 reads back as 0.85 and writes back as the same float. */
    private static JsonPrimitive number(float value) {
        return new JsonPrimitive(new BigDecimal(Float.toString(value)));
    }

    /**
     * The feature fields of one listed note, applied to a base (the existing note's features for a patch, {@link
     * NoteFeatures#NONE} for a whole record): an omitted field keeps the base's value, null turns an operator off (an
     * expression back to neutral), a value sets it. A repeat object's omitted members keep the base repeat's values.
     */
    static final class Patch {
        static final Patch NONE = new Patch(new JsonObject());

        private final JsonObject fields;

        private Patch(JsonObject fields) {
            this.fields = fields;
        }

        static Patch of(JsonObject note) {
            if (!named(note)) return NONE;
            JsonObject fields = new JsonObject();
            for (String key : KEYS) if (note.has(key)) fields.add(key, note.get(key));
            return new Patch(fields);
        }

        /** Why the recurrence it names is malformed on its own (a mask entry per pass); null when it is not. */
        String shape() {
            JsonElement r = fields.get("recurrence");
            if (r == null || r.isJsonNull()) return null;
            int length = r.getAsJsonObject().get("length").getAsInt(),
                    entries = r.getAsJsonObject().getAsJsonArray("mask").size();
            return entries == length
                    ? null
                    : "recurrence.mask has " + entries + " entries for length " + length + ": give one per pass";
        }

        /** The keys of {@code keys} it names, a value or null. */
        List<String> names(List<String> keys) {
            List<String> out = new java.util.ArrayList<>();
            for (String key : keys) if (fields.has(key)) out.add(key);
            return out;
        }

        /** Why the patch cannot apply to {@code base}; null when it can. */
        String problem(NoteFeatures base) {
            JsonElement repeat = fields.get("repeat");
            if (repeat != null
                    && !repeat.isJsonNull()
                    && base.repeat == null
                    && !repeat.getAsJsonObject().has("count"))
                return "repeat is off on this note: give repeat.count to turn it on";
            return null;
        }

        NoteFeatures apply(NoteFeatures base) {
            if (fields.size() == 0) return base;
            Builder b = base.toBuilder();
            JsonElement v;
            if ((v = fields.get("chance")) != null) b.chance = v.isJsonNull() ? null : v.getAsDouble();
            if ((v = fields.get("velocitySpread")) != null) b.velocitySpread = v.isJsonNull() ? 0 : v.getAsDouble();
            if ((v = fields.get("releaseVelocity")) != null)
                b.releaseVelocity = v.isJsonNull() ? DEFAULT_RELEASE_VELOCITY : v.getAsInt();
            if ((v = fields.get("repeat")) != null) b.repeat = v.isJsonNull() ? null : repeat(base.repeat, v);
            if ((v = fields.get("recurrence")) != null)
                b.recurrence = v.isJsonNull() ? null : Recurrence.of(v.getAsJsonObject());
            if ((v = fields.get("occurrence")) != null)
                b.occurrence = v.isJsonNull()
                        ? null
                        : NoteOccurrence.valueOf(v.getAsString().toUpperCase(Locale.ROOT));
            if ((v = fields.get("muted")) != null) b.muted = !v.isJsonNull() && v.getAsBoolean();
            for (Expression e : Expression.values())
                if ((v = fields.get(e.wire)) != null) b.expression(e, v.isJsonNull() ? e.neutral : v.getAsDouble());
            return b.build();
        }

        /** An enabled repeat with the given members over the note's (zero for a repeat that was off). */
        private static Repeat repeat(Repeat base, JsonElement value) {
            JsonObject r = value.getAsJsonObject();
            Repeat from = base != null ? base : new Repeat(0, 0, 0, 0);
            return new Repeat(
                    r.has("count") ? r.get("count").getAsInt() : from.count,
                    r.has("curve") ? r.get("curve").getAsDouble() : from.curve,
                    r.has("velocityEnd") ? r.get("velocityEnd").getAsDouble() : from.velocityEnd,
                    r.has("velocityCurve") ? r.get("velocityCurve").getAsDouble() : from.velocityCurve);
        }
    }

    @Override
    public boolean equals(Object other) {
        if (!(other instanceof NoteFeatures)) return false;
        NoteFeatures f = (NoteFeatures) other;
        return Objects.equals(chance, f.chance)
                && velocitySpread == f.velocitySpread
                && releaseVelocity == f.releaseVelocity
                && Objects.equals(repeat, f.repeat)
                && Objects.equals(recurrence, f.recurrence)
                && occurrence == f.occurrence
                && muted == f.muted
                && Arrays.equals(expression, f.expression);
    }

    @Override
    public int hashCode() {
        return Objects.hash(
                chance,
                velocitySpread,
                releaseVelocity,
                repeat,
                recurrence,
                occurrence,
                muted,
                Arrays.hashCode(expression));
    }
}
