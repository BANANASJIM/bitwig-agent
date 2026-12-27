package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.device.SlicingSettings;
import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipSlicer;
import dev.bitwigagent.launcher.Note;
import dev.bitwigagent.launcher.SamplerNotes;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.ArrayList;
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
 * start (arranger); the new track is found by its id appearing in the root group across the call. The dialog's slice
 * settings, kept in the project, are not read or written: the mode, sensitivity and limit are passed as values (the
 * dialog's "slice unwarped audio" path).
 *
 * <p>A sliced Sampler without Bitwig's bounce (6.1.7 native probe): Bitwig's Slice to sliced Sampler bounces the clip,
 * makes a Sampler from the bounce ({@code sampler.factory.create}: the file, its start and end in seconds, false for a
 * new Sampler's own root key), appends an instrument track to the root group ({@code track.root.create}, {@code
 * track.groupNode.add}), inserts the Sampler first in its devices ({@code device.list.insert}) and then slices it
 * ({@code sampler.factory.slice}: the single sample becomes a sliced one in Bitwig's default slicing, Divisions 8 from
 * key C1, which needs the device in the project); a requested slicing mode and setting are then set with the Sampler's
 * own slicing setters ({@link NativeSamplerAccess#slicing}), whose transactions merge into this one. Here the Sampler
 * is made from the audio event's own file and the
 * seconds it plays, so nothing is bounced. The note clip is the slice destination's: a new note clip spanning the slice
 * source ({@code slice.source.start}, {@code slice.source.end}) with a note per slice on the key the Sampler plays it
 * with ({@code sample.sliced.sliceKey}), placed by the source on the new track ({@code slice.source.place}: the
 * source's scene for a launcher clip, its start on the main lane for an arranger clip). All of it runs in one
 * transaction, one Undo step.
 */
public final class NativeClipSliceAccess implements ClipSlicer.Access {
    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final NativeTrackList tracks;
    private final Map<String, Object> modes;
    private final Constructor<?> launcherSource, arrangerSource, drumMachine, multisample;
    private final Method slicer, slices, create;
    private final LazyBinding<Sampling> sampling = new LazyBinding<>("Exact sliced Sampler bindings unavailable: ");

    NativeClipSliceAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
        tracks = new NativeTrackList(a, clips.launcher().resolver);
        Class<?> mode = a.type("slice.mode"), content = a.type("note.clipContent"), root = a.type("track.root");
        modes = NativeHost.constants(mode, ClipSlicer.MODES.values());
        launcherSource = a.exactConstructor("slice.launcherSource", content);
        arrangerSource = a.exactConstructor("slice.arrangerSource", content);
        drumMachine = a.exactConstructor("slice.drumMachine", root);
        multisample = a.exactConstructor("slice.multisample", root);
        slicer = a.exactMethod("slice.slicer.of", a.type("slice.slicer"), true, mode, double.class);
        slices = a.exactMethod("slice.splitter.slices", List.class, false, a.type("slice.source"));
        create = a.exactMethod("slice.destination.create", void.class, false, List.class, int.class);
    }

    /** Building a sliced Sampler track from an audio event, bound on first use. */
    final class Sampling {
        static final String LABEL = "Slice to Sampler", NOTES_LABEL = "Insert Slice Notes";
        /** A warp map that plays its audio linearly has its two end anchors only. */
        static final int LINEAR = 2;

        final NativeSamplerAccess samplers;
        final NativeNoteWriteAccess notes;
        final Object instrument;
        final Method file, start, length, sampleStart, sampleEnd, points, sampler, slice;
        /** A warp point's second of the audio, bound only for a warped event. */
        final LazyBinding<Method> time = new LazyBinding<>("Exact warp point bindings unavailable: ");

        final Method track, add, devices, insert, name, sliceStart, sliceEnd, key, from, to, clip, place;

        Sampling() throws ReflectiveOperationException {
            clips.model();
            samplers = new NativeSamplerAccess(a);
            notes = new NativeNoteWriteAccess(a);
            Class<?> device = a.type("sampler.device"), media = a.type("media.file"), kind = a.type("track.kind");
            instrument = NativeHost.constant(kind, "INSTRUMENT");
            file = a.exactMethod("audio.event.file", media, false);
            start = a.exactMethod("event.timed.start", double.class, false);
            length = a.exactMethod("event.enduring.length", double.class, false);
            sampleStart = a.exactMethod("audio.event.sampleStart", double.class, false);
            sampleEnd = a.exactMethod("audio.event.sampleEnd", double.class, false);
            points = a.exactMethod("audio.warpMap.points", List.class, false);
            sampler = a.exactMethod(
                    "sampler.factory.create", device, true, media, double.class, double.class, boolean.class);
            slice = a.exactMethod("sampler.factory.slice", void.class, true, device);
            track = a.exactMethod("track.root.create", a.type("track.player"), false, kind);
            add = a.exactMethod("track.groupNode.add", void.class, false, a.type("track.mixer"));
            devices = a.exactMethod("track.channel.devices", a.type("chain.deviceList"), false);
            insert = a.exactMethod(
                    "device.list.insert",
                    void.class,
                    false,
                    a.type("device"),
                    int.class,
                    boolean.class,
                    a.type("async.task"));
            name = a.exactMethod("device.named.name", String.class, false);
            sliceStart = a.exactMethod("sample.slice.start", double.class, false);
            sliceEnd = a.exactMethod("sample.slice.end", double.class, false);
            key = a.exactMethod("sample.sliced.sliceKey", int.class, false, a.type("sample.sliceItem"));
            from = a.exactMethod("slice.source.start", double.class, false);
            to = a.exactMethod("slice.source.end", double.class, false);
            clip = a.exactMethod(
                    "arranger.noteClip.create", a.type("arranger.noteClip"), true, double.class, double.class);
            place = a.exactMethod(
                    "slice.source.place", void.class, false, a.type("arranger.noteClip"), a.type("track.player"));
        }

        /**
         * The event as the note plan maps it: a linear warp map by the event's start, length and sample range (the
         * Slice to sliced Sampler path verified on 6.1.4, 6.1.7 and 6.1.10), a warped one by its beat markers, each a
         * point of the warp map on its beat ({@code event.timed.start}) at its second of the sample.
         */
        SamplerNotes.Event event(Object event) {
            return event(event, (Double) a.invoke(sampleStart, event), (Double) a.invoke(sampleEnd, event));
        }

        SamplerNotes.Event event(Object event, double from, double to) {
            double start = (Double) a.invoke(this.start, event);
            if (!Double.isFinite(start) || !Double.isFinite(from) || !Double.isFinite(to) || from == to)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Audio event has a zero or non-finite sample span and cannot be sliced to Sampler.");
            if (from < 0 || to < 0)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Audio event has a negative sample offset and cannot be sliced to Sampler.");
            Object warpMap = clips.warpMap(event);
            List<?> anchors = warpMap == null ? null : (List<?>) a.invoke(points, warpMap);
            if (anchors == null || anchors.size() < LINEAR)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Audio event warp map has fewer than " + LINEAR + " anchors ("
                                + (anchors == null ? 0 : anchors.size())
                                + ") and cannot be sliced to Sampler.");
            if (anchors.size() == LINEAR) {
                double len = (Double) a.invoke(length, event);
                if (!(len > 0 && Double.isFinite(len)))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE,
                            "Audio event has a zero or non-finite beat length and cannot be sliced to Sampler.");
                return SamplerNotes.Event.linear(start, len, from, to);
            }
            double[] seconds = new double[anchors.size()], beats = new double[anchors.size()];
            Method sampleTime = time.get(() -> a.exactMethod("audio.warpPoint.sampleTime", double.class, false));
            for (int i = 0; i < seconds.length; i++) {
                seconds[i] = (Double) a.invoke(sampleTime, anchors.get(i));
                beats[i] = (Double) a.invoke(this.start, anchors.get(i));
            }
            if (!SamplerNotes.Event.validAnchors(seconds, beats))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Audio event warp map has zero-span or non-monotonic anchors and cannot be sliced to Sampler.");
            return new SamplerNotes.Event(start, from, seconds, beats);
        }

        /** The slices of the sliced sample the Sampler holds, with their keys. */
        List<SamplerNotes.Slice> slices(Object device) {
            Object resource = samplers.resource(samplers.sampler(device));
            List<SamplerNotes.Slice> out = new ArrayList<>();
            for (Object each : samplers.slices(resource))
                out.add(new SamplerNotes.Slice(
                        (Double) a.invoke(sliceStart, each), (Double) a.invoke(sliceEnd, each), (Integer)
                                a.invoke(key, resource, each)));
            return out;
        }
    }

    /** The sliced Sampler bindings, bound on first use. */
    Sampling sampling() {
        return sampling.get(Sampling::new);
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

    /** The native objects a made sliced Sampler's note clip is placed with. */
    private static final class Placing {
        final Object project, device, track, source;

        Placing(Object project, Object device, Object track, Object source) {
            this.project = project;
            this.device = device;
            this.track = track;
            this.source = source;
        }
    }

    @Override
    public ClipSlicer.Sampled sampler(
            AudioClipWrite.Clip target, Runnable check, ClipSlicer.Shape admit, JsonObject slicing) {
        Sampling b = sampling();
        NativeAudioClip.Located at = clips.locate(target, check);
        List<Object> events = at.audio ? clips.events(at.clip) : List.of();
        List<String> before = tracks.ids(at.project);
        at.guard.run();
        Object event = null;
        double sampleStart = 0, sampleEnd = 0;
        SamplerNotes.Event played = null;
        if (at.audio && events.size() == 1) {
            event = events.get(0);
            sampleStart = (Double) a.invoke(b.sampleStart, event);
            sampleEnd = (Double) a.invoke(b.sampleEnd, event);
            played = b.event(event, sampleStart, sampleEnd);
            if (slicing != null) b.samplers.requireSlicing();
            at.guard.run();
        }
        admit.admit(at.audio, events.size());
        Object source = a.construct(target.arrangerRef != null ? arrangerSource : launcherSource, at.clip);
        Object[] made = new Object[2];
        SlicingSettings[] asked = new SlicingSettings[1];
        Object audioEvent = event;
        double from = sampleStart, to = sampleEnd;
        b.notes.transaction(at.project, Sampling.LABEL, () -> {
            made[0] = a.invoke(b.sampler, null, a.invoke(b.file, audioEvent), from, to, false);
            made[1] = a.invoke(b.track, tracks.root(at.project), b.instrument);
            a.invoke(b.add, tracks.root(at.project), made[1]);
            a.invoke(b.insert, a.invoke(b.devices, made[1]), made[0], 0, false, null);
            a.invoke(b.slice, null, made[0]);
            if (slicing == null) return;
            Object sliced = b.samplers.resource(b.samplers.sampler(made[0]));
            SlicingSettings initial = b.samplers.slicing(sliced).settings;
            asked[0] = initial.with(slicing);
            b.samplers.slicing(sliced, initial, asked[0]);
        });
        return new ClipSlicer.Sampled(
                TrackFactories.added(before, tracks.ids(at.project)),
                (String) a.invoke(b.name, made[0]),
                played,
                asked[0],
                slicing == null ? null : b.samplers.slicing(b.samplers.resource(b.samplers.sampler(made[0]))).settings,
                new Placing(at.project, made[0], made[1], source));
    }

    @Override
    public List<SamplerNotes.Slice> slices(ClipSlicer.Sampled made) {
        return sampling().slices(((Placing) made.handle).device);
    }

    @Override
    public void place(ClipSlicer.Sampled made, List<Note> notes) {
        Sampling b = sampling();
        Placing at = (Placing) made.handle;
        b.notes.transaction(at.project, Sampling.NOTES_LABEL, () -> {
            double from = (Double) a.invoke(b.from, at.source);
            Object clip = a.invoke(b.clip, null, from, (Double) a.invoke(b.to, at.source) - from);
            for (Note note : notes) b.notes.add(clip, note);
            a.invoke(b.place, at.source, clip, at.track);
        });
    }
}
