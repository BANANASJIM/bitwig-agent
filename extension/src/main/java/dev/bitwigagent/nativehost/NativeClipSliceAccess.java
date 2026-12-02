package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.launcher.ClipSlicer;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.List;

/**
 * Exact bindings for Slice to Drum Machine and Slice to Multisample without the dialog (X12a probe, 6.1.7). The
 * dialog's own path for a clip it is opened on: a slice source made from the clip ({@code slice.launcherSource} for a
 * launcher clip, {@code slice.arrangerSource} for an arranger clip, both public constructors taking the clip), cut by
 * the slicer of a mode ({@code slice.slicer.of(mode, sensitivity)}, then {@code slice.splitter.slices(source)}), and
 * handed with the slice limit to a destination made on the project's root track group ({@code slice.drumMachine} or
 * {@code slice.multisample}, then {@code slice.destination.create}). That runs synchronously in its own Undo step:
 * it appends an instrument track after the last main track with a Drum Machine (a pad named Slice N with a Sampler per
 * slice) or a Sampler, and a note clip, one note per slice from C1, in the source's scene (launcher) or at the source's
 * start (arranger). The dialog's slice settings, kept in the project, are not read or written: the mode, sensitivity
 * and limit are passed as values (the dialog's "slice unwarped audio" path).
 */
public final class NativeClipSliceAccess implements ClipSlicer.Access {
    private final NativeHost.Access a;
    private final NativeLauncherClip launcher;
    private final NativeArrangerAccess arranger;
    private final Class<?> audioClip, mode;
    private final Constructor<?> launcherSource, arrangerSource, drumMachine, multisample;
    private final Method slicer, slices, create, rootTrack;

    NativeClipSliceAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        launcher = new NativeLauncherClip(a);
        arranger = new NativeArrangerAccess(a);
        audioClip = a.type("clip.audio");
        mode = a.type("slice.mode");
        Class<?> content = a.type("note.clipContent"), root = a.type("track.root");
        launcherSource = a.exactConstructor("slice.launcherSource", content);
        arrangerSource = a.exactConstructor("slice.arrangerSource", content);
        drumMachine = a.exactConstructor("slice.drumMachine", root);
        multisample = a.exactConstructor("slice.multisample", root);
        slicer = a.exactMethod("slice.slicer.of", a.type("slice.slicer"), true, mode, double.class);
        slices = a.exactMethod("slice.splitter.slices", List.class, false, a.type("slice.source"));
        create = a.exactMethod("slice.destination.create", void.class, false, List.class, int.class);
        rootTrack = a.exactMethod("project.rootTrack", root, false);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public int launcher(
            Object slot, String trackId, String name, ClipSlicer.Slice slice, Runnable check, ClipSlicer.Admit admit) {
        NativeLauncherClip.Bound bound = launcher.clip(slot, trackId, name, check);
        return slice(bound.clip, launcherSource, bound.project, slice, bound::guard, admit);
    }

    @Override
    public int arranger(
            Object trackProxy, JsonObject ref, ClipSlicer.Slice slice, Runnable check, ClipSlicer.Admit admit) {
        NativeArrangerAccess.Located clip = arranger.locate(trackProxy, ref, check);
        return slice(clip.clip, arrangerSource, clip.lane.project, slice, clip::guard, admit);
    }

    @SuppressWarnings({"unchecked", "rawtypes"})
    private int slice(
            Object clip,
            Constructor<?> source,
            Object project,
            ClipSlicer.Slice slice,
            Runnable guard,
            ClipSlicer.Admit admit) {
        boolean audio = audioClip.isInstance(clip);
        List<?> cut = audio
                ? (List<?>) a.invoke(
                        slices,
                        a.invoke(slicer, null, Enum.valueOf((Class) mode, slice.mode), slice.sensitivity),
                        a.construct(source, clip))
                : List.of();
        guard.run();
        admit.admit(audio);
        Object root = a.invoke(rootTrack, project);
        a.invoke(create, a.construct(slice.drumMachine ? drumMachine : multisample, root), cut, slice.max);
        return Math.min(cut.size(), slice.max);
    }
}
