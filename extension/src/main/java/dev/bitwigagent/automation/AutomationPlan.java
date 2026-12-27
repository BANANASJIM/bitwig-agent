package dev.bitwigagent.automation;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.core.DisplayScale;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.RangeEdit;
import dev.bitwigagent.core.Reason;
import java.math.BigDecimal;
import java.util.*;
import java.util.function.DoubleUnaryOperator;
import java.util.function.Function;

/**
 * The domain side of one automation point write, as a pure function of the observed lane: the expected hash, display
 * values, the range rule and what the adapter must delete and insert. The adapter runs it inside its transaction and
 * hands back the lane it read before and after, which {@link #verify} checks.
 */
public final class AutomationPlan implements Function<Observed, AutomationPlan.Write> {
    /**
     * A requested point; {@code value} is null when {@code display} gives it, {@code linear}, {@code curve} and
     * {@code spread} when omitted.
     */
    static final class Request {
        final double beat;
        final Double value, curve, spread;
        final String display;
        final Boolean linear;
        /** The request's place among the listed points at its beat. */
        final int ordinal;

        Request(double beat, Double value, String display, Boolean linear, Double curve) {
            this(beat, value, display, linear, curve, null, 0);
        }

        Request(double beat, Double value, String display, Boolean linear, Double curve, Double spread, int ordinal) {
            this.ordinal = ordinal;
            this.beat = Point.beat(beat);
            this.value = value;
            this.display = display;
            this.linear = linear;
            this.curve = curve;
            this.spread = spread;
        }
    }

    /**
     * The range rule on one lane as native steps: the handles to delete, then each new point with its index in the
     * final lane, ascending. An empty write changes nothing.
     */
    public static final class Write {
        final RangeEdit.Change<Point> change;
        final List<Point> desired;
        public final List<Point> insert = new ArrayList<>();
        public final List<Integer> at = new ArrayList<>();
        public final List<Object> delete = new ArrayList<>();
        final List<Object> kept = new ArrayList<>();
        public final boolean empty;
        final Integer clamped;

        Write(List<Point> current, List<Point> listed, double[] range) {
            this(current, listed, range, null);
        }

        Write(List<Point> current, List<Point> listed, double[] range, Integer clamped) {
            this.clamped = clamped;
            change = RangeEdit.plan(
                    current,
                    listed,
                    range == null ? null : p -> AutomationLane.inRange(p.beat, range),
                    AutomationLane.KIND);
            desired = RangeEdit.apply(current, change);
            if (desired.size() > AutomationLane.MAX_LANE)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS,
                        "Write would leave " + desired.size()
                                + " automation points on the lane, exceeding the limit of " + AutomationLane.MAX_LANE
                                + "; nothing was written.");
            // RangeEdit.apply appends the written points after the kept ones: order the lane by beat, then place.
            desired.sort(
                    Comparator.<Point>comparingDouble(point -> point.beat).thenComparingInt(point -> point.ordinal));
            for (Point point : change.remove) delete.add(point.handle);
            for (RangeEdit.Update<Point> update : change.update) delete.add(update.before.handle);
            for (int i = 0; i < desired.size(); i++) {
                Point point = desired.get(i);
                if (point.handle != null) kept.add(point.handle);
                else {
                    insert.add(point);
                    at.add(i);
                }
            }
            if (insert.stream().anyMatch(point -> point.beat == 0)
                    && desired.stream().filter(point -> point.beat == 0).count() > 1)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Bitwig keeps only one automation point at beat 0. Nothing was written.");
            empty = change.isEmpty() || withoutBasePoint(current, desired).equals(desired);
        }

