package dev.bitwigagent.core;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Supplier;

/** A batch write: every entry is checked before any is written, then entries are written in order until one fails. */
public final class Batch {
    private final int size;
    private final JsonArray entries = new JsonArray();

    public Batch(int size) {
        this.size = size;
    }

    /** Each entry's check result; if any check refuses, the whole batch is refused and entries names each refusal. */
    static <T> List<T> checked(List<Supplier<T>> checks) {
        List<T> resolved = new ArrayList<>(checks.size());
        JsonArray refused = new JsonArray();
        Reason first = null;
        for (int i = 0; i < checks.size(); i++) {
            try {
                resolved.add(checks.get(i).get());
            } catch (RpcException error) {
                if (first == null) first = error.reason;
                JsonObject entry = Errors.error(error);
                entry.addProperty("index", i);
                refused.add(entry);
            }
        }
        if (first != null)
            throw Errors.entries(
                    first,
                    refused.size() + " of " + checks.size() + " entries failed their checks; nothing was written.",
                    refused);
        return resolved;
    }

    /** Adds a refused entry check to {@code refused} (with its index) and keeps the first refusal's reason. */
    public static void refuse(JsonArray refused, Reason[] first, int index, RpcException failure) {
        if (first[0] == null) first[0] = failure.reason;
        JsonObject entry = Errors.error(failure);
        entry.addProperty("index", index);
        refused.add(entry);
    }

    /** Refuses the whole batch of {@code size} entries when any entry check was refused; nothing was written. */
    public static void requireChecked(JsonArray refused, Reason[] first, int size) {
        if (refused.size() > 0)
            throw Errors.entries(
                    first[0],
                    refused.size() + " of " + size + " entries failed their checks; nothing was written.",
                    refused);
    }

    /** The batch's result: the worst outcome of the entries, and the entries. */
    public JsonObject result() {
        JsonObject out = Results.ofEntries(entries());
        out.add("entries", entries());
        return out;
    }

    /** Records the next entry's result; false when the batch stops here (an outcome that did not succeed). */
    public boolean record(JsonObject result) {
        entries.add(result);
        return Results.outcomeOf(result).succeeded();
    }

    /** Every recorded result, then each entry the batch did not reach as not_applied with reason not_reached. */
    public JsonArray entries() {
        JsonArray out = entries.deepCopy();
        while (out.size() < size) {
            JsonObject skipped = Results.notApplied();
            skipped.addProperty("reason", Reason.NOT_REACHED.wire());
            out.add(skipped);
        }
        return out;
    }
}
