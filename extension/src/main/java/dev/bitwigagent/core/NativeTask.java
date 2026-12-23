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
            scheduler.afterNative(
                    op,
                    executor,
                    work,
                    value -> {
                        if (pending != null) holds.release(pending, op);
                        then.accept(value);
                    },
                    error -> {
                        if (pending != null) holds.release(pending, op);
                        return error;
                    });
        } catch (RuntimeException | Error error) {
            if (pending != null) holds.release(pending, op);
            throw error;
        }
    }
}
