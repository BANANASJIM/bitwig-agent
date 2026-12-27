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

    private static final class SolveRun {
        final DisplaySolver.Result result;
        final long elapsedNanos;
        final int tasksRun;

        SolveRun(DisplaySolver.Result result, long elapsedNanos, int tasksRun) {
            this.result = result;
            this.elapsedNanos = elapsedNanos;
            this.tasksRun = tasksRun;
        }
    }

    private static SolveRun runSolveTimed(SolverFactory factory) {
        ScheduledTasks tasks = new ScheduledTasks();
        long start = tasks.now();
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
        int ran = 0;
        for (; ran < 4000 && out[0] == null && !tasks.isEmpty(); ran++)
            tasks.take().run();
        assertNotNull(out[0]);
        return new SolveRun(out[0], tasks.now() - start, ran);
    }

    private static DisplaySolver.Result runSolve(SolverFactory factory) {
        return runSolveTimed(factory).result;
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

    @Test
    void unchangedDisplayOnCountedPortBoundsSettleToSettlePolls() {
        MockPort silent = new MockPort(false, 0.5, v -> "-18.0 dB") {
            @Override
            public void write(double normalized) {
                writes++;
                value = Math.round(normalized * TICK_COUNT) / TICK_COUNT;
                valueSeq++;
            }
        };
        SolveRun bottom = runSolveTimed((scheduler, op, done) ->
                new DisplaySolver(scheduler, op, silent, DisplayScale.Kind.DB, DisplayScale.MINUS_INF, done));
        assertFalse(bottom.result.ok);
        assertEquals("display_not_reachable", bottom.result.failure);
        assertEquals(Reason.READBACK_MISMATCH, bottom.result.reason);
        assertTrue(bottom.result.restored);
        long maxBoundNanos = java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(
                (DisplaySolver.SETTLE_POLLS + 1) * Scheduler.POLL_MS);
        assertTrue(bottom.elapsedNanos <= maxBoundNanos, () -> "elapsedMs=" + (bottom.elapsedNanos / 1_000_000L));
        assertTrue(bottom.elapsedNanos < DisplaySolver.PROBE_TIMEOUT_NANOS);
    }

    @Test
    void seedAndBracketedInterpolationReduceProbesOnSmoothCurves() {
        DoubleFunction<String> panFmt = v -> {
            double p = (v - 0.5) * 200.0;
            return Math.abs(p) < 0.5 ? "0.00 %" : String.format(Locale.ROOT, "%.0f %%", p);
        };
        DisplaySolver.Result panLeft = solveKind(new MockPort(false, 0.5, panFmt), DisplayScale.Kind.PERCENT, -25.0);
        assertTrue(panLeft.ok);
        assertEquals("-25 %", panLeft.observedDisplay);
        assertEquals(1, panLeft.probes);

        DoubleFunction<String> cubicFader =
                v -> v <= 0 ? "-inf dB" : String.format(Locale.ROOT, "%.1f dB", 60.0 * Math.log10(v) + 6.0);
        for (double targetDb : new double[] {-24.0, -12.0, -6.0, 0.0}) {
            DisplaySolver.Result res = solveKind(new MockPort(false, 0.5, cubicFader), DisplayScale.Kind.DB, targetDb);
            assertTrue(res.ok, () -> "target=" + targetDb);
            assertTrue(res.probes <= 2, () -> "target=" + targetDb + " probes=" + res.probes);
        }

        DoubleFunction<String> sendCurve =
                v -> v <= 0 ? "-inf dB" : String.format(Locale.ROOT, "%.1f dB", 60.0 * Math.log10(v));
        DisplaySolver.Result sendRes = solveKind(new MockPort(false, 0.25, sendCurve), DisplayScale.Kind.DB, -12.0);
        assertTrue(sendRes.ok);
        assertEquals("-12.0 dB", sendRes.observedDisplay);
        assertTrue(sendRes.probes <= 6, () -> "probes=" + sendRes.probes);

        DisplaySolver.Result fine =
                solveQuantity(new MockPort(true, 0.25, DisplaySolverTest::fm4FreqOffset), "+1.20 Hz");
        assertTrue(fine.ok);
        assertTrue(fine.probes <= 5, () -> "probes=" + fine.probes);

        DoubleFunction<String> logHz = v -> String.format(Locale.ROOT, "%.0f Hz", 20.0 * Math.pow(1000.0, v));
        DisplaySolver.Result asc = solveQuantity(new MockPort(true, 0.2, logHz), "800 Hz");
        assertTrue(asc.ok);
        assertTrue(asc.probes <= 9, () -> "asc probes=" + asc.probes);

        DisplaySolver.Result desc = solveQuantity(new MockPort(true, 0.2, v -> logHz.apply(1.0 - v)), "800 Hz");
        assertTrue(desc.ok);
        assertTrue(desc.probes <= 9, () -> "desc probes=" + desc.probes);

        DoubleFunction<String> steep = v -> String.format(Locale.ROOT, "%.1f Hz", 10000.0 * Math.pow(v, 8));
        DisplaySolver.Result steepRes = solveQuantity(new MockPort(true, 0.9, steep), "2.0 Hz");
        assertTrue(steepRes.ok);
        assertTrue(steepRes.probes <= DisplaySolver.MAX_PROBES);
    }

    @Test
    void asyncDisplayPortWaitsPastSettlePollsForLateCallback() {
        ScheduledTasks tasks = new ScheduledTasks();
        FakeHost host = new FakeHost("host");
        host.on("scheduleTask", args -> {
            tasks.schedule((Runnable) args[0], ((Number) args[1]).longValue());
            return null;
        });
        Scheduler scheduler = new Scheduler(host.proxy(ControllerHost.class), tasks::now);
        HostOperation op = new HostOperation(tasks.after(10000));
        MockPort asyncPort = new MockPort(true, 0.2, v -> String.format(Locale.ROOT, "%.1f Hz", v * 100.0)) {
            @Override
            public boolean asyncDisplay() {
                return true;
            }

            @Override
            public void write(double normalized) {
                writes++;
                value = normalized;
                valueSeq++;
                String next = String.format(Locale.ROOT, "%.1f Hz", value * 100.0);
                tasks.schedule(
                        () -> {
                            shown = next;
                            displaySeq++;
                        },
                        120);
            }
        };
        DisplaySolver.Result[] out = new DisplaySolver.Result[1];
        DisplayScale.Quantity target = DisplayScale.quantity("50.0 Hz");
        scheduler.schedule(op, () -> new DisplaySolver(scheduler, op, asyncPort, target, r -> out[0] = r).start(), 0);
        for (int i = 0; i < 4000 && out[0] == null && !tasks.isEmpty(); i++)
            tasks.take().run();
        assertNotNull(out[0]);
        assertTrue(out[0].ok);
        assertEquals("50.0 Hz", out[0].observedDisplay);
    }

    @Test
    void endpointConfirmationSucceedsOnDuplicateSuppressingPortWhenEndpointSharesText() {
        DoubleFunction<String> sharedEnds =
                v -> v <= 0.002 ? "0 %" : v >= 0.998 ? "200 %" : String.format(Locale.ROOT, "%.1f %%", v * 200.0);
        for (String target : new String[] {"200 %", "0 %"}) {
            MockPort port = new MockPort(false, 0.3, sharedEnds);
            DisplaySolver.Result result = solveQuantity(port, target);
            assertTrue(result.ok, () -> target + ": " + result.json(target, 0));
            assertEquals(target, result.observedDisplay);
            double expected = target.startsWith("0") ? 0.0 : 1.0;
            assertEquals(expected, result.normalized, 1e-12, target);
            assertEquals(expected, port.value, 1e-12, target);
        }
    }

    @Test
    void returningFromRejectedApproximateEndpointSucceedsOnDuplicateSuppressingPort() {
        DoubleFunction<String> coarseInteriorAndEnd = v -> {
            if (v >= 0.45 && v <= 0.55) return "100 %";
            if (v >= 1.0 - 1e-9) return "100 %";
            return String.format(Locale.ROOT, "%.2f %%", v * 200.0);
        };
        MockPort port = new MockPort(false, 0.2, coarseInteriorAndEnd);
        DisplaySolver.Result result = solveQuantity(port, "100.45 %");
        assertTrue(result.ok, () -> result.json("100.45 %", 100.45).toString());
        assertEquals("100 %", result.observedDisplay);
        assertTrue(result.approximate);
        assertTrue(result.normalized > 0.44 && result.normalized < 0.56, () -> "normalized=" + result.normalized);
        assertEquals(result.normalized, port.value, 1e-12);
    }

    @Test
    void returningFromNearEndTickWritesBackMatchedTickOnNonReadsBackPort() {
        double nearTop = (TICK_COUNT - 1) / TICK_COUNT;
        DoubleFunction<String> onlyAtNearTop = v -> {
            if (Math.round(v * TICK_COUNT) == Math.round(TICK_COUNT)) return "205 %";
            if (Math.round(v * TICK_COUNT) == Math.round(TICK_COUNT - 1)) return "200 %";
            return String.format(Locale.ROOT, "%.2f %%", v * 199.0);
        };
        MockPort port = new MockPort(false, 0.3, onlyAtNearTop);
        DisplaySolver.Result result = solveQuantity(port, "200 %");
        assertTrue(result.ok, () -> result.json("200 %", 200).toString());
        assertEquals("200 %", result.observedDisplay);
        assertEquals(nearTop, result.normalized, 1e-12);
        assertEquals(nearTop, port.value, 1e-12);
    }

    @Test
    void deadSettledAsyncPortFailsClosedDuringEndpointConfirmation() {
        DoubleFunction<String> sharedTop = v -> v >= 0.99 ? "200 %" : String.format(Locale.ROOT, "%.1f %%", v * 200.0);
        MockPort deadAtEnd = new MockPort(true, 0.3, sharedTop) {
            @Override
            public boolean asyncDisplay() {
                return true;
            }

            @Override
            public long displaySettledSeq() {
                return 0;
            }

            @Override
            public void write(double normalized) {
                writes++;
                value = normalized;
                valueSeq++;
                if (normalized >= 0.999) return;
                String next = sharedTop.apply(value);
                if (!next.equals(shown)) {
                    shown = next;
                    displaySeq++;
                }
            }
        };
        DisplaySolver.Result result = solveQuantity(deadAtEnd, "200 %");
        assertFalse(result.ok);
        assertEquals("display_not_reachable", result.failure);
        assertTrue(result.restored);
        assertEquals(0.3, deadAtEnd.value, 1e-12);
    }

    @Test
    void confirmingApproximateCandidateEndpointSucceedsWhenBothEndsShareText() {
        DoubleFunction<String> bothEndsZero = v -> (v <= 0.0 || v >= 1.0) ? "0 %" : "50 %";
        MockPort port = new MockPort(false, 0.5, bothEndsZero);
        DisplaySolver.Result result = solveQuantity(port, "0.2 %");
        assertTrue(result.ok, () -> result.json("0.2 %", 0.2).toString());
        assertEquals("0 %", result.observedDisplay);
        assertEquals(0.0, result.normalized, 1e-12);
        assertTrue(result.approximate);
    }

    @Test
    void minusInfAtZeroDoesNotWriteWhileNonZeroStillWritesZero() {
        DoubleFunction<String> fader = v ->
                v <= 1.0 / TICK_COUNT ? "-inf dB" : String.format(Locale.ROOT, "%.1f dB", 60.0 * Math.log10(v) + 6.0);
        MockPort alreadyZero = new MockPort(false, 0.0, fader);
        DisplaySolver.Result noop = solveKind(alreadyZero, DisplayScale.Kind.DB, DisplayScale.MINUS_INF);
        assertTrue(noop.ok);
        assertEquals(0, noop.probes);
        assertFalse(noop.dispatched);
        assertFalse(noop.wrote());
        assertEquals(0, alreadyZero.writes);
        assertEquals(0.0, noop.normalized, 1e-12);
        assertEquals("-inf dB", noop.observedDisplay);

        MockPort nonZeroInf = new MockPort(false, 1.0 / TICK_COUNT, fader);
        DisplaySolver.Result snapped = solveKind(nonZeroInf, DisplayScale.Kind.DB, DisplayScale.MINUS_INF);
        assertTrue(snapped.ok);
        assertTrue(snapped.dispatched);
        assertTrue(snapped.wrote());
        assertEquals(1, nonZeroInf.writes);
        assertEquals(0.0, nonZeroInf.value, 1e-12);
        assertEquals(0.0, snapped.normalized, 1e-12);

        MockPort finiteFloor = new MockPort(false, 0.0, v -> "-60.0 dB");
        DisplaySolver.Result unreachable = solveKind(finiteFloor, DisplayScale.Kind.DB, DisplayScale.MINUS_INF);
        assertFalse(unreachable.ok);
        assertFalse(unreachable.dispatched);
        assertFalse(unreachable.wrote());
        assertEquals(0, finiteFloor.writes);
        assertEquals("display_not_reachable", unreachable.failure);
    }

    @Test
    void asyncPortTimeoutWithoutSettledSeqDoesNotConfirmUnverifiedEndpoint() {
        DoubleFunction<String> linearHz = v -> String.format(Locale.ROOT, "%.0f Hz", v * 100.0);
        MockPort deadAtTop = new MockPort(false, 0.2, linearHz) {
            boolean dead;

            @Override
            public boolean asyncDisplay() {
                return true;
            }

            @Override
            public void write(double normalized) {
                writes++;
                value = Math.round(normalized * TICK_COUNT) / TICK_COUNT;
                valueSeq++;
                if (value >= 1.0) dead = true;
                if (dead) return;
                String next = linearHz.apply(value);
                if (!next.equals(shown)) {
                    shown = next;
                    displaySeq++;
                }
            }
        };
        DisplaySolver.Result failed = solveQuantity(deadAtTop, "50 Hz");
        assertFalse(failed.ok, "async timeout without settled evidence must never accept 1.0 (100 Hz)");
        assertEquals("display_not_reachable", failed.failure);
        assertTrue(failed.restored);
        assertEquals(Math.round(0.2 * TICK_COUNT) / TICK_COUNT, deadAtTop.value, 1e-12);

        MockPort dropsOnlyTop = new MockPort(false, 0.2, linearHz) {
            @Override
            public boolean asyncDisplay() {
                return true;
            }

            @Override
            public void write(double normalized) {
                writes++;
                value = Math.round(normalized * TICK_COUNT) / TICK_COUNT;
                valueSeq++;
                if (value >= 1.0) return;
                shown = linearHz.apply(value);
                displaySeq++;
            }
        };
        DisplaySolver.Result returned = solveQuantity(dropsOnlyTop, "50 Hz");
        assertTrue(returned.ok, () -> returned.json("50 Hz", 50).toString());
        assertEquals("50 Hz", returned.observedDisplay);
        assertEquals(0.5, returned.normalized, 1e-3);
        assertEquals(0.5, dropsOnlyTop.value, 1e-3);
    }
}
