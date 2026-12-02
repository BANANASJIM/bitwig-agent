package dev.bitwigagent.nativehost;

import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipSlicer;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Exact bindings for Slice to Drum Machine and Slice to Multisample without the dialog (X12a probe, 6.1.7). The
 * dialog's own path for a clip it is opened on: a slice source made from the clip ({@code slice.launcherSource} for a
 * launcher clip, {@code slice.arrangerSource} for an arranger clip, both public constructors taking the clip), cut by
 * the slicer of a mode ({@code slice.slicer.of(mode, sensitivity)}, then {@code slice.splitter.slices(source)}), and
 * handed with the slice limit to a destination made on the project's root track group ({@code slice.drumMachine} or
 * {@code slice.multisample}, then {@code slice.destination.create}). That runs synchronously in its own Undo step:
 * it appends an instrument track after the last main track with a Drum Machine (a pad named Slice N with a Sampler per
 * slice) or a Sampler, and a note clip, one note per slice from C1, in the source's scene (launcher) or at the source's
 * start (arranger); the new track is found by its id appearing in the root group across the call. The dialog's slice settings, kept in the project, are not read or written: the mode, sensitivity
 * and limit are passed as values (the dialog's "slice unwarped audio" path).
 */
public final class NativeClipSliceAccess implements ClipSlicer.Access {
    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final NativeTrackList tracks;
    private final Map<String, Object> modes = new HashMap<>();
    private final Constructor<?> launcherSource, arrangerSource, drumMachine, multisample;
    private final Method slicer, slices, create;

    NativeClipSliceAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
        tracks = new NativeTrackList(a, clips.launcher().resolver);
        Class<?> mode = a.type("slice.mode"), content = a.type("note.clipContent"), root = a.type("track.root");
        for (Object constant : mode.getEnumConstants()) modes.put(((Enum<?>) constant).name(), constant);
        for (String name : ClipSlicer.MODES.values())
            if (!modes.containsKey(name)) throw new NoSuchFieldException("slice.mode." + name + " absent");
        launcherSource = a.exactConstructor("slice.launcherSource", content);
        arrangerSource = a.exactConstructor("slice.arrangerSource", content);
        drumMachine = a.exactConstructor("slice.drumMachine", root);
        multisample = a.exactConstructor("slice.multisample", root);
        slicer = a.exactMethod("slice.slicer.of", a.type("slice.slicer"), true, mode, double.class);
        slices = a.exactMethod("slice.splitter.slices", List.class, false, a.type("slice.source"));
        create = a.exactMethod("slice.destination.create", void.class, false, List.class, int.class);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** Slices the clip; the id of the one top-level track the destination added, or null when there is not one. */
    @Override
    public String slice(
            AudioClipWrite.Clip target, ClipSlicer.Slice slice, Runnable check, AudioClipWrite.Admit admit) {
        NativeAudioClip.Located at = clips.locate(target, check);
        Constructor<?> source = target.arrangerRef != null ? arrangerSource : launcherSource;
        List<?> cut = at.audio
                ? (List<?>) a.invoke(
                        slices,
                        a.invoke(slicer, null, modes.get(slice.mode), slice.sensitivity),
                        a.construct(source, at.clip))
                : List.of();
        List<String> before = tracks.ids(at.project);
        at.guard.run();
        admit.admit(at.audio);
        a.invoke(
                create,
                a.construct(slice.drumMachine ? drumMachine : multisample, tracks.root(at.project)),
                cut,
                slice.max);
        return TrackFactories.added(before, tracks.ids(at.project));
    }
}
