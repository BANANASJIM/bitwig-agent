package dev.bitwigagent.arranger;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Batch;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import java.util.function.Consumer;

/**
 * One write on each arranger clip of a list, in order. Every clip is checked before any is written; one that fails
 * refuses the whole batch. Writing stops at the first entry that does not succeed, and past the deadline the entries
 * written so far are the answer.
 */
final class ArrangerBatch {
    /** Checks one clip on its own operation: completes it when the clip may be written, fails it otherwise. */
    interface Check {
        void run(HostOperation check, JsonObject ref);
    }

    /** Writes one clip on its own operation. */
    interface Entry {
        void run(HostOperation entry, JsonObject ref, Consumer<JsonObject> done);
    }

    private ArrangerBatch() {}

    static void run(
            Scheduler scheduler,
            HostOperation op,
            JsonArray refs,
            Check check,
            Entry entry,
            Consumer<JsonObject> done) {
        checkAll(scheduler, op, refs, 0, new JsonArray(), new Reason[1], check, () -> {
            Batch batch = new Batch(refs.size());
            next(scheduler, op, refs, 0, batch, entry, done);
        });
    }

    private static void checkAll(
            Scheduler scheduler,
            HostOperation op,
            JsonArray refs,
            int i,
            JsonArray refused,
            Reason[] first,
            Check check,
            Runnable proceed) {
        if (i == refs.size()) {
            Batch.requireChecked(refused, first, refs.size());
            proceed.run();
            return;
        }
        HostOperation one = op.child();
        one.result.whenComplete((r, error) -> {
            if (error != null) Batch.refuse(refused, first, i, Errors.cause(error));
            scheduler.schedule(op, () -> checkAll(scheduler, op, refs, i + 1, refused, first, check, proceed), 0);
        });
        try {
            check.run(one, refs.get(i).getAsJsonObject());
        } catch (RpcException failure) {
            one.fail(failure);
        }
    }

    private static void next(
            Scheduler scheduler,
            HostOperation op,
            JsonArray refs,
            int i,
            Batch batch,
            Entry write,
            Consumer<JsonObject> done) {
        if (i == refs.size() || i > 0 && scheduler.now() >= scheduler.deadlineUntil(op)) {
            done.accept(batch.result());
            return;
        }
        HostOperation entry = new HostOperation(op.deadline);
        entry.result.whenComplete((result, error) -> {
            if (entry.dispatched()) op.markDispatched();
            if (batch.record(error == null ? result : Errors.entryResult(error)))
                scheduler.schedule(op, () -> next(scheduler, op, refs, i + 1, batch, write, done), 0);
            else done.accept(batch.result());
        });
        scheduler.schedule(
                op,
                () -> {
                    try {
                        write.run(entry, refs.get(i).getAsJsonObject(), entry.result::complete);
                    } catch (RuntimeException failure) {
                        entry.fail(failure);
                    }
                },
                0);
    }
}
