package dev.bitwigagent.launcher;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonPrimitive;
import java.util.ArrayList;
import java.util.List;

/**
 * What Bitwig's audio clip commands do to an audio event, as read back natively (6.1.7 probe): Reverse swaps the
 * event's sample start and end; a gain command multiplies every value of the event's gain curve by 10^(dB/60) (a
 * value is the cube root of the linear amplitude), clamped to 0..2 (+18.06 dB), after giving an empty curve one point
 * at 1 (0 dB).
 */
public final class AudioReadback {
    /** Bitwig's largest gain curve value. */
    static final double MAX_GAIN = 2;

    /** The curve's unity value, the one an empty curve gets before a gain command scales it. */
    private static final double UNITY = 1;

    /** Two curve values within rounding of each other. */
    private static final double EPS = 1e-9;

    /**
     * Two sample positions within single precision of each other, per second from the first on: 6.2 Beta 3 computes the
     * end of a 2 s event it reverses as 2.00000017.
     */
    private static final double POSITION_EPS = 1e-6;

    private AudioReadback() {}

    /** Whether every event of {@code now} has the sample range of the same event of {@code before}, swapped, within rounding. */
    public static boolean reversed(List<double[]> before, List<double[]> now) {
        if (before.size() != now.size()) return false;
        for (int i = 0; i < now.size(); i++) {
            double b0 = before.get(i)[0], b1 = before.get(i)[1];
            double n0 = now.get(i)[0], n1 = now.get(i)[1];
            if ((b0 != b1 && Double.compare(n0, n1) != Double.compare(b1, b0))
                    || !samePosition(n0, b1)
                    || !samePosition(n1, b0)) return false;
        }
        return true;
    }

    private static boolean samePosition(double a, double b) {
        return Math.abs(a - b) <= POSITION_EPS * Math.max(1, Math.abs(b));
    }

    /** Every event's gain curve after the gain commands of {@code steps} dB each, applied in order. */
    static List<double[]> gained(List<double[]> curves, int[] steps) {
        List<double[]> out = new ArrayList<>();
        for (double[] curve : curves) {
            double[] values = curve.length == 0 ? new double[] {UNITY} : curve.clone();
            for (int db : steps)
                for (int i = 0; i < values.length; i++)
                    values[i] = Math.min(MAX_GAIN, values[i] * Math.pow(10, db / 60.0));
            out.add(values);
        }
        return out;
    }

    /** Whether two lists of gain curves hold the same values, within rounding. */
    static boolean close(List<double[]> a, List<double[]> b) {
        if (a.size() != b.size()) return false;
        for (int i = 0; i < a.size(); i++) {
            if (a.get(i).length != b.get(i).length) return false;
            for (int j = 0; j < a.get(i).length; j++) if (Math.abs(a.get(i)[j] - b.get(i)[j]) > EPS) return false;
        }
        return true;
    }

    /**
     * Every value of every curve in dB, to two decimals: an empty curve is 0 dB, a value of 0 (silence) is null.
     */
    static JsonArray decibels(List<double[]> curves) {
        JsonArray out = new JsonArray();
        for (double[] curve : curves)
            for (double value : curve.length == 0 ? new double[] {UNITY} : curve)
                out.add(
                        value > 0
                                ? new JsonPrimitive(Math.round(6000 * Math.log10(value)) / 100.0)
                                : JsonNull.INSTANCE);
        return out;
    }
}
