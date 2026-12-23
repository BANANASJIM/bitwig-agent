package dev.bitwigagent.core;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.ControllerHost;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.ScheduledTasks;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/** Polling, deadlines and cancellation on virtual time; no sleeping and no host. */
public final class SchedulerTest {
    private static final long POLL = TimeUnit.MILLISECONDS.toNanos(Scheduler.POLL_MS);

    private final ScheduledTasks tasks = new ScheduledTasks();
    private final FakeHost host = new FakeHost("host");
    private final Scheduler scheduler;

    public SchedulerTest() {
        host.on("scheduleTask", args -> {
            tasks.schedule((Runnable) args[0], ((Number) args[1]).longValue());
            return null;
        });
        scheduler = new Scheduler(host.proxy(ControllerHost.class), tasks::now);
    }

    private void drain() {
        while (!tasks.isEmpty()) tasks.take().run();
    }

    @Test
    void anAlreadyTrueConditionFinishesWithoutScheduling() {
        HostOperation op = new HostOperation(tasks.after(1000));
        List<String> log = new ArrayList<>();
        scheduler.poll(op, tasks.after(500), () -> true, () -> log.add("done"), () -> log.add("timeout"));
        assertEquals(List.of("done"), log);
        assertTrue(tasks.isEmpty(), "nothing is queued once the first sample decides");
    }

    @Test
    void sampleEveryPeriodUntilTheConditionHolds() {
        HostOperation op = new HostOperation(tasks.after(1000));
        long start = tasks.now();
        int[] samples = {0};
        List<String> log = new ArrayList<>();
        scheduler.poll(op, tasks.after(500), () -> ++samples[0] == 4, () -> log.add("done"), () -> log.add("timeout"));
        drain();
        assertEquals(List.of("done"), log);
        assertEquals(4, samples[0]);
        assertEquals(3 * POLL, tasks.now() - start, "three polling periods between four samples");
    }

    @Test
    void theLastSampleAtOrAfterTheLimitTimesOut() {
        HostOperation op = new HostOperation(tasks.after(1000));
        long start = tasks.now();
        int[] samples = {0};
        List<String> log = new ArrayList<>();
        scheduler.poll(
                op,
                tasks.after(100),
                () -> {
                    samples[0]++;
                    return false;
                },
                () -> log.add("done"),
                () -> log.add("timeout"));
        drain();
        assertEquals(List.of("timeout"), log);
        assertEquals(6, samples[0], "samples at 0, 20, ... 100 ms; the one at the limit is the last");
        assertEquals(5 * POLL, tasks.now() - start);
    }

    @Test
    void aConditionMetAtTheLimitStillCountsAsDone() {
        HostOperation op = new HostOperation(tasks.after(1000));
        int[] samples = {0};
        List<String> log = new ArrayList<>();
        scheduler.poll(
                op,
                tasks.after(2 * Scheduler.POLL_MS),
                () -> ++samples[0] == 3,
                () -> log.add("done"),
                () -> log.add("timeout"));
        drain();
        assertEquals(List.of("done"), log);
    }

    @Test
    void oneFinisherIsToldWhetherTheConditionHeld() {
        HostOperation timedOut = new HostOperation(tasks.after(1000));
        List<Boolean> seen = new ArrayList<>();
        scheduler.poll(timedOut, tasks.after(40), () -> false, seen::add);
        drain();
        HostOperation met = new HostOperation(tasks.after(1000));
        scheduler.poll(met, tasks.after(40), () -> true, seen::add);
        assertEquals(List.of(false, true), seen);
    }

    @Test
    void sampleRunsUntilTheEndAndThenFinishes() {
        HostOperation op = new HostOperation(tasks.after(1000));
        int[] samples = {0};
        List<String> log = new ArrayList<>();
        scheduler.sample(op, tasks.after(60), () -> samples[0]++, () -> log.add("end"));
        drain();
        assertEquals(4, samples[0], "0, 20, 40 and 60 ms");
        assertEquals(List.of("end"), log);
    }

    @Test
    void concludeRunsTheFirstConclusionTheStepReturns() {
        HostOperation op = new HostOperation(tasks.after(1000));
        int[] steps = {0};
        List<String> log = new ArrayList<>();
        scheduler.conclude(
                op,
                tasks.after(500),
                () -> ++steps[0] < 3 ? null : () -> log.add("concluded " + steps[0]),
                () -> log.add("timeout"));
        drain();
        assertEquals(List.of("concluded 3"), log);
    }

    @Test
    void concludeTimesOutWhenNoStepConcludes() {
        HostOperation op = new HostOperation(tasks.after(1000));
        List<String> log = new ArrayList<>();
        scheduler.conclude(op, tasks.after(40), () -> null, () -> log.add("timeout"));
        drain();
        assertEquals(List.of("timeout"), log);
    }

    @Test
    void awaitOnlyEndsWhenTheDeadlineFailsTheOperation() {
        HostOperation op = new HostOperation(tasks.after(100));
        scheduler.await(op, () -> false, () -> fail("never done"));
        drain();
        assertRpcError("deadline", op);
    }

