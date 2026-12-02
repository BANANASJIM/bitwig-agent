package dev.bitwigagent.arranger;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The split readback check on plain spans. */
final class SplitReadbackTest {
    private static double[] span(double from, double to) {
        return new double[] {from, to};
    }

    @Test
    void eachPartIsFoundByItsEdgesWhateverTheLaneOrder() {
        List<double[]> spans = List.of(span(20, 24), span(10.5, 12), span(8, 9), span(9, 10.5));
        assertArrayEquals(new int[] {2, 3, 1}, SplitReadback.parts(spans, 2, 8, 12, new double[] {9, 10.5}));
        assertArrayEquals(
                new int[] {0, 1},
                SplitReadback.parts(List.of(span(8, 10 + 1e-7), span(10, 12)), 1, 8, 12, new double[] {10}));
    }

    @Test
    void aMissingPartOrAnotherClipCountIsUnknown() {
        assertTrue(assertThrows(
                        RpcException.class,
                        () -> SplitReadback.parts(List.of(span(8, 12)), 1, 8, 12, new double[] {10}))
                .unknown);
        assertTrue(assertThrows(
                        RpcException.class,
                        () -> SplitReadback.parts(
                                List.of(span(8, 10), span(10, 11), span(11, 12)), 1, 8, 12, new double[] {10}))
                .unknown);
        assertTrue(assertThrows(
                        RpcException.class,
                        () -> SplitReadback.parts(List.of(span(8, 10), span(10, 12)), 2, 8, 12, new double[] {10}))
                .unknown);
    }
}
