package dev.bitwigagent.arranger;

import com.bitwig.extension.controller.api.Application;
import com.bitwig.extension.controller.api.Clip;
import com.bitwig.extension.controller.api.Track;
import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueMatch;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.launcher.ClipCommands;
import dev.bitwigagent.launcher.NativeNotes;
import dev.bitwigagent.launcher.Note;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Predicate;

/**
 * Edits of one arranger clip through Bitwig's own arranger selection (S2, capability expansion §5.3). The clip is
 * located by its ref and checked before anything changes; then it is selected alone in the arranger's clip selection
 * and read back. Transpose, quantize and the loop and play fields go through the API's arranger cursor clip once it is
 * observed on the clip; a Bitwig clip command is dispatched under arranger focus; Split cuts at the arranger time
 * selection. Afterwards the user's selection (and focus, when it moved) and then the play position, which the selection
 * change moves, are put back on their own short operations, which never change the outcome; every result after the
 * selection says what was put back ({@code selectionSideEffect}, {@code focusSideEffect}, {@code positionSideEffect}).
 */
public final class ArrangerEdits {
    /** The native arranger selection; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The user's arranger clip selection and time selection, in the project of the clip {@code ref} names. */
        Object prior(Object trackProxy, JsonObject ref, Runnable check);

        /** Puts {@code prior} back and reads it back: true when both selections are again what they were. */
        boolean restore(Object prior, Runnable check);

        /** The row (as arranger.list reads it) of the clip {@code ref} names, by start and name; nothing selected. */
        JsonObject locate(Object trackProxy, JsonObject ref, Runnable check);

        /** Empties the arranger clip selection and its clip cursor, read back. */
        void clear(Object trackProxy, JsonObject ref, Runnable check);

        /** Selects the clip {@code ref} names alone in the arranger clip selection, read back; its row. */
        JsonObject select(Object trackProxy, JsonObject ref, Runnable check);

        /**
         * Splits the clip {@code ref} names at each beat of {@code at} (increasing, inside the clip) in one undo step and
         * reads the lane back: {clip: the first part's row, created: the other parts' rows}.
         */
        JsonObject split(Object trackProxy, JsonObject ref, double[] at, Runnable check, Runnable beforeWrite);

        /**
         * Slices the audio clip {@code ref} names in place with Bitwig's Slice in Place, by {@code mode} (the name of
         * its slice-in-place mode constant) and the onset {@code sensitivity}, in one undo step, and reads the lane
         * back: the rows of the clips that now cover the clip's span, in time order (one row when nothing was cut).
         */
        JsonArray sliceInPlace(
                Object trackProxy,
                JsonObject ref,
                String mode,
                double sensitivity,
                Runnable check,
                Runnable beforeWrite);

        /**
         * Bitwig's Consolidate on the arranger clips {@code refs} name, all on the main lane of the track behind
         * {@code trackProxy}, in one undo step, and reads the lane back: {clip: the one new clip's row, replaced: the
         * rows of the clips it took the place of, baked (a note clip only): the operator keys some replaced note
         * carried and no note of the new clip does}.
         */
        JsonObject consolidate(Object trackProxy, JsonArray refs, Runnable check, Runnable beforeWrite);

        /** The beat markers of every audio event of the audio clip {@code ref} names, in order: {sample time, tempo}. */
        List<double[]> markers(Object trackProxy, JsonObject ref, Runnable check);

