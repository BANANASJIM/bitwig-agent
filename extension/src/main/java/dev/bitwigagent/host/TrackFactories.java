package dev.bitwigagent.host;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import java.util.Collection;
import java.util.List;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * The writes that make a track and attribute it afterwards (PROTOCOL: track creation). Each holds its domain from
 * dispatch until its new track is attributed; while any is held, every other one is refused, so one creation never
 * names another's track.
 */
public final class TrackFactories {
    public static final String INSERTION = "tracks.insert",
            GROUP = "tracks.group",
            DUPLICATE = "tracks.duplicate",
            SLICE = "clips.slice";
    private static final List<String> ALL = List.of(INSERTION, GROUP, DUPLICATE, SLICE);

    private TrackFactories() {}

    /**
     * Refuses {@code refused} while a track creation is in flight ({@code busy}: wait for it to return) or unattributed
     * ({@code unresolved}: inspect, then ack).
     */
    public static void requireAttributed(Holds holds, String refused) {
        synchronized (holds) {
            for (Holds.View hold : holds.list())
                if (ALL.contains(hold.id) && !hold.ackable)
                    throw Errors.notApplied(
                            Reason.BUSY,
                            "A " + hold.id + " is making its track; " + refused + " is refused until it returns.");
            for (String hold : ALL)
                if (holds.held(hold))
                    throw holds.blocked(
                            hold,
                            "A prior " + hold + " operation remains unattributed; " + refused + " is refused.",
                            "Inspect tracks.list");
        }
    }

    /** Check and reserve under the same lock, including the time a native factory waits in its queue. */
    public static Runnable claim(Holds holds, HostOperation op, String method) {
        synchronized (holds) {
            requireAttributed(holds, method);
            String active = "A " + method + " is making its track.";
            String unresolved = "A prior " + method + " track remains unattributed.";
            if (SLICE.equals(method)) {
                holds.inFlight(SLICE, active);
                op.result.whenComplete((r, e) -> {
                    synchronized (holds) {
                        if (!op.dispatched()) holds.release(SLICE);
                        else if (holds.held(SLICE)) holds.place(SLICE, unresolved);
                    }
                });
                return () -> holds.release(SLICE);
            }
            AtomicBoolean attributed = new AtomicBoolean();
            holds.inFlight(method, op, active);
            op.result.whenComplete((r, e) -> {
                boolean verified =
                        r != null && r.has("outcome") && Results.outcomeOf(r).succeeded();
                synchronized (holds) {
                    if (holds.release(method, op) && op.dispatched() && !attributed.get() && !verified)
                        holds.place(method, unresolved);
                }
            });
            return () -> attributed.set(true);
        }
    }

    /** {@code next} of an unknown result, naming the slice's hold too while it is held. */
    public static String next(Holds holds, String next) {
        return holds.held(SLICE) ? next + " Track creation stays refused until you also ack " + SLICE + "." : next;
    }

    /** The one id in {@code after} that is not in {@code before}; null when there is none or more than one. */
    public static String added(Collection<String> before, Collection<String> after) {
        String found = null;
        for (String id : after) {
            if (before.contains(id)) continue;
            if (found != null) return null;
            found = id;
        }
        return found;
    }
}
