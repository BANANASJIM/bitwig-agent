package dev.bitwigagent.launcher;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.RangeEdit;
import java.math.BigDecimal;
import java.util.ArrayList;
import java.util.Collection;
import java.util.Comparator;
import java.util.HashMap;
import java.util.HashSet;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The domain rules of a note write, host-free. {@link #rules} judges the listed notes on their own, with the Python
 * validator's texts; {@link #plan} judges them against the clip as observed and returns the change of the range rule.
 * The native adapter runs {@link #plan} inside its transaction, the fake port and the public path run the same code.
 */
public final class NotePlan {
    /**
     * One listed note in request order; velocity and duration are null when notes.set omits them, and its operator and
     * expression fields patch the note's features.
     */
    static final class Listed {
        final int index, channel, pitch;
        final long beat;
        final Integer velocity;
        final Long duration;
        final NoteFeatures.Patch features;
        /** The requested beat and end, as messages show them; the end is null without a duration. */
        final BigDecimal shown, requestedEnd;

        Listed(int index, JsonObject n) {
            this.index = index;
            this.channel = n.has("channel") ? n.get("channel").getAsInt() : 0;
            this.pitch = n.get("pitch").getAsInt();
            this.beat = Note.ticks(n.get("beat").getAsDouble());
            this.shown = n.get("beat").getAsBigDecimal();
            this.velocity = n.has("velocity") ? n.get("velocity").getAsInt() : null;
            this.duration = n.has("duration") ? Note.ticks(n.get("duration").getAsDouble()) : null;
            this.features = NoteFeatures.Patch.of(n);
            this.requestedEnd = n.has("duration")
                    ? n.get("beat").getAsBigDecimal().add(n.get("duration").getAsBigDecimal())
                    : null;
        }

        Long end() {
            return duration == null ? null : beat + duration;
        }

        Long key() {
            return Note.ofTicks(channel, pitch, beat, 1, 1).key();
        }

        /**
         * The note this entry writes over {@code existing} (null: a new note); {@link #problem} is null first. Listed
         * under a range ({@code whole}) the entry is the whole note: features it does not name are default; without one
         * it patches the existing note's features. Velocity and duration have no default and stay when omitted.
         */
        Note resolve(Note existing, boolean whole) {
            if (existing == null)
                return Note.ofTicks(channel, pitch, beat, duration, velocity).with(features.apply(NoteFeatures.NONE));
            return existing.with(
                    velocity == null ? existing.velocity : velocity,
                    duration == null ? existing.duration : duration,
                    features.apply(base(existing, whole)));
        }

        /** Why this entry cannot be written over {@code existing} (null: a new note); null when it can. */
        String problem(Note existing, boolean whole) {
            String at = "notes[" + index + "] ";
            if (existing == null && (velocity == null || duration == null))
                return at + "is a new note (none at beat " + plain(shown) + ", pitch " + pitch
                        + (channel == 0 ? "" : ", channel " + channel) + "): give velocity and duration";
            String features = this.features.problem(base(existing, whole));
            return features == null ? null : at + features;
        }

        private static NoteFeatures base(Note existing, boolean whole) {
            return existing == null || whole ? NoteFeatures.NONE : existing.features;
        }
    }

    /** The fields of a notes.set {@code update}, applied to every existing note of the range. */
    static final class Update {
        final Integer velocity, velocityAdd, pitchShift;
        final Double velocityScale;
        final NoteFeatures.Patch features;

        Update(JsonObject u) {
            this.velocity = u.has("velocity") ? u.get("velocity").getAsInt() : null;
            this.velocityScale = u.has("velocityScale") ? u.get("velocityScale").getAsDouble() : null;
            this.velocityAdd = u.has("velocityAdd") ? u.get("velocityAdd").getAsInt() : null;
            this.pitchShift = u.has("pitchShift") ? u.get("pitchShift").getAsInt() : null;
            this.features = NoteFeatures.Patch.of(u);
        }

        static Update of(JsonObject p) {
            return p.has("update") ? new Update(p.getAsJsonObject("update")) : null;
        }

        String problem(Note n, int index) {
            String at = "update (note " + index + " at beat " + plain(n.beat) + ", pitch " + n.pitch + ") ";
            int pitch = n.pitch + (pitchShift == null ? 0 : pitchShift);
            if (pitch < 0 || pitch > 127)
                return at + "would move to pitch " + pitch + ": narrow range.pitches or shift by less";
            String features = this.features.problem(n.features);
            return features == null ? null : at + features;
        }

        Note apply(Note n) {
            double base = velocity != null ? velocity : n.velocity;
            int v = (int) Math.max(
                    1,
                    Math.min(
                            127,
                            Math.round(base * (velocityScale == null ? 1 : velocityScale)
                                    + (velocityAdd == null ? 0 : velocityAdd))));
            Note moved = n.with(v, n.duration, features.apply(n.features));
            return pitchShift == null ? moved : moved.transposed(pitchShift);
        }
    }

    static List<Listed> listed(JsonArray notes) {
        List<Listed> out = new ArrayList<>(notes.size());
        for (int i = 0; i < notes.size(); i++)
            out.add(new Listed(i, notes.get(i).getAsJsonObject()));
        return out;
    }

    private final List<Listed> listed;
    private final NoteRange range;
    /** The change the last {@link #plan} chose, for the result's summary. */
    RangeEdit.Change<Note> change;

    private final Update update;
    /** The notes an update matched; -1 for a plain write. */
    int matched = -1;
    /**
     * "about " when the observed notes are read at their cell's start (the public grid), so messages do not present
     * a cell value as the note's real time; empty when they are exact.
     */
    private final String about;

    NotePlan(List<Listed> listed, NoteRange range, boolean exact, Update update) {
        this.listed = listed;
        this.range = range;
        this.about = exact ? "" : "about ";
        this.update = update;
    }

    static String plain(BigDecimal value) {
        return value.stripTrailingZeros().toPlainString();
    }

    /**
     * A stored time as messages show it: rounded to 7 decimals, which still names the same tick (a tick is about
     * 9.5e-7 beat), so a value copied from a message is stored as the time it names.
     */
    static String plain(long ticks) {
        return plain(BigDecimal.valueOf(ticks)
                .divide(BigDecimal.valueOf(Note.TICKS))
                .setScale(7, java.math.RoundingMode.HALF_UP));
    }

    /**
     * The rules the listed notes break on their own: inside {@code range}, inside {@code length} (beats; null when the
     * clip is not known yet), no repeated (channel, pitch, beat), no overlap among them. Refused together.
     */
    static void rules(List<Listed> listed, NoteRange range, BigDecimal length) {
        List<Object[]> out = new ArrayList<>();
        Long limit = length == null ? null : Note.ticks(length.doubleValue());
        for (Listed n : listed) {
            String at = "notes[" + n.index + "]";
            String shape = n.features.shape();
            if (shape != null) add(out, n.index, at + " " + shape);
            String whole = range != null ? n.features.problem(NoteFeatures.NONE) : null;
            if (whole != null) add(out, n.index, at + " " + whole);
            if (limit != null && n.end() != null && n.end() > limit)
                add(
                        out,
                        n.index,
                        n.beat >= limit
                                ? at + " starts at beat " + plain(n.shown) + ", at or past the clip length "
                                        + plain(length)
                                : at + " ends at beat " + plain(n.requestedEnd) + ", past the clip length "
                                        + plain(length) + ": shorten it to duration <= "
                                        + plain(length.subtract(n.shown)));
            if (range != null && !range.all()) {
                if (n.beat < range.start)
                    add(
                            out,
                            n.index,
                            at + " beat " + plain(n.shown) + " is before range.start " + plain(range.shownStart)
                                    + ": move it inside, or lower range.start");
                else if (n.beat >= range.end)
                    add(
                            out,
                            n.index,
                            at + " beat " + plain(n.shown) + " is outside range [" + plain(range.shownStart) + ", "
                                    + plain(range.shownEnd) + "): move it inside, or raise range.end above "
                                    + plain(n.shown));
                else if (n.pitch < range.low || n.pitch > range.high)
                    add(
                            out,
                            n.index,
                            at + " pitch " + n.pitch + " is outside range.pitches [" + range.low + ", " + range.high
                                    + "]: move it inside, or widen range.pitches");
            }
        }
        Map<Long, Listed> cells = new HashMap<>();
        for (Listed n : listed) {
            Listed first = cells.putIfAbsent(n.key(), n);
            if (first != null)
                add(
                        out,
                        n.index,
                        "notes[" + n.index + "] repeats the channel, beat and pitch of notes[" + first.index
                                + "]: remove one");
        }
        Map<Integer, Listed> holders = new HashMap<>(); // per channel and pitch, the note so far that ends last
        List<Listed> byOnset = new ArrayList<>(listed);
        byOnset.sort(Comparator.comparingLong((Listed n) -> n.beat).thenComparingInt(n -> n.index));
        for (Listed n : byOnset) {
            int row = n.channel * 128 + n.pitch;
            Listed holder = holders.get(row);
            if (holder != null && holder.end() != null && holder.beat != n.beat && holder.end() > n.beat)
                add(
                        out,
                        n.index,
                        "notes[" + n.index + "] starts at beat " + plain(n.shown) + " before notes[" + holder.index
                                + "] on pitch " + n.pitch + " ends at beat " + plain(holder.requestedEnd)
                                + ": shorten notes[" + holder.index + "] to duration <= "
                                + plain(n.shown.subtract(holder.shown)));
            if (n.end() != null && (holder == null || holder.end() == null || n.end() > holder.end()))
                holders.put(row, n);
        }
        refuse(out);
    }

    /**
     * The change that writes the listed notes over {@code observed}, after the rules that need the clip: a new note
     * has velocity and duration, a written note ends by {@code loopEnd} (ticks) and overlaps no note left on its
     * channel and pitch. Pure: the native adapter calls it inside its transaction.
     */
    RangeEdit.Change<Note> plan(List<Note> observed, long loopEnd) {
        if (update != null) return planUpdate(observed, loopEnd);
        Map<Long, Note> byKey = new HashMap<>();
        for (Note n : observed) byKey.putIfAbsent(n.key(), n);
        List<Object[]> out = new ArrayList<>();
        List<Note> notes = new ArrayList<>(listed.size());
        Map<Note, Integer> index = new IdentityHashMap<>();
        for (Listed l : listed) {
            Note existing = byKey.get(l.key());
            String problem = l.problem(existing, range != null);
            if (problem != null) {
                add(out, l.index, problem);
                continue;
            }
            Note note = l.resolve(existing, range != null);
            notes.add(note);
            index.put(note, l.index);
        }
        refuse(out);
        RangeEdit.Change<Note> planned = RangeEdit.plan(observed, notes, range, Note.KIND);
        List<Note> written = planned.written();
        for (Note n : written) {
            int i = index.get(n);
            if (n.end() > loopEnd)
                add(
                        out,
                        i,
                        n.beat >= loopEnd
                                ? "notes[" + i + "] starts at beat " + plain(n.beat) + ", at or past the clip loop end "
                                        + plain(loopEnd) + ": lengthen the loop (clips.set) first"
                                : "notes[" + i + "] ends at beat " + plain(n.end()) + ", past the clip loop end "
                                        + plain(loopEnd) + ": shorten it to duration <= " + plain(loopEnd - n.beat)
                                        + ", or lengthen the loop (clips.set)");
        }
        overlaps(RangeEdit.apply(observed, planned), index, range != null, about, out);
        refuse(out);
        change = planned;
        return planned;
    }

    /**
     * The change that applies the update to every observed note of the range: a note that moves to another pitch is
     * removed and written at the new one. Refused together: observed notes sharing a key, a note landing on a note outside the range, or a shifted note
     * sustaining into or under a neighbour that stays on its new pitch.
     */
    private RangeEdit.Change<Note> planUpdate(List<Note> observed, long loopEnd) {
        List<Note> in = new ArrayList<>();
        for (Note n : observed) if (range.test(n)) in.add(n);
        in.sort(Note.ORDER);
        matched = in.size();
        Set<Long> seen = new HashSet<>();
        List<Object[]> duplicates = new ArrayList<>();
        for (int i = 0; i < in.size(); i++) {
            Note n = in.get(i);
            if (!seen.add(n.key()))
                add(
                        duplicates,
                        i,
                        "the clip holds two notes at beat " + plain(n.beat) + ", pitch " + n.pitch
                                + (n.channel == 0 ? "" : ", channel " + n.channel)
                                + ": notes.get the range and resolve the duplicate with a plain notes.set first");
        }
        refuse(duplicates);
        Map<Long, Note> outside = new HashMap<>();
        for (Note n : observed) if (!range.test(n)) outside.putIfAbsent(n.key(), n);
        List<Object[]> out = new ArrayList<>();
        List<Note> moved = new ArrayList<>(in.size());
        Set<Note> movedSet = new HashSet<>();
        Map<Note, Integer> movedIndex = new IdentityHashMap<>();
        for (int i = 0; i < in.size(); i++) {
            Note n = in.get(i);
            String problem = update.problem(n, i);
            if (problem != null) {
                add(out, i, problem);
                continue;
            }
            Note after = update.apply(n);
            Note clash = outside.get(after.key());
            if (clash != null)
                add(
                        out,
                        i,
                        "update (note " + i + " at beat " + plain(n.beat) + ", pitch " + n.pitch
                                + ") would land on the note outside the range at pitch " + after.pitch
                                + ": widen range.pitches to include it, or shift by another amount");
            moved.add(after);
            movedSet.add(after);
            movedIndex.put(after, i);
        }
        refuse(out);
        RangeEdit.Change<Note> planned =
                RangeEdit.plan(observed, moved, n -> range.test(n) || movedSet.contains(n), Note.KIND);
        for (Note n : planned.written()) {
            if (n.end() <= loopEnd) continue;
            int i = movedIndex.get(n);
            Note before = in.get(i);
            add(
                    out,
                    i,
                    n.beat >= loopEnd
                            ? "update (note " + i + " at beat " + plain(before.beat) + ", pitch " + before.pitch
                                    + ") starts at beat " + plain(n.beat) + ", at or past the clip loop end "
                                    + plain(loopEnd) + ": lengthen the loop (clips.set) first"
                            : "update (note " + i + " at beat " + plain(before.beat) + ", pitch " + before.pitch
                                    + ") ends at beat " + plain(n.end()) + ", past the clip loop end " + plain(loopEnd)
                                    + ": shorten it or lengthen the loop (clips.set) first");
        }
        if (update.pitchShift != null) {
            for (List<Note> row : rows(RangeEdit.apply(observed, planned))) {
                Note maxMoved = null, maxUnmoved = null;
                for (int k = 0; k < row.size(); k++) {
                    Note b = row.get(k);
                    if (movedSet.contains(b)) {
                        if (maxUnmoved != null && maxUnmoved.end() > b.beat) updateOverlap(maxUnmoved, b, k, out);
                        if (maxMoved == null || b.end() > maxMoved.end()) maxMoved = b;
                    } else {
                        if (maxMoved != null && maxMoved.end() > b.beat) updateOverlap(maxMoved, b, k, out);
                        if (maxUnmoved == null || b.end() > maxUnmoved.end()) maxUnmoved = b;
                    }
                }
            }
        }
        refuse(out);
        change = planned;
        return planned;
    }

    private static void updateOverlap(Note a, Note b, int order, List<Object[]> out) {
        add(
                out,
                order,
                "update would make the note at beat " + plain(a.beat) + " on pitch " + a.pitch
                        + " sustain into the note at beat " + plain(b.beat)
                        + ": narrow range.pitches or shift by another amount");
    }

    /** The notes of each channel and pitch, in onset order. */
    private static Collection<List<Note>> rows(List<Note> notes) {
        Map<Integer, List<Note>> rows = new HashMap<>();
        for (Note n : notes)
            rows.computeIfAbsent(n.channel * 128 + n.pitch, k -> new ArrayList<>())
                    .add(n);
        for (List<Note> row : rows.values()) row.sort(Comparator.comparingLong(n -> n.beat));
        return rows.values();
    }

    /** Each written note against every sustaining note on its channel and pitch: none may overlap another onset. */
    private static void overlaps(
            List<Note> after, Map<Note, Integer> written, boolean ranged, String about, List<Object[]> out) {
        for (List<Note> row : rows(after)) {
            Note maxWritten = null, maxExisting = null;
            for (Note b : row) {
                Integer ib = written.get(b);
                if (ib != null) {
                    if (maxWritten != null && maxWritten.end() > b.beat)
                        reportOverlap(maxWritten, b, written.get(maxWritten), ib, ranged, about, out);
                    if (maxExisting != null && maxExisting.end() > b.beat)
                        reportOverlap(maxExisting, b, null, ib, ranged, about, out);
                    if (maxWritten == null || b.end() > maxWritten.end()) maxWritten = b;
                } else {
                    if (maxWritten != null && maxWritten.end() > b.beat)
                        reportOverlap(maxWritten, b, written.get(maxWritten), null, ranged, about, out);
                    if (maxExisting == null || b.end() > maxExisting.end()) maxExisting = b;
                }
            }
        }
    }

    private static void reportOverlap(
            Note a, Note b, Integer ia, Integer ib, boolean ranged, String about, List<Object[]> out) {
        if (ia != null)
            add(
                    out,
                    ia,
                    "notes[" + ia + "] on pitch " + a.pitch + " ends at beat " + plain(a.end())
                            + ", past the onset of " + (ib != null ? "notes[" + ib + "]" : "the note") + " at "
                            + (ib != null ? "" : about) + "beat " + plain(b.beat) + ": shorten notes[" + ia
                            + "] to duration <= " + (ib != null ? "" : about) + plain(b.beat - a.beat)
                            + (ib == null && ranged ? ", or include beat " + plain(b.beat) + " in range" : ""));
        else
            add(
                    out,
                    ib,
                    "notes[" + ib + "] starts at beat " + plain(b.beat) + " while the note at " + about + "beat "
                            + plain(a.beat) + " on pitch " + b.pitch + " sustains to " + about + "beat "
                            + plain(a.end())
                            + (ranged
                                    ? ": include beat " + plain(a.beat) + " in range"
                                    : ": list that note with duration <= " + about + plain(b.beat - a.beat)));
    }

    private static void add(List<Object[]> out, int index, String message) {
        out.add(new Object[] {index, message});
    }

    /** The notes of a new clip: each listed note resolved on its own, refused together when one cannot be. */
    static List<Note> fresh(List<Listed> listed) {
        List<Object[]> out = new ArrayList<>();
        List<Note> notes = new ArrayList<>(listed.size());
        for (Listed l : listed) {
            String problem = l.problem(null, true);
            if (problem != null) add(out, l.index, problem);
            else notes.add(l.resolve(null, true));
        }
        refuse(out);
        return notes;
    }

    private static void refuse(List<Object[]> problems) {
        if (problems.isEmpty()) return;
        problems.sort(Comparator.comparingInt(v -> (Integer) v[0]));
        StringBuilder message = new StringBuilder("notes: " + problems.size()
                + (problems.size() == 1 ? " problem" : " problems") + ", nothing was written: ");
        for (int i = 0; i < problems.size(); i++)
            message.append(i == 0 ? "" : "; ").append(problems.get(i)[1]);
        throw Errors.invalid(message.toString());
    }
}
