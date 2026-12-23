package dev.bitwigagent.launcher;

import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import org.junit.jupiter.api.Test;

/** When two reads of an audio clip's sample ranges show a reverse. */
public final class AudioReadbackTest {
    @Test
    void aReverseSwapsEveryRangeWithinRounding() {
        assertTrue(reversed(new double[] {0, 2}, new double[] {2, 0}));
        assertTrue(reversed(new double[] {0, 2}, new double[] {2.00000017339533, 0}), "as 6.2 Beta 3 reads it back");
        assertTrue(reversed(new double[] {0, 600}, new double[] {600.0001, 0}), "rounding grows with the position");
    }

    @Test
    void anythingElseIsNotAReverse() {
        assertFalse(reversed(new double[] {0, 2}, new double[] {0, 2}));
        assertFalse(reversed(new double[] {0, 2}, new double[] {2.001, 0}));
        assertFalse(reversed(new double[] {0, 2}, new double[] {2, 0.00001}));
        assertFalse(reversed(new double[] {600, 600.0005}, new double[] {600, 600.0005}));
        assertTrue(reversed(new double[] {600, 600.0005}, new double[] {600.0005, 600}));
        assertTrue(reversed(new double[] {600, 600}, new double[] {600, 600}));
        assertFalse(AudioReadback.reversed(List.of(new double[] {0, 2}), List.of()));
    }

    private static boolean reversed(double[] before, double[] now) {
        return AudioReadback.reversed(List.of(before), List.of(now));
    }
}
