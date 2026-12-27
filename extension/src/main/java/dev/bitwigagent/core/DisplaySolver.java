package dev.bitwigagent.core;

import com.google.gson.*;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/**
 * Closed-loop write of a display target ("-6 dB", "25% L"). The controller API has no display-to-normalized setter and
 * the curve is not published, so the normalized value is bisected against the host's own observed display text.
 * Fails closed: an unparseable, unreachable or unobserved display restores the original value and says why.
 */
public final class DisplaySolver {
    public static final int MAX_PROBES = 28;
    public static final long PROBE_TIMEOUT_NANOS = TimeUnit.MILLISECONDS.toNanos(500);
    /** Polls after the value callback before the display text is read (the two callbacks are independent). */
    static final int SETTLE_POLLS = 2;

    private static final double TICK_COUNT = HostLimits.RESOLUTION - 1;
    private static final double INTERP_MARGIN = 0.001;
    private static final double DB_SEED_MIN = 0.02;
    private static final double DB_SEED_MAX = 0.98;

    /** Whether two normalized values round to the same 14-bit controller tick (1/16383). */
    public static boolean sameTick(double value, double x) {
        return Math.round(value * TICK_COUNT) == Math.round(x * TICK_COUNT);
    }

    /** One writable parameter as seen on the controller thread. */
    public interface Port {
        long valueSeq();

        JsonElement value();

        JsonElement display();

        void write(double normalized);

        void guard();

        /**
         * Whether {@link #valueSeq} moves only with this port's own read-back after each write, so whatever value it
         * reads is the probe's: a stepped parameter (an enum such as "2 oct") snaps the written value to its step.
         */
        default boolean readsBack() {
            return false;
        }

        /**
         * Whether the port holds {@code value} where {@code x} was written. The API takes ticks of 1/16383, so by
         * default two values are the same when they round to the same tick.
         */
        default boolean at(double value, double x) {
            return sameTick(value, x);
        }

        default long displaySeq() {
            return -1;
        }

        /**
         * Counts completed async display waits that ended without a text change; {@code -1} when the port does not
         * distinguish settled-unchanged from a still-pending callback.
         */
        default long displaySettledSeq() {
            return -1;
        }

        default boolean asyncDisplay() {
            return false;
        }

        default JsonElement enabled() {
            return JsonNull.INSTANCE;
        }

        default long enabledSeq() {
            return 0;
        }

        default void writeEnabled(boolean enabled) {}
    }

    public static final class Result {
        public boolean ok, dispatched, restoreAttempted, restored;
        /** The matched display shows a number other than the requested one, to {@code precision} (the display's own step). */
        public boolean approximate;

        public double precision = Double.NaN;
        public Reason reason;
        public String failure, observedDisplay;
        Boolean originalEnabled;
        public double normalized = Double.NaN, original = Double.NaN;
        int probes;

        /** Whether the solver dispatched a write: a display that already matched is solved with no write. */
        public boolean wrote() {
            return dispatched;
        }

        public JsonObject json(String requested, double target) {
            JsonObject out = new JsonObject();
            out.addProperty("requested", requested);
            if (target <= DisplayScale.MINUS_INF) out.addProperty("target", "-inf");
            else out.addProperty("target", target);
            if (observedDisplay != null) out.addProperty("observedDisplay", observedDisplay);
            if (!Double.isNaN(normalized)) out.addProperty("normalized", normalized);
            if (!Double.isNaN(original)) out.addProperty("originalNormalized", original);
            out.addProperty("probes", probes);
            out.addProperty("matched", ok);
            if (approximate) {
                out.addProperty("approximate", true);
                out.addProperty("displayPrecision", precision);
            }
            out.addProperty("method", "bisection_on_observed_display");
            if (failure != null) out.addProperty("failure", failure);
            if (restoreAttempted) out.addProperty("restored", restored);
            return out;
        }
    }

    private final Scheduler scheduler;
    private final HostOperation op;
    private final Port port;
    /** The fixed scale of a mixer value; null when the target is a quantity in whatever unit the parameter shows. */
    private final DisplayScale.Kind kind;

    private final DisplayScale.Quantity quantity;
    private final double target;
    private final Consumer<Result> done;
    private final Result result = new Result();
    private final java.util.List<double[]> seen = new java.util.ArrayList<>();
    private double lo = 0, hi = 1, floor = 0, ceiling = 1;
    private double loDisplay = Double.NaN, hiDisplay = Double.NaN;
    private double prevLo = Double.NaN, prevHi = Double.NaN;
    private boolean hadBracket;
    private int staleSide, staleCount;
    /** The ends of the scale still to try once bisection has converged without showing the target (a quantity only). */
    private final java.util.ArrayDeque<Double> ends = new java.util.ArrayDeque<>(java.util.List.of(0.0, 1.0));

