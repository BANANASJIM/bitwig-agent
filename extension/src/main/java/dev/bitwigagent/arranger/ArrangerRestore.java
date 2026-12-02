package dev.bitwigagent.arranger;

import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Scheduler;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/**
 * Puts the user's arranger state back after a step, on its own short operation that never changes the outcome: each
 * item runs on the native thread in order and records in the result whether it was put back; the play position, which
 * Bitwig moves on a selection change and on its Time menu (X9a and PR 182 native E2E), is put back on the controller
 * thread after them.
 */
final class ArrangerRestore {
    static final long NANOS = TimeUnit.MILLISECONDS.toNanos(250);
    private static final String POSITION = "positionSideEffect";

    /** Puts one thing back and reads it back: true when it is again what it was. */
    interface Put {
        boolean run(Runnable check);
    }

    /** One thing put back: its result key, the value when it was put back and the value when it was not. */
    static final class Item {
        final String key, restored, not;
        final Put put;

        Item(String key, String restored, String not, Put put) {
            this.key = key;
            this.restored = restored;
            this.not = not;
            this.put = put;
        }
    }

    private ArrangerRestore() {}

    /** Runs {@code items} in order, then hands {@code out} with each item's key set to {@code done}. */
    static void run(
            Scheduler scheduler,
            Consumer<Runnable> execute,
            List<Item> items,
            JsonObject out,
            Consumer<JsonObject> done) {
        HostOperation back = new HostOperation(scheduler.now() + NANOS);
        back.result.whenComplete((r, e) -> {
            for (Item item : items) if (!out.has(item.key)) out.addProperty(item.key, item.not);
            done.accept(out);
        });
        Runnable check = () -> scheduler.check(back);
        scheduler.afterNative(
                back,
                execute,
                () -> {
                    boolean[] put = new boolean[items.size()];
                    for (int i = 0; i < put.length; i++) {
                        try {
                            put[i] = items.get(i).put.run(check);
                        } catch (RuntimeException failure) {
                            put[i] = false;
                        }
                    }
                    return put;
                },
                put -> {
                    for (int i = 0; i < put.length; i++) {
                        Item item = items.get(i);
                        out.addProperty(item.key, put[i] ? item.restored : item.not);
                    }
                    back.result.complete(out);
                });
    }

    /**
     * Sets the play position back to {@code position} on its own short operation and reads it back, then hands {@code
     * out} with {@code positionSideEffect} restored or moved to {@code done}.
     */
    static void position(
            Scheduler scheduler, Transport transport, double position, JsonObject out, Consumer<JsonObject> done) {
        HostOperation back = new HostOperation(scheduler.now() + 2 * NANOS);
        back.result.whenComplete((r, e) -> {
            if (!out.has(POSITION)) out.addProperty(POSITION, "moved");
            done.accept(out);
        });
        // Accepted residual: the observed position can trail the document by a push, so the poll can pass on a stale
        // observation. No extra wait is added, because some ops never move the position. Natively, transport get read
        // the position back after the three Time commands (PR 182 E2E, round 2) and read 3 after every selection edit
        // (PR 187 recheck, runs 2026-12-01-222056-6.1.7 and 2026-12-01-222236-6.1.4).
        long until = scheduler.now() + NANOS;
        scheduler.schedule(
                back,
                () -> {
                    transport.setPosition(position);
                    scheduler.poll(
                            back,
                            until,
                            () -> Math.abs(transport.playPosition().get() - position) <= TimeEdit.EPS,
                            restored -> {
                                out.addProperty(POSITION, restored ? "restored" : "moved");
                                back.result.complete(out);
                            });
                },
                0);
    }
}
