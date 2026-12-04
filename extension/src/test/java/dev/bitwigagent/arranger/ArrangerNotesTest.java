package dev.bitwigagent.arranger;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.launcher.Note;
import dev.bitwigagent.launcher.NoteFeatures;
import java.util.*;
import org.junit.jupiter.api.Test;

/** Arranger note rows against a fake that keeps Bitwig 6.1.4's (channel, key) order; not native acceptance. */
public final class ArrangerNotesTest {

    /** Models YeP.TMF(channel, key, create) / fUX: the first int is the channel (0..15), the second the key (0..127). */
    static final class Native implements ArrangerNotes.Host {
        final boolean assertions;
        final Map<List<Integer>, Row> rows = new LinkedHashMap<>();

        Native(boolean assertions) {
            this.assertions = assertions;
        }

        static final class Row {
            final int channel, key;
            final List<Note> notes = new ArrayList<>();

            Row(int c, int k) {
                channel = c;
                key = k;
            }
        }

        public void add(Object clip, Note note) {
            addRaw(note, note.channel, note.pitch);
        }

        /** Native {@code note.clip.add(note, channel, key, selection)}. */
        void addRaw(Note note, int first, int second) {
            // Release builds run with Java assertions off, so a swapped call silently makes a row with channel 60.
            if (assertions && (first < 0 || first > 15))
                throw new AssertionError("channel " + first + " outside 0..15");
            if (assertions && (second < 0 || second > 127))
                throw new AssertionError("key " + second + " outside 0..127");
            rows.computeIfAbsent(List.of(first, second), k -> new Row(first, second))
                    .notes
                    .add(note);
        }

        public List<?> rows(Object clip) {
            return new ArrayList<>(rows.values());
        }

        public int channel(Object row) {
            return ((Row) row).channel;
        }

        public int key(Object row) {
            return ((Row) row).key;
        }

        public List<?> notes(Object row) {
            return ((Row) row).notes;
        }

        public Note read(int channel, int key, Object note) {
            Note n = (Note) note;
            return Note.read(channel, key, n.beatValue(), n.durationValue(), n.velocity / 127.0, n.features);
        }
    }

    /** A chord on one channel. */
    private static List<Note> chord(int channel) {
        return List.of(
                Note.canonical(channel, 60, 0, 1, 100),
                Note.canonical(channel, 64, 1, 1, 100),
                Note.canonical(channel, 67, 2, 1, 90),
                Note.canonical(channel, 72, 3, .5, 127));
    }

    @Test
    void writeAddressesRowsChannelFirst() {
        for (int channel : new int[] {0, 9, 15}) {
            Native host = new Native(true);
            ArrangerNotes.write(host, "clip", chord(channel));
            assertTrue(host.rows.size() == 4, "one row per pitch");
            for (Native.Row row : host.rows.values())
                assertTrue(
                        row.channel == channel && row.key >= 60 && row.key <= 72,
                        "row carries the requested channel and the pitch as key");
            ArrangerNotes.Readback readback = ArrangerNotes.verify(host, "clip", chord(channel));
            assertTrue(
                    readback.complete
                            && readback.invalidRows == 0
                            && readback.json.get("verified").getAsInt() == 4,
                    "channel-first write reads back complete");
        }
    }

    @Test
    void readbackComparesOperatorsAndExpressions() {
        NoteFeatures.Builder b = new NoteFeatures.Builder();
        b.chance = 0.5;
        b.expression(NoteFeatures.Expression.TIMBRE, 0.3);
        List<Note> notes = List.of(Note.canonical(0, 60, 0, 1, 100).with(b.build()));
        Native kept = new Native(true);
        ArrangerNotes.write(kept, "clip", notes);
        assertTrue(ArrangerNotes.verify(kept, "clip", notes).complete, "the note reads back with its features");
        Native lost = new Native(true);
        ArrangerNotes.write(lost, "clip", List.of(Note.canonical(0, 60, 0, 1, 100)));
        ArrangerNotes.Readback readback = ArrangerNotes.verify(lost, "clip", notes);
        assertTrue(
                !readback.complete
                        && readback.json.getAsJsonArray("unverifiedNotes").size() == 1,
                "a note that lost its operators does not verify");
    }

    @Test
    void readbackCatchesSwappedRows() {
        // The 0fcbad3 call order (pitch, channel): rows end up with channel 60 and key 0.
        Native host = new Native(false);
        for (Note n : chord(0)) host.addRaw(n, n.pitch, 0);
        ArrangerNotes.Readback readback = ArrangerNotes.verify(host, "clip", chord(0));
        assertTrue(
                readback.invalidRows == 4
                        && !readback.complete
                        && readback.json.get("verified").getAsInt() == 0,
                "swapped rows are invalid and never count as verified, whatever lookup order a reader uses");
    }

    @Test
    void readbackFlagsMissingAndExtraNotes() {
        Native host = new Native(true);
        ArrangerNotes.write(host, "clip", chord(0).subList(0, 3));
        ArrangerNotes.Readback missing = ArrangerNotes.verify(host, "clip", chord(0));
        assertTrue(
                !missing.complete
                        && missing.json.getAsJsonArray("unverifiedNotes").size() == 1,
                "a missing note is reported");
        Native wrongChannel = new Native(true);
        ArrangerNotes.write(wrongChannel, "clip", chord(1));
        assertTrue(
                !ArrangerNotes.verify(wrongChannel, "clip", chord(0)).complete,
                "notes on another channel do not verify");
        Native extra = new Native(true);
        ArrangerNotes.write(extra, "clip", chord(0));
        extra.add("clip", Note.canonical(0, 40, 3.5, .5, 64));
        assertTrue(
                !ArrangerNotes.verify(extra, "clip", chord(0)).complete, "an extra note in the clip fails the count");
    }
}