    private boolean endsTried;
    /** The finest display precision a probe inside the scale showed (NaN before one): an end must match as closely to count. */
    private double interior = Double.NaN;

    private boolean confirming;
    /** An interior match is being checked against the nearer end, which may show the same text: where it was found. */
    private boolean checkingEnd, returning;

    private double matchedAt;
    private String matchedDisplay, candidateDisplay;
    private double candidate = Double.NaN, candidateDiff = Double.MAX_VALUE;
    private double bestNormalized = Double.NaN, bestDiff = Double.POSITIVE_INFINITY;
    private String bestDisplay;

    public DisplaySolver(
            Scheduler scheduler,
            HostOperation op,
            Port port,
            DisplayScale.Kind kind,
            double target,
            Consumer<Result> done) {
        this(scheduler, op, port, kind, null, target, done);
    }

    /** A parameter whose display is a number in some unit ("800 Hz"); the unit must be the one the host shows. */
    public DisplaySolver(
            Scheduler scheduler, HostOperation op, Port port, DisplayScale.Quantity quantity, Consumer<Result> done) {
        this(scheduler, op, port, null, quantity, quantity.value, done);
    }

    private DisplaySolver(
            Scheduler scheduler,
            HostOperation op,
            Port port,
            DisplayScale.Kind kind,
            DisplayScale.Quantity quantity,
            double target,
            Consumer<Result> done) {
        this.scheduler = scheduler;
        this.op = op;
        this.port = port;
        this.kind = kind;
        this.quantity = quantity;
        this.target = target;
        this.done = done;
    }

    public void start() {
        port.guard();
        JsonElement now = port.value();
        if (now.isJsonNull() || port.display().isJsonNull())
            throw Errors.notApplied(Reason.NOT_READY, "Parameter value or display is not observed yet.");
        if (quantity != null) requireUnit(port.display().getAsString());
        result.original = now.getAsDouble();
        JsonElement enabled = port.enabled();
        result.originalEnabled = enabled.isJsonNull() ? null : enabled.getAsBoolean();
        if (matchesNow(port.display().getAsString(), now.getAsDouble())) return;
        probe(initialProbe());
    }

    private double initialProbe() {
        if (target <= DisplayScale.MINUS_INF) return 0;
        if (kind == DisplayScale.Kind.PERCENT) return Math.max(0.0, Math.min(1.0, (target + 100.0) / 200.0));
        if (kind == DisplayScale.Kind.DB)
            return Math.max(DB_SEED_MIN, Math.min(DB_SEED_MAX, Math.pow(10.0, (target - 6.0) / 60.0)));
        return 0.5;
    }

    /** The display already shows the target to its own resolution: nothing is written. */
    private boolean matchesNow(String shown, double value) {
        double number = number(shown), tol = tolerance(shown);
        if (!matches(number, tol, value)) return false;
        if (target <= DisplayScale.MINUS_INF && quantity == null && !port.at(value, 0)) {
            matchedDisplay = shown;
            return false;
        }
        result.normalized = value;
        result.observedDisplay = shown;
        accept(number, tol);
        return true;
    }

    private double number(String shown) {
        if (quantity == null) return DisplayScale.parse(kind, shown);
        DisplayScale.Quantity q = DisplayScale.quantity(shown);
        return q != null && q.unit.equals(quantity.unit) ? q.value : Double.NaN;
    }

    private double tolerance(String shown) {
        if (target <= DisplayScale.MINUS_INF) return 0.5;
        if (quantity == null) return DisplayScale.tolerance(shown);
        DisplayScale.Quantity q = DisplayScale.quantity(shown);
        return q == null ? 0.5 : q.resolution;
    }

    /** Before anything is written: a text display or another unit is unsupported_unit, never probed. */
    private void requireUnit(String shown) {
        DisplayScale.Quantity now = DisplayScale.quantity(shown);
        if (now == null || !now.unit.equals(quantity.unit))
            throw unsupportedUnit(
                    "The parameter does not display a number in " + quantity.unit
                            + " (write the display in the shape it shows)",
                    port.value(),
                    port.display());
    }

