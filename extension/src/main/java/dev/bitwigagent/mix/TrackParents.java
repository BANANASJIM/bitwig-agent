package dev.bitwigagent.mix;

import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.TrackWindow;
import java.util.*;

/**
 * Reads the native parent of every group whose parent the public proxies cannot give (a group's own parent proxy names
 * only itself and pre-order alone cannot place it), before a request that needs the track tree starts. The answers
 * are kept in the track window, where {@link TrackTree} uses them only if pre-order allows that parent; each request
 * reads them again, so a group moved in Bitwig since is not placed from an old answer.
 */
public final class TrackParents {
    /** Methods that read the tree, so start with the parents of the groups pre-order cannot place. */
    private static final Set<String> READERS = Set.of(
            "tracks.list", "tracks.insert", "tracks.group", "tracks.delete", "tracks.duplicate", "tracks.ungroup");

    /** The native parent lookup, run on the document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The parent of each group: {@link TrackWindow#ROOT_PARENT} or the parent group's id, by group id. */
        Map<String, String> parents(List<Object> groupProxies, List<String> groupIds);
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final PortHandle<Access> access;

    public TrackParents(Scheduler scheduler, TrackWindow window, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.window = window;
        this.access = access;
    }

    public static boolean reads(String method) {
        return READERS.contains(method);
    }

    /**
     * Runs {@code then} once the parents of those groups are read, at once when there are none or this host
     * cannot read them (the tree then stays as the public proxies leave it).
     */
    public void refresh(HostOperation op, Runnable then) {
        List<TrackTree.Node> open = TrackTree.capture(window).nativeOnly();
        if (open.isEmpty()) {
            then.run();
            return;
        }
        Access native_;
        try {
            native_ = access.get(op);
        } catch (RpcException unavailable) {
            if (!unavailable.is(Reason.NATIVE_UNAVAILABLE) && !unavailable.is(Reason.HOST_MISMATCH)) throw unavailable;
            then.run();
            return;
        }
        List<Object> proxies = new ArrayList<>();
        List<String> ids = new ArrayList<>();
        for (TrackTree.Node group : open) {
            proxies.add(window.bank().getItemAt(group.slot));
            ids.add(group.id);
        }
        Access bound = native_;
        scheduler.afterNative(op, bound::execute, () -> bound.parents(proxies, ids), parents -> {
            window.rememberGroupParents(parents);
            then.run();
        });
    }
}
