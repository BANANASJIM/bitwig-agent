package dev.bitwigagent.nativehost;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipPitch;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * Exact bindings for the Pitch expression of an audio clip's events, with no selection (6.1.10 static analysis).
 * Bitwig's Transpose on an audio pattern makes sure each event has a Pitch curve with a point ({@code
 * note.expressionEdits.ensurePoint(event, TRANSPOSE, null)}: an empty curve gets one point at the curve's value, 0),
 * then adds the semitones to every point of the curve ({@code note.expressions.lane(TRANSPOSE, false)} of {@code
 * audio.event.expressions}, its {@code note.expressionCurve.points}, each point's {@code note.expressionPoint.value}
 * and {@code note.expressionPoint.setValue}), clamped to -96..96 semitones; the same calls run here with any shift,
 * inside {@code project.begin(label, false)} / {@code project.end(false)}. An event's stretch mode is {@code
 * audio.event.stretchMode}, read for the result.
 */
public final class NativeClipPitchAccess implements ClipPitch.Access {
    private static final String LABEL = "Shift Pitch", TRANSPOSE = "TRANSPOSE";

    private final NativeHost.Access a;
    private final NativeAudioClip clips;
    private final LazyBinding<Bindings> bindings = new LazyBinding<>("Exact audio pitch bindings unavailable: ");

    NativeClipPitchAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        clips = new NativeAudioClip(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    Bindings bindings() {
        return bindings.get(Bindings::new);
    }

    final class Bindings {
        final Class<?> curve;
        final NativeExpressionKinds kinds = new NativeExpressionKinds(a, List.of(TRANSPOSE));
        final Method expressions, lane, points, value, setValue, ensure, stretchMode, begin, end;

        Bindings() throws ReflectiveOperationException {
            Class<?> owner = a.type("note.expressionOwner");
            if (!owner.isAssignableFrom(a.type("audio.event")))
                throw new NoSuchMethodException("The native audio event is not an expression owner.");
            curve = a.type("note.expressionCurve");
            clips.model();
            expressions = a.exactMethod("audio.event.expressions", a.type("audio.eventExpressions"), false);
            lane = a.exactMethod(
                    "note.expressions.lane", a.type("note.expressionLane"), false, kinds.type, boolean.class);
            points = a.exactMethod("note.expressionCurve.points", List.class, false);
            value = a.exactMethod("note.expressionPoint.value", double.class, false);
            setValue = a.exactMethod("note.expressionPoint.setValue", void.class, false, double.class);
            ensure = a.exactMethod(
                    "note.expressionEdits.ensurePoint",
                    void.class,
                    true,
                    owner,
                    kinds.type,
                    a.type("note.editorSelection"));
            stretchMode = a.exactMethod("audio.event.stretchMode", a.type("audio.stretchMode"), false);
            begin = a.exactMethod("project.begin", void.class, false, String.class, boolean.class);
            end = a.exactMethod("project.end", void.class, false, boolean.class);
        }

        /** The points of the event's Pitch curve; none when it has no curve. */
        List<?> points(Object event) {
            Object of = a.invoke(lane, a.invoke(expressions, event), kinds.of(TRANSPOSE), false);
            if (of == null) return List.of();
            if (!curve.isInstance(of))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "An audio event's Pitch is not a point curve.");
            return (List<?>) a.invoke(points, of);
        }

        List<ClipPitch.Event> read(Object clip) {
            List<ClipPitch.Event> out = new ArrayList<>();
            for (Object event : clips.events(clip)) {
                List<?> list = points(event);
                double[] pitch = new double[list.size()];
                for (int i = 0; i < pitch.length; i++) pitch[i] = (Double) a.invoke(value, list.get(i));
                out.add(new ClipPitch.Event(((Enum<?>) a.invoke(stretchMode, event)).name(), pitch));
            }
            return out;
        }

        void shift(Object event, double semitones) {
            a.invoke(ensure, null, event, kinds.of(TRANSPOSE), null);
            for (Object point : points(event)) a.invoke(setValue, point, (Double) a.invoke(value, point) + semitones);
        }
    }

    @Override
    public ClipPitch.Shifted shift(
            AudioClipWrite.Clip target, double semitones, Runnable check, ClipPitch.Admit admit) {
        Bindings b = bindings();
        NativeAudioClip.Located at = clips.locate(target, check);
        List<ClipPitch.Event> before = at.audio ? b.read(at.clip) : null;
        at.guard.run();
        admit.admit(before);
        a.invoke(b.begin, at.project, LABEL, false);
        try {
            for (Object event : clips.events(at.clip)) b.shift(event, semitones);
        } finally {
            a.invoke(b.end, at.project, false);
        }
        at.guard.run();
        return new ClipPitch.Shifted(before, b.read(at.clip));
    }
}
