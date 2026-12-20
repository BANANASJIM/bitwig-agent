package dev.bitwigagent.automation;

import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.core.Errors;
import java.util.ArrayList;
import java.util.List;
import java.util.function.DoubleUnaryOperator;

final class AutomationShift {
    private AutomationShift() {}

    static List<Point> listed(List<Point> lane, double start, double end, DoubleUnaryOperator map) {
        List<Point> inside = lane.stream()
                .filter(p -> AutomationLane.inRange(p.beat, new double[] {start, end}))
                .collect(java.util.stream.Collectors.toList());
        boolean startOnPoint = !inside.isEmpty() && inside.get(0).beat == start,
                endOnPoint = !inside.isEmpty() && inside.get(inside.size() - 1).beat == end;
        double[] moved =
                inside.stream().mapToDouble(p -> map.applyAsDouble(p.value)).toArray();
        List<Point> out = new ArrayList<>();
        double left = valueAt(lane, start);
        double first = startOnPoint ? moved[0] : map.applyAsDouble(left);
        if (start > 0 && first != left) out.add(edge(start, left, true, 0));
        if (!startOnPoint) out.add(edge(start, first, crossing(lane, start)));
        for (int i = 0; i < moved.length; i++) {
            Point point = inside.get(i);
            out.add(Point.written(point.beat, moved[i], point.linear, point.curve, point.spread, 0, false));
        }
        double right = valueAt(lane, end);
        if (endOnPoint) {
            Point last = inside.get(inside.size() - 1);
            if (moved[moved.length - 1] != last.value)
                out.add(Point.written(end, last.value, last.linear, last.curve, last.spread, 0, false));
        } else {
            Point shape = crossing(lane, end);
            double last = map.applyAsDouble(right);
            out.add(edge(end, last, shape));
            if (last != right) out.add(edge(end, right, shape));
        }
        return ordered(out);
    }

    private static Point edge(double beat, double value, boolean linear, double curve) {
        return Point.written(beat, value, linear, curve, 0, 0, false);
    }

    private static Point edge(double beat, double value, Point shape) {
        return edge(beat, value, shape.linear, shape.curve);
    }

    private static List<Point> ordered(List<Point> points) {
        List<Point> out = new ArrayList<>(points.size());
        for (Point point : points) {
            Point before = out.isEmpty() ? null : out.get(out.size() - 1);
            out.add(point.at(before != null && before.beat == point.beat ? before.ordinal + 1 : 0));
        }
        return out;
    }

    private static Point before(List<Point> lane, double beat) {
        Point out = null;
        for (Point point : lane) if (point.beat < beat) out = point;
        return out;
    }

    private static Point after(List<Point> lane, double beat) {
        for (Point point : lane) if (point.beat >= beat) return point;
        return null;
    }

    private static Point crossing(List<Point> lane, double beat) {
        Point before = before(lane, beat);
        return before == null ? Point.written(beat, 0, true, 0, 0, 0, false) : before;
    }

    private static double valueAt(List<Point> lane, double beat) {
        Point before = before(lane, beat), after = after(lane, beat);
        if (before == null) return after.value;
        if (!before.linear || after == null) return before.value;
        if (after.beat == beat) return after.value;
        if (before.curve != 0)
            throw Errors.invalid("Beat " + beat + " falls inside a curved segment between beats " + before.beat
                    + " and " + after.beat + ", which cannot be split exactly: move the range edge onto a point or"
                    + " into a straight or hold segment.");
        return before.value + (after.value - before.value) * (beat - before.beat) / (after.beat - before.beat);
    }
}
