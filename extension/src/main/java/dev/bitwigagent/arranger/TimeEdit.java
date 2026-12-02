package dev.bitwigagent.arranger;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.util.*;

/**
 * What one arranger Time menu command leaves on a clip lane, by the clips' starts, lengths and names: Insert Silence
 * moves the clips from the range start on later by the range length; Remove Time deletes the clips inside the range and
 * moves later ones earlier; Duplicate Time copies the clips inside the range to its end and moves later ones later. A
 * clip that crosses an edge the command cuts at would be cut (and readback could not tell), so it is refused before
 * anything changes.
 */
public final class TimeEdit {
    static final double EPS = ArrangerNotes.EPS;

    /** One clip on a lane, as arranger.list reads it. */
    static final class Span {
        final double start, length;
        final String name;

        Span(double start, double length, String name) {
            this.start = start;
            this.length = length;
            this.name = name;
        }

        static Span of(JsonObject row) {
            return new Span(
                    row.get("start").getAsDouble(),
                    row.get("length").getAsDouble(),
                    row.get("name").getAsString());
        }

        double end() {
            return start + length;
        }

        Span at(double start) {
            return new Span(start, length, name);
        }

        boolean same(Span other) {
            return Math.abs(start - other.start) <= EPS
                    && Math.abs(length - other.length) <= EPS
                    && name.equals(other.name);
        }
    }

    private static final Comparator<Span> ORDER = Comparator.comparingDouble((Span s) -> s.start)
            .thenComparing(s -> s.name)
            .thenComparingDouble(s -> s.length);

    private TimeEdit() {}

    /** The lane's clips after {@code op} over [start, end); refuses a clip crossing an edge the command cuts at. */
    static List<Span> expected(String op, List<Span> lane, double start, double end) {
        double length = end - start;
        boolean insert = op.equals("insertSilence");
        List<Span> out = new ArrayList<>();
        for (Span clip : lane) {
            crossing(clip.name, clip.start, clip.end(), start);
            if (!insert) crossing(clip.name, clip.start, clip.end(), end);
            if (clip.start >= (insert ? start : end) - EPS)
                out.add(clip.at(clip.start + (op.equals("remove") ? -length : length)));
            else if (clip.start < start - EPS) out.add(clip);
            else if (op.equals("duplicate")) {
                out.add(clip);
                out.add(clip.at(clip.start + length));
            }
        }
        out.sort(ORDER);
        return out;
    }

    /** Refuses the arranger clip {@code name} over {@code start}..{@code end} when it crosses {@code edge}. */
    public static void crossing(String name, double start, double end, double edge) {
        if (start < edge - EPS && end > edge + EPS)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "Arranger clip " + name + " (" + start + ".." + end + ") crosses " + edge
                            + "; split it there first (clips.split). Nothing was changed.");
    }

    /** Whether {@code lane} holds exactly the {@code expected} clips, in any order. */
    static boolean matches(List<Span> expected, List<Span> lane) {
        if (expected.size() != lane.size()) return false;
        List<Span> now = new ArrayList<>(lane);
        now.sort(ORDER);
        for (int i = 0; i < now.size(); i++) if (!now.get(i).same(expected.get(i))) return false;
        return true;
    }
}
