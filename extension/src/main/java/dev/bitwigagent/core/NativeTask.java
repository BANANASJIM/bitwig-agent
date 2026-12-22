package dev.bitwigagent.core;

import java.util.function.Consumer;
import java.util.function.Supplier;

public final class NativeTask {
    private NativeTask() {}

    public static <T> void run(
            Scheduler scheduler,
            Holds holds,
            HostOperation op,
            String pending,
            String description,
            Consumer<Runnable> executor,
            Supplier<T> work,
            Consumer<T> then) {
        if (pending != null) {
            holds.inFlight(pending, op, description);
            op.result.whenComplete((r, e) -> holds.release(pending, op));
        }
        try {
            executor.accept(() -> {
                try {
                    T value = work.get();
                    scheduler.schedule(
                            op,
                            () -> {
                                if (pending != null) holds.release(pending, op);
                                then.accept(value);
                            },
                            0);
                } catch (RuntimeException | Error error) {
                    if (pending != null) holds.release(pending, op);
                    scheduler.fail(op, error);
                }
            });
        } catch (RuntimeException | Error error) {
            if (pending != null) holds.release(pending, op);
            throw error;
        }
    }
}