    /** The unsupported_unit refusal, carrying the parameter's current value and display so the expected format is visible. */
    public static RpcException unsupportedUnit(String problem, JsonElement value, JsonElement display) {
        StringBuilder message = new StringBuilder(problem).append("; it is now ");
        boolean known = false;
        if (value != null && !value.isJsonNull()) {
            message.append("value ").append(value.getAsString());
            known = true;
        }
        if (display != null && !display.isJsonNull()) {
            message.append(known ? ", displaying \"" : "displaying \"")
                    .append(display.getAsString())
                    .append('"');
            known = true;
        }
        if (!known) message.append("not observed yet");
        return Errors.notApplied(
                Reason.UNSUPPORTED_UNIT,
                message.append(". Or write the value you read.").toString());
    }

    private void probe(double x) {
        port.guard();
        // The scheduler throws deadline_exceeded once the deadline passes, so stop while a restore still fits.
        if (scheduler.remaining(op.deadline) < 2 * PROBE_TIMEOUT_NANOS + Scheduler.DEADLINE_MARGIN_NANOS) {
            fail("deadline", Reason.DEADLINE);
            return;
        }
        result.probes++;
        long before = port.valueSeq(), shown = port.displaySeq(), settled = port.displaySettledSeq();
        boolean same = holds(x);
        if (!same) {
            op.markDispatched();
            result.dispatched = true;
            port.write(x);
        }
        if (same) settle(x, -1, -1);
        else awaitValue(x, before, shown, settled);
    }

    private boolean targetHolds() {
        try {
            port.guard();
            return true;
        } catch (RpcException error) {
            if (error.is(Reason.TARGET_CHANGED)) return false;
            throw error;
        }
    }

    private void awaitValue(double x, long before, long shown, long settled) {
        scheduler.poll(
                op,
                scheduler.now() + PROBE_TIMEOUT_NANOS,
                () -> !targetHolds() || port.valueSeq() > before && (port.readsBack() || holds(x)),
                () -> {
                    if (targetHolds()) settle(x, shown, settled);
                    else fail("target_changed", Reason.TARGET_CHANGED);
                },
                () -> fail("probe_not_observed", Reason.NOT_OBSERVED));
    }

    private void settle(double x, long shown, long settled) {
        boolean counted = shown >= 0 && port.displaySeq() >= 0;
        boolean tracksSettled = settled >= 0 && port.displaySettledSeq() >= 0;
        boolean bounded = counted && !port.asyncDisplay();
        int[] polls = {0};
        scheduler.poll(
                op,
                counted ? scheduler.now() + PROBE_TIMEOUT_NANOS : op.deadline,
                () -> !targetHolds()
                        || (counted && port.displaySeq() > shown)
                        || (tracksSettled && port.displaySettledSeq() > settled)
                        || (!counted || bounded) && polls[0]++ >= SETTLE_POLLS,
                reported -> {
                    if (!targetHolds()) {
                        fail("target_changed", Reason.TARGET_CHANGED);
                        return;
                    }
                    boolean fresh = !counted || (reported && port.displaySeq() > shown);
                    boolean unchanged =
                            !fresh && reported && (tracksSettled ? port.displaySettledSeq() > settled : bounded);
                    evaluate(x, fresh, unchanged);
                });
    }

