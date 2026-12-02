package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;

/** What each arranger Time menu command is expected to leave on a lane (the readback comparison's half). */
final class TimeEditTest {
    private static TimeEdit.Span span(double start, double length, String name) {
        return new TimeEdit.Span(start, length, name);
    }

    private static final List<TimeEdit.Span> LANE =
            List.of(span(16, 8, "Verse"), span(0, 8, "Intro"), span(24, 8, "Chorus"));

    private static List<String> shown(List<TimeEdit.Span> lane) {
        return lane.stream().map(s -> s.name + "@" + s.start).collect(Collectors.toList());
    }

    @Test
    void insertSilenceMovesEveryClipFromTheStartOnLater() {
        assertEquals(
                List.of("Intro@0.0", "Verse@24.0", "Chorus@32.0"),
                shown(TimeEdit.expected("insertSilence", LANE, 8, 16)));
        assertEquals(
                List.of("Intro@0.0", "Verse@20.0", "Chorus@28.0"),
                shown(TimeEdit.expected("insertSilence", LANE, 16, 20)),
                "a clip starting at the range start moves");
    }

    @Test
    void removeDeletesTheClipsInsideAndPullsLaterOnesEarlier() {
        assertEquals(List.of("Intro@0.0", "Chorus@16.0"), shown(TimeEdit.expected("remove", LANE, 16, 24)));
        assertEquals(List.of("Intro@0.0", "Verse@8.0", "Chorus@16.0"), shown(TimeEdit.expected("remove", LANE, 8, 16)));
    }

    @Test
    void duplicateCopiesTheClipsInsideToTheEndAndPushesLaterOnes() {
        assertEquals(
                List.of("Intro@0.0", "Verse@16.0", "Verse@24.0", "Chorus@32.0"),
                shown(TimeEdit.expected("duplicate", LANE, 16, 24)));
    }

    @Test
    void aClipCrossingAnEdgeTheCommandCutsAtIsRefused() {
        assertRpcError("invalid_params", () -> TimeEdit.expected("insertSilence", LANE, 20, 21));
        assertRpcError("invalid_params", () -> TimeEdit.expected("remove", LANE, 8, 20));
        assertRpcError("invalid_params", () -> TimeEdit.expected("duplicate", LANE, 4, 16));
        // Insert Silence cuts nothing at its end.
        assertEquals(3, TimeEdit.expected("insertSilence", LANE, 8, 20).size());
    }

    @Test
    void aLaneMatchesInAnyOrderWithinTheTolerance() {
        List<TimeEdit.Span> expected = TimeEdit.expected("insertSilence", LANE, 8, 16);
        assertTrue(TimeEdit.matches(
                expected, List.of(span(32, 8, "Chorus"), span(0, 8, "Intro"), span(24.0000001, 8, "Verse"))));
        assertFalse(TimeEdit.matches(expected, List.of(span(0, 8, "Intro"), span(24, 8, "Verse"))));
        assertFalse(
                TimeEdit.matches(expected, List.of(span(32, 8, "Chorus"), span(0, 8, "Intro"), span(24, 4, "Verse"))));
        assertFalse(
                TimeEdit.matches(expected, List.of(span(32, 8, "Chorus"), span(0, 8, "Intro"), span(24, 8, "Bridge"))));
    }
}
