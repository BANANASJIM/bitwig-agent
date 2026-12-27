package dev.bitwigagent.automation;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationFake.Native;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.automation.AutomationLane.Values;
import dev.bitwigagent.core.RpcException;
import java.util.*;
import org.junit.jupiter.api.Test;

/** The planner on observed lanes: expect, display values, curve, the range rule as native steps, and readback. */
final class AutomationPlanTest {
    static final String EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

    static Point p(double beat, double value, boolean linear) {
        return new Point(beat, value, linear, 0);
    }

    static AutomationPlan.Request r(double beat, double value, Boolean linear) {
        return new AutomationPlan.Request(beat, value, null, linear, null);
    }

    static AutomationPlan.Request shown(double beat, String display) {
        return new AutomationPlan.Request(beat, null, display, null, null);
    }

    static Observed lane(List<Point> points, String... displays) {
        return AutomationFake.observed(true, AutomationFake.natives(points), List.of(displays));
    }

    static AutomationPlan.Write plan(List<Point> points, double[] range, AutomationPlan.Request... requests) {
        List<String> displays = new ArrayList<>();
        for (AutomationPlan.Request request : requests) if (request.display != null) displays.add(request.display);
        return new AutomationPlan(null, List.of(requests), range).apply(lane(points, displays.toArray(new String[0])));
    }

    static JsonObject summary(int inserted, int updated, int removed, int unchanged) {
        JsonObject out = new JsonObject();
        out.addProperty("inserted", inserted);
        out.addProperty("updated", updated);
        out.addProperty("removed", removed);
        out.addProperty("unchanged", unchanged);
        return out;
    }

    static List<Object> handles(Observed observed, int... indices) {
        List<Object> out = new ArrayList<>();
        for (int i : indices) out.add(observed.points.get(i).handle);
        return out;
    }

    @Test
    void theRangeRuleAsNativeSteps() {
        Point a = p(0, 0.2, true), b = p(8, 0.4, false), c = p(16, 0.6, true);
        List<Point> points = List.of(a, b, c);
        Observed observed = lane(points);
        AutomationPlan.Write ranged =
                new AutomationPlan(null, List.of(r(9, 1, false)), new double[] {8, 12}).apply(observed);
        assertEquals(List.of(a, p(9, 1, false), c), ranged.desired, "inclusive range replace keeps points outside it");
        assertEquals(handles(observed, 1), ranged.delete);
        assertEquals(handles(observed, 0, 2), ranged.kept);
        assertEquals(List.of(1), ranged.at);
        AutomationPlan.Write upsert =
                new AutomationPlan(null, List.of(r(4, 1, null), r(16, 0.9, null)), null).apply(observed);
        assertEquals(4, upsert.desired.size(), "without range nothing is removed");
        assertEquals(handles(observed, 2), upsert.delete, "an updated point is replaced natively");
        assertEquals(List.of(1, 3), upsert.at, "new points land at their lane index");
        assertTrue(
                upsert.desired.get(1).linear && upsert.desired.get(3).linear,
                "omitted interpolation is linear for a new point and kept for an updated one");
        assertEquals(summary(1, 1, 0, 0), upsert.summary(true), "summary counts inserted, updated, removed, unchanged");
        assertEquals(summary(0, 0, 0, 0), upsert.summary(false), "nothing written counts nothing changed");
        assertFalse(
                plan(points, null, r(8, 0.5, null)).desired.get(1).linear,
                "an update without interpolation keeps hold");
        AutomationPlan.Write cleared = plan(points, AutomationLane.ALL);
        assertTrue(cleared.desired.isEmpty() && cleared.delete.size() == 3, "range all with no points clears the lane");
        AutomationPlan.Write equal = plan(points, new double[] {8, 8}, r(8, 0.4 + 1e-12, false));
        assertTrue(
                equal.empty && equal.summary(false).equals(summary(0, 0, 0, 1)), "an equal point is already matched");
        AutomationPlan.Write base = plan(List.of(p(0, 0.5, true)), AutomationLane.ALL);
        assertTrue(base.empty, "a lane holding only Bitwig's base point is already cleared");
    }

    static AutomationPlan.Request step(double beat, double value, int ordinal) {
        return new AutomationPlan.Request(beat, value, null, null, null, null, ordinal);
    }

