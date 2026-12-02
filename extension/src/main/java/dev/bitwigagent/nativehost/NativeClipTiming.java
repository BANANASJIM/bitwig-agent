package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;

/** Exact getters for a clip event's play and loop timing. */
final class NativeClipTiming {
    final Method timing, playStart, playStop, loop, loopEnabled, position, duration, doubleGet, boolGet;
    private final NativeHost.Access a;

    /** A clip's timing in content beats: where it starts and stops playing, and its loop. */
    static final class Read {
        final double playStart, playStop, loopStart, loopLength;
        final boolean loopEnabled;

        private Read(double playStart, double playStop, boolean loopEnabled, double loopStart, double loopLength) {
            this.playStart = playStart;
            this.playStop = playStop;
            this.loopEnabled = loopEnabled;
            this.loopStart = loopStart;
            this.loopLength = loopLength;
        }
    }

    NativeClipTiming(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        Class<?> number = a.type("model.floatProperty"), bool = a.type("model.booleanProperty");
        timing = a.exactMethod("clip.timed.timing", a.type("clip.timing"), false);
        playStart = a.exactMethod("clip.playRange.start", a.type("clip.playStart"), false);
        playStop = a.exactMethod("clip.playRange.stop", a.type("clip.playStop"), false);
        loop = a.exactMethod("clip.loopSettings.range", a.type("time.range"), false);
        loopEnabled = a.exactMethod("clip.loopSettings.enabled", bool, false);
        position = a.exactMethod("time.positioned.position", number, false);
        duration = a.exactMethod("time.sized.duration", number, false);
        doubleGet = a.exactMethod("model.floatProperty.get", double.class, false);
        boolGet = a.exactMethod("model.booleanProperty.get", boolean.class, false);
    }

    /** The timing of {@code clip}, a clip event. */
    Read read(Object clip) {
        Object t = a.invoke(timing, clip), range = a.invoke(loop, t);
        return new Read(
                value(a.invoke(position, a.invoke(playStart, t))),
                value(a.invoke(position, a.invoke(playStop, t))),
                (Boolean) a.invoke(boolGet, a.invoke(loopEnabled, t)),
                value(a.invoke(position, range)),
                value(a.invoke(duration, range)));
    }

    private double value(Object property) {
        return (Double) a.invoke(doubleGet, property);
    }
}
