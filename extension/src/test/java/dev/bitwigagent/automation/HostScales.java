package dev.bitwigagent.automation;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.automation.AutomationLane.Values;
import dev.bitwigagent.core.DisplayScale;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.function.DoubleFunction;
import java.util.function.DoubleUnaryOperator;

enum HostScales {
    VOLUME(
            n -> n <= 0 ? Double.NEGATIVE_INFINITY : 20 * Math.log10(2 * n * n * n),
            plain -> Math.cbrt(Math.pow(10, plain / 20) / 2),
            n -> n <= 0 ? "-inf dB" : String.format(Locale.ROOT, "%.1f dB", 20 * Math.log10(2 * n * n * n))),
    FREQUENCY(n -> 20 * Math.pow(1000, n), hz -> Math.log(hz / 20) / Math.log(1000), n -> {
        double hz = 20 * Math.pow(1000, n);
        return hz < 1000
                ? String.format(Locale.ROOT, "%.0f Hz", hz)
                : String.format(Locale.ROOT, "%.2f kHz", hz / 1000);
    }),
    PERCENT(n -> 100 * n, plain -> plain / 100, n -> String.format(Locale.ROOT, "%.1f %%", 100 * n));
    private final DoubleUnaryOperator plainOf, normalizedOf;
    final DoubleFunction<String> display;

    HostScales(DoubleUnaryOperator plainOf, DoubleUnaryOperator normalizedOf, DoubleFunction<String> display) {
        this.plainOf = plainOf;
        this.normalizedOf = normalizedOf;
        this.display = display;
    }

    double normalized(String text) {
        return parse(text).normalized;
    }

    Parsed parse(String text) {
        DisplayScale.Quantity quantity = DisplayScale.quantity(text);
        if (quantity == null) return Parsed.UNPARSEABLE;
        double plain = quantity.value <= DisplayScale.MINUS_INF ? Double.NEGATIVE_INFINITY : quantity.value;
        double n = Math.max(0, Math.min(1, normalizedOf.applyAsDouble(plain)));
        return new Parsed(plain, n, plainOf.applyAsDouble(n), display.apply(n));
    }

    Observed observed(List<Point> points) {
        return new Observed(
                true, points, Map.of(), display, new JsonObject(), Values.CONTINUOUS, n -> n, this::parse, List.of());
    }

    Point at(double beat, String text) {
        return new Point(beat, normalized(text), true, 0);
    }
}