    /** A lane with a step at beat 8: 0.2 (linear) then 0.8 (hold, curve 0.5), between points at 0 and 16. */
    static List<Point> stepped() {
        return List.of(p(0, 0.1, true), p(8, 0.2, true), new Point(8, 0.8, false, 0.5), p(16, 0.9, true));
    }

    static List<Point> after(List<Point> points, AutomationPlan plan) {
        List<Native> lane = AutomationFake.natives(points);
        return AutomationFake.observed(
                        true,
                        AutomationFake.execute(lane, plan.apply(AutomationFake.observed(true, lane, List.of()))),
                        List.of())
                .points;
    }

    @Test
    void aStepIsTwoPointsAtOneBeatInLaneOrder() {
        List<Point> lane = stepped();
        Observed observed = lane(lane);
        assertEquals(
                List.of(0, 0, 1, 0),
                observed.points.stream().map(q -> q.ordinal).collect(java.util.stream.Collectors.toList()));
        List<AutomationPlan.Request> asRead = List.of(
                step(0, 0.1, 0),
                step(8, 0.2, 0),
                new AutomationPlan.Request(8, 0.8, null, false, 0.5, null, 1),
                step(16, 0.9, 0));
        assertTrue(
                new AutomationPlan(null, asRead, AutomationLane.ALL).apply(observed).empty,
                "get then set(all) of a pair is already matched");
        assertTrue(new AutomationPlan(null, asRead, null).apply(observed).empty, "and so is the same upsert");
        AutomationPlan create = new AutomationPlan(null, List.of(step(4, 0.3, 0), step(4, 0.6, 1)), null);
        AutomationPlan.Write made = create.apply(lane(List.of(p(0, 0.1, true))));
        assertEquals(
                List.of(p(0, 0.1, true), p(4, 0.3, true), p(4, 0.6, true)), made.desired, "a new step keeps its order");
        assertEquals(List.of(1, 2), made.at);
        assertEquals(made.desired, after(List.of(p(0, 0.1, true)), create));
    }

    @Test
    void threePointsAtOneBeatRoundTripAndMustAllBeListedWithoutARange() {
        List<Point> lane = List.of(p(4, 0.1, true), p(4, 0.5, false), p(4, 0.9, true));
        Observed observed = lane(lane);
        List<AutomationPlan.Request> asRead = List.of(
                new AutomationPlan.Request(4, 0.1, null, true, 0.0, null, 0),
                new AutomationPlan.Request(4, 0.5, null, false, 0.0, null, 1),
                new AutomationPlan.Request(4, 0.9, null, true, 0.0, null, 2));
        assertTrue(new AutomationPlan(null, asRead, AutomationLane.ALL).apply(observed).empty, "get then set(all)");
        RpcException fewer = assertThrows(
                RpcException.class, () -> new AutomationPlan(null, asRead.subList(0, 2), null).apply(observed));
        assertEquals("beat 4 holds 3 points (a step); list all of them in order, or give a range", fewer.getMessage());
        AutomationPlan third =
                new AutomationPlan(null, List.of(step(4, 0.1, 0), step(4, 0.5, 1), step(4, 0.7, 2)), null);
        assertEquals(List.of(p(4, 0.1, true), new Point(4, 0.5, false, 0), p(4, 0.7, true)), after(lane, third));
    }

    @Test
    void withoutARangeListedPointsUpdateTheStepInOrder() {
        List<Point> lane = stepped();
        Observed observed = lane(lane);
        AutomationPlan first = new AutomationPlan(null, List.of(step(8, 0.3, 0), step(8, 0.8, 1)), null);
        AutomationPlan.Write write = first.apply(observed);
        assertEquals(handles(observed, 1), write.delete, "only the first point of the step changes");
        assertEquals(handles(observed, 0, 2, 3), write.kept);
        assertEquals(List.of(1), write.at, "the updated first point goes back before the kept second one");
        assertEquals(
                List.of(p(0, 0.1, true), p(8, 0.3, true), new Point(8, 0.8, false, 0.5), p(16, 0.9, true)),
                after(lane, first),
                "the second point keeps the interpolation and curve it omits");
        AutomationPlan more = new AutomationPlan(null, List.of(step(16, 0.9, 0), step(16, 0.4, 1)), null);
        assertEquals(
                List.of(p(16, 0.9, true), p(16, 0.4, true)),
                after(lane, more).subList(3, 5),
                "listing more points than the beat holds updates in order and inserts the rest after");
        RpcException fewer = assertThrows(
                RpcException.class, () -> new AutomationPlan(null, List.of(step(8, 0.5, 0)), null).apply(observed));
        assertEquals("invalid_target", fewer.reason.wire());
        assertFalse(fewer.unknown);
        assertEquals("beat 8 holds 2 points (a step); list all of them in order, or give a range", fewer.getMessage());
        AutomationPlan collapse = new AutomationPlan(null, List.of(step(8, 0.5, 0)), new double[] {8, 8});
        assertEquals(
                List.of(p(0, 0.1, true), p(8, 0.5, true), p(16, 0.9, true)),
                after(lane, collapse),
                "with a range the beat becomes exactly the listed point");
    }

