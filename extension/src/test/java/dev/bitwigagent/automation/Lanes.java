package dev.bitwigagent.automation;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.automation.AutomationLane.Values;
import java.util.List;
import java.util.Map;
import java.util.function.DoubleFunction;
import java.util.function.DoubleUnaryOperator;

/** Observed lanes for tests: a continuous arranger lane without automation clips unless given otherwise. */
final class Lanes {
    private Lanes() {}

    static Observed observed(
            boolean exists, List<Point> points, Map<String, Parsed> parsed, DoubleFunction<String> display) {
        return observed(exists, points, parsed, display, Values.CONTINUOUS, DoubleUnaryOperator.identity());
    }

    static Observed observed(
            boolean exists,
            List<Point> points,
            Map<String, Parsed> parsed,
            DoubleFunction<String> display,
            Values values,
            DoubleUnaryOperator snap) {
        return new Observed(
                exists,
                points,
                parsed,
                display,
                new JsonObject(),
                values,
                snap,
                shown -> Parsed.UNPARSEABLE,
                List.of());
    }
}
