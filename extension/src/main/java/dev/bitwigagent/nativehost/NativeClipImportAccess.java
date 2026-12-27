package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.ClipImport;
import java.io.File;
import java.lang.reflect.Constructor;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.EnumMap;
import java.util.List;
import java.util.Map;

/**
 * Exact bindings for a file dropped into an empty launcher slot with a Stretch behavior (User Guide, Dashboard: Audio
 * Import, "modifier keys during the drag" pick another mode). The public InsertionPoint.insertFile makes the slot's
 * document insertion point, a {@code insertion.launcherClip} on the native slot with no callback, and inserts the
 * file with the copy modifier alone, so the Dashboard's Stretch behavior decides. Here the same insertion point gets
 * the copy modifier and one of the clip insertion's audio import modifiers ({@code insertion.audioImport}: stretched,
 * original speed, raw audio), the option the drop's audio import mode reads before the Dashboard default. Bitwig reads
 * the file asynchronously and fills the slot later; the caller observes that.
 *
 * <p>The readback is each audio event's stretch mode ({@code audio.event.stretchMode}), its length in beats, the
 * seconds between its sample start and end, and its tempo when its warp map is its two end anchors (60 times beats
 * over seconds; a warped event has no one tempo), as clips.stretch reads them.
 */
final class NativeClipImportAccess implements ClipImport.Access {
    /** The points of a warp map that plays its audio linearly: its two end anchors. */
    private static final int LINEAR = 2;

    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final Class<?> audioClip;
    private final Constructor<?> point;
    private final Method insertFile, with, stretchMode, length, sampleStart, sampleEnd, warpPoints;
    private final Object none, copy;
    private final Map<ClipImport.Stretch, Object> modifiers = new EnumMap<>(ClipImport.Stretch.class);

    NativeClipImportAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
        audioClip = a.type("clip.audio");
        Class<?> kind = a.type("insertion.copyKind"), set = a.type("insertion.modifiers");
        point = a.exactConstructor("insertion.launcherClip", a.type("launcher.slot"), a.type("insertion.callback"));
        insertFile = a.exactMethod(
                "insertion.point.insertFile", boolean.class, false, File.class, set, a.type("async.task"));
        with = a.exactMethod("insertion.modifiers.with", set, false, kind, boolean.class);
        none = a.exactConstant("insertion.modifiers.none", set);
        copy = a.exactConstant("insertion.copyKind.copy", kind);
        modifiers.put(ClipImport.Stretch.SYNC, a.exactConstant("insertion.audioImport.stretched", kind));
        modifiers.put(ClipImport.Stretch.NEUTRAL, a.exactConstant("insertion.audioImport.originalSpeed", kind));
        modifiers.put(ClipImport.Stretch.RAW, a.exactConstant("insertion.audioImport.raw", kind));
        stretchMode = a.exactMethod("audio.event.stretchMode", a.type("audio.stretchMode"), false);
        length = a.exactMethod("event.enduring.length", double.class, false);
        sampleStart = a.exactMethod("audio.event.sampleStart", double.class, false);
        sampleEnd = a.exactMethod("audio.event.sampleEnd", double.class, false);
        warpPoints = a.exactMethod("audio.warpMap.points", List.class, false);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public void insert(
            Object slot,
            String trackId,
            String path,
            ClipImport.Stretch stretch,
            Runnable check,
            Runnable beforeWrite) {
        NativeLauncherClip.Bound bound = clips.launcher().empty(slot, trackId, check);
        Object target = a.construct(point, bound.slot, null);
        Object chosen = a.invoke(with, a.invoke(with, none, copy, true), modifiers.get(stretch), true);
        bound.guard();
        beforeWrite.run();
        // false: no native task; the caller's readback of the slot still decides.
        a.invoke(insertFile, target, new File(path), chosen, null);
    }

    @Override
    public List<ClipImport.Event> events(Object slot, String trackId, String name, Runnable check) {
        NativeLauncherClip.Bound at = clips.launcher().clip(slot, trackId, name, check);
        if (!audioClip.isInstance(at.clip)) return null;
        List<ClipImport.Event> out = new ArrayList<>();
        for (Object event : clips.events(at.clip)) {
            double beats = (Double) a.invoke(length, event);
            double seconds = Math.abs((Double) a.invoke(sampleEnd, event) - (Double) a.invoke(sampleStart, event));
            boolean linear = ((List<?>) a.invoke(warpPoints, clips.warpMap(event))).size() == LINEAR;
            out.add(new ClipImport.Event(
                    ((Enum<?>) a.invoke(stretchMode, event)).name(),
                    beats,
                    seconds,
                    linear && seconds > 0 ? 60 * beats / seconds : null));
        }
        return out;
    }
}