    @Test
    void curveIsWrittenWhenGivenAndKeptWhenOmitted() {
        Point curved = new Point(8, 0.4, false, 0.6);
        assertTrue(plan(List.of(curved), null, r(8, 0.4, false)).empty, "a listed point keeps the curve it omits");
        AutomationPlan.Write bent = new AutomationPlan(
                        null, List.of(new AutomationPlan.Request(8, 0.4, null, null, -0.25)), null)
                .apply(lane(List.of(curved)));
        assertEquals(List.of(new Point(8, 0.4, false, -0.25)), bent.desired, "a given curve replaces the point's");
        AutomationPlan.Write fresh = new AutomationPlan(
                        null, List.of(new AutomationPlan.Request(2, 0.1, null, null, 1.0)), null)
                .apply(lane(List.of()));
        assertEquals(List.of(new Point(2, 0.1, true, 1)), fresh.desired, "a new point takes the given curve");
        assertEquals(0, plan(List.of(), null, r(2, 0.1, null)).desired.get(0).curve, "a new point is straight");
    }

    @Test
    void withARangeAnOmittedFieldIsItsDefaultNotTheOldPointsValue() {
        Point held = new Point(32, 0.4, false, 0.6);
        AutomationPlan.Write ranged = plan(List.of(held), new double[] {32, 32}, r(32, 0.4, null));
        assertEquals(List.of(new Point(32, 0.4, true, 0)), ranged.desired);
        assertEquals(1, ranged.change.update.size(), "the held point counts as updated");
        assertEquals(List.of(held), plan(List.of(held), null, r(32, 0.4, null)).desired, "without range it is kept");
        AutomationPlan.Write reset = plan(stepped(), new double[] {8, 8}, step(8, 0.2, 0), step(8, 0.8, 1));
        assertEquals(List.of(p(8, 0.2, true), p(8, 0.8, true)), reset.desired.subList(1, 3), "a step: both defaults");
    }

    @Test
    void displaysAreWhatTheParametersOwnTextReads() {
        AutomationPlan.Write minus6 = plan(List.of(), null, shown(0, "-6 dB"), shown(4, "-6.0 dB"));
        double n = (-6 - AutomationFake.MIN) / (AutomationFake.MAX - AutomationFake.MIN);
        assertEquals(List.of(new Point(0, n, true, 0), new Point(4, n, true, 0)), minus6.desired);
        assertEquals(
                List.of("-6 dB", "-6.0 dB"),
                new AutomationPlan(null, List.of(shown(0, "-6 dB"), r(1, 0.5, null), shown(4, "-6.0 dB")), null)
                        .displays(),
                "the adapter resolves exactly the requested displays");
        assertTrue(
                plan(List.of(new Point(0, n, true, 0)), null, shown(0, "-6 dB")).empty,
                "replaying a display write is already matched");
        String[] refusedAsUnit = {"800 Hz", "Off", "loud"};
        for (String text : refusedAsUnit) {
            RpcException e = assertThrows(RpcException.class, () -> plan(List.of(), null, shown(0, text)), text);
            assertEquals("unsupported_unit", e.reason.wire(), text);
            assertTrue(!e.unknown && e.getMessage().contains("\"-60.0 dB\" to \"6.0 dB\""), e.getMessage());
        }
        RpcException beyond = assertThrows(RpcException.class, () -> plan(List.of(), null, shown(0, "+12 dB")));
        assertEquals("out_of_bounds", beyond.reason.wire());
        assertTrue(beyond.getMessage().contains("outside the parameter's range"), beyond.getMessage());
        RpcException garbled = assertThrows(RpcException.class, () -> plan(List.of(), null, shown(0, "1 2 dB")));
        assertEquals("unsupported_unit", garbled.reason.wire(), "text the host cannot parse");
    }

