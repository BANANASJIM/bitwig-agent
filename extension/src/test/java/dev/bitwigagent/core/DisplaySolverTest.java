package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.ControllerHost;
import com.google.gson.JsonElement;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.ScheduledTasks;
import java.util.Locale;
import java.util.function.Consumer;
import java.util.function.DoubleFunction;
import org.junit.jupiter.api.Test;

public final class DisplaySolverTest {

    private static final double TICK_COUNT = HostLimits.RESOLUTION - 1;

    private static class MockPort implements DisplaySolver.Port {
        private final boolean nativePort;
        private final DoubleFunction<String> formatter;
        double value;
        String shown;
        long valueSeq;
        long displaySeq;
        int writes;

        MockPort(boolean nativePort, double initial, DoubleFunction<String> formatter) {
            this.nativePort = nativePort;
            this.formatter = formatter;
            this.value = initial;
            this.shown = formatter.apply(initial);
        }

        @Override
        public long valueSeq() {
            return valueSeq;
        }

        @Override
        public JsonElement value() {
            return new JsonPrimitive(value);
        }

        @Override
        public JsonElement display() {
            return new JsonPrimitive(shown);
        }

        @Override
        public long displaySeq() {
            return displaySeq;
        }

        @Override
        public boolean readsBack() {
            return nativePort;
        }

        @Override
        public boolean at(double a, double b) {
            return nativePort ? Math.abs(a - b) <= StepGrid.EPSILON : DisplaySolver.Port.super.at(a, b);
        }

        @Override
        public void write(double normalized) {
            writes++;
            value = nativePort ? normalized : Math.round(normalized * TICK_COUNT) / TICK_COUNT;
            valueSeq++;
            String next = formatter.apply(value);
            if (nativePort || !next.equals(shown)) {
                shown = next;
                displaySeq++;
            }
        }

        @Override
        public void guard() {}
    }

    @FunctionalInterface
    private interface SolverFactory {
        DisplaySolver create(Scheduler scheduler, HostOperation op, Consumer<DisplaySolver.Result> done);
    }

    private static DisplaySolver.Result runSolve(SolverFactory factory) {
        ScheduledTasks tasks = new ScheduledTasks();
        FakeHost host = new FakeHost("host");
        host.on("scheduleTask", args -> {
            tasks.schedule((Runnable) args[0], ((Number) args[1]).longValue());
            return null;
        });
        Scheduler scheduler = new Scheduler(host.proxy(ControllerHost.class), tasks::now);
        HostOperation op = new HostOperation(tasks.after(10000));
        DisplaySolver.Result[] out = new DisplaySolver.Result[1];
        scheduler.schedule(
                op, () -> factory.create(scheduler, op, r -> out[0] = r).start(), 0);
        for (int i = 0; i < 4000 && out[0] == null && !tasks.isEmpty(); i++)
            tasks.take().run();
        assertNotNull(out[0]);
        return out[0];
    }

    private static DisplaySolver.Result solveQuantity(DisplaySolver.Port port, String target) {
        DisplayScale.Quantity quantity = DisplayScale.quantity(target);
        assertNotNull(quantity);
        return runSolve((scheduler, op, done) -> new DisplaySolver(scheduler, op, port, quantity, done));
    }

    private static DisplaySolver.Result solveKind(DisplaySolver.Port port, DisplayScale.Kind kind, double target) {
        return runSolve((scheduler, op, done) -> new DisplaySolver(scheduler, op, port, kind, target, done));
    }

    private static String fm4FreqOffset(double v) {
        double hz = (v - 0.5) * 2000.0;
        if (Math.abs(hz) >= 1000.0) return String.format(Locale.ROOT, "%+.2f kHz", hz / 1000.0);
        return String.format(Locale.ROOT, "%+.2f Hz", hz);
    }

    private static String msRange(double v) {
        double ms = 31.6 * Math.pow(10.0, v);
        return ms >= 100.0 ? String.format(Locale.ROOT, "%.0f ms", ms) : String.format(Locale.ROOT, "%.1f ms", ms);
    }

    @Test
    void nativePortSolvesFineFrequencyOffsetWithinProbeBudget() {
        MockPort port = new MockPort(true, 0.25, DisplaySolverTest::fm4FreqOffset);
        DisplaySolver.Result result = solveQuantity(port, "+1.20 Hz");
        assertTrue(result.ok, () -> result.json("+1.20 Hz", 1.2).toString());
        assertEquals("+1.20 Hz", result.observedDisplay);
        assertEquals(0.5006, result.normalized, 2.5e-6);
        assertTrue(result.probes <= DisplaySolver.MAX_PROBES);
        assertEquals("+1.20 Hz", port.shown);
    }

