package dev.bitwigagent.device;

import dev.bitwigagent.core.Errors;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** The host-free rules of one slice edit: the slice starts it must leave, from the starts before it. */
final class SliceEdit {
    /**
     * How far before the requested time Bitwig's insert manual slice starts the new slice, in seconds (6.1.7 native
     * probe: 0.1 became 0.09995, 0.3123 became 0.31225). The new slice's sample zone is empty, and setting its end to
     * its start pushes the start back by the minimum zone length (6.1.7 {@code KUZ}: 5.0E-5); a moved slice keeps its
     * length and lands exactly where asked.
     */
    static final double INSERT_LEAD = 5.0E-5;

    enum Op {
        INSERT,
        MOVE,
        DELETE
    }

    final Op op;
    /** The slice moved or deleted, an index of the starts before the edit; -1 for an insert. */
    final int index;
    /** The requested start of the new or moved slice; NaN for a delete. */
    final double start;

    SliceEdit(Op op, int index, double start) {
        this.op = op;
        this.index = index;
        this.start = start;
    }

    /**
     * Move and delete take any slice, computed or manual, in any slicing mode, as Bitwig 6.1 allows ("slices can be
     * adjusted, created and deleted by hand in every mode"): the 6.1.7 and 6.1.4 native E2E moved computed slice 4 in
     * Divisions mode, and a 6.1.7 probe deleted a computed slice there, each read back as asked, so the slice starts
     * read back are the whole proof and neither {@code manual} nor the mode is checked.
     *
     * <p>The starts the edit must leave, or null when {@code before} already has them (nothing to write). A new or moved
     * slice must start inside the slicing range, {@code [rangeStart, rangeEnd)}, where no other slice starts.
     */
    List<Double> after(List<Double> before, double rangeStart, double rangeEnd) {
        List<Double> after = new ArrayList<>(before);
        if (op == Op.DELETE) {
            after.remove(index);
            return after;
        }
        if (op == Op.MOVE) {
            if (before.get(index) == start) return null;
            after.remove(index);
        } else if (before.contains(start)) return null;
        double placed = op == Op.INSERT ? start - INSERT_LEAD : start;
        if (placed < rangeStart || placed >= rangeEnd)
            throw Errors.invalid("A slice must start inside the slicing range, " + rangeStart + " to " + rangeEnd
                    + " seconds" + (op == Op.INSERT ? " (an inserted one " + INSERT_LEAD + " s before start)." : "."));
        if (after.contains(placed)) throw Errors.invalid("Another slice already starts at " + placed + ".");
        after.add(placed);
        Collections.sort(after);
        return after;
    }
}