    /** One display request on a lane whose parameter resolves {@code text} as given. */
    static double resolved(String text, AutomationLane.Parsed parsed, String bottom, String top) {
        Observed lane = Lanes.observed(false, List.of(), Map.of(text, parsed), n -> n == 0 ? bottom : top);
        return AutomationPlan.value(lane, shown(0, text));
    }

    @Test
    void displaysInPercentRatioAndMinusInfinity() {
        assertEquals(0.5, resolved("50 %", new AutomationLane.Parsed(50, 0.5, 50, "50.0 %"), "0.00 %", "100 %"));
        assertEquals(0.5, resolved("50", new AutomationLane.Parsed(50, 0.5, 50, "50.0 %"), "0.00 %", "100 %"), "bare");
        assertEquals(0.25, resolved("4:1", new AutomationLane.Parsed(4, 0.25, 4, "1:4.00"), "1:1.00", "1:16.0"));
        assertEquals(0.25, resolved("4", new AutomationLane.Parsed(4, 0.25, 4, "1:4.00"), "1:1.00", "1:16.0"), "bare");
        assertRpcError(
                "unsupported_unit",
                () -> resolved("1", new AutomationLane.Parsed(4, 0.25, 4, "1:4.00"), "1:1.00", "1:16.0"));
        double inf = Double.NEGATIVE_INFINITY;
        assertEquals(
                0,
                resolved("-inf dB", new AutomationLane.Parsed(inf, 0, inf, "-inf dB"), "-inf dB", "+6.0 dB"),
                "minus infinity on a range whose floor is minus infinity");
        for (String text : List.of("-Inf dB", "-inf dB", "-oo dB", "-∞ dB")) {
            assertEquals(0, resolved(text, Parsed.UNPARSEABLE, "-Inf dB", "+6.0 dB"), text);
            assertEquals(0, resolved(text, new Parsed(0, 0.7937, 0, "0.00 dB"), "-Inf dB", "+6.0 dB"), text);
        }
        assertEquals(1, resolved("-Inf dB", Parsed.UNPARSEABLE, "0.00 dB", "-Inf dB"));
        RpcException floor = assertThrows(
                RpcException.class,
                () -> resolved("-inf dB", new AutomationLane.Parsed(inf, 0, -60, "-60.0 dB"), "-60.0 dB", "+6.0 dB"));
        assertEquals("out_of_bounds", floor.reason.wire(), "minus infinity past a finite floor");
        assertRpcError("out_of_bounds", () -> resolved("-Inf dB", Parsed.UNPARSEABLE, "-60.0 dB", "+6.0 dB"));
        assertRpcError("unsupported_unit", () -> resolved("-Inf dB", Parsed.UNPARSEABLE, "20 Hz", "20.0 kHz"));
        assertRpcError("unsupported_unit", () -> resolved("-Inf dB", Parsed.UNPARSEABLE, "Off", "+6.0 dB"));
        assertRpcError("unsupported_unit", () -> resolved("-inf Hz", Parsed.UNPARSEABLE, "-Inf dB", "+6.0 dB"));
        assertTrue(AutomationPlan.outside(inf, -60)
                && AutomationPlan.outside(-60, inf)
                && !AutomationPlan.outside(inf, inf));
        assertEquals(
                (-6 - AutomationFake.MIN) / (AutomationFake.MAX - AutomationFake.MIN),
                plan(List.of(), null, shown(0, "-6")).desired.get(0).value,
                1e-9,
                "a bare number is read in the unit the parameter shows");
    }

    @Test
    void expectComparesTheWholeLaneHash() {
        List<Point> points = List.of(p(0, 0.2, true));
        new AutomationPlan(AutomationLane.hash(points), List.of(), null).apply(lane(points));
        RpcException e =
                assertThrows(RpcException.class, () -> new AutomationPlan(EMPTY, List.of(), null).apply(lane(points)));
        assertTrue(
                e.reason.wire().equals("target_changed") && !e.unknown, "a hash mismatch is refused before dispatch");
        assertEquals(AutomationLane.hash(points), e.observed.get("pointsHash").getAsString());
    }

