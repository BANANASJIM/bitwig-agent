package dev.bitwigagent.core;

import com.bitwig.extension.controller.api.ColorValue;
import com.bitwig.extension.controller.api.SettableColorValue;
import java.util.Locale;

/** "#rrggbb" colors over the host's float color values. */
public final class HexColor {
    private HexColor() {}

    /** The host's color as "#rrggbb", each channel rounded to its nearest 8-bit step. */
    public static String of(ColorValue color) {
        return String.format(
                Locale.ROOT,
                "#%02x%02x%02x",
                Math.round(color.red() * 255),
                Math.round(color.green() * 255),
                Math.round(color.blue() * 255));
    }

    public static void set(SettableColorValue color, String hex) {
        color.set(channel(hex, 1) / 255f, channel(hex, 3) / 255f, channel(hex, 5) / 255f);
    }

    /**
     * Whether two "#rrggbb" colors differ by at most one 8-bit step per channel: the host stores floats and snaps some
     * colors by one step (natively, #ff8800 reads back #fe8800).
     */
    public static boolean withinOneStep(String a, String b) {
        for (int at = 1; at < 7; at += 2) if (Math.abs(channel(a, at) - channel(b, at)) > 1) return false;
        return true;
    }

    private static int channel(String hex, int at) {
        return Integer.parseInt(hex.substring(at, at + 2), 16);
    }
}
