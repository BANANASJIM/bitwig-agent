package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.AudioClipWrite;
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
 * length is kept as far as its audio reaches), and {@code stretch.operation.perform} applies it in one Undo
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
    private final NativeAudioClip clips;
    /** The points of a warp map that plays its audio linearly: its two end anchors. */
    private static final int LINEAR = 2;

    /** Each feature binds on its first use, so a key one lacks fails only that feature. */
    private final LazyBinding<Stretch> stretch = new LazyBinding<>("Exact Set Event Tempo bindings unavailable: ");

    private final LazyBinding<Method[]> project = new LazyBinding<>("Exact project tempo bindings unavailable: ");

    NativeClipTempoAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** The Set Event Tempo bindings. */
    final class Stretch {
        final Method create, setTempo, setKeepEnd, perform, length, sampleStart, sampleEnd, warpPoints;

        Stretch() throws ReflectiveOperationException {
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
            length = a.exactMethod("event.enduring.length", double.class, false);
            sampleStart = a.exactMethod("audio.event.sampleStart", double.class, false);
            sampleEnd = a.exactMethod("audio.event.sampleEnd", double.class, false);
            clips.model();
            warpPoints = a.exactMethod("audio.warpMap.points", List.class, false);
        }

        /**
         * Each audio event's length in beats and its tempo, from its warp map: 60 times its length over the audio
         * seconds between its start and end; that is the event's tempo when its map is one linear segment, two warp
         * anchors (an imported loop, each event of a clip copied from an arranger range, and every event after Set
         * Event Tempo, X12b probe; the User Guide's Clip Menu Functions: Set Event Tempo "sets a fixed tempo for the
         * contained audio events").
         */
        ClipTempo.Events events(Object clip) {
            List<Object> all = clips.events(clip);
            double[] tempo = new double[all.size()], beats = new double[all.size()];
            boolean[] linear = new boolean[all.size()];
            for (int i = 0; i < beats.length; i++) {
                Object event = all.get(i);
                linear[i] = ((List<?>) a.invoke(warpPoints, clips.warpMap(event))).size() == LINEAR;
                beats[i] = (Double) a.invoke(length, event);
                double seconds = Math.abs((Double) a.invoke(sampleEnd, event) - (Double) a.invoke(sampleStart, event));
                tempo[i] = seconds > 0 ? 60 * beats[i] / seconds : Double.NaN;
            }
            return new ClipTempo.Events(tempo, beats, linear);
        }
    }

    /** The Set Event Tempo bindings, bound on first use. */
    Stretch stretchBindings() {
        return stretch.get(Stretch::new);
    }

    /** The clip tempo and project tempo setter, bound on first use. */
    Method[] projectBindings() {
        return project.get(() -> new Method[] {
            a.exactMethod("note.clip.tempo", double.class, false),
            a.exactMethod("project.state.setTempo", void.class, false, double.class)
        });
    }

    @Override
    public ClipTempo.Stretched stretch(
            AudioClipWrite.Clip target, double tempo, boolean keepEnd, Runnable check, ClipTempo.Shape admit) {
        Stretch b = stretchBindings();
        NativeAudioClip.Located at = clips.locate(target, check);
        ClipTempo.Events before = at.audio ? b.events(at.clip) : null;
        at.guard.run();
        admit.admit(before);
        Object selection = clips.arrangerObjects(at.project);
        Object operation = a.invoke(b.create, null, new ArrayList<>(List.of(at.clip)), selection, null);
        a.invoke(b.setTempo, operation, tempo);
        a.invoke(b.setKeepEnd, operation, keepEnd);
        a.invoke(b.perform, operation);
        at.guard.run();
        return new ClipTempo.Stretched(before, b.events(at.clip));
    }

    @Override
    public double project(AudioClipWrite.Clip target, Runnable check, ClipTempo.Elevate admit) {
        Method[] b = projectBindings();
        NativeAudioClip.Located at = clips.locate(target, check);
        double tempo = at.audio ? (Double) a.invoke(b[0], at.clip) : 0;
        at.guard.run();
        if (admit.admit(at.audio, tempo)) {
            a.invoke(b[1], at.project, tempo);
            at.guard.run();
        }
        return tempo;
    }
}
