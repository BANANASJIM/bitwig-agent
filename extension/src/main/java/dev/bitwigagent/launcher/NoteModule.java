package dev.bitwigagent.launcher;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.RangeEdit;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.Consumer;
import java.util.function.Supplier;

/**
 * Note reads and writes of one clip, in one record shape and one range rule. Arranger clips are read and written
 * through the native binding only. With the exact native binding a
 * read sees every note without selecting anything and a write is one Undo step read back natively; without it the
 * public note grid is read and written window by window ({@link PublicNotes}).
 */
public final class NoteModule implements HostModule {
    static final Set<String> METHODS = Set.of("notes.get", "notes.set");
    /** A bound on a plain note's JSON, so the notes a response may list fit the message cap that requests share. */
    static final int NOTE_BYTES = 128;
    /** At most this many notes per response; a request of as many notes fits the same cap. */
    static final int NOTE_LIMIT = HostLimits.LIMITS.maxMessageBytes / NOTE_BYTES;
    /**
     * The JSON a response's notes may take: notes with operators and expressions are larger than {@link #NOTE_BYTES},
     * so the list also stops here; the rest of the result fits in the remainder.
     */
    static final int NOTES_BYTES = HostLimits.LIMITS.maxMessageBytes - (1 << 16);
    /** Why the public path does not read or write expressions. */
    private static final String PUBLIC_UNREAD =
            "the public API does not read them back (its getters do not return" + " what its setters take)";
    /** Expected or unexpected notes a readback mismatch lists. */
    private static final int MISMATCH_LIMIT = 16;

    private final LauncherState state;
    private final Scheduler scheduler;
    private final PublicNotes publicNotes;
    private final ArrangerModule arranger;
    final NativeNotes natives;

