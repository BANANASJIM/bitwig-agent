package dev.bitwigagent.nativehost;

import dev.bitwigagent.mix.MixModule;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * The project's track selection ({@code project.state.selections}, then {@code selection.documentBase.tracks}): what
 * the API's selectInEditor sets and Bitwig's track commands run on. Its items are the native tracks, a group as its
 * own track.
 */
public final class NativeTrackSelectionAccess implements MixModule.Selection {
    private final NativeHost.Access a;
    private final NativeTrackResolver resolver;
    private final Class<?> projectType;
    private final Method selections, tracks, items;

    public NativeTrackSelectionAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        resolver = new NativeTrackResolver(a);
        projectType = a.type("project");
        selections = a.exactMethod("project.state.selections", a.type("selection.document"), false);
        tracks = a.exactMethod("selection.documentBase.tracks", a.type("selection.tracks"), false);
        items = a.exactMethod("selection.base.items", List.class, false);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public boolean only(Object trackProxy, String trackId, Runnable check) {
        a.documentThread();
        check.run();
        Object track =
                resolver.resolve(trackProxy, trackId, NativeTrackResolver.Kind.CHANNEL, NativeTrackResolver.Kind.GROUP);
        List<Object> now = selected(of(resolver.owner(track, projectType)));
        return now.size() == 1 && now.get(0) == track;
    }

    /** The project's track selection. */
    Object of(Object project) {
        return a.invoke(tracks, a.invoke(selections, project));
    }

    /** The tracks a track selection holds now, in its order; a copy the caller may keep. */
    List<Object> selected(Object selection) {
        return new ArrayList<>((List<?>) a.invoke(items, selection));
    }
}
