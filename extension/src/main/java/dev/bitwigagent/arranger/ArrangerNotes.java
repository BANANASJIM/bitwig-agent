package dev.bitwigagent.arranger;

import com.google.gson.*;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.launcher.Note;
import java.util.*;

/**
 * Note writes, operators and expressions included, into a native arranger note clip. Bitwig 6.1.4 addresses a note row as (channel, key): the clip's
 * insert-note call and the row factory both take the MIDI channel first and assert it is 0..15. Readback walks
 * every row and reads channel and key through their own getters, so it does not depend on that argument order.
 */
public final class ArrangerNotes {
    /** Beats within this distance are the same position or length; the arranger's tolerance, not the host's. */
    public static final double EPS = 1e-6;

    private ArrangerNotes() {}

    public interface Host {
        /**
         * Adds the note to the clip: native {@code note.clip.add(note, channel, key, selection)}, then its operators
         * and expressions.
         */
        void add(Object clip, Note note);

        List<?> rows(Object clip);

        int channel(Object row);

        int key(Object row);

        List<?> notes(Object row);

        /** The native note of row (channel, key) with its operators and expressions. */
        Note read(int channel, int key, Object note);
    }

    public static void write(Host host, Object clip, List<Note> notes) {
        for (Note n : notes) host.add(clip, n);
    }

    public static final class Readback {
        public final JsonObject json;
        /** Rows with a channel outside 0..15 or a key outside 0..127: Bitwig's editor cannot draw them. */
        public final int invalidRows;

        public final boolean complete;

        Readback(JsonObject json, int invalidRows, boolean complete) {
            this.json = json;
            this.invalidRows = invalidRows;
            this.complete = complete;
        }
    }

    public static Readback verify(Host host, Object clip, List<Note> notes) {
        int invalid = 0, count = 0;
        List<Note> seen = new ArrayList<>();
        for (Object row : host.rows(clip)) {
            int c = host.channel(row), k = host.key(row);
            boolean valid = c >= 0 && c <= 15 && k >= 0 && k <= 127;
            if (!valid) invalid++;
            for (Object note : host.notes(row)) {
                count++;
                if (valid) seen.add(host.read(c, k, note));
            }
        }
        int verified = 0;
        JsonArray missing = new JsonArray();
        for (Note n : notes) {
            if (seen.remove(n)) verified++;
            else {
                JsonObject m = new JsonObject();
                m.addProperty("beat", n.beatValue());
                m.addProperty("pitch", n.pitch);
                missing.add(m);
            }
        }
        JsonObject out = new JsonObject();
        out.addProperty("requested", notes.size());
        out.addProperty("verified", verified);
        out.addProperty("notesInClip", count);
        out.add("unverifiedNotes", missing);
        out.addProperty("invalidRows", invalid);
        Results.readBy(out, Verification.NATIVE_READBACK);
        return new Readback(out, invalid, invalid == 0 && verified == notes.size() && count == notes.size());
    }
}