    @Test
    void verifyComparesTheLaneAfterTheWriteWithThePlan() {
        Point a = p(0, 0.2, true), b = p(8, 0.4, false);
        List<Native> before = AutomationFake.natives(List.of(a, b));
        Observed observed = AutomationFake.observed(true, before, List.of());
        AutomationPlan.Write write = new AutomationPlan(null, List.of(r(8, 0.5, null)), null).apply(observed);
        List<Native> after = AutomationFake.execute(before, write);
        AutomationPlan.verify(write, AutomationFake.observed(true, after, List.of()));
        List<Native> lost = new ArrayList<>(after);
        lost.remove(0);
        lost.add(0, new Native(a));
        assertUnknown("disappeared", write, lost);
        List<Native> stale = new ArrayList<>(after);
        stale.add(before.get(1));
        assertUnknown("still on the lane", write, stale);
        List<Native> extra = new ArrayList<>(after);
        extra.add(new Native(p(9, 0.1, true)));
        assertUnknown("holds 3 points", write, extra);
        List<Native> wrong = new ArrayList<>(after);
        wrong.set(1, new Native(p(8, 0.51, true)));
        assertUnknown("reads back as", write, wrong);
    }

    @Test
    void clearingALaneLeavesOnlyBitwigsBasePointAndThatCountsAsCleared() {
        Point base = p(0, 0.5, true), other = p(8, 0.4, false);
        List<Point> none = List.of();
        assertEquals(none, AutomationPlan.withoutBasePoint(List.of(base), none));
        assertEquals(
                List.of(other), AutomationPlan.withoutBasePoint(List.of(other), none), "only beat 0 is a base point");
        assertEquals(
                List.of(base, other), AutomationPlan.withoutBasePoint(List.of(base, other), none), "only a lone point");
        assertEquals(
                List.of(base),
                AutomationPlan.withoutBasePoint(List.of(base), List.of(base)),
                "never when points are wanted");
        List<Native> lane = AutomationFake.natives(List.of(base, other));
        AutomationPlan.Write clear = new AutomationPlan(null, List.of(), AutomationLane.ALL)
                .apply(AutomationFake.observed(true, lane, List.of()));
        AutomationPlan.verify(clear, AutomationFake.observed(true, List.of(new Native(base)), List.of()));
        AutomationPlan.verify(clear, AutomationFake.observed(true, lane.subList(0, 1), List.of()));
        assertUnknown("holds 1 points", clear, List.of(new Native(other)));
    }

    @Test
    void pointsAreCanonical() {
        assertEquals(p(1.0 / 3, 0.1, true), p(1.0 / 3 + 1e-9, 0.1 + 1e-12, true));
        assertNotEquals(p(0, 0.1, true), p(0, 0.1, false));
        assertNotEquals(p(0, 0.1, true), "point");
        assertEquals(p(0, 0.1, true).hashCode(), new Point(0, 0.1, true, 0, 0, new Object()).hashCode());
        assertEquals(EMPTY, AutomationLane.hash(List.of()), "empty lane hash is SHA-256 of nothing");
        assertNotEquals(AutomationLane.hash(List.of(p(0, 0.1, true))), AutomationLane.hash(List.of(p(0, 0.1, false))));
        assertNotEquals(
                AutomationLane.hash(List.of(p(0, 0.1, true))),
                AutomationLane.hash(List.of(new Point(0, 0.1, true, 0.1))),
                "curve changes the hash");
    }

    @Test
    void spreadEntersTheHashOnlyWhenItIsNotZero() throws Exception {
        java.security.MessageDigest sha = java.security.MessageDigest.getInstance("SHA-256");
        byte[] digest = sha.digest("0.0,0.1,linear,0.0\n".getBytes(java.nio.charset.StandardCharsets.UTF_8));
        StringBuilder before = new StringBuilder();
        for (byte b : digest) before.append(String.format("%02x", b));
        assertEquals(
                before.toString(),
                AutomationLane.hash(List.of(p(0, 0.1, true))),
                "a lane without spread keeps the hash it had before spread was read");
        Point spread = new Point(0, 0.1, true, 0, 0.25, null);
        assertNotEquals(AutomationLane.hash(List.of(p(0, 0.1, true))), AutomationLane.hash(List.of(spread)));
        assertNotEquals(p(0, 0.1, true), spread, "spread is part of the point");
        assertEquals(0.25, spread.json(n -> "").get("spread").getAsDouble());
        assertTrue(spread.toString().contains("spread 0.25")
                && !p(0, 0.1, true).toString().contains("spread"));
    }