    @Test
    void aSettledOperationStopsBeingPolled() {
        HostOperation op = new HostOperation(tasks.after(1000));
        int[] samples = {0};
        scheduler.poll(
                op,
                tasks.after(500),
                () -> {
                    if (++samples[0] == 2) op.result.complete(new JsonObject());
                    return false;
                },
                () -> fail("done"),
                () -> fail("timeout"));
        drain();
        assertEquals(2, samples[0]);
    }

    @Test
    void aClosedSchedulerRefusesFurtherSteps() {
        HostOperation op = new HostOperation(tasks.after(1000));
        scheduler.poll(op, tasks.after(500), () -> false, () -> fail("done"), () -> fail("timeout"));
        scheduler.close();
        drain();
        assertRpcError("not_ready", op);
    }

    @Test
    void anObservationWindowNeverCrossesTheDeadlineMargin() {
        HostOperation roomy = new HostOperation(tasks.after(10_000));
        assertEquals(tasks.now() + Scheduler.OBSERVE_WINDOW_NANOS, scheduler.observeUntil(roomy));
        HostOperation tight = new HostOperation(tasks.after(300));
        assertEquals(tight.deadline - Scheduler.DEADLINE_MARGIN_NANOS, scheduler.observeUntil(tight));
        assertEquals(tight.deadline - Scheduler.DEADLINE_MARGIN_NANOS, scheduler.deadlineUntil(tight));
    }

    @Test
    void afterNativeMarshalsFailureToControllerThreadAndGuardsClosed() {
        HostOperation op = new HostOperation(tasks.after(1000));
        scheduler.afterNative(
                op,
                Runnable::run,
                () -> {
                    throw Errors.notApplied(Reason.NOT_READY, "native boom");
                },
                v -> fail("never succeeds"));
        assertFalse(op.result.isDone());
        assertEquals(1, tasks.size());
        drain();
        assertRpcError("not_ready", op);

        HostOperation terminal = new HostOperation(tasks.after(1000));
        List<Runnable> deliveries = new ArrayList<>();
        terminal.witness = (o, unknown, deliver) -> deliveries.add(deliver);
        JsonObject unknown = new JsonObject();
        unknown.addProperty("outcome", Outcome.UNKNOWN.wire());
        terminal.result.complete(unknown);
        scheduler.schedule(terminal, () -> fail("must not run while annotating"), 0);
        scheduler.fail(terminal, Errors.notApplied(Reason.INTERNAL, "late"));
        assertTrue(tasks.isEmpty());
        deliveries.get(0).run();

        scheduler.close();
        assertFalse(scheduler.post(() -> fail("closed"), 0));
        HostOperation closedOp = new HostOperation(tasks.after(1000));
        scheduler.schedule(closedOp, () -> fail("closed"), 0);
        assertRpcError("not_ready", closedOp);
        HostOperation nativeClosed = new HostOperation(tasks.after(1000));
        scheduler.fail(nativeClosed, Errors.notApplied(Reason.INTERNAL, "closed fail"));
        assertRpcError("internal", nativeClosed);
    }

    @Test
    void runNativeAndAfterNativeMapFailures() {
        HostOperation mappedRun = new HostOperation(tasks.after(1000));
        scheduler.runNative(
                mappedRun,
                Runnable::run,
                () -> {
                    throw new LinkageError("missing");
                },
                error -> Errors.nativeFailure("Grid operation", error));
        drain();
        assertRpcError("native_unavailable", mappedRun);

        HostOperation plainRun = new HostOperation(tasks.after(1000));
        List<String> log = new ArrayList<>();
        scheduler.runNative(plainRun, Runnable::run, () -> log.add("ran"));
        assertEquals(List.of("ran"), log);

        HostOperation mappedAfter = new HostOperation(tasks.after(1000));
        scheduler.afterNative(
                mappedAfter,
                Runnable::run,
                () -> {
                    throw new IllegalStateException("bad");
                },
                v -> fail("never succeeds"),
                error -> Errors.nativeFailure("modulator read", error));
        drain();
        assertRpcError("native_unavailable", mappedAfter);
    }

    @Test
    void timeComparisonsHandleSignedLongWraparoundAndImmediateAwaitDeadline() {
        long[] clock = {Long.MAX_VALUE - 10};
        Scheduler wrapped = new Scheduler(host.proxy(ControllerHost.class), () -> clock[0]);
        long future = clock[0] + 50;
        assertEquals(50, wrapped.remaining(future));
        assertFalse(wrapped.expired(future));
        assertEquals(clock[0], Scheduler.earlier(clock[0], future));
        assertEquals(clock[0], Scheduler.earlier(future, clock[0]));
        clock[0] = future;
        assertTrue(wrapped.expired(future));

        HostOperation alreadyExpired = new HostOperation(tasks.now());
        assertThrows(RpcException.class, () -> scheduler.await(alreadyExpired, () -> false, () -> fail("never done")));
    }

    @Test
    void postReturnsFalseAndFailFallsBackDirectWhenHostScheduleThrows() {
        host.on("scheduleTask", args -> {
            throw new IllegalStateException("host torn down");
        });
        assertFalse(scheduler.post(() -> fail("must not schedule"), 0));
        HostOperation op = new HostOperation(tasks.after(1000));
        scheduler.fail(op, Errors.notApplied(Reason.INTERNAL, "teardown failure"));
        assertRpcError("internal", op);
    }
}
