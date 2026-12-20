package dev.bitwigagent.automation;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.automation.AutomationLane.Values;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

final class AutomationShiftTest {
    static double n(double db) {
        return (db + 60) / 66;
    }

    static Point at(double beat, double db, boolean linear) {
        return new Point(beat, n(db), linear, 0);
    }

    static AutomationPlan.Write shift(List<Point> lane, double start, double end, double offset, double scale) {
        return AutomationPlan.shifting(null, new double[] {start, end}, offset, scale)
                .apply(AutomationPlanTest.lane(lane));
    }

    @Test
    void pointsInsideMoveByTheOffsetAndTheEdgesKeepTheLaneOutsideUnchanged() {
        AutomationPlan.Write write =
                shift(List.of(at(0, -12, true), at(8, -6, true), at(16, -6, true), at(24, -12, true)), 8, 16, -3, 1);
        assertEquals(
                List.of(
                        at(0, -12, true),
                        at(8, -6, true),
                        at(8, -9, true),
                        at(16, -9, true),
                        at(16, -6, true),
                        at(24, -12, true)),
                write.desired);
        assertEquals(0, write.clamped, "nothing left the parameter's range");
    }

    @Test
    void aShiftStartingAtZeroHasNoIncomingSegmentButRestoresTheRightEdge() {
        List<Point> lane = List.of(at(0, -12, true), at(4, -6, false), at(8, -9, true));
        AutomationPlan.Write write = shift(lane, 0, 4, 3, 1);
        assertEquals(List.of(at(0, -9, true), at(4, -3, false), at(4, -6, false), at(8, -9, true)), write.desired);
        assertEquals(2, write.change.update.size());
        assertEquals(1, write.change.insert.size());
    }

    @Test
    void aShiftFromZeroToAnInteriorBeatCreatesOnlyOnePointAtTheOrigin() {
        List<Point> lane = List.of(at(2, -12, true), at(6, -6, false));
        AutomationPlan.Write write = shift(lane, 0, 4, 3, 1);
        assertEquals(
                List.of(at(0, -9, true), at(2, -9, true), at(4, -6, true), at(4, -9, true), at(6, -6, false)),
                write.desired);
    }

    @Test
    void theFirstPointAfterZeroKeepsItsIncomingValue() {
        AutomationPlan.Write write = shift(List.of(at(2, -12, true), at(4, -6, false)), 2, 4, 3, 1);
        assertEquals(List.of(at(2, -12, true), at(2, -9, true), at(4, -3, false), at(4, -6, false)), write.desired);
    }

    @Test
    void anEdgeInsideAStraightSegmentIsSplitAtTheValueTheLaneHasThere() {
        AutomationPlan.Write write = shift(List.of(at(0, -12, true), at(8, -6, true), at(16, 0, true)), 4, 12, -6, 1);
        assertEquals(
                List.of(
                        at(0, -12, true),
                        at(4, -9, true),
                        at(4, -15, true),
                        at(8, -12, true),
                        at(12, -9, true),
                        at(12, -3, true),
                        at(16, 0, true)),
                write.desired);
    }

    @Test
    void anEdgeInsideAHoldSegmentKeepsTheHeldValueOutside() {
        AutomationPlan.Write write =
                shift(List.of(at(0, -12, false), at(8, -12, false), at(16, 0, true)), 4, 12, -6, 1);
        assertEquals(
                List.of(
                        at(0, -12, false),
                        at(4, -12, true),
                        at(4, -18, false),
                        at(8, -18, false),
                        at(12, -18, false),
                        at(12, -12, false),
                        at(16, 0, true)),
                write.desired);
    }

    @Test
    void aRangeWithoutPointsInsideIsRefusedBecauseAShiftMovesPointsItDoesNotDraw() {
        assertRpcError("target_not_found", () -> shift(List.of(at(0, -6, true), at(32, -6, true)), 8, 16, -3, 1));
        assertRpcError("target_not_found", () -> shift(List.of(at(0, -6, true), at(4, -6, true)), 8, 16, -3, 1));
    }

    @Test
    void scaleMultipliesTheDisplayedNumberBeforeTheOffset() {
        AutomationPlan.Write write = shift(List.of(at(0, -12, true), at(8, -12, true)), 0, 8, 1, 0.5);
        assertEquals(List.of(at(0, -5, true), at(8, -5, true), at(8, -12, true)), write.desired);
    }

    @Test
    void aShiftPastTheParametersRangeClampsAndCountsIt() {
        AutomationPlan.Write write = shift(List.of(at(0, -6, true), at(8, 2, true), at(16, -6, true)), 0, 16, 20, 1);
        assertEquals(
                List.of(1.0, 1.0, 1.0),
                List.of(write.desired.get(0).value, write.desired.get(1).value, write.desired.get(2).value));
        assertEquals(3, write.clamped);
        assertEquals(3, write.summary(true).get("clamped").getAsInt());
        assertEquals(0, write.summary(false).get("clamped").getAsInt());
    }

    @Test
    void aCurvedSegmentCannotBeSplitButItsEndPointsCanBeShifted() {
        Point curved = new Point(0, n(-12), true, 0.5);
        List<Point> lane = List.of(curved, at(8, -6, true), at(16, 0, true));
        assertRpcError("invalid_params", () -> shift(lane, 4, 12, -6, 1));
        AutomationPlan.Write whole = shift(lane, 0, 16, -6, 1);
        assertEquals(0.5, whole.desired.get(0).curve, "a shifted point keeps its curve");
    }

