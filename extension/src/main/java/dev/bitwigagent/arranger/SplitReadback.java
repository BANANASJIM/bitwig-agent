package dev.bitwigagent.arranger;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;

/**
 * What a split must read back on its lane (one more clip per point, and a clip spanning each pair of edges), and what
 * a slice in place must: clips covering the sliced clip's span end to end.
 */
public final class SplitReadback {
    private SplitReadback() {}

    /**
     * The index in {@code spans} ({start, end} of each clip on the lane after the split) of the part spanning each
     * consecutive pair of edges ({@code start}, each point of {@code at}, {@code end}); unknown when a part is missing
     * or the lane does not hold {@code before} clips plus one per point.
     */
    public static int[] parts(List<double[]> spans, int before, double start, double end, double[] at) {
        double[] edges = new double[at.length + 2];
        edges[0] = start;
        System.arraycopy(at, 0, edges, 1, at.length);
        edges[edges.length - 1] = end;
        int[] out = new int[at.length + 1];
        for (int i = 0; i < out.length; i++) {
            out[i] = spanning(spans, edges[i], edges[i + 1]);
            if (out[i] < 0)
                throw Errors.unknown(
                        Reason.READBACK_MISMATCH,
                        "No clip spans " + edges[i] + ".." + edges[i + 1] + " after the split.");
        }
        if (spans.size() != before + at.length)
            throw Errors.unknown(
                    Reason.READBACK_MISMATCH,
                    "The lane holds " + spans.size() + " clips after the split, not " + (before + at.length) + ".");
        return out;
    }

    public static int[] tiling(List<double[]> spans, double start, double end) {
        Integer[] order = new Integer[spans.size()];
        for (int i = 0; i < order.length; i++) order[i] = i;
        Arrays.sort(
                order,
                Comparator.comparingDouble((Integer i) -> spans.get(i)[0]).thenComparingDouble(i -> spans.get(i)[1]));
        int[] out = new int[spans.size()];
        double edge = start;
        for (int i = 0; i < out.length; i++) {
            int index = order[i];
            double[] span = spans.get(index);
            if (Math.abs(span[0] - edge) > ArrangerNotes.EPS)
                throw Errors.unknown(
                        Reason.READBACK_MISMATCH, "No clip starts at " + edge + " inside the sliced clip's span.");
            out[i] = index;
            edge = span[1];
        }
        if (Math.abs(edge - end) > ArrangerNotes.EPS)
            throw Errors.unknown(
                    Reason.READBACK_MISMATCH, "The slices end at " + edge + ", not at the clip's end " + end + ".");
        return out;
    }

    private static int spanning(List<double[]> spans, double from, double to) {
        for (int i = 0; i < spans.size(); i++)
            if (Math.abs(spans.get(i)[0] - from) <= ArrangerNotes.EPS
                    && Math.abs(spans.get(i)[1] - to) <= ArrangerNotes.EPS) return i;
        return -1;
    }
}