    public NoteModule(LauncherState state, NativeNotes natives, ArrangerModule arranger) {
        this.state = state;
        this.scheduler = state.scheduler;
        this.natives = natives;
        this.arranger = arranger;
        this.publicNotes = new PublicNotes(state);
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        NoteRange.require(p);
        if (!method.equals("notes.set")) return;
        if (p.has("update")) {
            if (p.has("notes") || !p.has("range"))
                throw Errors.invalid("update takes range and no notes: it changes the notes of that range");
            JsonObject update = p.getAsJsonObject("update");
            if (update.size() == 0) throw Errors.invalid("update names no field");
            return;
        }
        if (!p.has("range") && p.getAsJsonArray("notes").size() == 0)
            throw Errors.invalid(
                    "notes is empty: give range (e.g. \"all\") to clear that range, or list notes to write");
        NotePlan.rules(NotePlan.listed(p.getAsJsonArray("notes")), NoteRange.of(p), null);
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        boolean write = method.equals("notes.set");
        NoteRange range = NoteRange.of(p);
        NotePlan.Update update = write ? NotePlan.Update.of(p) : null;
        JsonArray notes = update != null ? new JsonArray() : write ? p.getAsJsonArray("notes") : null;
        List<NotePlan.Listed> listed = notes != null ? NotePlan.listed(notes) : null;
        if (ArrangerEdits.isArranger(p.getAsJsonObject("target"))) {
            arrangerNotes(op, p.getAsJsonObject("target"), range, listed, update);
            return;
        }
        state.targets.enterClip(op, p.getAsJsonObject("target"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            if (write) state.requireResolved(target.id(), target.scene());
            LauncherState.requireContent(target.slot);
            NativeNotes.Access access = natives.access(op);
            if (write) refuseUnread(listed, update, unread(access), access != null);
            if (update != null && access == null)
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE,
                        "update needs the native note binding, which this Bitwig does not have. Nothing was written.");
            if (access == null) state.acquire(op);
            if (write) {
                NotePlan plan = new NotePlan(listed, range, access != null, update);
                if (access != null) writeNative(op, target, range, plan, access);
                else
                    publicNotes.write(
                            op,
                            target,
                            listed,
                            range,
                            plan,
                            mismatch -> op.result.complete(publicWritten(target, range, plan, mismatch)));
            } else if (access != null) readNative(op, target, range, access);
            else publicNotes.read(op, target, range, read -> op.result.complete(publicRead(target, range, read)));
        });
    }

    /** The record keys this path cannot read back: the expressions without the native binding. */
    static List<String> unread(NativeNotes.Access access) {
        return access != null ? access.unread() : NoteFeatures.EXPRESSION_KEYS;
    }

    /** A listed note that names a key this path cannot read back is refused before anything is selected or written. */
    static void refuseUnread(
            List<NotePlan.Listed> listed, NotePlan.Update update, List<String> unread, boolean nativePath) {
        List<String> named = new ArrayList<>();
        for (NotePlan.Listed l : listed)
            for (String key : l.features.names(unread)) if (!named.contains(key)) named.add(key);
        if (update != null) for (String key : update.features.names(unread)) if (!named.contains(key)) named.add(key);
        if (named.isEmpty()) return;
        String fields = String.join(", ", named);
        throw Errors.notApplied(
                Reason.NATIVE_UNAVAILABLE,
                (nativePath
                                ? "This Bitwig's native note binding cannot read or write these fields: " + fields
                                : "Without the native note binding these fields are not written: " + fields + " ("
                                        + PUBLIC_UNREAD + ")")
                        + ". Nothing was written.");
    }

    // ---- arranger clips: native only ----

    /**
     * notes.get or notes.set ({@code listed} non-null) on an arranger clip, located by start and name on its track's
     * main lane: the same native read and one-transaction write as a launcher clip; there is no public path.
     */
    private void arrangerNotes(
            HostOperation op, JsonObject ref, NoteRange range, List<NotePlan.Listed> listed, NotePlan.Update update) {
        // Arranger clips have no public note path: an unbound port is the call's refusal.
        NativeNotes.Access access = natives.port.get(op);
        if (listed != null) refuseUnread(listed, update, access.unread(), true);
        ArrangerModule.Session s = arranger.open(op, ref, listed != null);
        if (listed == null) {
            scheduler.afterNative(
                    op,
                    access::execute,
                    () -> access.readArranger(s.track, ref, s.check),
                    clip -> op.result.complete(nativeRead(ref, range, clip, access.unread())));
            return;
        }
        NotePlan plan = new NotePlan(listed, range, true, update);
        List<Note> before = new ArrayList<>();
        scheduler.afterNative(
                op,
                access::execute,
                () -> access.editArranger(
                        s.track,
                        ref,
                        s.check,
                        observed -> {
                            before.addAll(observed.notes);
                            return plan.plan(observed.notes, observed.loopEnd());
                        },
                        s.beforeWrite),
                after -> op.result.complete(nativeWritten(
                        ref,
                        range,
                        plan,
                        before,
                        after,
                        s::settled,
                        () -> s.unresolved(Reason.READBACK_MISMATCH, "The notes did not read back as planned."))));
    }

    /**
     * notes.get of every arranger clip of {@code clips} in one native job on {@code op}: per clip an object with its
     * {@code result} (what notes.get returns) or its {@code error}, in order. Refused as a whole, as notes.get is,
     * while another native arranger operation is pending or when the note binding is missing.
     */
    public void readArranger(HostOperation parent, List<JsonObject> clips, Consumer<List<JsonObject>> done) {
        NativeNotes.Access access = natives.port.get(parent);
        HostOperation op = parent.child();
        Map<String, JsonObject> tracks = new LinkedHashMap<>();
        for (JsonObject clip : clips) {
            JsonObject track = clip.getAsJsonObject("track");
            tracks.putIfAbsent(track.get("id").getAsString(), track);
        }
        List<String> ids = new ArrayList<>(tracks.keySet());
        ArrangerModule.Session s = arranger.open(op, new ArrayList<>(tracks.values()), false);
        op.result.whenComplete((finished, error) -> {
            if (error == null) return;
            List<JsonObject> refused = new ArrayList<>();
            for (int i = 0; i < clips.size(); i++) {
                JsonObject entry = new JsonObject();
                entry.add("error", Errors.error(Errors.cause(error)));
                refused.add(entry);
            }
            scheduler.post(() -> done.accept(refused), 0);
        });
        scheduler.afterNative(
                op,
                access::execute,
                () -> {
                    List<Object> reads = new ArrayList<>();
                    for (JsonObject clip : clips) {
                        Object track = s.tracks.get(ids.indexOf(
                                clip.getAsJsonObject("track").get("id").getAsString()));
                        try {
                            reads.add(access.readArranger(track, clip, s.check));
                        } catch (RpcException refused) {
                            reads.add(refused);
                        }
                    }
                    return reads;
                },
                reads -> {
                    List<JsonObject> out = new ArrayList<>();
                    for (int i = 0; i < clips.size(); i++) {
                        JsonObject entry = new JsonObject();
                        if (reads.get(i) instanceof RpcException)
                            entry.add("error", Errors.error((RpcException) reads.get(i)));
                        else
                            entry.add(
                                    "result",
                                    nativeRead(
                                            clips.get(i), null, (NativeNotes.Observed) reads.get(i), access.unread()));
                        out.add(entry);
                    }
                    done.accept(out);
                    op.result.complete(new JsonObject());
                });
    }

    // ---- native ----

    private void readNative(HostOperation op, LauncherState.Target target, NoteRange range, NativeNotes.Access access) {
        String id = target.id(), expected = target.slot.api.name().get();
        Runnable check = state.nativeCheck(op, target);
        scheduler.afterNative(
                op,
                access::execute,
                () -> access.read(target.slot.api, id, expected, check),
                clip -> op.result.complete(nativeRead(state.clipRef(target), range, clip, access.unread())));
    }

    private static JsonObject nativeRead(
            JsonObject ref, NoteRange range, NativeNotes.Observed clip, List<String> unread) {
        JsonObject out = new JsonObject();
        out.add("ref", ref);
        out.add("loop", loop(clip.loopStart, clip.loopLength));
        listing(out, range, clip.notes);
        unreadFields(out, unread);
        out.addProperty("exact", true);
        return out;
    }

    /**
     * One native task: read every note, plan the range rule against them, write the change in one Undo step and read
     * the clip back; the outcome compares that readback with the planned content.
     */
    private void writeNative(
            HostOperation op, LauncherState.Target target, NoteRange range, NotePlan plan, NativeNotes.Access access) {
        state.guard(op, target);
        String id = target.id(), expected = target.slot.api.name().get();
        Runnable check = state.nativeCheck(op, target);
        LauncherState.Reservation reservation = state.reserve(op, target, "notes.set");
        List<Note> before = new ArrayList<>();
        try {
            scheduler.afterNative(
                    op,
                    access::execute,
                    () -> access.edit(
                            target.slot.api,
                            id,
                            expected,
                            check,
                            observed -> {
                                before.addAll(observed.notes);
                                return plan.plan(observed.notes, observed.loopEnd());
                            },
                            () -> {
                                check.run();
                                op.markDispatched();
                                state.promote(reservation);
                            }),
                    after -> {
                        if (plan.change.isEmpty()) state.releaseReservation(reservation);
                        op.result.complete(nativeWritten(
                                state.clipRef(target),
                                range,
                                plan,
                                before,
                                after,
                                () -> state.release(reservation),
                                () -> state.unresolved(
                                        new JsonObject(),
                                        Reason.READBACK_MISMATCH,
                                        "The notes did not read back as planned.")));
                    });
        } catch (RuntimeException | Error failure) {
            state.releaseReservation(reservation);
            throw failure;
        }
    }

    /**
     * The result of a native write: {@code release} lifts the write's hold when the readback matches the plan, and
     * {@code unresolved} makes the unknown result (its hold kept) when it does not.
     */
    private static JsonObject nativeWritten(
            JsonObject ref,
            NoteRange range,
            NotePlan plan,
            List<Note> before,
            NativeNotes.Observed after,
            Runnable release,
            Supplier<JsonObject> unresolved) {
        RangeEdit.Change<Note> change = plan.change;
        JsonObject out;
        if (change.isEmpty()) out = Results.outcome(Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
        else {
            List<Note> expected = new ArrayList<>(RangeEdit.apply(before, change));
            JsonObject mismatch = mismatch(expected, after.notes);
            if (mismatch == null) {
                out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                release.run();
            } else {
                out = unresolved.get();
                out.add("mismatch", mismatch);
            }
        }
        written(out, ref, range, change, NativeNotes.undo(true, change.isEmpty() ? 0 : 1), true);
        if (plan.matched >= 0) out.getAsJsonObject("summary").addProperty("matched", plan.matched);
        out.addProperty("count", after.notes.size());
        return out;
    }

    /** Notes expected but not read back and notes read back but not expected; null when they agree. */
    static JsonObject mismatch(List<Note> expected, List<Note> actual) {
        Map<Note, Integer> counts = new HashMap<>();
        for (Note n : actual) counts.merge(n, 1, Integer::sum);
        List<Note> missing = new ArrayList<>();
        for (Note n : expected) {
            int remaining = counts.getOrDefault(n, 0);
            if (remaining > 0) counts.put(n, remaining - 1);
            else missing.add(n);
        }
        List<Note> extra = new ArrayList<>();
        for (Map.Entry<Note, Integer> entry : counts.entrySet())
            for (int i = 0; i < entry.getValue(); i++) extra.add(entry.getKey());
        if (missing.isEmpty() && extra.isEmpty()) return null;
        JsonObject out = new JsonObject();
        out.add("missing", notes(missing));
        out.add("unexpected", notes(extra));
        return out;
    }

    private static JsonArray notes(List<Note> list) {
        list.sort(Note.ORDER);
        JsonArray out = new JsonArray();
        for (Note n : list.subList(0, Math.min(MISMATCH_LIMIT, list.size()))) out.add(n.json());
        return out;
    }

    // ---- public ----

    private JsonObject publicRead(LauncherState.Target target, NoteRange range, PublicNotes.Read read) {
        JsonObject out = new JsonObject();
        out.add("ref", state.clipRef(target));
        out.add(
                "loop",
                loop(state.clip.getLoopStart().get(), state.clip.getLoopLength().get()));
        listing(out, range, read.notes);
        unreadFields(out, NoteFeatures.EXPRESSION_KEYS);
        if (read.incomplete != null) {
            out.addProperty("complete", false);
            out.addProperty("incompleteReason", read.incomplete);
        }
        out.addProperty("exact", false);
        out.addProperty("onsetResolution", NoteGrid.BEAT_GRID);
        return out;
    }

    /** {@code mismatch}: null when every touched window read back as planned, else the window that did not. */
    private JsonObject publicWritten(LauncherState.Target target, NoteRange range, NotePlan plan, JsonObject mismatch) {
        RangeEdit.Change<Note> change = plan.change;
        int dispatched = change.insert.size() + change.update.size() + change.remove.size();
        JsonObject out;
        if (mismatch == null)
            out = Results.outcome(
                    change.isEmpty() ? Outcome.ALREADY_MATCHED : Outcome.APPLIED, Verification.API_READBACK);
        else {
            out = Results.unknown();
            out.addProperty("reason", Reason.READBACK_MISMATCH.wire());
            out.add("mismatch", mismatch);
        }
        written(out, state.clipRef(target), range, change, publicUndo(change, dispatched), false);
        return out;
    }

    /**
     * The undo of a public write: every note is its own step, and a note whose operators are set has a step per
     * setter, so the steps are not one per note.
     */
    private static String publicUndo(RangeEdit.Change<Note> change, int dispatched) {
        for (Note n : change.written()) if (!n.features.equals(NoteFeatures.NONE)) return NativeNotes.PER_STEP;
        return NativeNotes.undo(false, dispatched);
    }

    // ---- the note stage of clips.insert ----

    /** The notes of a clips.insert, canonical, after the rules that need no clip ({@code length} in beats). */
    public static List<Note> insertNotes(JsonArray notes, java.math.BigDecimal length) {
        List<NotePlan.Listed> listed = NotePlan.listed(notes);
        NotePlan.rules(listed, null, length);
        return NotePlan.fresh(listed);
    }

    /** noteWrite of a native clips.insert: the created clip, read back natively, against the requested notes. */
    JsonObject insertedNative(LauncherState.Target target, List<Note> requested, NativeNotes.Observed created) {
        JsonObject mismatch = mismatch(new ArrayList<>(requested), created.notes);
        JsonObject out;
        if (mismatch == null) out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        else {
            out = Results.unknown();
            out.addProperty("reason", Reason.READBACK_MISMATCH.wire());
            out.add("mismatch", mismatch);
        }
        RangeEdit.Change<Note> change = RangeEdit.plan(List.of(), requested, null, Note.KIND);
        written(out, state.clipRef(target), null, change, NativeNotes.ONE_STEP, true);
        out.addProperty("count", created.notes.size());
        return out;
    }

    /** The note stage of a public clips.insert: the listed notes written into the new clip like notes.set. */
    void insertPublic(HostOperation op, LauncherState.Target target, JsonArray notes) {
        List<NotePlan.Listed> listed = NotePlan.listed(notes);
        NotePlan plan = new NotePlan(listed, null, false, null);
        publicNotes.write(
                op,
                target,
                listed,
                null,
                plan,
                mismatch -> op.result.complete(publicWritten(target, null, plan, mismatch)));
    }

    // ---- results ----

    private static void written(
            JsonObject out,
            JsonObject ref,
            NoteRange range,
            RangeEdit.Change<Note> change,
            String undo,
            boolean exact) {
        out.add("ref", ref);
        if (range != null) out.add("range", range.json());
        JsonObject summary = new JsonObject();
        summary.addProperty("inserted", change.insert.size());
        summary.addProperty("updated", change.update.size());
        summary.addProperty("removed", change.remove.size());
        summary.addProperty("unchanged", change.unchanged);
        out.add("summary", summary);
        out.addProperty("undo", undo);
        out.addProperty("exact", exact);
    }

    /**
     * count, complete and notes of the range (all notes without one), capped at {@link #NOTE_LIMIT} notes and
     * {@link #NOTES_BYTES} of JSON.
     */
    private static void listing(JsonObject out, NoteRange range, List<Note> notes) {
        JsonArray list = new JsonArray();
        int count = 0;
        long bytes = 0;
        for (Note n : notes) {
            if (range != null && !range.test(n)) continue;
            if (count++ >= NOTE_LIMIT || bytes > NOTES_BYTES) continue;
            JsonObject json = n.json();
            bytes += json.toString().length() + 1;
            if (bytes <= NOTES_BYTES) list.add(json);
        }
        if (range != null) out.add("range", range.json());
        out.addProperty("count", count);
        out.addProperty("complete", count == list.size());
        out.add("notes", list);
    }

    /** Record keys this read could not see; absent when it saw every field. */
    private static void unreadFields(JsonObject out, List<String> unread) {
        if (unread.isEmpty()) return;
        JsonArray keys = new JsonArray();
        for (String key : unread) keys.add(key);
        out.add("unreadFields", keys);
    }

    private static JsonObject loop(double start, double length) {
        JsonObject loop = new JsonObject();
        loop.addProperty("start", start);
        loop.addProperty("length", length);
        return loop;
    }
}