    static AutomationPlan.Request spread(double beat, double value, Double spread) {
        return new AutomationPlan.Request(beat, value, null, null, null, spread, 0);
    }

    @Test
    void spreadIsWrittenWhenGivenAndKeptWhenOmitted() {
        Point random = new Point(8, 0.4, true, 0, 0.3, null);
        AutomationPlan.Write moved = plan(List.of(random), null, r(8, 0.6, null));
        assertEquals(List.of(new Point(8, 0.6, true, 0, 0.3, null)), moved.desired, "an update keeps its spread");
        assertTrue(plan(List.of(random), null, r(8, 0.4, null)).empty, "a listed point keeps the spread it omits");
        AutomationPlan.Write cleared =
                new AutomationPlan(null, List.of(spread(8, 0.4, 0.0)), null).apply(lane(List.of(random)));
        assertEquals(List.of(new Point(8, 0.4, true, 0)), cleared.desired, "a given spread replaces the point's");
        assertEquals(
                List.of(new Point(8, 0.4, true, 0)),
                plan(List.of(random), new double[] {8, 8}, r(8, 0.4, null)).desired,
                "with a range an omitted spread is 0");
        assertEquals(
                0.5,
                new AutomationPlan(null, List.of(spread(2, 0.1, 0.5)), null)
                        .apply(lane(List.of()))
                        .desired
                        .get(0)
                        .spread,
                "a new point takes the given spread");
    }

    static void assertUnknown(String message, AutomationPlan.Write write, List<Native> after) {
        RpcException e = assertThrows(
                RpcException.class,
                () -> AutomationPlan.verify(write, AutomationFake.observed(true, after, List.of())));
        assertTrue(e.reason.wire().equals("readback_mismatch") && e.unknown, "a readback mismatch is unknown");
        assertTrue(e.getMessage().contains(message), e.getMessage());
    }

    static Observed stepped(Values values, Map<String, Parsed> parsed) {
        return Lanes.observed(true, List.of(), parsed, n -> "C", values, n -> Math.rint(n * 11) / 11);
    }

    @Test
    void aSteppedLaneHoldsAndSnapsItsOptions() {
        Observed key = stepped(Values.OPTIONS, Map.of("D", new Parsed(2, 2 / 11.0, 2, "D"), "H", Parsed.UNPARSEABLE));
        AutomationPlan.Write write = new AutomationPlan(null, List.of(r(0, 0.3, null), shown(4, "D")), null).apply(key);
        assertEquals(
                List.of(new Point(0, 3 / 11.0, false, 0), new Point(4, 2 / 11.0, false, 0)),
                write.desired,
                "a stepped point holds by default; a normalized value snaps to an option, a label is that option");
        assertRpcError("invalid_params", () -> new AutomationPlan(null, List.of(r(0, 0.3, true)), null).apply(key));
        assertRpcError(
                "invalid_params",
                () -> new AutomationPlan(null, List.of(new AutomationPlan.Request(0, 0.3, null, null, 0.5)), null)
                        .apply(key));
        assertRpcError("unsupported_unit", () -> new AutomationPlan(null, List.of(shown(0, "H")), null).apply(key));
        assertRpcError("invalid_params", () -> new AutomationPlan(null, List.of(spread(0, 0.3, 0.1)), null).apply(key));
        assertEquals(
                0,
                new AutomationPlan(null, List.of(spread(0, 0.3, 0.0)), null)
                        .apply(key)
                        .desired
                        .get(0)
                        .spread,
                "a stepped point written back with spread 0 is accepted");
        Point option = new Point(0, 3 / 11.0, false, 0);
        Observed read =
                Lanes.observed(true, List.of(option), Map.of(), n -> "D#", Values.OPTIONS, n -> Math.rint(n * 11) / 11);
        JsonObject row = option.json(read.display);
        assertEquals(0, row.get("spread").getAsDouble(), "an option point reads with spread 0");
        AutomationPlan.Request back = new AutomationPlan.Request(
                0,
                row.get("value").getAsDouble(),
                null,
                false,
                0.0,
                row.get("spread").getAsDouble(),
                0);
        assertTrue(
                new AutomationPlan(null, List.of(back), AutomationLane.ALL).apply(read).empty,
                "an option lane read written back whole is already matched");
    }