    @Test
    void controllerApiPortTerminatesCleanlyWhenTargetFallsBetweenAdjacentTicks() {
        MockPort gapPort = new MockPort(false, 0.25, DisplaySolverTest::fm4FreqOffset);
        DisplaySolver.Result gap = solveQuantity(gapPort, "+1.20 Hz");
        assertFalse(gap.ok);
        assertEquals("display_not_reachable", gap.failure);
        assertEquals(Reason.READBACK_MISMATCH, gap.reason);
        assertTrue(gap.restored);
        assertEquals(Math.round(0.25 * TICK_COUNT) / TICK_COUNT, gapPort.value, 1e-12);
        assertTrue(gap.probes <= 20);
        double nearestHz = DisplayScale.quantity(gap.observedDisplay).value;
        assertTrue(Math.abs(nearestHz - 1.20) <= 0.13);

        MockPort reachablePort = new MockPort(false, 0.25, v -> String.format(Locale.ROOT, "%.1f Hz", 200.0 * v));
        DisplaySolver.Result ok = solveQuantity(reachablePort, "73.4 Hz");
        assertTrue(ok.ok);
        assertEquals("73.4 Hz", ok.observedDisplay);
        assertTrue(ok.probes <= DisplaySolver.MAX_PROBES);
    }

    @Test
    void unreachableBelowMinimumReportsNearestEndpointInsteadOfLastProbedEnd() {
        for (boolean nativePort : new boolean[] {true, false}) {
            MockPort port = new MockPort(nativePort, 0.5, DisplaySolverTest::msRange);
            DisplaySolver.Result result = solveQuantity(port, "22 ms");
            assertFalse(result.ok);
            assertEquals("display_not_reachable", result.failure);
            assertEquals(Reason.READBACK_MISMATCH, result.reason);
            if (nativePort) assertEquals(0.0, result.normalized, 1e-12);
            else assertTrue(result.normalized >= 0.0 && result.normalized < 0.001);
            assertEquals("31.6 ms", result.observedDisplay);
            assertTrue(result.restored);
            assertEquals(nativePort ? 0.5 : Math.round(0.5 * TICK_COUNT) / TICK_COUNT, port.value, 1e-12);
        }
    }

    @Test
    void unreachableAboveMaximumReportsHighEndpointAndRestoresOriginal() {
        MockPort port = new MockPort(true, 0.3, DisplaySolverTest::msRange);
        DisplaySolver.Result result = solveQuantity(port, "500 ms");
        assertFalse(result.ok);
        assertEquals("display_not_reachable", result.failure);
        assertEquals(1.0, result.normalized, 1e-12);
        assertEquals("316 ms", result.observedDisplay);
        assertTrue(result.restored);
        assertEquals(0.3, port.value, 1e-12);
    }

    @Test
    void descendingScaleReportsActualNearestEndpointOnUnreachableTargets() {
        DoubleFunction<String> descending = v -> msRange(1.0 - v);
        MockPort lowPort = new MockPort(true, 0.5, descending);
        DisplaySolver.Result below = solveQuantity(lowPort, "22 ms");
        assertFalse(below.ok);
        assertEquals("display_not_reachable", below.failure);
        assertEquals(1.0, below.normalized, 1e-12);
        assertEquals("31.6 ms", below.observedDisplay);
        assertTrue(below.restored);
        assertEquals(0.5, lowPort.value, 1e-12);

        MockPort highPort = new MockPort(true, 0.5, descending);
        DisplaySolver.Result above = solveQuantity(highPort, "500 ms");
        assertFalse(above.ok);
        assertEquals("display_not_reachable", above.failure);
        assertEquals(0.0, above.normalized, 1e-12);
        assertEquals("316 ms", above.observedDisplay);
        assertTrue(above.restored);
        assertEquals(0.5, highPort.value, 1e-12);
    }