    /**
     * Reads the probe's display and narrows. A text that is not {@code fresh} (a counted port reported none for this
     * probe) may still be the text of the value before, so it narrows the search but never ends it as matched — except
     * when confirming an endpoint or returning to {@code matchedAt} after {@code matchedDisplay} was already freshly
     * observed, where a duplicate-suppressing observer reports no callback for identical text.
     */
    private void evaluate(double x, boolean fresh, boolean unchanged) {
        JsonElement display = port.display();
        result.normalized = port.value().getAsDouble();
        result.observedDisplay = display.isJsonNull() ? null : display.getAsString();
        boolean bottom = target <= DisplayScale.MINUS_INF;
        double number = number(result.observedDisplay), tol = tolerance(result.observedDisplay);
        if (fresh && !Double.isNaN(number)) {
            double diff = Math.abs(number - target);
            if (diff < bestDiff || (diff == bestDiff && atEnd(result.normalized) && !atEnd(bestNormalized))) {
                bestDiff = diff;
                bestNormalized = result.normalized;
                bestDisplay = result.observedDisplay;
            }
        }
        if (checkingEnd) {
            checkingEnd = false;
            if ((fresh || unchangedMatch(unchanged, matchedDisplay)) && matches(number, tol, result.normalized)) {
                accept(number, tol);
                return;
            }
            returning = true;
            probe(matchedAt);
            return;
        }
        if (returning) {
            if ((fresh || unchangedMatch(unchanged, matchedDisplay)) && matches(number, tol, result.normalized))
                accept(number, tol);
            else notReachable();
            return;
        }
        if (endsTried) {
            boolean confirmed = fresh || (confirming && unchangedMatch(unchanged, candidateDisplay));
            if (confirmed && matches(number, tol, result.normalized)) {
                double diff = Math.abs(number - target);
                if (diff <= StepGrid.EPSILON || confirming || candidate == x) {
                    accept(number, tol);
                    return;
                }
                if (diff < candidateDiff) {
                    candidate = x;
                    candidateDiff = diff;
                    candidateDisplay = result.observedDisplay;
                }
            }
            if (!ends.isEmpty()) probe(ends.poll());
            else if (!Double.isNaN(candidate) && !confirming) {
                confirming = true;
                probe(candidate);
            } else notReachable();
            return;
        }
        if (Double.isNaN(number)) {
            // An end of the scale may read "Off": that is out of range, not a failure, while the target itself parses.
            if (bottom || quantity == null || seen.isEmpty()) {
                fail("display_unparseable", Reason.READBACK_MISMATCH);
                return;
            }
            if (x < 0.5) floor = Math.max(floor, x);
            else ceiling = Math.min(ceiling, x);
            narrow();
            step();
            return;
        }
        if ((fresh || (bottom && unchangedMatch(unchanged, matchedDisplay)))
                && matches(number, tol, result.normalized)) {
            if (quantity != null && !atEnd(result.normalized)) {
                // The text may be an end's too (Bitwig shows "200 %" from 0.998 to 1): the end is the exact value.
                matchedAt = x;
                matchedDisplay = result.observedDisplay;
                checkingEnd = true;
                probe(x < 0.5 ? 0 : 1);
                return;
            }
            accept(number, tol);
            return;
        }
        if (bottom) {
            notReachable();
            return;
        }
        if (!atEnd(result.normalized)) interior = Double.isNaN(interior) ? tol : Math.min(interior, tol);
        seen.add(new double[] {x, number});
        narrow();
        step();
    }

    private boolean unchangedMatch(boolean unchanged, String expected) {
        return unchanged && expected != null && expected.equals(result.observedDisplay);
    }

    private void step() {
        double mid = (lo + hi) / 2;
        if (result.probes >= MAX_PROBES || hi <= lo || port.at(lo, hi) || port.at(mid, lo) || port.at(mid, hi))
            unreachable();
        else probe(nextProbe(mid));
    }

    private double nextProbe(double mid) {
        if (Double.isNaN(loDisplay) || Double.isNaN(hiDisplay) || staleCount >= 2) return mid;
        boolean logScale = quantity != null
                && (quantity.unit.equals("hz") || quantity.unit.equals("s"))
                && loDisplay > 0
                && hiDisplay > 0
                && target > 0;
        double fLo = (logScale ? Math.log(loDisplay) - Math.log(target) : loDisplay - target);
        double fHi = (logScale ? Math.log(hiDisplay) - Math.log(target) : hiDisplay - target);
        if (fLo * fHi >= 0) return mid;
        if (staleSide == -1) fLo *= 0.5;
        else if (staleSide == 1) fHi *= 0.5;
        double frac = -fLo / (fHi - fLo);
        if (frac < INTERP_MARGIN || frac > 1.0 - INTERP_MARGIN) return mid;
        double x = lo + frac * (hi - lo);
        return port.at(x, lo) || port.at(x, hi) ? mid : x;
    }

    /**
     * Bisection cannot land on an end of the scale ("0 %" is reached only at 0, while the probes close in on 0.01 %), so a
     * quantity not found is tried at 0 and at 1 before it is called unreachable.
     */
    private void unreachable() {
        if (quantity == null) {
            notReachable();
            return;
        }
        endsTried = true;
        probe(ends.poll());
    }

    private void notReachable() {
        if (bestDisplay != null) {
            result.normalized = bestNormalized;
            result.observedDisplay = bestDisplay;
        }
        fail("display_not_reachable", Reason.READBACK_MISMATCH);
    }

    private void narrow() {
        boolean ascending = true;
        for (int i = 1; i < seen.size(); i++) {
            double dn = seen.get(i)[1] - seen.get(0)[1], dx = seen.get(i)[0] - seen.get(0)[0];
            if (dn != 0) {
                ascending = dn * dx > 0;
                break;
            }
        }
        lo = floor;
        hi = ceiling;
        loDisplay = Double.NaN;
        hiDisplay = Double.NaN;
        for (double[] probe : seen) {
            boolean below = probe[1] < target;
            if (below == ascending) {
                if (probe[0] >= lo) {
                    lo = probe[0];
                    loDisplay = probe[1];
                }
            } else if (probe[0] <= hi) {
                hi = probe[0];
                hiDisplay = probe[1];
            }
        }
        updateStale();
    }

