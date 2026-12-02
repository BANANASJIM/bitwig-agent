package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.ClipSlicer;
import dev.bitwigagent.launcher.ClipTempo;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * Exact bindings for Set Event Tempo and Set Project Tempo on one audio clip without the dialog, a selection or focus
 * (X12b probe, 6.1.7).
 *
 * <p>Set Event Tempo: Bitwig's dialog runs the clip tempo operation the clip selection makes from its audio clips;
 * {@code stretch.clipOperation.create} makes the same operation from a list of clips given directly. Its selection
 * argument only names the project the Undo step runs in, so the project's arranger clip selection is passed and
 * neither selection is read or changed; its item-handler argument is stored and never read, so it is null. The
 * operation takes the tempo ({@code stretch.operation.setTempo}, clamped to 20..9999) and whether each event keeps its
 * audio end ({@code stretch.operation.setKeepEnd}, true by default: the event's length in beats changes; false: its
 * length is kept and it plays more or less of the audio), and {@code stretch.operation.perform} applies it in one Undo
 * step ("Set Clip Tempo"), synchronously. An event's tempo is read from its warp map: its length in beats over the
 * audio seconds between its start and end ({@code audio.event.sampleStart}, {@code audio.event.sampleEnd}), times 60;
 * after the operation the warp map is linear, so this is the tempo set.
 *
 * <p>Set Project Tempo: Bitwig's command sets the project tempo ({@code project.state.setTempo}, its own Undo step,
 * overriding tempo automation while there is some) to the clip's tempo ({@code note.clip.tempo}, the clip's BPM; Set
 * Event Tempo does not change it). The same two calls run here on the clip given, with no selection.
 */
public final class NativeClipTempoAccess implements ClipTempo.Access {
    private final NativeHost.Access a;
    private final NativeLauncherClip launcher;
    private final NativeArrangerAccess arranger;
    private final Class<?> audioClip;
    private final Method create, setTempo, setKeepEnd, perform, clipTempo, setProjectTempo;
    private final Method selections, editor, objects, content, lanes, events, length, sampleStart, sampleEnd;

    NativeClipTempoAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        launcher = new NativeLauncherClip(a);
        arranger = new NativeArrangerAccess(a);
        audioClip = a.type("clip.audio");
        create = a.exactMethod(
                "stretch.clipOperation.create",
                a.type("stretch.clipOperation"),
                true,
                List.class,
                a.type("selection.items"),
                a.type("selection.itemHandler"));
        setTempo = a.exactMethod("stretch.operation.setTempo", void.class, false, double.class);
        setKeepEnd = a.exactMethod("stretch.operation.setKeepEnd", void.class, false, boolean.class);
        perform = a.exactMethod("stretch.operation.perform", void.class, false);
        clipTempo = a.exactMethod("note.clip.tempo", double.class, false);
        setProjectTempo = a.exactMethod("project.state.setTempo", void.class, false, double.class);
        selections = a.exactMethod("project.state.selections", a.type("selection.document"), false);
        editor = a.exactMethod("selection.document.arranger", a.type("selection.arranger"), false);
        objects = a.exactMethod("selection.panel.objects", a.type("selection.arrangerObjects"), false);
        content = a.exactMethod("clip.audio.content", a.type("audio.content"), false);
        lanes = a.exactMethod("audio.content.lanes", List.class, false);
        events = a.exactMethod("audio.lane.events", List.class, false);
        length = a.exactMethod("event.enduring.length", double.class, false);
        sampleStart = a.exactMethod("audio.event.sampleStart", double.class, false);
        sampleEnd = a.exactMethod("audio.event.sampleEnd", double.class, false);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** A located clip, its project and the guard that re-checks it. */
    private final class Located {
        final Object clip, project;
        final Runnable guard;

        Located(ClipTempo.Clip target, Runnable check) {
            if (target.arrangerRef != null) {
                NativeArrangerAccess.Located at = arranger.locate(target.proxy, target.arrangerRef, check);
                clip = at.clip;
                project = at.lane.project;
                guard = at::guard;
            } else {
                NativeLauncherClip.Bound at = launcher.clip(target.proxy, target.trackId, target.name, check);
                clip = at.clip;
                project = at.project;
                guard = at::guard;
            }
        }
    }

    @Override
    public ClipTempo.Stretched stretch(
            ClipTempo.Clip target, double tempo, boolean keepEnd, Runnable check, ClipSlicer.Admit admit) {
        Located at = new Located(target, check);
        boolean audio = audioClip.isInstance(at.clip);
        ClipTempo.Events before = audio ? events(at.clip) : null;
        at.guard.run();
        admit.admit(audio);
        Object selection = a.invoke(objects, a.invoke(editor, a.invoke(selections, at.project)));
        Object operation = a.invoke(create, null, new ArrayList<>(List.of(at.clip)), selection, null);
        a.invoke(setTempo, operation, tempo);
        a.invoke(setKeepEnd, operation, keepEnd);
        a.invoke(perform, operation);
        return new ClipTempo.Stretched(before, events(at.clip));
    }

    @Override
    public double project(ClipTempo.Clip target, Runnable check, ClipTempo.Elevate admit) {
        Located at = new Located(target, check);
        boolean audio = audioClip.isInstance(at.clip);
        double tempo = audio ? (Double) a.invoke(clipTempo, at.clip) : 0;
        at.guard.run();
        if (admit.admit(audio, tempo)) a.invoke(setProjectTempo, at.project, tempo);
        return tempo;
    }

    /**
     * Each audio event's length in beats and its tempo, from its warp map: 60 times its length over the audio seconds
     * between its start and end.
     */
    private ClipTempo.Events events(Object clip) {
        List<Object> all = new ArrayList<>();
        for (Object lane : (List<?>) a.invoke(lanes, a.invoke(content, clip)))
            all.addAll((List<?>) a.invoke(events, lane));
        double[] tempo = new double[all.size()], beats = new double[all.size()];
        for (int i = 0; i < beats.length; i++) {
            Object event = all.get(i);
            beats[i] = (Double) a.invoke(length, event);
            tempo[i] = 60 * beats[i] / ((Double) a.invoke(sampleEnd, event) - (Double) a.invoke(sampleStart, event));
        }
        return new ClipTempo.Events(tempo, beats);
    }
}
