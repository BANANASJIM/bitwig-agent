package dev.bitwigagent.automation;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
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
    void anEdgeInsideAStraightSegmentIsSplitAtTheValueTheLaneHasThere() {
        AutomationPlan.Write write = shift(List.of(at(0, -12, true), at(16, 0, true)), 4, 12, -6, 1);
        assertEquals(
                List.of(
                        at(0, -12, true),
                        at(4, -9, true),
                        at(4, -15, true),
                        at(12, -9, true),
                        at(12, -3, true),
                        at(16, 0, true)),
                write.desired);
    }

    @Test
    void anEdgeInsideAHoldSegmentKeepsTheHeldValueOutside() {
        AutomationPlan.Write write = shift(List.of(at(0, -12, false), at(16, 0, true)), 4, 12, -6, 1);
        assertEquals(
                List.of(
                        at(0, -12, false),
                        at(4, -12, true),
                        at(4, -18, false),
                        at(12, -18, false),
                        at(12, -12, false),
                        at(16, 0, true)),
                write.desired);
    }

    @Test
    void aRangeInAFlatStretchAndOutsideTheLanePointsStillSteps() {
        AutomationPlan.Write flat = shift(List.of(at(0, -6, true), at(32, -6, true)), 8, 16, -3, 1);
        assertEquals(
                List.of(
                        at(0, -6, true),
                        at(8, -6, true),
                        at(8, -9, true),
                        at(16, -9, true),
                        at(16, -6, true),
                        at(32, -6, true)),
                flat.desired);
        AutomationPlan.Write past = shift(List.of(at(0, -6, true), at(4, -6, true)), 8, 16, -3, 1);
        assertEquals(6, past.desired.size());
        assertEquals(List.of(at(8, -9, true), at(16, -9, true)), past.desired.subList(3, 5));
    }

    @Test
    void scaleMultipliesTheDisplayedNumberBeforeTheOffset() {
        AutomationPlan.Write write = shift(List.of(at(0, -12, true), at(8, -12, true)), 0, 8, 1, 0.5);
        assertEquals(List.of(at(0, -12, true), at(0, -5, true), at(8, -5, true), at(8, -12, true)), write.desired);
    }

    @Test
    void aShiftPastTheParametersRangeClampsAndCountsIt() {
        AutomationPlan.Write write = shift(List.of(at(0, -6, true), at(8, 2, true), at(16, -6, true)), 0, 16, 20, 1);
        assertEquals(
                List.of(1.0, 1.0, 1.0),
                List.of(write.desired.get(1).value, write.desired.get(2).value, write.desired.get(3).value));
        assertEquals(3, write.clamped);
        assertEquals(3, write.summary(true).get("clamped").getAsInt());
        assertEquals(0, write.summary(false).get("clamped").getAsInt());
    }

    @Test
    void aCurvedSegmentCannotBeSplitButItsEndPointsCanBeShifted() {
        Point curved = new Point(0, n(-12), true, 0.5);
        List<Point> lane = List.of(curved, at(16, 0, true));
        assertRpcError("invalid_params", () -> shift(lane, 4, 12, -6, 1));
        AutomationPlan.Write whole = shift(lane, 0, 16, -6, 1);
        assertEquals(0.5, whole.desired.get(1).curve, "a shifted point keeps its curve");
    }

    @Test
    void aLaneWithoutPointsAndASteppedLaneAreRefused() {
        assertRpcError("target_not_found", () -> shift(List.of(), 0, 8, -3, 1));
        Observed stepped = Lanes.observed(true, List.of(at(0, -6, false)), Map.of(), v -> "x", Values.OPTIONS, v -> v);
        assertRpcError(
                "unsupported_scope",
                () -> AutomationPlan.shifting(null, new double[] {0, 8}, 1, 1).apply(stepped));
    }

    @Test
    void aPointAtMinusInfinityStaysAndTheExpectedHashIsHonoured() {
        Observed silent = new Observed(
                true,
                List.of(new Point(0, 0, true, 0), at(8, -6, true)),
                Map.of(),
                v -> "x",
                new JsonObject(),
                Values.CONTINUOUS,
                v -> v,
                v -> v == 0 ? Double.NEGATIVE_INFINITY : -60 + 66 * v,
                plain -> Math.max(0, Math.min(1, (plain + 60) / 66)),
                List.of());
        AutomationPlan.Write write =
                AutomationPlan.shifting(null, new double[] {0, 8}, -3, 1).apply(silent);
        assertEquals(0.0, write.desired.get(0).value);
        assertEquals(n(-9), write.desired.get(1).value, 1e-9);
        assertRpcError(
                "target_changed",
                () -> AutomationPlan.shifting(AutomationPlanTest.EMPTY, new double[] {0, 8}, -3, 1)
                        .apply(silent));
    }
}