    private void updateStale() {
        boolean bracket = !Double.isNaN(loDisplay) && !Double.isNaN(hiDisplay);
        if (!bracket || !hadBracket) {
            staleSide = 0;
            staleCount = 0;
        } else {
            boolean loMoved = lo != prevLo;
            boolean hiMoved = hi != prevHi;
            if (loMoved && !hiMoved) {
                staleCount = staleSide == 1 ? staleCount + 1 : 1;
                staleSide = 1;
            } else if (hiMoved && !loMoved) {
                staleCount = staleSide == -1 ? staleCount + 1 : 1;
                staleSide = -1;
            } else {
                staleSide = 0;
                staleCount = 0;
            }
        }
        hadBracket = bracket;
        prevLo = lo;
        prevHi = hi;
    }

    /** Put the original value (and enabled state, which a probe write can flip) back and report whether the host showed it; never retried. */
    private void fail(String failure, Reason reason) {
        result.failure = failure;
        result.reason = reason;
        if (!result.dispatched) {
            done.accept(result);
            return;
        }
        result.restoreAttempted = true;
        try {
            port.guard();
            long before = port.valueSeq(), enabledBefore = port.enabledSeq();
            boolean value = !at(port.value(), result.original);
            JsonElement enabledNow = port.enabled();
            boolean enabled = result.originalEnabled != null
                    && !enabledNow.isJsonNull()
                    && enabledNow.getAsBoolean() != result.originalEnabled;
            if (!value && !enabled) {
                result.restored = true;
                done.accept(result);
                return;
            }
            if (value) port.write(result.original);
            if (enabled) port.writeEnabled(result.originalEnabled);
            awaitRestore(before, enabledBefore, value, enabled);
        } catch (RpcException error) {
            done.accept(result);
        }
    }

    private void awaitRestore(long before, long enabledBefore, boolean value, boolean enabled) {
        scheduler.poll(
                op,
                scheduler.now() + PROBE_TIMEOUT_NANOS,
                () -> !targetHolds() || restored(before, enabledBefore, value, enabled),
                () -> {
                    result.restored = targetHolds();
                    done.accept(result);
                },
                () -> done.accept(result));
    }

    private boolean restored(long before, long enabledBefore, boolean value, boolean enabled) {
        JsonElement enabledNow = port.enabled();
        boolean valueOk = !value || (port.valueSeq() > before && at(port.value(), result.original));
        boolean enabledOk = !enabled
                || (port.enabledSeq() > enabledBefore
                        && !enabledNow.isJsonNull()
                        && enabledNow.getAsBoolean() == result.originalEnabled);
        return valueOk && enabledOk;
    }

    /** Ends the solve as matched; a display that shows another number than the one asked for says to what precision. */
    private void accept(double number, double tol) {
        result.ok = true;
        if (quantity != null && Math.abs(number - target) > StepGrid.EPSILON) {
            result.approximate = true;
            result.precision = Math.round(2 * (tol - 1e-9) * 1e9) / 1e9;
        }
        done.accept(result);
    }

    private boolean at(JsonElement value, double x) {
        return !value.isJsonNull() && port.at(value.getAsDouble(), x);
    }

    private boolean atEnd(double value) {
        return port.at(value, 0) || port.at(value, 1);
    }

    /**
     * Whether a display of the target's unit shows it. A quantity at an end of the scale may show fewer digits than the
     * inside does ("100 %" for 100.45 %), so there it counts only when exact or as close as the inside was seen to
     * show.
     */
    private boolean matches(double number, double tol, double value) {
        double limit = quantity != null && atEnd(value)
                ? Math.min(tol, Double.isNaN(interior) ? StepGrid.EPSILON : interior)
                : tol;
        return Math.abs(number - target) <= limit;
    }

    private boolean holds(double x) {
        return endsTried || checkingEnd || returning || target <= DisplayScale.MINUS_INF || port.readsBack()
                ? at(port.value(), x)
                : near(port.value(), x);
    }

    private static boolean near(JsonElement value, double x) {
        return !value.isJsonNull() && Math.abs(value.getAsDouble() - x) <= HostLimits.TOLERANCE;
    }
}
