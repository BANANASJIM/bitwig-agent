package dev.bitwigagent.core;

import java.util.ArrayList;
import java.util.List;
import java.util.function.BooleanSupplier;
import java.util.function.Supplier;

/**
 * Every domain's unresolved or in-flight write, in one place. An unresolved hold stays until the agent inspects state
 * and calls {@code ack} with its id; an in-flight hold is released only by its owner when the work settles; a job hold
 * is in flight until its request has returned, then {@code ack} gives up on it through its owner.
 */
public final class Holds {
    /** What {@code status} lists: the id {@code ack} takes, whether it accepts it and what is held. */
    public static final class View {
        public final String id, description;
        public final boolean ackable;

        View(String id, String description, boolean ackable) {
            this.id = id;
            this.description = description;
            this.ackable = ackable;
        }
    }

    private static final class Hold {
        final String domain, id;
        final Object key;
        final Supplier<String> description;
        final BooleanSupplier ackable;
        final Runnable abandon;
        final String waitNext;

        Hold(
                String domain,
                String id,
                Object key,
                Supplier<String> description,
                BooleanSupplier ackable,
                Runnable abandon,
                String waitNext) {
            this.waitNext = waitNext;
            this.domain = domain;
            this.id = id;
            this.key = key;
            this.description = description;
            this.ackable = ackable;
            this.abandon = abandon;
        }
    }

    private static final String WAIT_NEXT = "Wait for its request to return; ack releases only unresolved holds.";

    private final List<Hold> holds = new ArrayList<>();
    private int sequence;

    /** An unresolved hold identified by its domain alone; its id is the domain. */
    public void place(String domain, String description) {
        put(domain, domain, () -> description, () -> true, null);
    }

    /** An unresolved hold per {@code key}; a description that supplies null counts as released. */
    public void place(String domain, Object key, Supplier<String> description) {
        put(domain, key, description, () -> true, null);
    }

    public void inFlight(String domain, String description) {
        put(domain, domain, null, () -> description, () -> false, null, WAIT_NEXT);
    }

    public void inFlight(String domain, Object owner, String description) {
        put(domain, owner, domain, () -> description, () -> false, null, WAIT_NEXT);
    }

    /**
     * Reserve a write through its final result. An undispatched refusal or a verified result frees it.
     * Otherwise replace only this owner's reservation with an ackable hold, without an admission gap.
     */
    public void untilResult(String domain, HostOperation op, String active, String unresolved) {
        inFlight(domain, op, active);
        op.result.whenComplete((result, error) -> {
            boolean verified = result != null
                    && result.has("outcome")
                    && Results.outcomeOf(result).succeeded();
            synchronized (this) {
                if (release(domain, op) && op.dispatched() && !verified) place(domain, unresolved);
            }
        });
    }

    public void job(String domain, Supplier<String> description, BooleanSupplier returned, Runnable abandon) {
        put(domain, domain, description, returned, abandon);
    }

    public void watch(String domain, Supplier<String> description, String next) {
        put(domain, domain, null, description, () -> false, null, next);
    }

    private void put(
            String domain, Object key, Supplier<String> description, BooleanSupplier ackable, Runnable abandon) {
        put(domain, key, null, description, ackable, abandon, WAIT_NEXT);
    }

    private synchronized void put(
            String domain,
            Object key,
            String explicitId,
            Supplier<String> description,
            BooleanSupplier ackable,
            Runnable abandon,
            String waitNext) {
        for (int i = 0; i < holds.size(); i++) {
            Hold existing = holds.get(i);
            if (existing.domain.equals(domain) && existing.key.equals(key)) {
                holds.set(i, new Hold(domain, existing.id, key, description, ackable, abandon, waitNext));
                return;
            }
        }
        String id = explicitId != null ? explicitId : key.equals(domain) ? domain : domain + ":" + ++sequence;
        holds.add(new Hold(domain, id, key, description, ackable, abandon, waitNext));
    }

    public void release(String domain) {
        release(domain, domain);
    }

    public synchronized boolean release(String domain, Object key) {
        return holds.removeIf(hold -> hold.domain.equals(domain) && hold.key.equals(key));
    }

    public synchronized boolean held(String domain) {
        for (Hold hold : holds) if (hold.domain.equals(domain) && hold.description.get() != null) return true;
        return false;
    }

    public synchronized <T> List<T> keys(String domain, Class<T> type) {
        List<T> out = new ArrayList<>();
        for (Hold hold : holds)
            if (hold.domain.equals(domain) && hold.description.get() != null) out.add(type.cast(hold.key));
        return out;
    }

    /** The refusal a write gets while {@code domain} is held: what to inspect, then which id to ack. */
    public synchronized RpcException blocked(String domain, String message, String inspect) {
        List<String> ids = new ArrayList<>();
        for (Hold hold : holds) if (hold.domain.equals(domain) && hold.description.get() != null) ids.add(hold.id);
        return Errors.notApplied(Reason.UNRESOLVED, message, inspect + ", then ack " + String.join(" / ", ids) + ".");
    }

    public synchronized void requireClear(String domain, String busyMessage, String unresolvedMessage, String inspect) {
        List<String> ids = new ArrayList<>();
        for (Hold hold : holds) {
            if (!hold.domain.equals(domain) || hold.description.get() == null) continue;
            if (!hold.ackable.getAsBoolean()) throw Errors.notApplied(Reason.BUSY, busyMessage);
            ids.add(hold.id);
        }
        if (!ids.isEmpty())
            throw Errors.notApplied(
                    Reason.UNRESOLVED, unresolvedMessage, inspect + ", then ack " + String.join(" / ", ids) + ".");
    }

    public synchronized List<View> list() {
        List<View> out = new ArrayList<>();
        for (Hold hold : holds) {
            String text = hold.description.get();
            if (text != null) out.add(new View(hold.id, text, hold.ackable.getAsBoolean()));
        }
        return out;
    }

    /** Releases the unresolved hold {@code id} and returns its description. */
    public String ack(String id) {
        return ack(id, () -> {});
    }

    /** The dispatch guard checks expiry after even a slow job lookup, immediately before the mutation. */
    public synchronized String ack(String id, Runnable beforeRelease) {
        for (Hold hold : holds) {
            String text = hold.description.get();
            if (!hold.id.equals(id) || text == null) continue;
            if (!hold.ackable.getAsBoolean()) throw Errors.notApplied(Reason.BUSY, text, hold.waitNext);
            beforeRelease.run();
            if (hold.abandon == null) holds.remove(hold);
            else hold.abandon.run();
            return text;
        }
        throw Errors.notApplied(Reason.UNKNOWN_HOLD, "No current hold has id " + id + ".", "status lists the holds.");
    }
}
