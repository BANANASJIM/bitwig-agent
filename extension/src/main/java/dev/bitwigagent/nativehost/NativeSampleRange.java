package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;

/**
 * The part of its sample an audio event plays, from start to end, so a reversed event's end is before its start.
 * Through 6.1.10 Reverse swaps {@code audio.event.sampleStart} and {@code audio.event.sampleEnd}. 6.2 has a flag for it
 * ({@code audio.event.reversed}) and leaves the two as they are in an unstretched event (6.2 Beta 3, natively), so with
 * that key in the table the flag decides the direction.
 */
final class NativeSampleRange {
    private static final String REVERSED = "audio.event.reversed";
    private final NativeHost.Access a;
    private final Method start, end, reversed;

    NativeSampleRange(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        start = a.exactMethod("audio.event.sampleStart", double.class, false);
        end = a.exactMethod("audio.event.sampleEnd", double.class, false);
        reversed = a.lists(REVERSED) ? a.exactMethod(REVERSED, boolean.class, false) : null;
    }

    double[] of(Object event) {
        double from = (Double) a.invoke(start, event), to = (Double) a.invoke(end, event);
        if (reversed == null) return new double[] {from, to};
        double low = Math.min(from, to), high = Math.max(from, to);
        return Boolean.TRUE.equals(a.invoke(reversed, event)) ? new double[] {high, low} : new double[] {low, high};
    }
}
