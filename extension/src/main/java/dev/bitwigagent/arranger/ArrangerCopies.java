package dev.bitwigagent.arranger;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.launcher.AudioReadback;
import dev.bitwigagent.launcher.NativeNotes;
import dev.bitwigagent.launcher.Note;
import java.util.*;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * Copies and moves of arranger clips onto any track's timeline, and their pattern identity (capability expansion
 * §5.2): Bitwig's own model calls on the clips (a copy of the clip event put on the destination lane; make unique),
 * nothing selected or focused, each one Undo step, read back natively by the clip set of the lanes and the patterns
 * the clips use. Clips that use the same pattern are alias clips.
 */
public final class ArrangerCopies {
    /**
     * What a copy makes: its own pattern, an alias of the source, or the clip moved to another lane with its content
     * (the moved clip does not keep the source's pattern object: PR 182 native E2E, 6.1.4 and 6.1.7).
     */
    public enum Mode {
        COPY,
        ALIAS,
        MOVE
    }

    /** The native clip copies; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The row (as arranger.list reads it) of the clip {@code ref} names; nothing selected. */
        JsonObject locate(Object trackProxy, JsonObject ref, Runnable check);

        /**
         * Puts a copy of the clip {@code ref} names on the main lane of the track behind {@code toProxy} at {@code
         * start} (MOVE: and deletes the clip) in one Undo step, refusing an overlap there before anything changes, and
         * reads both lanes back: {clip: the new clip's row, patternClips: how many clips use its pattern,
         * automationClips: the automation clips that follow the source clip, carried on its own track (as read back)
         * or staying}.
         */
        JsonObject copy(
                Object fromProxy,
                JsonObject ref,
                Object toProxy,
                String toId,
                double start,
                Mode mode,
                Runnable check,
                Runnable beforeWrite);

        /**
         * Gives the clip {@code ref} names a pattern of its own in one Undo step and reads it back: {clip: its row,
         * patternClips, changed: false when its pattern was already its own (nothing was written)}.
         */
        JsonObject makeUnique(Object trackProxy, JsonObject ref, Runnable check, Runnable beforeWrite);

        /**
         * Bitwig's Reverse on the clip {@code ref} names, a note or audio clip, in one Undo step ({@code admit} runs
         * right before it with the clip's row and may refuse): each audio event's sample range ({start, end}, swapped
         * by Reverse) before and after; empty for a note clip.
         */
        Reversed reverse(Object trackProxy, JsonObject ref, Runnable check, Consumer<JsonObject> admit);

