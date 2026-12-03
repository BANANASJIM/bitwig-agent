package dev.bitwigagent.launcher;

import static org.junit.jupiter.api.Assertions.*;

import java.util.List;
import org.junit.jupiter.api.Test;

/** Host-free: the note clip that plays a sliced Sampler's slices. */
final class SamplerNotesTest {
    @Test
    void eachSliceIsANoteOnItsKeyAtItsStartMappedToTheClipsBeats() {
        // An event at beat 2 playing 0.5..2.5 s of its sample over 8 beats: 4 beats per second.
        SamplerNotes.Event event = new SamplerNotes.Event(2, 8, .5, 2.5);
        List<Note> notes = SamplerNotes.notes(
                event, List.of(new SamplerNotes.Slice(.5, 1, 36), new SamplerNotes.Slice(1, 1.5, 40)));
        assertEquals(List.of(Note.canonical(0, 36, 2, 2, 127), Note.canonical(0, 40, 4, 2, 127)), notes);
    }
}