        /**
         * Bitwig's Quantize Audio on the audio clip {@code ref} names, in its own Undo step, with fresh Quantize Audio
         * settings apart from the position {@code amount}, {@code grid} (the name of its quantize grid constant, null for
         * the fresh value) and the onset {@code sensitivity} (null for the fresh value). Into {@code settings}, also when
         * the call fails after the write: {@link #SETTINGS} restored, changed (with settingsChanged, the properties that
         * differ) or unknown, for the project's Quantize Audio settings.
         */
        void quantizeAudio(
                Object trackProxy,
                JsonObject ref,
                double amount,
                String grid,
                Double sensitivity,
                JsonObject settings,
                Runnable check,
                Runnable beforeWrite);
    }

    /** The result key saying whether the project's Quantize Audio settings came back as they were. */
    public static final String SETTINGS = "settingsSideEffect";

    /**
     * Bitwig's quantize grids by clips.quantize's grid: a quantize grid enum of its own, with no bar and other constant
     * names than the slice-in-place modes.
     */
    public static final Map<String, String> GRIDS = Map.of(
            "1/2", "HALFS",
            "1/4", "QUARTERS",
            "1/8", "EIGHTH",
            "1/16", "SIXTEENTH",
            "1/32", "THIRTY_SECONDS");

    /** Bitwig's slice-in-place modes by clips.slice's by. */
    public static final Map<String, String> IN_PLACE_MODES = Map.of(
            "onset", "ONSET",
            "bar", "BARS",
            "1/2", "HALFS",
            "1/4", "QUARTERS",
            "1/8", "EIGHTH",
            "1/16", "SIXTEENTH",
            "1/32", "THIRTY_SECONDS");
    /** The beats between the lines of each note grid; Slice in Place cuts on the arranger's lines, not the clip's. */
    private static final Map<String, Double> GRID_BEATS =
            Map.of("1/2", 2.0, "1/4", 1.0, "1/8", 0.5, "1/16", 0.25, "1/32", 0.125);

    /** The clips.set fields of an arranger clip that go through the arranger cursor clip, in write order. */
    public static final List<String> TIMING = List.of("loopEnabled", "loop", "shuffle", "accent");

    private static final List<String> GROOVE = List.of("shuffle", "accent");

    private static final String SELECTION = "selectionSideEffect", FOCUS = "focusSideEffect";
    /** Bitwig's Consolidate prints operators into fixed notes (User Guide, Operator Functions); the result says which. */
    static final String BAKED =
            "Bitwig's Consolidate printed at least these note operators into fixed notes (a clip with a fixed Seed prints"
                    + " Chance and Spread; Recurrence and Occurrence results are flattened); an operator some new notes still"
                    + " carry is not listed; notes.set the source notes back to keep them: ";

    private static final long RESTORE_NANOS = ArrangerRestore.NANOS;
    private static final double EPS = ArrangerNotes.EPS;
    private static final Map<String, ValueMatch> EXPECT =
            Map.of("name", ValueMatch.EXACT, "length", ValueMatch.raw(EPS));

    private final Scheduler scheduler;
    private final ArrangerModule arranger;
    private final Application application;
    private final Clip cursor;
    private final Track cursorTrack;
    private final PortHandle<Access> port;
    private final PortHandle<ClipCommands.Access> focus;
    private final PortHandle<NativeNotes.Access> notes;
    private final Transport transport;

    /** {@code cursor} is the API's arranger cursor clip, made during init. */
    public ArrangerEdits(
            Scheduler scheduler,
            ArrangerModule arranger,
            Application application,
            Clip cursor,
            PortHandle<Access> port,
            PortHandle<ClipCommands.Access> focus,
            PortHandle<NativeNotes.Access> notes,
            Transport transport) {
        this.scheduler = scheduler;
        this.arranger = arranger;
        this.application = application;
        this.cursor = cursor;
        this.port = port;
        this.focus = focus;
        this.notes = notes;
        this.transport = transport;
        transport.playPosition().markInterested();
        cursorTrack = cursor.getTrack();
        cursorTrack.channelId().markInterested();
        cursor.exists().markInterested();
        cursor.isLoopEnabled().markInterested();
        cursor.getLoopStart().markInterested();
        cursor.getLoopLength().markInterested();
        cursor.getPlayStart().markInterested();
        cursor.getPlayStop().markInterested();
        cursor.getShuffle().markInterested();
        cursor.getAccent().markInterested();
    }

    /** Whether a clip ref names an arranger clip (a lane position) rather than a launcher slot. */
    public static boolean isArranger(JsonObject clipRef) {
        return clipRef.has("lane");
    }

    /**
     * What a call puts back after each step: the user's arranger selection, keyboard focus when a command moved it,
     * and the play position, all as they were before the call's first step. One per call; a batch's entries share it.
     */
    private static final class Restore {
        private volatile Object prior, focus;
        private volatile boolean focusRead;
        /** Read and set on the controller thread only. */
        private Double position;
    }

    private Restore restore() {
        return new Restore();
    }

    // ---- transpose and quantize ----

    /** clips.transpose on an arranger clip: every note moves by semitones, read back natively. */
    public void transpose(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        int semitones = p.get("semitones").getAsInt();
        JsonObject ref = p.getAsJsonObject("target");
        noteEdit(
                op,
                arranger.open(op, ref, true),
                ref,
                "transpose",
                before -> {
                    int low = before.stream().mapToInt(n -> n.pitch).min().getAsInt(),
                            high = before.stream().mapToInt(n -> n.pitch).max().getAsInt();
                    if (low + semitones < 0 || high + semitones > 127)
                        throw Errors.invalid("transpose would move a note outside MIDI 0..127 (pitch range " + low
                                + ".." + high + ")");
                    List<Note> expected = new ArrayList<>();
                    for (Note n : before) expected.add(n.transposed(semitones));
                    expected.sort(Note.ORDER);
                    return expected::equals;
                },
                () -> cursor.transpose(semitones),
                (s, before, now) -> s.unresolved(
                        now.equals(before) ? Reason.NOT_OBSERVED : Reason.READBACK_MISMATCH,
                        "The transpose was sent but the notes did not read back moved by " + semitones
                                + " semitones; arranger writes are held."),
                done);
    }

    /** clips.quantize on an arranger clip: Quantize Audio on an audio clip, the cursor clip's quantize otherwise. */
    public void quantize(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject ref = p.getAsJsonObject("target");
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        scheduler.afterNative(op, access::execute, () -> access.locate(s.track, ref, s.check), row -> {
            if ("audio".equals(row.get("kind").getAsString())) quantizeAudio(op, s, ref, p, done);
            else quantizeNotes(op, s, ref, p, done);
        });
    }

    /**
     * Verified by the same notes apart from their starts (by channel, pitch, velocity and duration) with at least one
     * start moved. Amount 1 snaps to the host grid and is idempotent, so nothing moved there is not_observed without a
     * hold.
     */
    private void quantizeNotes(
            HostOperation op, ArrangerModule.Session s, JsonObject ref, JsonObject p, Consumer<JsonObject> done) {
        if (p.has("grid") || p.has("sensitivity"))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "grid and sensitivity take an audio clip");
        double amount = p.get("amount").getAsDouble();
        noteEdit(
                op,
                s,
                ref,
                "quantize",
                before -> now -> !now.equals(before) && unplaced(now).equals(unplaced(before)),
                () -> cursor.quantize(amount),
                (session, before, now) -> {
                    if (amount == 1 && now.equals(before)) {
                        session.settled();
                        JsonObject out = Results.unknown();
                        out.addProperty("reason", Reason.NOT_OBSERVED.wire());
                        out.addProperty("note", "no start moved: already on the host quantize grid; nothing is held");
                        return out;
                    }
                    return session.unresolved(
                            now.equals(before) ? Reason.NOT_OBSERVED : Reason.READBACK_MISMATCH,
                            "The quantize was sent but the notes did not read back as quantized; arranger writes are"
                                    + " held.");
                },
                done);
    }

    /** The result of a note edit whose notes never read back as expected. */
    private interface Unmatched {
        JsonObject result(ArrangerModule.Session s, List<Note> before, List<Note> now);
    }

    /** Selects the note clip, sends {@code write} through the cursor clip and waits for {@code plan}'s readback. */
    private void noteEdit(
            HostOperation op,
            ArrangerModule.Session s,
            JsonObject ref,
            String kind,
            Function<List<Note>, Predicate<List<Note>>> plan,
            Runnable write,
            Unmatched unmatched,
            Consumer<JsonObject> done) {
        NativeNotes.Access reader = notes.get(op);
        List<Note> before = new ArrayList<>();
        step(
                op,
                s,
                ref,
                restore(),
                false,
                Pick.VIA_CURSOR,
                row -> {
                    requireNotes(row, kind);
                    before.addAll(read(reader, s, ref));
                    if (before.isEmpty())
                        throw Errors.notApplied(Reason.NO_NOTES, "The clip has no notes to " + kind + ".");
                    return plan.apply(before);
                },
                (step, expected, row) -> awaitCursor(step, s, row, () -> {
                    s.beforeWrite.run();
                    write.run();
                    awaitNotes(
                            step,
                            s,
                            ref,
                            reader,
                            expected,
                            now -> {
                                s.settled();
                                JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                                out.add("compared", compared(before, now));
                                return out;
                            },
                            now -> unmatched.result(s, before, now));
                }),
                out -> {
                    out.addProperty("op", kind);
                    out.add("ref", ref);
                    done.accept(out);
                });
    }

    private static void requireNotes(JsonObject row, String what) {
        if (!"instrument".equals(row.get("kind").getAsString()))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, what + " takes a note clip; this arranger clip is not.");
    }

    /** The notes without their starts, as a multiset: what quantize must leave alone. */
    private static Map<List<Object>, Integer> unplaced(List<Note> notes) {
        Map<List<Object>, Integer> out = new HashMap<>();
        for (Note n : notes)
            out.merge(List.of(n.channel, n.pitch, n.velocity, n.duration, n.features), 1, Integer::sum);
        return out;
    }

    // ---- quantize audio ----

    /**
     * Quantize Audio on an arranger audio clip with fresh settings: Bitwig moves beat markers on the clip's transients
     * toward the grid and computes their tempos after its Undo step (X12g probe, 6.1.7), so the markers are read until
     * every tempo is set and then compared with before. Nothing is selected and the arranger selection is left as it was
     * (X12g native run with a clip selected). The project's Quantize Audio settings are set for the call and put back in
     * the same native task; settingsSideEffect says whether they read back as before, on success and failure alike.
     */
    private void quantizeAudio(
            HostOperation op, ArrangerModule.Session s, JsonObject ref, JsonObject p, Consumer<JsonObject> done) {
        double amount = p.get("amount").getAsDouble();
        String grid = p.has("grid") ? GRIDS.get(p.get("grid").getAsString()) : null;
        Double sensitivity = p.has("sensitivity") ? p.get("sensitivity").getAsDouble() : null;
        Access access = port.get(op);
        JsonObject settings = new JsonObject();
        HostOperation step = op.child();
        step.result.whenComplete((result, error) -> {
            if (error != null && !s.dispatched()) op.fail(error);
            else {
                JsonObject out = s.finish(result, error);
                for (Map.Entry<String, JsonElement> entry : settings.entrySet())
                    out.add(entry.getKey(), entry.getValue());
                out.addProperty("op", "quantize");
                out.add("ref", ref);
                done.accept(out);
            }
        });
        List<double[]> before = new ArrayList<>();
        scheduler.afterNative(
                step,
                access::execute,
                () -> {
                    before.addAll(access.markers(s.track, ref, s.check));
                    access.quantizeAudio(s.track, ref, amount, grid, sensitivity, settings, s.check, s.beforeWrite);
                    return true;
                },
                sent -> awaitMarkers(step, s, ref, access, before));
    }

    /** Reads the clip's beat markers until every tempo is set or the deadline passes, then compares them. */
    private void awaitMarkers(
            HostOperation step, ArrangerModule.Session s, JsonObject ref, Access access, List<double[]> before) {
        long until = scheduler.deadlineUntil(step);
        scheduler.afterNative(step, access::execute, () -> access.markers(s.track, ref, s.check), now -> {
            boolean set = now.stream().allMatch(marker -> marker[1] > 0);
            if (set || scheduler.expired(until)) step.result.complete(quantized(s, before, now, set));
            else scheduler.schedule(step, () -> awaitMarkers(step, s, ref, access, before), Scheduler.POLL_MS);
        });
    }

    /**
     * Markers that changed are applied. Markers set and unchanged are not_observed without a hold at any amount: Bitwig
     * computed them and nothing moved. Markers whose tempos are still unset at the deadline hold arranger writes.
     */
    private static JsonObject quantized(
            ArrangerModule.Session s, List<double[]> before, List<double[]> now, boolean set) {
        boolean same = before.size() == now.size()
                && java.util.stream.IntStream.range(0, now.size())
                        .allMatch(i -> Arrays.equals(before.get(i), now.get(i)));
        if (set && !same) {
            s.settled();
            JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
            JsonObject compared = new JsonObject();
            compared.addProperty("markersBefore", before.size());
            compared.addProperty("markersAfter", now.size());
            out.add("compared", compared);
            return out;
        }
        if (set) {
            s.settled();
            JsonObject out = Results.unknown();
            out.addProperty("reason", Reason.NOT_OBSERVED.wire());
            out.addProperty("note", "no beat marker changed; probably already quantized to this grid; nothing is held");
            return out;
        }
        return s.unresolved(
                Reason.NOT_OBSERVED,
                "Quantize Audio was sent but Bitwig did not finish its beat markers in time; arranger writes are held.");
    }

    // ---- loop and play fields ----

    /**
     * The TIMING fields of a clips.set on an arranger clip, written through the cursor clip and read back natively;
     * {@code done} gets {fields: per-field results, selectionSideEffect}. {@code expect} (name, length) is compared
     * first when no earlier step of the set compared it.
     */
    public void timing(HostOperation op, JsonObject ref, JsonObject p, JsonObject expect, Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        step(
                op,
                s,
                ref,
                restore(),
                false,
                Pick.VIA_CURSOR,
                row -> {
                    if (expect != null) {
                        JsonObject observed = new JsonObject();
                        observed.add("name", row.get("name"));
                        observed.add("length", row.get("length"));
                        ValueMatch.requireExpected(expect, observed, EXPECT);
                    }
                    return row;
                },
                (step, located, row) -> {
                    boolean groove = GROOVE.stream().anyMatch(p::has);
                    if (!groove && matches(p, row)) {
                        step.result.complete(fields(p, row, requested(p)));
                        return;
                    }
                    awaitCursor(step, s, row, () -> {
                        JsonObject current = grooved(row);
                        Set<String> already = new HashSet<>();
                        for (String key : requested(p)) if (matches(key, p.get(key), current)) already.add(key);
                        if (already.equals(requested(p))) {
                            step.result.complete(fields(p, current, already));
                            return;
                        }
                        s.beforeWrite.run();
                        writeTiming(p);
                        awaitRow(step, s, ref, access, p, now -> {
                            s.settled();
                            return fields(p, now, already);
                        });
                    });
                },
                done);
    }

    private JsonObject grooved(JsonObject row) {
        JsonObject out = row.deepCopy();
        out.addProperty("shuffle", cursor.getShuffle().get());
        out.addProperty("accent", cursor.getAccent().get());
        return out;
    }

    private void writeTiming(JsonObject p) {
        if (p.has("shuffle")) cursor.getShuffle().set(p.get("shuffle").getAsBoolean());
        if (p.has("accent")) cursor.getAccent().setImmediately(p.get("accent").getAsDouble());
        if (p.has("loopEnabled"))
            cursor.isLoopEnabled().set(p.get("loopEnabled").getAsBoolean());
        if (p.has("loop")) {
            JsonObject loop = p.getAsJsonObject("loop");
            if (loop.has("start")) cursor.getLoopStart().set(loop.get("start").getAsDouble());
            if (loop.has("length"))
                cursor.getLoopLength().set(loop.get("length").getAsDouble());
        }
    }

    /** Polls the clip's native row until every requested field reads back; past the deadline, each field's own outcome. */
    private void awaitRow(
            HostOperation step,
            ArrangerModule.Session s,
            JsonObject ref,
            Access access,
            JsonObject p,
            Function<JsonObject, JsonObject> matched) {
        long until = scheduler.deadlineUntil(step) - RESTORE_NANOS;
        scheduler.afterNative(step, access::execute, () -> access.locate(s.track, ref, s.check), located -> {
            JsonObject now = follows(s.id, located) ? grooved(located) : located;
            if (matches(p, now)) step.result.complete(matched.apply(now));
            else if (scheduler.expired(until)) step.result.complete(unmatched(s, p, now));
            else scheduler.schedule(step, () -> awaitRow(step, s, ref, access, p, matched), Scheduler.POLL_MS);
        });
    }

    /** Fields that read back are applied, the others unknown; arranger writes stay held when any is unknown. */
    private static JsonObject unmatched(ArrangerModule.Session s, JsonObject p, JsonObject row) {
        JsonObject fields = new JsonObject();
        for (String key : TIMING)
            if (p.has(key))
                fields.add(
                        key,
                        matches(key, p.get(key), row)
                                ? Results.field(
                                        p.get(key),
                                        observed(key, p.get(key), row),
                                        Outcome.APPLIED,
                                        null,
                                        verification(key))
                                : Results.unknownField(
                                        p.get(key), observed(key, p.get(key), row), Reason.READBACK_MISMATCH));
        JsonObject out = s.unresolved(
                Reason.READBACK_MISMATCH, "Clip fields were sent but did not all read back; arranger writes are held.");
        out.add("fields", fields);
        return out;
    }

    /** Every requested field with {@code outcome}, compared with {@code row}. */
    private static Set<String> requested(JsonObject p) {
        Set<String> keys = new LinkedHashSet<>();
        for (String key : TIMING) if (p.has(key)) keys.add(key);
        return keys;
    }

    private static JsonObject fields(JsonObject p, JsonObject row, Set<String> already) {
        JsonObject fields = new JsonObject();
        for (String key : requested(p))
            fields.add(
                    key,
                    Results.field(
                            p.get(key),
                            observed(key, p.get(key), row),
                            already.contains(key) ? Outcome.ALREADY_MATCHED : Outcome.APPLIED,
                            null,
                            verification(key)));
        JsonObject out = new JsonObject();
        Results.stamp(
                out, Results.worst(fields.asMap().values()), fields.asMap().values());
        out.add("fields", fields);
        return out;
    }

    private static Verification verification(String key) {
        return GROOVE.contains(key) ? Verification.API_READBACK : Verification.NATIVE_READBACK;
    }

    private static boolean matches(JsonObject p, JsonObject row) {
        for (String key : TIMING) if (p.has(key) && !matches(key, p.get(key), row)) return false;
        return true;
    }

    private static boolean matches(String key, JsonElement requested, JsonObject row) {
        if (!row.has(key)) return false;
        if (key.equals("loopEnabled") || key.equals("shuffle"))
            return requested.getAsBoolean() == row.get(key).getAsBoolean();
        if (key.equals("accent")) return ValueMatch.NORMALIZED.matches(requested, row.get(key));
        if (!key.equals("loop"))
            return near(requested.getAsDouble(), row.get(key).getAsDouble());
        JsonObject loop = row.getAsJsonObject("loop");
        for (Map.Entry<String, JsonElement> e : requested.getAsJsonObject().entrySet())
            if (!near(e.getValue().getAsDouble(), loop.get(e.getKey()).getAsDouble())) return false;
        return true;
    }

    /** The row's value of a requested field, in the request's shape (loop: only the members requested). */
    private static JsonElement observed(String key, JsonElement requested, JsonObject row) {
        if (!key.equals("loop")) return row.get(key);
        JsonObject out = new JsonObject();
        for (String member : requested.getAsJsonObject().keySet())
            out.add(member, row.getAsJsonObject("loop").get(member));
        return out;
    }

    // ---- Bitwig clip commands ----

    /**
     * {@code command} on the arranger note clip {@code ref} names, under arranger focus, verified by its notes
     * changing.
     */
    private void command(
            HostOperation op,
            JsonObject ref,
            ClipCommands.Command command,
            Restore restore,
            Consumer<JsonObject> done) {
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        ClipCommands.Access commands = focus.get(op);
        NativeNotes.Access reader = notes.get(op);
        step(
                op,
                s,
                ref,
                restore,
                true,
                Pick.SELECT,
                row -> {
                    admit(command, row);
                    return read(reader, s, ref);
                },
                (step, before, row) -> scheduler.afterNative(
                        step,
                        access::execute,
                        () -> {
                            // Focus and selection again right before the dispatch, read back.
                            access.select(s.track, ref, s.check);
                            return commands.focusArranger(s.check);
                        },
                        focused -> {
                            if (!focused) throw notFocused();
                            s.beforeWrite.run();
                            for (String action : command.actions)
                                application.getAction(action).invoke();
                            awaitNotes(
                                    step,
                                    s,
                                    ref,
                                    reader,
                                    now -> !now.equals(before),
                                    now -> {
                                        s.settled();
                                        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                                        out.add("compared", compared(before, now));
                                        return out;
                                    },
                                    now -> s.unresolved(
                                            Reason.NOT_OBSERVED,
                                            "Bitwig's " + command.name
                                                    + " was sent but its effect was not observed; arranger"
                                                    + " writes are held."));
                        }),
                out -> {
                    out.addProperty("op", command.name);
                    out.add("ref", ref);
                    out.add("actions", command.actionsJson());
                    done.accept(out);
                });
    }

    /**
     * Refuses a command that does not run on arranger clips, and any arranger clip but a note clip: on an arranger
     * audio clip Bitwig ran normalize and gain on the previously selected clip (X9a native E2E, 6.1.7), so no audio
     * command is sent there.
     */
    private static void admit(ClipCommands.Command command, JsonObject row) {
        if (!command.arranger)
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, command.name + " takes launcher clips only.");
        if (!row.get("kind").getAsString().equals("instrument"))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    command.name + " on an arranger clip takes note clips only; audio clips are not reached reliably.");
        ClipCommands.verify(command, ClipCommands.Kind.NOTES);
    }

    static RpcException notFocused() {
        return Errors.notApplied(
                Reason.NOT_READY,
                "Keyboard focus did not reach the arranger timeline; nothing was sent. Show the Arrange view's "
                        + "timeline and close any dialog, then retry.");
    }

    /**
     * {@code command} on each arranger clip of {@code refs} in order ({@link ArrangerBatch}): every target is located
     * and its kind checked before any is written.
     */
    public void transform(HostOperation op, JsonArray refs, ClipCommands.Command command, Consumer<JsonObject> done) {
        Restore restore = restore();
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
                            () -> {
                                admit(command, access.locate(s.track, ref, s.check));
                                return true;
                            },
                            admitted -> check.result.complete(new JsonObject()));
                },
                (entry, ref, written) -> command(entry, ref, command, restore, written),
                done);
    }

    // ---- split ----

    /**
     * clips.split: the clip cut at each beat of at with Bitwig's Split on the arranger time selection; the result's
     * ref is the first part's and created lists the others.
     */
    public void split(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonObject ref = p.getAsJsonObject("target");
        JsonArray points = p.getAsJsonArray("at");
        double[] at = new double[points.size()];
        for (int i = 0; i < at.length; i++) at[i] = points.get(i).getAsDouble();
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        step(
                op,
                s,
                ref,
                restore(),
                false,
                Pick.NONE,
                row -> {
                    double start = row.get("start").getAsDouble(),
                            end = row.get("end").getAsDouble();
                    for (double point : at)
                        if (point <= start + EPS || point >= end - EPS)
                            throw Errors.notApplied(
                                    Reason.INVALID_PARAMS,
                                    "at " + point + " is not strictly inside the clip (" + start + ".." + end
                                            + "); nothing was split.");
                    return row;
                },
                (step, located, row) -> scheduler.afterNative(
                        step, access::execute, () -> access.split(s.track, ref, at, s.check, s.beforeWrite), result -> {
                            s.settled();
                            JsonObject clip = result.getAsJsonObject("clip");
                            JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                            out.add(
                                    "ref",
                                    s.clipRef(
                                            clip.get("start").getAsDouble(),
                                            clip.get("name").getAsString()));
                            JsonArray created = new JsonArray();
                            for (JsonElement part : result.getAsJsonArray("created")) {
                                JsonObject row2 = part.getAsJsonObject();
                                created.add(s.clipRef(
                                        row2.get("start").getAsDouble(),
                                        row2.get("name").getAsString()));
                            }
                            out.add("created", created);
                            out.addProperty("nativeUndo", true);
                            out.addProperty("undoGroupingVerified", false);
                            step.result.complete(out);
                        }),
                out -> {
                    out.addProperty("op", "split");
                    done.accept(out);
                });
    }

    // ---- slice in place ----

    /**
     * clips.slice to inPlace: the audio clip cut into clips on its lane by {@code mode} and {@code sensitivity}, read
     * back as the clips that cover its span end to end; clips lists their refs in time order. Nothing cut (no onset
     * found) reads back as the clip alone: unknown/not_observed without a hold.
     */
    public void sliceInPlace(
            HostOperation op, JsonObject ref, String by, double sensitivity, Consumer<JsonObject> done) {
        String mode = IN_PLACE_MODES.get(by);
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        step(
                op,
                s,
                ref,
                restore(),
                false,
                Pick.NONE,
                row -> {
                    if (!"audio".equals(row.get("kind").getAsString()))
                        throw Errors.notApplied(
                                Reason.UNSUPPORTED_SCOPE, "clips.slice to inPlace takes an audio clip.");
                    requireGridLine(by, row);
                    return row;
                },
                (step, located, row) -> scheduler.afterNative(
                        step,
                        access::execute,
                        () -> access.sliceInPlace(s.track, ref, mode, sensitivity, s.check, s.beforeWrite),
                        parts -> {
                            s.settled();
                            step.result.complete(sliced(s, parts));
                        }),
                done);
    }

    /**
     * clips.consolidate: Bitwig's Consolidate on arranger clips of one track, without a selection (it selects the new
     * clip; the user's selection and the play position are put back after).
     */
    public void consolidate(HostOperation op, JsonObject p, Consumer<JsonObject> done) {
        JsonArray refs = p.getAsJsonArray("targets");
        JsonObject ref = refs.get(0).getAsJsonObject();
        ArrangerModule.Session s = arranger.open(op, ref, true);
        Access access = port.get(op);
        step(
                op,
                s,
                ref,
                restore(),
                false,
                Pick.NONE,
                row -> row,
                (step, located, row) -> scheduler.afterNative(
                        step,
                        access::execute,
                        () -> access.consolidate(s.track, refs, s.check, s.beforeWrite),
                        joined -> {
                            s.settled();
                            JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                            out.addProperty("op", "consolidate");
                            JsonObject clip = placed(s, joined.getAsJsonObject("clip"));
                            out.add("ref", clip.get("ref"));
                            out.add("clip", clip);
                            JsonArray replaced = new JsonArray();
                            for (JsonElement r : joined.getAsJsonArray("replaced"))
                                replaced.add(placed(s, r.getAsJsonObject()));
                            out.add("replaced", replaced);
                            JsonArray baked = joined.getAsJsonArray("baked");
                            if (baked != null) {
                                out.add("baked", baked);
                                if (baked.size() > 0) Results.addWarning(out, BAKED + baked + ".");
                            }
                            out.addProperty("nativeUndo", true);
                            step.result.complete(out);
                        }),
                done);
    }

    /** A clip row as {ref, start, length}. */
    private static JsonObject placed(ArrangerModule.Session s, JsonObject row) {
        JsonObject clip = new JsonObject();
        clip.add(
                "ref", s.clipRef(row.get("start").getAsDouble(), row.get("name").getAsString()));
        clip.add("start", row.get("start"));
        clip.add("length", row.get("length"));
        return clip;
    }

    /** Refuses a note grid with no line strictly inside the clip: Bitwig would cut nothing. */
    private static void requireGridLine(String by, JsonObject row) {
        Double step = GRID_BEATS.get(by);
        if (step == null) return;
        double start = row.get("start").getAsDouble(), end = row.get("end").getAsDouble();
        if (Math.ceil((start + EPS) / step) * step >= end - EPS)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "No " + by + " grid line lies inside the clip (" + start + ".." + end + "); nothing was sliced.");
    }

    private static JsonObject sliced(ArrangerModule.Session s, JsonArray parts) {
        if (parts.size() == 1) {
            JsonObject out = Results.unknown();
            out.addProperty("reason", Reason.NOT_OBSERVED.wire());
            out.addProperty("note", "nothing was cut: no slice point inside the clip; nothing is held");
            return out;
        }
        JsonArray clips = new JsonArray();
        for (JsonElement part : parts) clips.add(placed(s, part.getAsJsonObject()));
        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        out.addProperty("op", "slice");
        out.add("clips", clips);
        out.addProperty("slices", clips.size());
        out.addProperty("nativeUndo", true);
        return out;
    }

    // ---- the shared step ----

    /** What a step does once the clip is selected, on the controller thread. */
    private interface Then<T> {
        void run(HostOperation step, T admitted, JsonObject row);
    }

    /** How a step selects its clip: not at all, alone in the clip selection, or so the cursor clip must move to it. */
    private enum Pick {
        NONE,
        SELECT,
        VIA_CURSOR
    }

    /**
     * One step on the clip {@code ref} names under {@code s}. On the native thread: the clip is located and {@code
     * admit} checks its row (a refusal fails {@code op} with nothing changed); the user's selection, and focus when
     * {@code focused}, are recorded once per call; focus moves to the arranger timeline when {@code focused}; then the
     * clip is selected as {@code pick} says. VIA_CURSOR first empties the selection and its clip cursor and waits for
     * the API cursor clip to be observed empty, so the cursor clip seen afterwards has moved to this clip and is not a
     * look-alike that held the previous selection. Then {@code then} runs on the controller thread. Whatever the step
     * ends with after that, the selection (and focus) is put back before {@code done} gets the result; a failure after
     * the write was dispatched is unknown and keeps arranger writes held.
     */
    private <T> void step(
            HostOperation op,
            ArrangerModule.Session s,
            JsonObject ref,
            Restore restore,
            boolean focused,
            Pick pick,
            Function<JsonObject, T> admit,
            Then<T> then,
            Consumer<JsonObject> done) {
        Access access = port.get(op);
        ClipCommands.Access commands = focused ? focus.get(op) : null;
        if (restore.position == null)
            restore.position = transport.playPosition().get();
        HostOperation step = op.child();
        AtomicBoolean changing = new AtomicBoolean();
        step.result.whenComplete((result, error) -> {
            if (!changing.get()) {
                if (error == null) done.accept(result);
                else op.fail(error);
                return;
            }
            putBack(access, commands, restore, s.finish(result, error), done);
        });
        scheduler.afterNative(
                step,
                access::execute,
                () -> {
                    JsonObject row = access.locate(s.track, ref, s.check);
                    T admitted = admit.apply(row);
                    if (restore.prior == null) restore.prior = access.prior(s.track, ref, s.check);
                    if (focused) {
                        if (!restore.focusRead) {
                            restore.focus = commands.focused(s.check);
                            restore.focusRead = true;
                        }
                        if (!commands.focusArranger(s.check)) {
                            // A focus request that half-moved focus is undone before refusing.
                            refocus(commands, restore, s.check);
                            throw notFocused();
                        }
                    }
                    changing.set(true);
                    if (pick == Pick.VIA_CURSOR) access.clear(s.track, ref, s.check);
                    return new Selected<>(admitted, pick == Pick.SELECT ? access.select(s.track, ref, s.check) : row);
                },
                selected -> {
                    if (pick != Pick.VIA_CURSOR) {
                        then.run(step, selected.admitted, selected.row);
                        return;
                    }
                    scheduler.poll(
                            step,
                            scheduler.observeUntil(step),
                            () -> !cursor.exists().get(),
                            () -> scheduler.afterNative(
                                    step,
                                    access::execute,
                                    () -> access.select(s.track, ref, s.check),
                                    row -> then.run(step, selected.admitted, row)),
                            () -> {
                                throw Errors.notApplied(
                                        Reason.NOT_READY,
                                        "Bitwig's arranger cursor clip was not observed leaving the previous selection;"
                                                + " nothing was sent.");
                            });
                });
    }

    /** What a step's native part hands to its controller part. */
    private static final class Selected<T> {
        final T admitted;
        final JsonObject row;

        Selected(T admitted, JsonObject row) {
            this.admitted = admitted;
            this.row = row;
        }
    }

    /**
     * Puts focus (when a command moved it) and the selection back on their own short operation ({@link
     * ArrangerRestore}), then the play position.
     */
    private void putBack(
            Access access, ClipCommands.Access commands, Restore restore, JsonObject out, Consumer<JsonObject> done) {
        List<ArrangerRestore.Item> items = new ArrayList<>();
        if (commands != null)
            items.add(new ArrangerRestore.Item(
                    FOCUS, "restored", "arranger", check -> commands.refocus(restore.focus, check)));
        items.add(new ArrangerRestore.Item(
                SELECTION, "restored", "replaced", check -> access.restore(restore.prior, check)));
        ArrangerRestore.run(
                scheduler,
                access::execute,
                items,
                out,
                put -> ArrangerRestore.position(scheduler, transport, restore.position, put, done));
    }

    /** Moves focus back to what it was before the call; false when that is not confirmed or the binding throws. */
    private static boolean refocus(ClipCommands.Access commands, Restore restore, Runnable check) {
        try {
            return commands.refocus(restore.focus, check);
        } catch (RuntimeException failure) {
            return false;
        }
    }

    // ---- reading back ----

    /** Waits until the arranger cursor clip is observed on the selected clip, then runs {@code write}. */
    private void awaitCursor(HostOperation step, ArrangerModule.Session s, JsonObject row, Runnable write) {
        scheduler.poll(step, scheduler.observeUntil(step), () -> follows(s.id, row), write, () -> {
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Bitwig's arranger cursor clip was not observed on the selected clip; nothing was sent.");
        });
    }

    /** Whether the cursor clip is on the track and shows the row's loop and play values. */
    private boolean follows(String trackId, JsonObject row) {
        JsonObject loop = row.getAsJsonObject("loop");
        return cursor.exists().get()
                && trackId.equals(cursorTrack.channelId().get())
                && cursor.isLoopEnabled().get() == row.get("loopEnabled").getAsBoolean()
                && near(cursor.getLoopStart().get(), loop.get("start").getAsDouble())
                && near(cursor.getLoopLength().get(), loop.get("length").getAsDouble())
                && near(cursor.getPlayStart().get(), row.get("playStart").getAsDouble())
                && near(cursor.getPlayStop().get(), row.get("playStop").getAsDouble());
    }

    /** Reads the notes natively until {@code done} holds; past the deadline, {@code unmatched}'s result. */
    private void awaitNotes(
            HostOperation step,
            ArrangerModule.Session s,
            JsonObject ref,
            NativeNotes.Access reader,
            Predicate<List<Note>> done,
            Function<List<Note>, JsonObject> matched,
            Function<List<Note>, JsonObject> unmatched) {
        long until = scheduler.deadlineUntil(step) - RESTORE_NANOS;
        scheduler.afterNative(step, reader::execute, () -> read(reader, s, ref), now -> {
            if (done.test(now)) step.result.complete(matched.apply(now));
            else if (scheduler.expired(until)) step.result.complete(unmatched.apply(now));
            else
                scheduler.schedule(
                        step, () -> awaitNotes(step, s, ref, reader, done, matched, unmatched), Scheduler.POLL_MS);
        });
    }

    private static List<Note> read(NativeNotes.Access reader, ArrangerModule.Session s, JsonObject ref) {
        List<Note> out = new ArrayList<>(reader.readArranger(s.track, ref, s.check).notes);
        out.sort(Note.ORDER);
        return out;
    }

    private static JsonObject compared(List<Note> before, List<Note> after) {
        JsonObject out = new JsonObject();
        out.addProperty("notesBefore", before.size());
        out.addProperty("notesAfter", after.size());
        return out;
    }

    private static boolean near(double a, double b) {
        return Math.abs(a - b) <= EPS;
    }
}
