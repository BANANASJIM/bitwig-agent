package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

/** An audio event's sample range with and without the host's reversed flag, on a stand-in host jar. */
public final class NativeSampleRangeTest {
    @Test
    void withoutAFlagTheRangeIsStartAndEndAsStored() throws Exception {
        host().run(access -> {
            assertArrayEquals(new double[] {1, 3}, range(access, 1, 3, true));
            assertArrayEquals(new double[] {3, 1}, range(access, 3, 1, false));
        });
    }

    @Test
    void theFlagDecidesTheDirectionWhereTheHostHasOne() throws Exception {
        host().member("audio.event.reversed", "audio.event", "reversed").run(access -> {
            assertArrayEquals(new double[] {1, 3}, range(access, 1, 3, false));
            assertArrayEquals(new double[] {3, 1}, range(access, 1, 3, true));
            assertArrayEquals(new double[] {3, 1}, range(access, 3, 1, true));
        });
    }

    private static StandInHost host() {
        return new StandInHost()
                .type("audio.event", Event.class)
                .member("audio.event.sampleStart", "audio.event", "start")
                .member("audio.event.sampleEnd", "audio.event", "end");
    }

    private static double[] range(NativeHost.Access access, double start, double end, boolean reversed)
            throws Exception {
        Object event = access.exactConstructor("audio.event", double.class, double.class, boolean.class)
                .newInstance(start, end, reversed);
        return new NativeSampleRange(access).of(event);
    }

    public static final class Event {
        private final double start, end;
        private final boolean reversed;

        public Event(double start, double end, boolean reversed) {
            this.start = start;
            this.end = end;
            this.reversed = reversed;
        }

        public double start() {
            return start;
        }

        public double end() {
            return end;
        }

        public boolean reversed() {
            return reversed;
        }
    }
}
