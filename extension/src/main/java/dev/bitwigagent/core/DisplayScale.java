package dev.bitwigagent.core;

import java.math.BigDecimal;
import java.math.MathContext;
import java.util.regex.*;

/** Host-free reading of the display strings Bitwig shows for mixer values. No curve is assumed: only text is read. */
public final class DisplayScale {
    public enum Kind {
        DB,
        PERCENT
    }
    /** Stand-in for a displayed "-inf": finite so it orders and compares like a number. */
    public static final double MINUS_INF = -1e9;

    private static final Pattern NUMBER = Pattern.compile("([+\\-−]?)\\s*(\\d+(?:[.,]\\d+)?|[.,]\\d+)");
    private static final Pattern LEFT = Pattern.compile("(?<![a-z])(l|left)(?![a-z])");
    private static final Pattern RIGHT = Pattern.compile("(?<![a-z])(r|right)(?![a-z])");
    private static final Pattern CENTER = Pattern.compile("center|centre|(?<![a-z])c(?![a-z])");

    /** A displayed number with its unit, in the unit's base scale: "1.2 kHz" is 1200 Hz, "-6 dB" is -6 dB. */
    public static final class Quantity {
        public final double value;
        /** The base unit, lower case: hz, s, db, %, st, ...; empty for a plain number ("0.00" semitones on Polymer's Pitch). */
        final String unit;
        /** Half of the last displayed digit, in the base unit: what the host's own text can tell apart. */
        final double resolution;

        private Quantity(double value, String unit, double resolution) {
            this.value = value;
            this.unit = unit;
            this.resolution = resolution;
        }
    }

    private static final Pattern QUANTITY =
            Pattern.compile("^\\s*([+\\-−]?)\\s*(\\d+(?:[.,]\\d+)?|[.,]\\d+)\\s*([a-z%°µ]*)\\s*$");
    /** "1:2.00", "4:1": two plain numbers around a colon. */
    private static final Pattern RATIO =
            Pattern.compile("^\\s*(\\d+(?:[.,]\\d+)?|[.,]\\d+)\\s*:\\s*(\\d+(?:[.,]\\d+)?|[.,]\\d+)\\s*$");
    /** The unit a ratio display is read in: the value is the compression-style strength, "1:x" and "x:1" both x. */
    public static final String RATIO_UNIT = "ratio";

    private static final Pattern MINUS_INFINITY =
            Pattern.compile("^\\s*[\\-−]\\s*(?:inf\\w*|∞|oo)\\s*([a-z%°µ]+)\\s*$");

    private DisplayScale() {}

    /** A number with or without a unit ("800 Hz", "-6 dB", "1.5 kHz", "-inf dB", "-4.00"), or null for any other text. */
    public static Quantity quantity(String text) {
        if (text == null) return null;
        String t = text.trim().toLowerCase(java.util.Locale.ROOT);
        Matcher infinite = MINUS_INFINITY.matcher(t);
        if (infinite.matches()) return new Quantity(MINUS_INF, infinite.group(1), 0.5);
        Matcher ratio = RATIO.matcher(t);
        if (ratio.matches()) return ratio(ratio.group(1), ratio.group(2));
        Matcher m = QUANTITY.matcher(t);
        if (!m.matches()) return null;
        double number = Double.parseDouble(m.group(2).replace(',', '.'));
        if (m.group(1).equals("-") || m.group(1).equals("−")) number = -number;
        String unit = m.group(3);
        double factor = 1;
        switch (unit) {
            case "khz":
                unit = "hz";
                factor = 1000;
                break;
            case "ms":
                unit = "s";
                factor = 1e-3;
                break;
            case "µs":
            case "us":
                unit = "s";
                factor = 1e-6;
                break;
            default:
        }
        return new Quantity(number * factor, unit, tolerance(t) * factor);
    }

    /**
     * A ratio display "a:b" is read as larger / smaller, so Bitwig's "1:8.00" and the usual "8:1" both mean 8 and the
     * value is never below 1. Its resolution is that of the displayed larger side, divided by the smaller.
     */
    private static Quantity ratio(String left, String right) {
        double a = Double.parseDouble(left.replace(',', '.')), b = Double.parseDouble(right.replace(',', '.'));
        if (a <= 0 || b <= 0) return null;
        boolean leftBig = a > b;
        double big = leftBig ? a : b, small = leftBig ? b : a;
        return new Quantity(big / small, RATIO_UNIT, tolerance(leftBig ? left : right) / small);
    }

