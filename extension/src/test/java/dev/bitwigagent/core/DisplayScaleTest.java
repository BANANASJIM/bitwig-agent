package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

/** Host-free reading of mixer display text; no claim about what Bitwig really prints beyond these shapes. */
public final class DisplayScaleTest {

    @Test
    void db() {
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-6.0 dB"), -6.0, "plain dB");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-12 dB"), -12, "integer dB");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "+3.5dB"), 3.5, "explicit plus, no space");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-0,5 dB"), -0.5, "decimal comma");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "−6.0 dB"), -6.0, "unicode minus");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-inf dB"), DisplayScale.MINUS_INF, "minus infinity");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-Inf dB"), DisplayScale.MINUS_INF, "capitalized minus infinity");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-oo dB"), DisplayScale.MINUS_INF, "double-o minus infinity");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-OO dB"), DisplayScale.MINUS_INF, "uppercase double-o");
        eq(DisplayScale.parse(DisplayScale.Kind.DB, "-∞ dB"), DisplayScale.MINUS_INF, "minus infinity symbol");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, "-oo Hz"), "double-o in another unit is not dB");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, "-oops dB"), "word starting with oo is not infinity");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, "-6.0"), "no unit is not dB");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, "loud"), "text is not understood");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, ""), "empty");
        nan(DisplayScale.parse(DisplayScale.Kind.DB, null), "null");
    }

    @Test
    void pan() {
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "25% L"), -25, "left suffix");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "L 25%"), -25, "left prefix");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "40% R"), 40, "right");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "50% left"), -50, "word left");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "Center"), 0, "center");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "C"), 0, "C");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "0.00 %"), 0, "host centre");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "-25.0 %"), -25, "host left");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "-30%"), -30, "signed percent");
        eq(DisplayScale.parse(DisplayScale.Kind.PERCENT, "100% R"), 100, "full right");
        nan(DisplayScale.parse(DisplayScale.Kind.PERCENT, "25"), "bare number is ambiguous");
        nan(DisplayScale.parse(DisplayScale.Kind.PERCENT, "25% L R"), "both sides");
        nan(DisplayScale.parse(DisplayScale.Kind.PERCENT, "left-ish"), "unknown words");
    }

    @Test
    void tolerance() {
        near(DisplayScale.tolerance("-6.0 dB"), 0.05, "one decimal is a 0.05 half step");
        near(DisplayScale.tolerance("-6 dB"), 0.5, "integer display is a 0.5 half step");
        near(DisplayScale.tolerance("-6.25 dB"), 0.005, "two decimals");
        near(DisplayScale.tolerance("Center"), 0.5, "no digits falls back to 0.5");
    }

    @Test
    void aRequestedDisplayReadsAsTheShownOneToTheCoarserResolution() {
        assertTrue(DisplayScale.reads("800 Hz", "800 Hz"));
        assertTrue(DisplayScale.reads("6.8 kHz", "6.80 kHz"), "units scale and digits differ");
        assertTrue(DisplayScale.reads("-6.04 dB", "-6.0 dB"), "within the shown text's resolution");
        assertFalse(DisplayScale.reads("-6.2 dB", "-6.0 dB"), "beyond both resolutions");
        assertFalse(DisplayScale.reads("800 Hz", "800 ms"), "another unit");
        assertTrue(DisplayScale.reads("2", "2.00"), "plain numbers");
        assertFalse(DisplayScale.reads("2.1", "2.00"));
        assertTrue(DisplayScale.reads(" off", "Off "), "text compares as text");
        assertFalse(DisplayScale.reads("Off", "0.0 dB"), "text against a number");
        assertTrue(DisplayScale.reads("50", "50.0 %"), "a plain number reads in the unit shown");
        assertTrue(DisplayScale.reads("6.8", "6.80 kHz"), "as the number shown, not in base units");
        assertFalse(DisplayScale.reads("51", "50.0 %"));
        assertFalse(DisplayScale.reads("-6", "-inf dB"), "a plain number is never minus infinity");
        assertTrue(DisplayScale.reads("50 %", "50.0 %"), "percent");
        assertFalse(DisplayScale.reads("50 %", "55.0 %"));
        assertTrue(DisplayScale.reads("-inf dB", "-inf dB"), "minus infinity reads as itself");
        assertTrue(DisplayScale.reads("-Inf dB", "-Inf dB"), "capitalized minus infinity");
        assertTrue(DisplayScale.reads("-inf dB", "-Inf dB"), "case-insensitive minus infinity");
        assertTrue(DisplayScale.reads("-oo dB", "-Inf dB"), "double-o matches host minus infinity");
        assertTrue(DisplayScale.reads("-∞ dB", "-Inf dB"), "symbol matches host minus infinity");
        assertFalse(DisplayScale.reads("-inf dB", "-60.0 dB"), "and not as the floor of a finite range");
        assertTrue(DisplayScale.reads("4:1", "1:4.00"), "a ratio reads either way round");
        assertFalse(DisplayScale.reads("4:1", "1:2.00"));
        assertTrue(DisplayScale.reads("4", "1:4.00"), "a plain number reads a ratio's strength, not the 1 side");
        assertFalse(DisplayScale.reads("1", "1:4.00"), "1 does not read as 1:4.00");
        assertTrue(DisplayScale.reads("1", "1:1.00"), "1 reads as 1:1.00");
        assertTrue(DisplayScale.reads("4.0", "1:4.04"), "plain number vs ratio compares to coarser resolution");
        assertFalse(DisplayScale.reads("4.0", "1:4.20"));
        assertFalse(DisplayScale.reads("4.00", "1:4.02"), "ratio resolution comes from the strength side");
        assertTrue(DisplayScale.reads("4", "4.00:1"), "plain number reads reversed ratio too");
        assertTrue(DisplayScale.reads("1.5", "2:3"), "plain number reads non-unit ratio strength");
        assertFalse(DisplayScale.reads("-4", "1:4.00"), "negative plain number never reads as a ratio");
        assertFalse(DisplayScale.reads("1:4", "4.00"), "ratio request does not read as a plain number");
        assertTrue(DisplayScale.otherUnit("4:1", "-6 dB"), "a ratio is its own unit");
        assertTrue(DisplayScale.otherUnit("800 Hz", "-6 dB"));
        assertFalse(DisplayScale.otherUnit("800 Hz", "1.2 kHz"), "kHz is hertz");
        assertFalse(DisplayScale.otherUnit("800 Hz", "Off"), "text has no unit");
    }

    @Test
    void aQuantityIsANumberInABaseUnitWithTheResolutionOfItsLastDigit() {
        DisplayScale.Quantity hertz = DisplayScale.quantity("800 Hz");
        assertEquals("hz", hertz.unit);
        eq(hertz.value, 800, "hertz");
        assertEquals(0.5, hertz.resolution, 1e-3, "an integer display tells hertz apart to half a hertz");
        DisplayScale.Quantity kilo = DisplayScale.quantity("1.20 kHz");
        assertEquals("hz", kilo.unit, "kHz is hertz");
        eq(kilo.value, 1200, "kilohertz scaled to hertz");
        assertEquals(5, kilo.resolution, 1e-3, "two decimals of a kilohertz are ten hertz, half of that is five");
        eq(DisplayScale.quantity("250 ms").value, 0.25, "milliseconds scaled to seconds");
        assertEquals("s", DisplayScale.quantity("0.25 s").unit);
        eq(DisplayScale.quantity("-6,5 dB").value, -6.5, "decimal comma and sign");
        eq(DisplayScale.quantity("−6 dB").value, -6, "unicode minus");
        eq(DisplayScale.quantity("-inf dB").value, DisplayScale.MINUS_INF, "minus infinity");
        eq(DisplayScale.quantity("-Inf dB").value, DisplayScale.MINUS_INF, "capitalized minus infinity");
        eq(DisplayScale.quantity("-oo dB").value, DisplayScale.MINUS_INF, "double-o minus infinity");
        assertNull(DisplayScale.quantity("-oops dB"), "word starting with oo is not infinity");
        assertEquals("%", DisplayScale.quantity("25 %").unit);
        assertEquals("%", DisplayScale.quantity("25%").unit);
        eq(DisplayScale.quantity("-4.00").value, -4, "a plain number");
        assertEquals("", DisplayScale.quantity("-4.00").unit);
        near(DisplayScale.quantity("-4.00").resolution, 0.005, "resolution of a plain number");
        assertFalse(DisplayScale.otherUnit("50", "50.0 %"), "a plain number has no unit to differ");
        assertTrue(DisplayScale.otherUnit("800 Hz", "-6 dB"));
    }

    @Test
    void aRatioReadsAsItsStrengthWhicheverSideTheOneIsOn() {
        for (String text : new String[] {"1:8.00", "1:8", "8:1", "8.0:1", " 1 : 8 ", "1,00:8"}) {
            DisplayScale.Quantity q = DisplayScale.quantity(text);
            assertEquals(DisplayScale.RATIO_UNIT, q.unit, text);
            eq(q.value, 8, text);
        }
        eq(DisplayScale.quantity("1:2.00").value, 2, "host display");
        eq(DisplayScale.quantity("4:1").value, 4, "4:1 is 1:4");
        eq(DisplayScale.quantity("1:1").value, 1, "no compression");
        eq(DisplayScale.quantity("2:3").value, 1.5, "other pairs are larger over smaller");
        near(DisplayScale.quantity("1:6.00").resolution, 0.005, "resolution of the shown digits");
        near(DisplayScale.quantity("6.0:1").resolution, 0.05, "resolution of the larger side");
        for (String text : new String[] {"0:4", "4:0", "1:", ":4", "1:2:3", "a:b", "1:2 dB"})
            assertNull(DisplayScale.quantity(text), text);
    }

    @Test
    void textThatIsNotANumberWithAUnitIsNoQuantity() {
        for (String text : new String[] {"LP 24", "Hz", "", "  ", "loud", "1 2 Hz", "800 Hz LP", "C#3"})
            assertNull(DisplayScale.quantity(text), text);
        assertNull(DisplayScale.quantity(null));
    }

    private static void eq(double a, double b, String m) {
        if (Math.abs(a - b) > 1e-9) throw new AssertionError(m + ": " + a + " != " + b);
    }

    private static void near(double a, double b, String m) {
        if (Math.abs(a - b) > 1e-6) throw new AssertionError(m + ": " + a + " != " + b);
    }

    private static void nan(double a, String m) {
        if (!Double.isNaN(a)) throw new AssertionError(m + ": expected NaN, got " + a);
    }
}
