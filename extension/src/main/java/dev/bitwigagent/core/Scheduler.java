package dev.bitwigagent.core;

import com.bitwig.extension.controller.api.ControllerHost;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.LongSupplier;
import java.util.function.Supplier;
import java.util.function.UnaryOperator;

/** Controller-thread task queue, the one clock, request deadlines and polling for observed state. */
public final class Scheduler implements AutoCloseable {
    public static final long POLL_MS = 20;
    /** One observation window per write and ONE margin before the deadline (>= 2x every poll period, so the last poll
     *  always runs and a late controller thread still yields the bounded not-observed result, not deadline_exceeded). */
    public static final long OBSERVE_WINDOW_NANOS = TimeUnit.MILLISECONDS.toNanos(750);

    public static final long DEADLINE_MARGIN_NANOS = TimeUnit.MILLISECONDS.toNanos(50);

    private final ControllerHost host;
    /** The controller's monotonic clock in nanoseconds; request deadlines are on the same clock. */
    private final LongSupplier clock;

    private volatile boolean closed;

    public Scheduler(ControllerHost host, LongSupplier clock) {
        this.host = host;
        this.clock = clock;
    }

    public long now() {
        return clock.getAsLong();
    }

    public long remaining(long until) {
        return until - now();
    }

    public boolean expired(long until) {
        return remaining(until) <= 0;
    }

    public static long earlier(long a, long b) {
        return a - b <= 0 ? a : b;
    }

    public void schedule(HostOperation operation, Runnable task, long delayMs) {
        if (operation.isTerminal()) return;
        if (closed) {
            operation.fail(Errors.of(Reason.NOT_READY, "Extension has stopped.", operation.dispatched()));
            return;
        }
        host.scheduleTask(
                () -> {
                    if (operation.isTerminal()) return;
                    try {
                        check(operation);
                        task.run();
                    } catch (RuntimeException | Error error) {
                        operation.fail(error);
                    }
                },
                delayMs);
    }

    public boolean post(Runnable task, long delayMs) {
        if (closed) return false;
        try {
            host.scheduleTask(task, delayMs);
            return true;
        } catch (RuntimeException failed) {
            return false;
        }
    }

    public void fail(HostOperation operation, Throwable failure) {
        if (operation.isTerminal()) return;
        if (!post(() -> operation.fail(failure), 0)) operation.fail(failure);
    }

    public void runNative(HostOperation operation, Consumer<Runnable> executor, Runnable work) {
        runNative(operation, executor, work, UnaryOperator.identity());
    }

    public void runNative(
            HostOperation operation, Consumer<Runnable> executor, Runnable work, UnaryOperator<Throwable> mapFailure) {
        executor.accept(() -> {
            try {
                work.run();
            } catch (RuntimeException | Error failure) {
                fail(operation, mapFailure.apply(failure));
            }
        });
    }

    public <T> void afterNative(
            HostOperation operation, Consumer<Runnable> executor, Supplier<T> work, Consumer<T> then) {
        afterNative(operation, executor, work, then, UnaryOperator.identity());
    }

    public <T> void afterNative(
            HostOperation operation,
            Consumer<Runnable> executor,
            Supplier<T> work,
            Consumer<T> then,
            UnaryOperator<Throwable> mapFailure) {
        runNative(
                operation,
                executor,
                () -> {
                    T value = work.get();
                    schedule(operation, () -> then.accept(value), 0);
                },
                mapFailure);
    }

    public void poll(HostOperation operation, long until, BooleanSupplier done, Runnable onDone, Runnable onTimeout) {
        if (done.getAsBoolean()) onDone.run();
        else if (expired(until)) onTimeout.run();
        else schedule(operation, () -> poll(operation, until, done, onDone, onTimeout), POLL_MS);
    }

    public void poll(HostOperation operation, long until, BooleanSupplier done, Consumer<Boolean> finish) {
        poll(operation, until, done, () -> finish.accept(true), () -> finish.accept(false));
    }

    public void conclude(HostOperation operation, long until, Supplier<Runnable> step, Runnable onTimeout) {
        Runnable[] conclusion = new Runnable[1];
        poll(operation, until, () -> (conclusion[0] = step.get()) != null, () -> conclusion[0].run(), onTimeout);
    }

    public void await(HostOperation operation, BooleanSupplier done, Runnable onDone) {
        poll(operation, operation.deadline, done, onDone, () -> check(operation));
    }

    public void sample(HostOperation operation, long until, Runnable sample, Runnable onEnd) {
        poll(
                operation,
                until,
                () -> {
                    sample.run();
                    return false;
                },
                () -> {},
                onEnd);
    }

    public long observeUntil(HostOperation operation) {
        return earlier(deadlineUntil(operation), now() + OBSERVE_WINDOW_NANOS);
    }

    public long deadlineUntil(HostOperation operation) {
        return operation.deadline - DEADLINE_MARGIN_NANOS;
    }

    public void check(HostOperation operation) {
        if (closed) throw Errors.of(Reason.NOT_READY, "Extension has stopped.", operation.dispatched());
        if (operation.isTerminal())
            throw Errors.of(Reason.CANCELLED, "Operation is no longer awaiting a result.", operation.dispatched());
        if (expired(operation.deadline))
            throw Errors.of(
                    Reason.DEADLINE, "Deadline expired; inspect state before another write.", operation.dispatched());
    }

    @Override
    public void close() {
        closed = true;
    }
}