    /** Bitwig's time signature codes (its codec on 6.1.4 and 6.1.7) by display. */
    static final Map<String, Integer> CODES = Map.ofEntries(
            Map.entry("4/4", 268435492),
            Map.entry("3/4", 201326628),
            Map.entry("2/2", 134217748),
            Map.entry("3/2", 201326612),
            Map.entry("5/8", 335544372),
            Map.entry("6/8", 402653236),
            Map.entry("7/8", 469762100),
            Map.entry("9/8", 603979828),
            Map.entry("12/8", 805306420),
            Map.entry("13/8", 872415284),
            Map.entry("7/16", 469762116),
            Map.entry("3+3+2/8", 204505140));

    static final double MAX = Integer.MAX_VALUE;

    /** A time signature lane as the adapter reads it: each point's value is its code / MAX, unrounded. */
    static Observed signatures(List<Point> points, String display) {
        int c = CODES.get(display);
        return Lanes.observed(
                true,
                points,
                Map.of(display, new Parsed(c, c / MAX, c, display)),
                n -> "",
                Values.CODED,
                n -> (int) (n * MAX) / MAX);
    }

    @Test
    void aTimeSignatureIsWrittenAndComparedByItsCode() {
        for (Map.Entry<String, Integer> signature : CODES.entrySet()) {
            String display = signature.getKey();
            AutomationPlan.Write write = new AutomationPlan(null, List.of(shown(32, display)), AutomationLane.ALL)
                    .apply(signatures(List.of(), display));
            int stored = (int) (write.insert.get(0).value * MAX);
            assertEquals((int) signature.getValue(), stored, display + " is stored as its own code");
            Observed after = signatures(List.of(Point.coded(32, stored / MAX, new Object())), display);
            AutomationPlan.verify(write, after);
            assertTrue(
                    new AutomationPlan(null, List.of(shown(32, display)), AutomationLane.ALL).apply(after).empty,
                    display + " written again is already matched");
            assertTrue(
                    new AutomationPlan(null, List.of(r(32, after.points.get(0).value, null)), AutomationLane.ALL)
                            .apply(after)
                            .empty,
                    display + ": the value a read returned writes back as already matched");
            Observed neighbour = signatures(List.of(Point.coded(32, (stored - 1) / MAX, new Object())), display);
            assertThrows(
                    RpcException.class,
                    () -> AutomationPlan.verify(write, neighbour),
                    display + ": a neighbouring code reads back as a mismatch, not as the same point");
        }
        assertFalse(Values.CONTINUOUS.stepped());
    }

    @Test
    void aNormalizedTimeSignatureMustNameOneARealSignatureHas() {
        Observed lane = Lanes.observed(true, List.of(), Map.of(), n -> "", Values.CODED, n -> {
            int code = (int) (n * MAX);
            if (!CODES.containsValue(code)) throw dev.bitwigagent.core.Errors.invalid(n + " names no time signature");
            return code / MAX;
        });
        for (double arbitrary : new double[] {0.5, 0.0, 0.1, 0.25, 0.999, 1.0})
            assertRpcError(
                    "invalid_params",
                    () -> new AutomationPlan(null, List.of(r(32, arbitrary, null)), null).apply(lane));
        double read = CODES.get("7/8") / MAX;
        assertEquals(
                List.of(Point.coded(32, read, null)),
                new AutomationPlan(null, List.of(r(32, read, null)), null).apply(lane).desired,
                "the value a read returned is accepted as its own code");
    }

    @Test
    void rejectsWritesExceedingMaxLaneBeforeDispatch() {
        List<Point> full = new ArrayList<>(AutomationLane.MAX_LANE);
        for (int i = 0; i < AutomationLane.MAX_LANE; i++) full.add(p(i, 0.5, true));
        Observed observed = lane(full);

        // Adding a 65,537th point exceeds AutomationLane.MAX_LANE and is refused before dispatch.
        RpcException overflow = assertRpcError(
                "out_of_bounds",
                () -> new AutomationPlan(null, List.of(r(AutomationLane.MAX_LANE, 0.75, true)), null).apply(observed));
        assertFalse(overflow.unknown);
        assertTrue(overflow.getMessage().contains(String.valueOf(AutomationLane.MAX_LANE)), overflow.getMessage());

        // Updating an existing point keeps size at MAX_LANE and is allowed.
        AutomationPlan.Write update = new AutomationPlan(null, List.of(r(0, 0.75, true)), null).apply(observed);
        assertEquals(AutomationLane.MAX_LANE, update.desired.size());
    }
}
