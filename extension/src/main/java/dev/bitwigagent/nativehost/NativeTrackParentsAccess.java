package dev.bitwigagent.nativehost;

import dev.bitwigagent.mix.TrackParents;
import java.util.*;

/**
 * Exact binding for the parent of a track group in the native track model ({@code document.channel.parent}), read from
 * the group the bank proxy points at. The public parent proxy of a group reports the group itself, so this is the only
 * place a group's parent can be read; the parent is the root or a group, named by its public id.
 */
public final class NativeTrackParentsAccess implements TrackParents.Access {
    private final NativeHost.Access a;
    private final NativeTrackResolver resolver;

    public NativeTrackParentsAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        resolver = new NativeTrackResolver(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public Map<String, String> parents(List<Object> groupProxies, List<String> groupIds) {
        a.documentThread();
        Map<String, String> out = new LinkedHashMap<>();
        for (int i = 0; i < groupProxies.size(); i++) {
            Object group = resolver.resolve(groupProxies.get(i), groupIds.get(i), NativeTrackResolver.Kind.GROUP);
            out.put(groupIds.get(i), resolver.parentId(resolver.parent(group)));
        }
        return out;
    }
}