    private static final java.util.Set<String> SHIFTABLE_UNITS =
            java.util.Set.of("", "db", "%", "hz", "s", "st", "ct", "oct", "bpm", "°");

    public static boolean shiftable(Quantity quantity) {
        return quantity != null && SHIFTABLE_UNITS.contains(quantity.unit);
    }

    private static final Pattern SHOWN =
            Pattern.compile("^\\s*([+\\-−]?)\\s*(\\d+(?:[.,]\\d+)?|[.,]\\d+)\\s*([a-zA-Z%°µ]*)\\s*$");

    public static String restated(String shown, double base) {
        Matcher m = SHOWN.matcher(shown == null ? "" : shown);
        if (!m.matches()) return null;
        double factor = 1;
        switch (m.group(3).toLowerCase(java.util.Locale.ROOT)) {
            case "khz":
                factor = 1000;
                break;
            case "ms":
                factor = 1e-3;
                break;
            case "µs":
            case "us":
                factor = 1e-6;
                break;
            default:
        }
        String number = new BigDecimal(base / factor)
                .round(new MathContext(8))
                .stripTrailingZeros()
                .toPlainString();
        return m.group(3).isEmpty() ? number : number + " " + m.group(3);
    }

    /** Whether two display texts are numbers in different units ("800 Hz" and "-6 dB"); false when either has none. */
    public static boolean otherUnit(String a, String b) {
        Quantity x = quantity(a), y = quantity(b);
        return x != null && y != null && !x.unit.isEmpty() && !y.unit.isEmpty() && !x.unit.equals(y.unit);
    }

    /**
     * Whether a requested display text reads as the one the host shows for it: numbers in the same unit equal to the
     * coarser of the two texts' resolutions; a plain number as the number shown, in the unit shown ("50" reads as
     * "50.0 %"); any other text only when it is the same text.
     */
    public static boolean reads(String requested, String shown) {
        Quantity x = quantity(requested), y = quantity(shown);
        if (x == null || y == null) return requested.trim().equalsIgnoreCase(shown.trim());
        if (x.unit.isEmpty() && !RATIO_UNIT.equals(y.unit))
            return y.value > MINUS_INF
                    && Math.abs(number(requested) - number(shown)) <= Math.max(tolerance(requested), tolerance(shown));
        return (x.unit.isEmpty() || x.unit.equals(y.unit))
                && Math.abs(x.value - y.value) <= Math.max(x.resolution, y.resolution);
    }

    private static double number(String bare) {
        Matcher m = NUMBER.matcher(bare);
        m.find();
        return signed(m);
    }

    /** Numeric value in dB or signed percent (negative = left); NaN when the text is not understood. */
    public static double parse(Kind kind, String text) {
        if (text == null) return Double.NaN;
        String t = text.trim().toLowerCase(java.util.Locale.ROOT);
        if (t.isEmpty()) return Double.NaN;
        Matcher m = NUMBER.matcher(t);
        boolean number = m.find();
        if (kind == Kind.DB) {
            if (t.contains("inf") || t.contains("∞"))
                return t.contains("-") || t.contains("−") ? MINUS_INF : Double.NaN;
            Matcher inf = MINUS_INFINITY.matcher(t);
            if (inf.matches() && inf.group(1).equals("db")) return MINUS_INF;
            if (!number || !t.contains("db")) return Double.NaN;
            return signed(m);
        }
        boolean left = LEFT.matcher(t).find(), right = RIGHT.matcher(t).find();
        if (left && right) return Double.NaN;
        if (!number) return CENTER.matcher(t).find() && !left && !right ? 0 : Double.NaN;
        if (!t.contains("%") && !left && !right) return Double.NaN;
        double value = signed(m);
        if (left) return -Math.abs(value);
        if (right) return Math.abs(value);
        return value;
    }

    private static double signed(Matcher m) {
        double value = Double.parseDouble(m.group(2).replace(',', '.'));
        return m.group(1).isEmpty() || m.group(1).equals("+") ? value : -value;
    }

    /** Half of the last displayed digit: the resolution the host's own text can distinguish. */
    static double tolerance(String observed) {
        Matcher m = NUMBER.matcher(observed == null ? "" : observed);
        if (!m.find()) return 0.5;
        String digits = m.group(2).replace(',', '.');
        int dot = digits.indexOf('.');
        return 0.5 * Math.pow(10, -(dot < 0 ? 0 : digits.length() - dot - 1)) + 1e-9;
    }
}