        /**
         * Copies the launcher clips behind {@code slotProxies} (a scene's clips, one on each track behind {@code
         * trackProxies}) onto those tracks' main lanes at {@code start} in one Undo step, refusing an overlap on any
         * of them before anything changes, and reads every lane back: {clips: each new clip's row, in track order}.
         */
        JsonObject fromScene(
                List<? extends Object> trackProxies,
                List<String> trackIds,
                List<? extends Object> slotProxies,
                double start,
                Runnable check,
                Runnable beforeWrite);
    }

    /** A reversed clip's audio events: each one's sample range before and after; none for a note clip. */
    public static final class Reversed {
        final List<double[]> before, after;

        public Reversed(List<double[]> before, List<double[]> after) {
            this.before = before;
            this.after = after;
        }
    }

    /** The track types whose main lane takes a clip of each arranger.list kind. */
    private static final Map<String, Set<String>> LANES =
            Map.of("instrument", Set.of("Instrument", "Hybrid"), "audio", Set.of("Audio", "Hybrid"));

    private static final String NONE = "none";

    private final Scheduler scheduler;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;
    private final PortHandle<NativeNotes.Access> notes;

    public ArrangerCopies(
            Scheduler scheduler,
            ArrangerModule arranger,
            PortHandle<Access> port,
            PortHandle<NativeNotes.Access> notes) {
        this.scheduler = scheduler;
        this.arranger = arranger;
        this.port = port;
        this.notes = notes;
    }

    /** clips.copy from an arranger clip: onto {@code to.track}'s timeline at {@code to.start}, alias when asked. */
    public void copy(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject to = p.getAsJsonObject("to");
        boolean alias = p.has("alias") && p.get("alias").getAsBoolean();
        transfer(
                op,
                p.getAsJsonObject("from"),
                to.getAsJsonObject("track"),
                to.get("start").getAsDouble(),
                alias ? Mode.ALIAS : Mode.COPY,
                done);
    }

    /** Whether a clips.move goes to another track than the clip's own (else it is the same-lane move). */
    public static boolean crossTrack(JsonObject p) {
        JsonObject to = p.getAsJsonObject("to");
        return to.has("track")
                && !to.getAsJsonObject("track")
                        .get("id")
                        .getAsString()
                        .equals(p.getAsJsonObject("target")
                                .getAsJsonObject("track")
                                .get("id")
                                .getAsString());
    }

    /** clips.move of an arranger clip onto another track's timeline at {@code to.start}. */
    public void move(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject to = p.getAsJsonObject("to");
        transfer(
                op,
                p.getAsJsonObject("target"),
                to.getAsJsonObject("track"),
                to.get("start").getAsDouble(),
                Mode.MOVE,
                done);
    }

    private void transfer(
            HostOperation op, JsonObject from, JsonObject toTrack, double start, Mode mode, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, List.of(from.getAsJsonObject("track"), toTrack), true);
        String toType = s.tracks.get(1).trackType().get();
        Access access = port.get(op);
        write(
                op,
                s,
                access,
                () -> {
                    JsonObject before = access.locate(s.track, from, s.check);
                    admit(before, toType);
                    JsonObject result = access.copy(
                            s.track, from, s.tracks.get(1), s.ids.get(1), start, mode, s.check, s.beforeWrite);
                    result.add("previous", before);
                    return result;
                },
                result -> {
                    s.settled();
                    JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    JsonObject clip = s.row(1, result.getAsJsonObject("clip"));
                    out.add("ref", clip.remove("ref"));
                    out.add("clip", clip);
                    if (mode == Mode.ALIAS) out.add("aliasOf", from);
                    // The clip's record before the move, as the same-track move returns it.
                    if (mode == Mode.MOVE) out.add("previous", s.row(0, result.getAsJsonObject("previous")));
                    out.add("pattern", pattern(result));
                    out.add("automationClips", result.get("automationClips"));
                    out.addProperty("op", mode == Mode.MOVE ? "move" : "copy");
                    undoStep(out, true);
                    return out;
                },
                done);
    }

    /**
     * clips.copy of a scene onto the arranger: the clips behind {@code slotProxies} (the scene's slots on the tracks
     * {@code trackRefs} name, read in the scene window at {@code offset}) land at {@code start} on their own tracks.
     */
    public void fromScene(
            HostOperation op,
            List<JsonObject> trackRefs,
            List<? extends Object> slotProxies,
            int offset,
            JsonObject scene,
            double start,
            Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, trackRefs, true, offset);
        Access access = port.get(op);
        write(
                op,
                s,
                access,
                () -> access.fromScene(s.tracks, s.ids, slotProxies, start, s.check, s.beforeWrite),
                result -> {
                    s.settled();
                    JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    out.add("scene", scene);
                    JsonArray clips = new JsonArray();
                    JsonArray rows = result.getAsJsonArray("clips");
                    for (int i = 0; i < rows.size(); i++) {
                        JsonObject clip = s.row(i, rows.get(i).getAsJsonObject()), entry = new JsonObject();
                        entry.add("ref", clip.remove("ref"));
                        entry.add("clip", clip);
                        clips.add(entry);
                    }
                    out.add("clips", clips);
                    out.addProperty("op", "copyScene");
                    undoStep(out, true);
                    return out;
                },
                done);
    }

    /** The kind of the clip {@code row} reads, refused unless it is a note or audio clip. */
    private static String kind(JsonObject row) {
        String kind = row.get("kind").getAsString();
        if (!LANES.containsKey(kind))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, "Only note and audio clips are taken; this arranger clip is neither.");
        return kind;
    }

    /** A clip of {@code row}'s kind may land on a track of type {@code toType}; anything else is refused. */
    private static void admit(JsonObject row, String toType) {
        String kind = kind(row);
        Set<String> takes = LANES.get(kind);
        if (!takes.contains(toType))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "This " + kind + " clip lands on a track of type " + String.join(" or ", new TreeSet<>(takes))
                            + "; the destination track is " + toType + ".");
    }

    /**
     * clips.transform makeUnique on arranger clips ({@link ArrangerBatch}): every target is located first; a clip
     * whose pattern is already its own is already_matched with nothing written.
     */
    public void makeUnique(HostOperation op, JsonArray refs, Consumer<JsonObject> done) {
        batch(op, refs, this::unique, done);
    }

    /**
     * clips.transform reverse on arranger clips ({@link ArrangerBatch}), Bitwig's own Reverse on each clip with no
     * selection or focus: a note clip is verified by its notes changing, an audio clip by every audio event's sample
     * range read back swapped.
     */
    public void reverse(HostOperation op, JsonArray refs, Consumer<JsonObject> done) {
        batch(op, refs, this::reverse, done);
    }

    private void batch(HostOperation op, JsonArray refs, ArrangerBatch.Entry entry, Consumer<JsonObject> done) {
        ArrangerBatch.run(
                scheduler,
                op,
                refs,
                (check, ref) -> {
                    ArrangerModule.Session s = arranger.open(check, ref, true);
                    Access access = port.get(check);
                    scheduler.afterNative(
                            check,
                            access::execute,
                            () -> kind(access.locate(s.track, ref, s.check)),
                            kind -> check.result.complete(new JsonObject()));
                },
                entry,
                done);
    }

    private void reverse(HostOperation op, JsonObject ref, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        NativeNotes.Access reader = notes.get(op);
        List<List<Note>> read = new ArrayList<>();
        double[] range = new double[2];
        write(
                op,
                s,
                access,
                () -> {
                    Reversed reversed = access.reverse(s.track, ref, s.check, row -> {
                        if (kind(row).equals("instrument")) {
                            System.arraycopy(mirrorRange(row), 0, range, 0, 2);
                            read.add(plain(reader.readArranger(s.track, ref, s.check).notes));
                            if (read.get(0).isEmpty())
                                throw Errors.notApplied(
                                        Reason.NO_NOTES, "The clip has no notes to reverse; nothing was sent.");
                        }
                        s.beforeWrite.run();
                    });
                    if (!read.isEmpty()) read.add(plain(reader.readArranger(s.track, ref, s.check).notes));
                    return reversed;
                },
                reversed -> {
                    boolean notes = !read.isEmpty();
                    JsonObject compared = new JsonObject();
                    boolean matched;
                    if (notes) {
                        matched = read.get(1).equals(mirrored(read.get(0), range[0] + range[1]));
                        compared.addProperty("notesBefore", read.get(0).size());
                        compared.addProperty("notesAfter", read.get(1).size());
                    } else {
                        matched = AudioReadback.reversed(reversed.before, reversed.after);
                        compared.addProperty("events", reversed.after.size());
                    }
                    JsonObject out;
                    if (matched) {
                        s.settled();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                    } else
                        out = s.unresolved(
                                Reason.READBACK_MISMATCH,
                                "Bitwig's Reverse ran but the clip did not read back reversed; arranger writes are"
                                        + " held.");
                    out.add("compared", compared);
                    out.add("ref", ref);
                    out.addProperty("op", "reverse");
                    undoStep(out, true);
                    return out;
                },
                done);
    }

    /**
     * The range Bitwig mirrors a clip's notes in (its clip reverse, 6.1.10 static analysis): the loop when the clip
     * loops, else its play range; a note at b lasting d moves to start + end - b - d (natively on 6.1.10 and 6.1.7, a
     * 4-beat clip mirrored 60@0, 64@1, 67@2.5 to 67@0.5, 64@2.5, 60@3.5).
     */
    static double[] mirrorRange(JsonObject row) {
        if (row.get("loopEnabled").getAsBoolean()) {
            JsonObject loop = row.getAsJsonObject("loop");
            double start = loop.get("start").getAsDouble();
            return new double[] {start, start + loop.get("length").getAsDouble()};
        }
        return new double[] {
            row.get("playStart").getAsDouble(), row.get("playStop").getAsDouble()
        };
    }

    /** {@code notes} mirrored in a range whose ends add up to {@code ends}, sorted. */
    static List<Note> mirrored(List<Note> notes, double ends) {
        List<Note> out = new ArrayList<>();
        for (Note n : notes)
            out.add(Note.canonical(
                    n.channel, n.pitch, ends - n.beatValue() - n.durationValue(), n.durationValue(), n.velocity));
        out.sort(Note.ORDER);
        return out;
    }

    /**
     * The notes without their operators and expressions, sorted: Reverse also reverses expression curves, so a note's
     * start values may change.
     */
    private static List<Note> plain(List<Note> notes) {
        List<Note> out = new ArrayList<>();
        for (Note n : notes) out.add(Note.canonical(n.channel, n.pitch, n.beatValue(), n.durationValue(), n.velocity));
        out.sort(Note.ORDER);
        return out;
    }

    private void unique(HostOperation op, JsonObject ref, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        write(
                op,
                s,
                access,
                () -> access.makeUnique(s.track, ref, s.check, s.beforeWrite),
                result -> {
                    boolean changed = result.get("changed").getAsBoolean();
                    if (changed) s.settled();
                    JsonObject out = Results.outcome(
                            changed ? Outcome.APPLIED : Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
                    out.add("ref", ref);
                    out.add("pattern", pattern(result));
                    out.addProperty("op", "makeUnique");
                    undoStep(out, changed);
                    return out;
                },
                done);
    }

    /** What a result says of the pattern a clip uses: how many clips use it. */
    private static JsonObject pattern(JsonObject result) {
        JsonObject out = new JsonObject();
        out.add("clips", result.get("patternClips"));
        return out;
    }

    /** What a native copy says of its side effects: nothing selected, one native Undo step when it wrote. */
    public static void undoStep(JsonObject out, boolean written) {
        out.addProperty("selectionSideEffect", NONE);
        out.addProperty("nativeUndo", written);
        out.addProperty("undoGroupingVerified", false);
    }

    /**
     * Runs {@code work} on the native thread and shapes its result on the controller thread; a failure after the write
     * was dispatched is unknown with the quarantine's next step, one before it is the request's error.
     */
    private <T> void write(
            HostOperation op,
            ArrangerModule.Session s,
            Access access,
            Supplier<T> work,
            Function<T, JsonObject> shape,
            Consumer<JsonObject> done) {
        HostOperation step = op.child();
        step.result.whenComplete((result, error) -> {
            if (error != null && !s.dispatched()) op.fail(error);
            else done.accept(s.finish(result, error));
        });
        scheduler.afterNative(step, access::execute, work, result -> step.result.complete(shape.apply(result)));
    }
}