    @Test
    void aLaneWithoutPointsAndASteppedLaneAreRefused() {
        assertRpcError("target_not_found", () -> shift(List.of(), 0, 8, -3, 1));
        Observed stepped = Lanes.observed(true, List.of(at(0, -6, false)), Map.of(), v -> "x", Values.OPTIONS, v -> v);
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 1, 1).apply(stepped));
    }

    static List<String> shown(HostScales scale, AutomationPlan.Write write) {
        return write.desired.stream()
                .map(point -> scale.display.apply(point.value))
                .collect(java.util.stream.Collectors.toList());
    }

    static AutomationPlan.Write shift(HostScales scale, List<Point> lane, double offset, double scale2) {
        return AutomationPlan.shifting(null, new double[] {8, 16}, offset, scale2)
                .apply(scale.observed(lane));
    }

    @Test
    void aVolumeLaneMovesByDecibelsThroughItsNonlinearScaleAndAMinusInfinityPointStays() {
        HostScales v = HostScales.VOLUME;
        AutomationPlan.Write write = shift(
                v,
                List.of(v.at(0, "-6 dB"), v.at(8, "-1 dB"), v.at(12, "-5 dB"), v.at(16, "-1 dB"), v.at(24, "-1 dB")),
                -3,
                1);
        assertEquals(
                List.of("-6.0 dB", "-1.0 dB", "-4.0 dB", "-8.0 dB", "-4.0 dB", "-1.0 dB", "-1.0 dB"), shown(v, write));
        AutomationPlan.Write silent = shift(v, List.of(v.at(0, "-inf dB"), v.at(8, "-1 dB"), v.at(16, "-1 dB")), -3, 1);
        assertEquals("-inf dB", v.display.apply(silent.desired.get(0).value));
        assertEquals("-4.0 dB", v.display.apply(silent.desired.get(2).value));
        AutomationPlan.Write up = shift(v, List.of(v.at(8, "-1 dB"), v.at(16, "-1 dB")), 10, 1);
        assertEquals(2, up.clamped, "+9 dB is past the +6 dB the volume reaches");
        assertEquals("6.0 dB", v.display.apply(up.desired.get(1).value));
    }

    @Test
    void aFrequencyLaneScalesTheDisplayedHertzAcrossTheKilohertzSwitch() {
        HostScales f = HostScales.FREQUENCY;
        AutomationPlan.Write halved = shift(f, List.of(f.at(8, "320 Hz"), f.at(16, "2 kHz")), 0, 0.5);
        assertEquals(List.of("320 Hz", "160 Hz", "1.00 kHz", "2.00 kHz"), shown(f, halved));
        AutomationPlan.Write raised = shift(f, List.of(f.at(8, "800 Hz"), f.at(16, "800 Hz")), 400, 1);
        assertEquals("1.20 kHz", f.display.apply(raised.desired.get(1).value));
    }

    @Test
    void aPercentLaneShiftsPercentagePointsAndCountsWhatTheRangeClamped() {
        HostScales p = HostScales.PERCENT;
        AutomationPlan.Write write = shift(p, List.of(p.at(8, "50 %"), p.at(16, "95 %")), 10, 1);
        assertEquals(List.of("50.0 %", "60.0 %", "100.0 %", "95.0 %"), shown(p, write));
        assertEquals(1, write.clamped);
    }

    @Test
    void aDisplayWithoutANumberCannotBeShifted() {
        Observed named = new Observed(
                true,
                List.of(new Point(0, 0.5, true, 0)),
                Map.of(),
                v -> "LP 24",
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                shown -> AutomationLane.Parsed.UNPARSEABLE,
                List.of());
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 1, 1).apply(named));
        HostScales f = HostScales.FREQUENCY;
        Observed unreadable = new Observed(
                true,
                List.of(f.at(0, "320 Hz")),
                Map.of(),
                f.display,
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                shown -> AutomationLane.Parsed.UNPARSEABLE,
                List.of());
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 1, 1).apply(unreadable));
        Observed ratio = new Observed(
                true,
                List.of(new Point(0, 0.5, true, 0)),
                Map.of(),
                v -> "1:2.00",
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                shown -> AutomationLane.Parsed.UNPARSEABLE,
                List.of());
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 1, 1).apply(ratio));
    }

    @Test
    void aSidedDisplayAndAParserThatMisreadsTheShiftedTextAreRefused() {
        Observed sided = new Observed(
                true,
                List.of(new Point(0, 0.7, true, 0)),
                Map.of(),
                v -> "40 L",
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                shown -> AutomationLane.Parsed.UNPARSEABLE,
                List.of());
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 20, 1).apply(sided));
        HostScales f = HostScales.FREQUENCY;
        Observed misreads = new Observed(
                true,
                List.of(f.at(0, "320 Hz")),
                Map.of(),
                f.display,
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                text -> {
                    Parsed read = f.parse(text);
                    return new Parsed(read.plain, read.normalized, read.restored, f.display.apply(read.normalized / 2));
                },
                List.of());
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 0, 0.5).apply(misreads));
        assertRpcError(
                "invalid_params",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, Double.MAX_VALUE, 1e300)
                        .apply(HostScales.PERCENT.observed(List.of(HostScales.PERCENT.at(0, "50 %")))));
    }

    @Test
    void theExpectedHashIsHonoured() {
        assertRpcError(
                "target_changed",
                () -> AutomationPlan.shifting(AutomationPlanTest.EMPTY, new double[] {0, 8}, -3, 1)
                        .apply(HostScales.VOLUME.observed(List.of(HostScales.VOLUME.at(0, "-6 dB")))));
    }
}