    @Test
    void offRegionAtLowEndReportsNearestFiniteProbeOnUnreachableTarget() {
        DoubleFunction<String> withOff = v -> v < 0.05 ? "Off" : msRange((v - 0.05) / 0.95);
        MockPort port = new MockPort(false, 0.5, withOff);
        DisplaySolver.Result result = solveQuantity(port, "22 ms");
        assertFalse(result.ok);
        assertEquals("display_not_reachable", result.failure);
        assertEquals("31.6 ms", result.observedDisplay);
        assertTrue(result.normalized >= 0.05 && result.normalized < 0.051);
        assertEquals("31.6 ms", withOff.apply(result.normalized));
        assertTrue(result.restored);
    }

    @Test
    void kindScaleReportsNearestObservedProbeWhenUnreachable() {
        MockPort port = new MockPort(false, 0.5, v -> {
            double db = -60.0 + 60.0 * v;
            return String.format(Locale.ROOT, "%.1f dB", Math.abs(db) < 0.05 ? 0.0 : db);
        });
        DisplaySolver.Result high = solveKind(port, DisplayScale.Kind.DB, 12.0);
        assertFalse(high.ok);
        assertEquals("display_not_reachable", high.failure);
        assertEquals("0.0 dB", high.observedDisplay);
        assertTrue(high.restored);

        DisplaySolver.Result bottom = solveKind(port, DisplayScale.Kind.DB, DisplayScale.MINUS_INF);
        assertFalse(bottom.ok);
        assertEquals("display_not_reachable", bottom.failure);
        assertEquals("-60.0 dB", bottom.observedDisplay);
        assertEquals(0.0, bottom.normalized, 1e-12);
        assertTrue(bottom.restored);
    }

    @Test
    void nonMonotonicScaleAndDriftedReturnReportNearestObservedProbe() {
        MockPort nonMono = new MockPort(true, 0.5, v -> {
            if (v == 0.5) return "50 %";
            if (v > 0.5) return "40 %";
            return "30 %";
        });
        DisplaySolver.Result inverted = solveQuantity(nonMono, "60 %");
        assertFalse(inverted.ok);
        assertEquals("display_not_reachable", inverted.failure);
        assertEquals("50 %", inverted.observedDisplay);
        assertEquals(0.5, inverted.normalized, 1e-12);
        assertTrue(inverted.restored);

        int[] seenMatch = {0};
        MockPort drifting = new MockPort(true, 0.2, v -> {
            if (Math.abs(v - 0.5) < 1e-9) return ++seenMatch[0] == 1 ? "50.0 %" : "60.0 %";
            return String.format(Locale.ROOT, "%.1f %%", v * 100.0);
        });
        DisplaySolver.Result drifted = solveQuantity(drifting, "50.0 %");
        assertFalse(drifted.ok);
        assertEquals("display_not_reachable", drifted.failure);
        assertEquals("50.0 %", drifted.observedDisplay);
        assertEquals(0.5, drifted.normalized, 1e-12);
        assertTrue(drifted.restored);
    }

    @Test
    void offRegionBudgetExhaustionReportsNearestFiniteProbe() {
        double boundary = 0.123456789;
        DoubleFunction<String> withOff = v -> v < boundary ? "Off" : msRange((v - boundary) / (1.0 - boundary));
        MockPort port = new MockPort(true, 0.5, withOff);
        DisplaySolver.Result result = solveQuantity(port, "22 ms");
        assertFalse(result.ok);
        assertEquals("display_not_reachable", result.failure);
        assertEquals("31.6 ms", result.observedDisplay);
        assertTrue(result.normalized >= boundary);
        assertTrue(result.restored);
    }

    @Test
    void staleDisplayOnEndpointDoesNotOverwriteConfirmedNearestProbe() {
        DoubleFunction<String> withOff = v -> v < 0.05 ? "Off" : msRange((v - 0.05) / 0.95);
        MockPort port = new MockPort(false, 0.5, withOff) {
            @Override
            public void write(double normalized) {
                writes++;
                value = Math.round(normalized * TICK_COUNT) / TICK_COUNT;
                valueSeq++;
                if (value == 0.0) return;
                String next = withOff.apply(value);
                if (!next.equals(shown)) {
                    shown = next;
                    displaySeq++;
                }
            }
        };
        DisplaySolver.Result result = solveQuantity(port, "22 ms");
        assertFalse(result.ok);
        assertEquals("display_not_reachable", result.failure);
        assertEquals("31.6 ms", result.observedDisplay);
        assertTrue(result.normalized >= 0.05);
        assertTrue(result.restored);
    }
}
