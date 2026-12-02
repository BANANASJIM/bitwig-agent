package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.AudioClipWrite;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/** The clip an audio clip write names, launcher or arranger, resolved exactly; no cursor or GUI selection. */
final class NativeAudioClip {
    private final NativeHost.Access a;
    private final NativeLauncherClip launcher;
    private final NativeArrangerAccess arranger;
    private final Class<?> audioClip;

    private final LazyBinding<Model> model = new LazyBinding<>("Exact audio clip model bindings unavailable: ");

    NativeAudioClip(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        launcher = new NativeLauncherClip(a);
        arranger = new NativeArrangerAccess(a);
        audioClip = a.type("clip.audio");
    }

    /** A located clip, its project and the guard that re-checks it against the request. */
    final class Located {
        final Object clip, project;
        final boolean audio;
        final Runnable guard;

        private Located(Object clip, Object project, Runnable guard) {
            this.clip = clip;
            this.project = project;
            this.guard = guard;
            audio = audioClip.isInstance(clip);
        }
    }

    Located locate(AudioClipWrite.Clip target, Runnable check) {
        if (target.arrangerRef != null) {
            NativeArrangerAccess.Located at = arranger.locate(target.proxy, target.arrangerRef, check);
            return new Located(at.clip, at.lane.project, at::guard);
        }
        NativeLauncherClip.Bound at = launcher.clip(target.proxy, target.trackId, target.name, check);
        return new Located(at.clip, at.project, at::guard);
    }

    NativeLauncherClip launcher() {
        return launcher;
    }

    /**
     * An audio clip's audio events and their warp maps, and a project's arranger selection (its selection document,
     * the arranger editor and the editor's clip selection), which the item handler runs on: bound on first use, so a
     * host without these keys fails only the features that use them.
     */
    final class Model {
        final Method content, lanes, events, warpMap, selections, editor, objects;

        Model() throws ReflectiveOperationException {
            content = a.exactMethod("clip.audio.content", a.type("audio.content"), false);
            lanes = a.exactMethod("audio.content.lanes", List.class, false);
            events = a.exactMethod("audio.lane.events", List.class, false);
            warpMap = a.exactMethod("audio.event.warpMap", a.type("audio.warpMap"), false);
            selections = a.exactMethod("project.state.selections", a.type("selection.document"), false);
            editor = a.exactMethod("selection.document.arranger", a.type("selection.arranger"), false);
            objects = a.exactMethod("selection.panel.objects", a.type("selection.arrangerObjects"), false);
        }
    }

    Model model() {
        return model.get(Model::new);
    }

    /** Every audio event of the audio clip, lane by lane. */
    List<Object> events(Object clip) {
        Model m = model();
        List<Object> out = new ArrayList<>();
        for (Object lane : (List<?>) a.invoke(m.lanes, a.invoke(m.content, clip)))
            out.addAll((List<?>) a.invoke(m.events, lane));
        return out;
    }

    /** The warp map of an audio event. */
    Object warpMap(Object event) {
        return a.invoke(model().warpMap, event);
    }

    /** The project's selection document. */
    Object selections(Object project) {
        return a.invoke(model().selections, project);
    }

    /** The project's arranger editor. */
    Object arrangerEditor(Object project) {
        return a.invoke(model().editor, selections(project));
    }

    /** The arranger editor's clip selection. */
    Object arrangerObjects(Object project) {
        return a.invoke(model().objects, arrangerEditor(project));
    }
}
