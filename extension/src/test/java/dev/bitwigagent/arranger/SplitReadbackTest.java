package dev.bitwigagent.arranger;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The split and slice-in-place readback checks on plain spans. */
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

    @Test
    void slicesAreOrderedByTimeWhenTheyCoverTheSpanEndToEnd() {
        List<double[]> spans = List.of(span(17, 18), span(16, 16.0004), span(18, 20), span(16.0004, 17));
        assertArrayEquals(new int[] {1, 3, 0, 2}, SplitReadback.tiling(spans, 16, 20));
        assertArrayEquals(new int[] {0}, SplitReadback.tiling(List.of(span(16, 20)), 16, 20));
    }

    @Test
    void aGapOrAShortCoverIsUnknown() {
        assertTrue(assertThrows(
                        RpcException.class, () -> SplitReadback.tiling(List.of(span(16, 17), span(17.5, 20)), 16, 20))
                .unknown);
        assertTrue(assertThrows(
                        RpcException.class, () -> SplitReadback.tiling(List.of(span(16, 17), span(17, 19)), 16, 20))
                .unknown);
    }

    @Test
    void epsilonSliverSlicesTileWithoutReMatching() {
        assertArrayEquals(new int[] {0, 1}, SplitReadback.tiling(List.of(span(0.0, 5e-7), span(5e-7, 4.0)), 0.0, 4.0));
        assertArrayEquals(new int[] {1, 0}, SplitReadback.tiling(List.of(span(5e-7, 4.0), span(0.0, 5e-7)), 0.0, 4.0));
        assertArrayEquals(new int[] {0, 1}, SplitReadback.tiling(List.of(span(0.0, 0.0), span(0.0, 4.0)), 0.0, 4.0));
    }
}
