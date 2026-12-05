package dev.bitwigagent.grid;

import java.util.concurrent.TimeUnit;
import java.util.function.LongSupplier;

final class GridDeadline {
    private static final long NEXT_ENTRY_MARGIN_NANOS = TimeUnit.MILLISECONDS.toNanos(1500);
    private static final int SLOWEST_ENTRY_FACTOR = 2;

    private GridDeadline() {}

    static boolean tooLate(LongSupplier timeLeft, long slowestNanos) {
        return timeLeft.getAsLong() < Math.max(NEXT_ENTRY_MARGIN_NANOS, SLOWEST_ENTRY_FACTOR * slowestNanos);
    }
}
