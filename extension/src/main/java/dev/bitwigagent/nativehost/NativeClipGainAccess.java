package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipGain;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * Exact bindings for the gain of an audio clip's events, with no selection (6.1.10 static analysis). Bitwig's Gain
 * +6dB/+1dB/-1dB/-6dB commands call, for each audio event of the clip, its gain curve's change by dB ({@code
 * audio.event.expressions}, {@code audio.eventExpressions.gain}, then {@code audio.gainCurve.changeDb}): an empty curve
 * first gets one point at 1 (0 dB), then every point's value is multiplied by the cube root of the dB as a linear
 * gain and clamped to the curve's range (0..2). The same call runs here with any whole dB, inside {@code
 * project.begin(label, false)} / {@code project.end(false)}. The values are read with {@code
 * note.expressionCurve.points} and {@code note.expressionPoint.value}.
 */
public final class NativeClipGainAccess implements ClipGain.Access {
    private static final String LABEL = "Change Gain";

    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final LazyBinding<Bindings> bindings = new LazyBinding<>("Exact audio gain bindings unavailable: ");

    NativeClipGainAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    private final class Bindings {
        final Method expressions, gain, points, value, changeDb, begin, end;

        Bindings() throws ReflectiveOperationException {
            clips.model();
            Class<?> curve = a.type("audio.gainCurve");
            expressions = a.exactMethod("audio.event.expressions", a.type("audio.eventExpressions"), false);
            gain = a.exactMethod("audio.eventExpressions.gain", curve, false);
            points = a.exactMethod("note.expressionCurve.points", List.class, false);
            value = a.exactMethod("note.expressionPoint.value", double.class, false);
            changeDb = a.exactMethod("audio.gainCurve.changeDb", void.class, false, double.class);
            begin = a.exactMethod("project.begin", void.class, false, String.class, boolean.class);
            end = a.exactMethod("project.end", void.class, false, boolean.class);
        }

        Object curve(Object event) {
            return a.invoke(gain, a.invoke(expressions, event));
        }

        List<double[]> read(Object clip) {
            List<double[]> out = new ArrayList<>();
            for (Object event : clips.events(clip)) {
                List<?> list = (List<?>) a.invoke(points, curve(event));
                double[] values = new double[list.size()];
                for (int i = 0; i < values.length; i++) values[i] = (Double) a.invoke(value, list.get(i));
                out.add(values);
            }
            return out;
        }
    }

    @Override
    public ClipGain.Gained gain(AudioClipWrite.Clip target, int db, Runnable check, ClipGain.Admit admit) {
        Bindings b = bindings.get(Bindings::new);
        NativeAudioClip.Located at = clips.locate(target, check);
        List<double[]> before = at.audio ? b.read(at.clip) : null;
        at.guard.run();
        if (!admit.admit(before)) return new ClipGain.Gained(before, before);
        a.invoke(b.begin, at.project, LABEL, false);
        try {
            for (Object event : clips.events(at.clip)) a.invoke(b.changeDb, b.curve(event), (double) db);
        } finally {
            a.invoke(b.end, at.project, false);
        }
        at.guard.run();
        return new ClipGain.Gained(before, b.read(at.clip));
    }
}
