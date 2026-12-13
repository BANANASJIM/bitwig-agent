package dev.bitwigagent.core;

/** The normalized positions a stepped parameter can hold: evenly spaced (an integer range) or listed (options). */
public final class StepGrid {
    /** Float noise in a position or a tie, far below any host step. */
    public static final double EPSILON = 1e-9;

    private final double[] listed;
    private final long intervals;

    private StepGrid(double[] listed, long intervals) {
        this.listed = listed;
        this.intervals = intervals;
    }

    /** The integers min..max at 0..1; a single integer is the one position 0, and a range that ends before it starts is invalid. */
    public static StepGrid evenly(long min, long max) {
        if (max < min) throw Errors.invalid("The parameter's integer range " + min + ".." + max + " is empty.");
        return new StepGrid(null, max - min);
    }

    /** The listed positions, ascending and distinct. */
    public static StepGrid of(double[] ascending) {
        if (ascending.length == 0) throw Errors.notApplied(Reason.INVALID_TARGET, "The parameter lists no options.");
        return new StepGrid(ascending, 0);
    }

    /** The position closest to {@code x}; a tie goes to the lower one. */
    public double nearest(double x) {
        if (listed == null) {
            if (intervals == 0) return 0;
            long index = (long) Math.ceil(Math.min(1, Math.max(0, x)) * intervals - 0.5 - EPSILON);
            return index / (double) intervals;
        }
        for (int i = 0; i + 1 < listed.length; i++)
            if (x <= (listed[i] + listed[i + 1]) / 2 + EPSILON) return listed[i];
        return listed[listed.length - 1];
    }
}
