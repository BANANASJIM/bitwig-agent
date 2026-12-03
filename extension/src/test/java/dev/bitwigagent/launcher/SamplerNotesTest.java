package dev.bitwigagent.launcher;

import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import org.junit.jupiter.api.Test;

/** Host-free: the note clip that plays a sliced Sampler's slices. */
final class SamplerNotesTest {
    @Test
    void eachSliceIsANoteOnItsKeyAtItsStartMappedToTheClipsBeats() {
        // An event at beat 2 playing 0.5..2.5 s of its sample over 8 beats: 4 beats per second.
        SamplerNotes.Event event = SamplerNotes.Event.linear(2, 8, .5, 2.5);
        List<Note> notes = SamplerNotes.notes(
                event, List.of(new SamplerNotes.Slice(.5, 1, 36), new SamplerNotes.Slice(1, 1.5, 40)));
        assertEquals(List.of(Note.canonical(0, 36, 2, 2, 127), Note.canonical(0, 40, 4, 2, 127)), notes);
    }

    @Test
    void aWarpedEventMovesItsSlicesThroughItsBeatMarkers() {
        // Warp beats 10, 12, 16 at 0, 1, 2 s (2 beats in the first second, 4 in the second); the event plays 0.5 s at
        // clip beat 4, so 0.5 s is warp beat 11.
        SamplerNotes.Event event = new SamplerNotes.Event(4, .5, new double[] {0, 1, 2}, new double[] {10, 12, 16});
        assertEquals(4, event.beat(.5));
        assertEquals(5, event.beat(1));
        assertEquals(7, event.beat(1.5));
        assertEquals(9, event.beat(2));
        assertEquals(13, event.beat(3), "past the last marker along the last stretch");
        assertEquals(3, event.beat(0), "before the first marker along the first stretch");
        assertEquals(2, event.beat(-.5));
    }

    @Test
    void aSliceAboveTheHighestKeyGetsNoNote() {
        SamplerNotes.Event event = SamplerNotes.Event.linear(0, 4, 0, 2);
        List<Note> notes = SamplerNotes.notes(
                event,
                List.of(
                        new SamplerNotes.Slice(0, 1, 127),
                        new SamplerNotes.Slice(1, 2, 128),
                        new SamplerNotes.Slice(1, 2, -1)));
        assertEquals(List.of(Note.canonical(0, 127, 0, 2, 127)), notes);
    }
}
