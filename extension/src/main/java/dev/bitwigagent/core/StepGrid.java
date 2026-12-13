package dev.bitwigagent.core;

/** The normalized positions a stepped parameter can hold, ascending. */
public final class StepGrid {
    private StepGrid() {}

    /** The positions of an integer range: {@code max - min + 1} of them, evenly spaced from 0 to 1; null for fewer than two. */
    public static double[] evenly(int min, int max) {
        if (max <= min) return null;
        double[] grid = new double[max - min + 1];
        for (int i = 0; i < grid.length; i++) grid[i] = i / (double) (grid.length - 1);
        return grid;
    }

    /** The position closest to {@code x}; the lower one when two are equally close. */
    public static double nearest(double[] grid, double x) {
        double best = grid[0];
        for (double position : grid) if (Math.abs(position - x) < Math.abs(best - x)) best = position;
        return best;
    }
}
