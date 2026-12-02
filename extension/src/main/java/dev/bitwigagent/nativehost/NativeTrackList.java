package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * The public ids of a project's top-level tracks, read natively: the root track group's children ({@code
 * track.root.tracks}), each by {@link NativeTrackResolver#identity}. A track creation that runs on the document thread
 * finds its new track by comparing two reads.
 */
final class NativeTrackList {
    private final NativeHost.Access a;
    private final NativeTrackResolver resolver;
    private final Method root, tracks;

    NativeTrackList(NativeHost.Access a, NativeTrackResolver resolver) throws ReflectiveOperationException {
        this.a = a;
        this.resolver = resolver;
        root = a.exactMethod("project.rootTrack", a.type("track.root"), false);
        tracks = a.exactMethod("track.root.tracks", List.class, false);
    }

    /** The project's root track group. */
    Object root(Object project) {
        return a.invoke(root, project);
    }

    /** The ids of the project's top-level tracks, in order. */
    List<String> ids(Object project) {
        List<String> out = new ArrayList<>();
        for (Object track : (List<?>) a.invoke(tracks, root(project)))
            out.add(resolver.identity(track).toString());
        return out;
    }
}