        JsonObject summary(boolean applied) {
            JsonObject out = new JsonObject();
            out.addProperty("inserted", applied ? change.insert.size() : 0);
            out.addProperty("updated", applied ? change.update.size() : 0);
            out.addProperty("removed", applied ? change.remove.size() : 0);
            out.addProperty("unchanged", change.unchanged);
            if (clamped != null) out.addProperty("clamped", applied ? clamped : 0);
            return out;
        }
    }

    private final String expectedHash;
    private final List<Request> requests;
    private final double[] range;
    private final double[] shift;

    /** {@code expectedHash} is null without expect; {@code range} null without one, else as the module parses it. */
    AutomationPlan(String expectedHash, List<Request> requests, double[] range) {
        this(expectedHash, requests, range, null);
    }

    private AutomationPlan(String expectedHash, List<Request> requests, double[] range, double[] shift) {
        this.expectedHash = expectedHash;
        this.requests = requests;
        this.range = range;
        this.shift = shift;
    }

    static AutomationPlan shifting(String expectedHash, double[] range, double offset, double scale) {
        return new AutomationPlan(expectedHash, List.of(), range, new double[] {offset, scale});
    }

    /** The display texts the adapter must resolve on the lane's parameter before planning. */
    List<String> displays() {
        List<String> out = new ArrayList<>();
        for (Request request : requests) if (request.display != null) out.add(request.display);
        return out;
    }

    @Override
    public Write apply(Observed lane) {
        requireExpected(lane.points, expectedHash);
        if (shift != null) return shifted(lane);
        Map<Object, Point> byKey = new HashMap<>();
        Map<Double, Integer> onLane = new HashMap<>(), asked = new HashMap<>();
        for (Point point : lane.points) {
            byKey.put(AutomationLane.KIND.key(point), point);
            onLane.merge(point.beat, 1, Integer::sum);
        }
        for (Request request : requests) asked.merge(request.beat, 1, Integer::sum);
        if (range == null) requireEveryPointAtEachBeat(onLane, asked);
        List<Point> listed = new ArrayList<>();
        for (Request request : requests) {
            Point inPlace = range == null ? byKey.get(List.of(request.beat, request.ordinal)) : null;
            listed.add(written(inPlace, request, value(lane, request), lane.values));
        }
        return new Write(lane.points, listed, range);
    }

    private Write shifted(Observed lane) {
        if (lane.values.stepped())
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "A stepped lane (time signature or options) has no number to offset or scale; write its points.");
        if (lane.points.stream().noneMatch(point -> AutomationLane.inRange(point.beat, range)))
            throw Errors.notApplied(
                    Reason.TARGET_NOT_FOUND,
                    "The lane has no points in range; shift moves points, it does not draw. Nothing was written.");
        int[] clamped = {0};
        Map<Double, Parsed> cache = new HashMap<>();
        DoubleUnaryOperator map = value -> {
            Parsed parsed = cache.computeIfAbsent(value, v -> moved(lane, v));
            if (parsed == null) return value;
            if (outside(parsed.plain, parsed.restored)) clamped[0]++;
            return parsed.normalized;
        };
        List<Point> listed = AutomationShift.listed(lane.points, range[0], range[1], map);
        return new Write(lane.points, listed, range, clamped[0]);
    }

    private Parsed moved(Observed lane, double value) {
        String shown = lane.display.apply(value);
        DisplayScale.Quantity quantity = DisplayScale.quantity(shown);
        if (!DisplayScale.shiftable(quantity))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "The parameter displays \"" + shown + "\", which is not a plain number in dB, %, Hz, s, st, ct,"
                            + " oct or bpm to offset or scale; write its points.");
        if (quantity.value <= DisplayScale.MINUS_INF) return null;
        double number = quantity.value * shift[1] + shift[0];
        if (!Double.isFinite(number))
            throw Errors.invalid("The shifted value of \"" + shown + "\" is not a finite number.");
        String text = DisplayScale.restated(shown, number);
        Parsed parsed = text == null ? Parsed.UNPARSEABLE : lane.parse.apply(text);
        boolean clamps = parsed.parsed && outside(parsed.plain, parsed.restored);
        if (!parsed.parsed
                || DisplayScale.otherUnit(text, parsed.shown)
                || !clamps && !DisplayScale.reads(text, parsed.shown))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "The parameter does not read back \"" + text + "\" as the shifted \"" + shown
                            + "\"; write its points.");
        return parsed;
    }

    /**
     * Without a range nothing is deleted, so the listed points at a beat must cover the lane's: they update its points
     * in order and the rest are inserted after them. Fewer would leave no way to tell which point is meant.
     */
    private static void requireEveryPointAtEachBeat(Map<Double, Integer> onLane, Map<Double, Integer> asked) {
        for (Map.Entry<Double, Integer> beat : asked.entrySet()) {
            int held = onLane.getOrDefault(beat.getKey(), 0);
            if (beat.getValue() < held)
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        "beat "
                                + new BigDecimal(beat.getKey())
                                        .stripTrailingZeros()
                                        .toPlainString() + " holds " + held
                                + " points (a step); list all of them in order, or give a range");
        }
    }

    /**
     * The point a request writes. {@code observed} is the point in its place (beat and place at that beat) when there
     * is no range: the request keeps what it omits (interpolation, curve, spread) from it. With a range the listed
     * record is the whole point ({@code observed} null) and an omitted field is its default, as for a new point:
     * linear, curve 0, spread 0 (on a stepped lane hold, which is all it stores).
     */
    static Point written(Point observed, Request listed, double value, AutomationLane.Values values) {
        boolean stepped = values.stepped();
        boolean linear = listed.linear != null ? listed.linear : !stepped && (observed == null || observed.linear);
        double curve = listed.curve != null ? listed.curve : observed == null ? 0 : observed.curve;
        double spread = listed.spread != null ? listed.spread : observed == null ? 0 : observed.spread;
        if (stepped && (linear || curve != 0 || spread != 0))
            throw Errors.invalid("Points on a stepped lane (time signature or options) hold with curve 0 and no spread;"
                    + " omit interpolation, curve and spread.");
        return Point.written(
                listed.beat, value, linear, curve, spread, listed.ordinal, values == AutomationLane.Values.CODED);
    }

    static double value(Observed lane, Request request) {
        if (request.display == null) return lane.snap.applyAsDouble(request.value);
        Parsed parsed = lane.parsed.get(request.display);
        if (lane.values.stepped()) {
            if (!parsed.parsed)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_UNIT,
                        "The lane has no value {display: \"" + request.display + "\"}; write one it displays, e.g. \""
                                + (lane.values == AutomationLane.Values.CODED ? "7/8" : lane.display.apply(0))
                                + "\".");
            return parsed.normalized;
        }
        DisplayScale.Quantity requested = DisplayScale.quantity(request.display);
        if (requested != null && requested.value <= DisplayScale.MINUS_INF) {
            String bottom = lane.display.apply(0);
            if (DisplayScale.reads(request.display, bottom)) return 0;
            String top = lane.display.apply(1);
            if (DisplayScale.reads(request.display, top)) return 1;
            if (DisplayScale.otherUnit(request.display, bottom) || DisplayScale.quantity(bottom) == null)
                throw unsupported(lane, request);
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "{display: \"" + request.display + "\"} lies outside the parameter's range " + span(lane) + ".");
        }
        if (!parsed.parsed || DisplayScale.otherUnit(request.display, parsed.shown)) throw unsupported(lane, request);
        if (outside(parsed.plain, parsed.restored))
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "{display: \"" + request.display + "\"} lies outside the parameter's range " + span(lane) + ".");
        if (!DisplayScale.reads(request.display, parsed.shown)) throw unsupported(lane, request);
        return parsed.normalized;
    }

    private static RuntimeException unsupported(Observed lane, Request request) {
        return Errors.notApplied(
                Reason.UNSUPPORTED_UNIT,
                "The parameter does not read {display: \"" + request.display + "\"}; it displays " + span(lane)
                        + ". Write a display in that form, or the normalized value.");
    }

    private static String span(Observed lane) {
        return "\"" + lane.display.apply(0) + "\" to \"" + lane.display.apply(1) + "\"";
    }

    /** Relative difference at which a parsed value no longer survives the value range's clamp. */
    static final double PLAIN_TOLERANCE = 1e-9;

    /**
     * Whether the value range clamped a parsed value: it did not come back. An infinite value ("-inf dB") survives
     * only on a range whose end is that same infinity.
     */
    static boolean outside(double plain, double restored) {
        if (plain == restored) return false;
        if (Double.isInfinite(plain) || Double.isInfinite(restored)) return true;
        return Math.abs(restored - plain) > PLAIN_TOLERANCE * Math.max(1, Math.abs(plain));
    }

    static void requireExpected(List<Point> current, String expectedHash) {
        if (expectedHash == null || AutomationLane.hash(current).equals(expectedHash)) return;
        JsonObject observed = new JsonObject();
        observed.addProperty("pointsHash", AutomationLane.hash(current));
        throw Errors.expectMismatch("The lane's pointsHash differs from expect; nothing was written.", observed);
    }

    /**
     * Bitwig keeps a base point at beat 0 when the last points of a lane are deleted: a lane that should be empty and
     * holds exactly one point at beat 0 counts as cleared. Nothing else is excused.
     */
    static List<Point> withoutBasePoint(List<Point> lane, List<Point> wanted) {
        boolean base = wanted.isEmpty() && lane.size() == 1 && lane.get(0).beat == 0;
        return base ? List.of() : lane;
    }

    /**
     * The lane after a write against what the write planned: every kept point is the same handle, no deleted one is
     * left (but Bitwig's base point), and the points equal the desired ones exactly.
     */
    static void verify(Write write, Observed after) {
        Set<Object> present = Collections.newSetFromMap(new IdentityHashMap<>());
        for (Point point : after.points) present.add(point.handle);
        for (Object handle : write.kept)
            if (!present.contains(handle))
                throw mismatch("A point the write did not touch disappeared; inspect automation.points.get.");
        List<Point> settled = withoutBasePoint(after.points, write.desired);
        Object base = settled == after.points ? null : after.points.get(0).handle;
        for (Object handle : write.delete)
            if (present.contains(handle) && handle != base)
                throw mismatch("A replaced point is still on the lane; inspect automation.points.get.");
        if (settled.size() != write.desired.size())
            throw mismatch("Native lane holds " + settled.size() + " points after the write, expected "
                    + write.desired.size() + "; inspect automation.points.get before another write.");
        for (int i = 0; i < settled.size(); i++)
            if (!write.desired.get(i).equals(settled.get(i)))
                throw mismatch("Native point " + i + " reads back as " + settled.get(i) + ", expected "
                        + write.desired.get(i) + "; inspect automation.points.get before another write.");
    }

    private static RuntimeException mismatch(String message) {
        return Errors.unknown(Reason.READBACK_MISMATCH, message);
    }
}
