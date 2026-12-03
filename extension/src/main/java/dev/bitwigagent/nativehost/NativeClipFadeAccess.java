package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipFades;
import java.lang.reflect.Method;

/**
 * Exact bindings for an audio clip's clip-level fades with no selection (6.1.7 static analysis, checked natively on
 * 6.1.7 and 6.1.4). Launcher and arranger audio clips are the one concrete subclass of {@code clip.audio}, which holds
 * the fade in and fade out: a length in beats (0: no fade; stored on the note grid), a curve ({@code fade.shape}, whose
 * host constants are named {@code SLOPE} and {@code S_CURVE}) and a level, the linear gain at the fade's midpoint (1 by
 * default, shown as 0.0 dB in the Inspector; 0.5 shows -6.0 dB, 4 shows +12.0 dB, 0 shows -Inf dB). Each field has a
 * plain getter and a public final setter that ends in the undo-recording setter; the setters run inside {@code
 * project.begin(label, false)} / {@code project.end(false)}, so the transaction manager reports one Undo step (one Undo
 * reverted a write of four fields). The clip's length ({@code event.enduring.length}) bounds the fades. The curve
 * exponents the host keeps beside them are derived and never written.
 */
public final class NativeClipFadeAccess implements ClipFades.Access {
    private static final String LABEL = "Set Clip Fades";

    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final LazyBinding<Bindings> bindings = new LazyBinding<>("Exact clip fade bindings unavailable: ");

    NativeClipFadeAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** One side's getters and setters: length, shape and level. */
    private final class Side {
        final Class<?> shapeType;
        final Method length, setLength, shape, setShape, level, setLevel;

        Side(String side, Class<?> shapeType) throws ReflectiveOperationException {
            this.shapeType = shapeType;
            length = a.exactMethod("clip.audio.fade" + side + "Length", double.class, false);
            setLength = a.exactMethod("clip.audio.setFade" + side + "Length", void.class, false, double.class);
            shape = a.exactMethod("clip.audio.fade" + side + "Shape", shapeType, false);
            setShape = a.exactMethod("clip.audio.setFade" + side + "Shape", void.class, false, shapeType);
            level = a.exactMethod("clip.audio.fade" + side + "Level", double.class, false);
            setLevel = a.exactMethod("clip.audio.setFade" + side + "Level", void.class, false, double.class);
        }

        ClipFades.Fade read(Object clip) {
            return new ClipFades.Fade(
                    (Double) a.invoke(length, clip),
                    ClipFades.Shape.valueOf(((Enum<?>) a.invoke(shape, clip)).name()),
                    (Double) a.invoke(level, clip));
        }

        void write(Object clip, ClipFades.Fade patch) {
            if (patch == null) return;
            if (patch.length != null) a.invoke(setLength, clip, patch.length);
            if (patch.shape != null) a.invoke(setShape, clip, constant(shapeType, patch.shape.name()));
            if (patch.level != null) a.invoke(setLevel, clip, patch.level);
        }
    }

    @SuppressWarnings({"unchecked", "rawtypes"}) // the host enum class is only known by reflection
    private static Object constant(Class<?> type, String name) {
        return Enum.valueOf((Class) type, name);
    }

    private final class Bindings {
        final Side in, out;
        final Method length, begin, end;

        Bindings() throws ReflectiveOperationException {
            Class<?> shapeType = a.type("fade.shape");
            in = new Side("In", shapeType);
            out = new Side("Out", shapeType);
            length = a.exactMethod("event.enduring.length", double.class, false);
            begin = a.exactMethod("project.begin", void.class, false, String.class, boolean.class);
            end = a.exactMethod("project.end", void.class, false, boolean.class);
        }

        ClipFades.Fades read(Object clip) {
            return new ClipFades.Fades(in.read(clip), out.read(clip));
        }
    }

    @Override
    public ClipFades.Faded set(
            AudioClipWrite.Clip target, ClipFades.Fades patch, Runnable check, ClipFades.Admit admit) {
        Bindings b = bindings.get(Bindings::new);
        NativeAudioClip.Located at = clips.locate(target, check);
        ClipFades.Observed before =
                at.audio ? new ClipFades.Observed(b.read(at.clip), (Double) a.invoke(b.length, at.clip)) : null;
        at.guard.run();
        if (!admit.admit(before)) return new ClipFades.Faded(before, before.fades);
        a.invoke(b.begin, at.project, LABEL, false);
        try {
            b.in.write(at.clip, patch.in);
            b.out.write(at.clip, patch.out);
        } finally {
            a.invoke(b.end, at.project, false);
        }
        at.guard.run();
        return new ClipFades.Faded(before, b.read(at.clip));
    }
}
