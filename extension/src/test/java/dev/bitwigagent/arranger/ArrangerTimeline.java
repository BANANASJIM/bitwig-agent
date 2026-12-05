package dev.bitwigagent.arranger;

import com.bitwig.extension.controller.api.*;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.ScheduledTasks;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.RangeEdit;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.launcher.NativeNotes;
import dev.bitwigagent.launcher.Note;
import dev.bitwigagent.launcher.NoteFeatures;
import java.util.*;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * One track's arranger timeline in memory, for consumer tests: its clips and notes, the arranger clip selection and
 * time selection, and an API arranger cursor clip that follows the selection when {@link #follow}. Never native
 * evidence.
 */
public final class ArrangerTimeline implements ArrangerEdits.Access {
    /** One arranger clip. */
    public static final class Clip {
        public double start, length, loopStart, loopLength, playStart, playStop;
        public String name, kind = "instrument";
        public boolean loopEnabled = true, shuffle;
        public double accent = 0.5;
        public final List<Note> notes = new ArrayList<>();
        /** An audio clip's beat markers: {sample time, tempo}. */
        public final List<double[]> markers = new ArrayList<>();
        /** An audio clip's events: each one's sample range {start, end}. */
        public final List<double[]> ranges = new ArrayList<>();

        Clip(double start, double length, String name) {
            this.start = start;
            this.length = length;
            this.name = name;
            loopLength = length;
            playStop = length;
        }
    }

    public final List<Clip> clips = new ArrayList<>();
    private List<Clip> selection = new ArrayList<>(), shown = new ArrayList<>();
    /** Host time the API cursor clip takes to show a changed selection; until then it shows the previous one. */
    public long lagMs;

    private long changedAt;
    /** Added to what the cursor clip reports for a field (loopEnabled flips when present). */
    public final Map<String, Double> skew = new HashMap<>();

    public boolean restoreThrows, failReadAfterWrite;
    /** Host time a native note read takes, in milliseconds. */
    public long readMs;
    /** Host time the restore takes, in milliseconds. */
    public long restoreMs;

    public double timeFrom, timeTo;
    /** Whether the cursor clip follows the selection, the selection takes a clip, and writes land. */
    public boolean follow = true, selectable = true, restorable = true, applyCursor = true, applySplit = true;

    public int selects, clears, splits, cursorWrites, reads;
    /** Where a slice in place cuts (beats inside the clip, increasing; empty cuts nothing), and whether it lands. */
    public double[] sliceAt = {};

    public boolean applySlice = true;
    /** The mode and sensitivity of the last slice in place. */
    public String sliceMode;

    public double sliceSensitivity;
    /** The sample times a Quantize Audio leaves markers at (null changes nothing), and whether settings come back. */
    public double[] quantizedAt;

    /**
     * For reporting tests only, not native behaviour: the settingsSideEffect the native restore reports (restored on
     * every native run), and whether Bitwig computes the markers' tempos and whether the call fails after the write.
     */
    public String settingsResult = "restored";

    public boolean computeTempos = true, failQuantize;
    public int quantizes;
    /** The values of the last Quantize Audio. */
    public double quantizeAmount;

    public String quantizeGrid;
    public Double quantizeSensitivity;
    /** Runs as a clip is selected alone, with that clip. */
    public java.util.function.Consumer<Clip> onSelect = clip -> {};
    /** Runs at each cut of a split, with its beat. */
    public java.util.function.DoubleConsumer onCut = at -> {};
    /** Whether Bitwig's Reverse lands, and how often it ran. */
    public boolean applyReverse = true, applyConsolidate = true;

    public int consolidates;

    public int reverses;

    private final Supplier<String> trackId;
    private final ScheduledTasks tasks;
    private final FakeHost cursor = FakeHost.of(com.bitwig.extension.controller.api.Clip.class, "arrangerCursor");

    public ArrangerTimeline(Supplier<String> trackId, ScheduledTasks tasks) {
        this.trackId = trackId;
        this.tasks = tasks;
        FakeHost track = FakeHost.of(Track.class, "arrangerCursorTrack");
        track.live("channelId", () -> followed() == null ? "" : trackId.get());
        cursor.on("getTrack", a -> track.proxy(Track.class));
        cursor.live("exists", () -> followed() != null);
        cursor.on(
                "isLoopEnabled",
                a -> setting(
                        SettableBooleanValue.class,
                        c -> skew.containsKey("loopEnabled") != c.loopEnabled,
                        (c, v) -> c.loopEnabled = (Boolean) v));
        cursor.on(
                "getShuffle",
                a -> setting(SettableBooleanValue.class, c -> c.shuffle, (c, v) -> c.shuffle = (Boolean) v));
        cursor.on("getAccent", a -> accent());
        cursor.on("getLoopStart", a -> beats("loopStart", c -> c.loopStart, (c, v) -> c.loopStart = v));
        cursor.on("getLoopLength", a -> beats("loopLength", c -> c.loopLength, (c, v) -> c.loopLength = v));
        cursor.on("getPlayStart", a -> beats("playStart", c -> c.playStart, (c, v) -> c.playStart = v));
        cursor.on("getPlayStop", a -> beats("playStop", c -> c.playStop, (c, v) -> c.playStop = v));
        cursor.on("transpose", a -> {
            cursorWrites++;
            if (applyCursor) replace(n -> n.transposed((Integer) a[0]));
            return null;
        });
        cursor.on("quantize", a -> {
            cursorWrites++;
            if (applyCursor)
                replace(n ->
                        Note.canonical(n.channel, n.pitch, Math.round(n.beatValue()), n.durationValue(), n.velocity));
            return null;
        });
    }

    /** The API arranger cursor clip. */
    public com.bitwig.extension.controller.api.Clip cursor() {
        return cursor.proxy(com.bitwig.extension.controller.api.Clip.class);
    }

    public Clip add(double start, double length, String name) {
        Clip clip = new Clip(start, length, name);
        clips.add(clip);
        return clip;
    }

    /** The clips selected now. */
    public List<Clip> selection() {
        return selection;
    }

    /** Sets the selection; the cursor clip shows it {@link #lagMs} later. */
    public void select(List<Clip> clips) {
        shown = visible();
        selection = new ArrayList<>(clips);
        changedAt = tasks.now();
    }

    private List<Clip> visible() {
        return tasks.now() >= changedAt + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(lagMs) ? selection : shown;
    }

    private Clip followed() {
        List<Clip> now = visible();
        return follow && now.size() == 1 ? now.get(0) : null;
    }

    private interface Beats {
        void set(Clip clip, double value);
    }

    private SettableBeatTimeValue beats(String field, Function<Clip, Double> get, Beats set) {
        return setting(
                SettableBeatTimeValue.class,
                c -> get.apply(c) + skew.getOrDefault(field, 0.0),
                (c, v) -> set.set(c, (Double) v));
    }

    private SettableRangedValue accent() {
        FakeHost value = FakeHost.of(SettableRangedValue.class, "accent");
        value.on("get", a -> followed() == null ? 0.0 : followed().accent);
        value.on("setImmediately", a -> {
            cursorWrites++;
            if (applyCursor) followed().accent = (Double) a[0];
            return null;
        });
        return value.proxy(SettableRangedValue.class);
    }

    private interface Write {
        void set(Clip clip, Object value);
    }

    private <T> T setting(Class<T> type, Function<Clip, Object> get, Write set) {
        FakeHost value = FakeHost.of(type, "setting");
        value.on(
                "get",
                a -> followed() == null
                        ? (type == SettableBooleanValue.class ? (Object) false : (Object) 0.0)
                        : get.apply(followed()));
        value.on("set", a -> {
            cursorWrites++;
            if (applyCursor) set.set(followed(), a[0]);
            return null;
        });
        return value.proxy(type);
    }

    private void replace(Function<Note, Note> change) {
        List<Note> notes = followed().notes;
        notes.replaceAll(change::apply);
    }

    /** The clip a ref names, as the native locate finds it: by start, then name. */
    public Clip find(JsonObject ref) {
        double start = ref.get("start").getAsDouble();
        for (Clip clip : clips) {
            if (clip.start != start) continue;
            if (!clip.name.equals(ref.get("name").getAsString()))
                throw Errors.targetChanged(
                        "fixture: another clip starts there",
                        Refs.arrangerClip(ref.getAsJsonObject("track"), clip.start, clip.name));
            return clip;
        }
        throw Errors.targetNotFound(ref, "fixture: no arranger clip starts there");
    }

    /**
     * Bitwig's Reverse on the clip {@code ref} names, as the 6.1.10 and 6.1.7 native runs observed it: each note
     * mirrored in the clip's loop or play range (a note at b lasting d moves to start + end - b - d), each audio
     * event's sample start and end swapped. Runs {@code admit} with the clip's row first.
     */
    public ArrangerCopies.Reversed reverse(
            JsonObject ref, Runnable check, java.util.function.Consumer<JsonObject> admit) {
        check.run();
        Clip clip = find(ref);
        List<double[]> before = ranges(clip);
        admit.accept(row(clip));
        reverses++;
        if (applyReverse) {
            double[] range = ArrangerCopies.mirrorRange(row(clip));
            List<Note> mirrored = ArrangerCopies.mirrored(clip.notes, range[0] + range[1]);
            clip.notes.clear();
            clip.notes.addAll(mirrored);
            clip.ranges.replaceAll(r -> new double[] {r[1], r[0]});
        }
        return new ArrangerCopies.Reversed(before, ranges(clip));
    }

    /**
     * Bitwig's Consolidate as the 6.1.10 native run observed it: one clip without a name from the first clip's start to
     * the last clip's end replaces every clip in that span, holding their notes at their places in it; Bitwig selects
     * the new clip. Lands when {@link #applyConsolidate}. Its notes are as a clip with a random Seed consolidates
     * (observed): Chance, Spread and Repeats stay, Recurrence and Occurrence are flattened (a note whose recurrence
     * skips the first pass is gone); the adapter reports the operators lost as baked.
     */
    @Override
    public JsonObject consolidate(Object trackProxy, JsonArray refs, Runnable check, Runnable beforeWrite) {
        check.run();
        List<Clip> targets = new ArrayList<>();
        for (com.google.gson.JsonElement ref : refs) targets.add(find(ref.getAsJsonObject()));
        double from = targets.stream().mapToDouble(c -> c.start).min().getAsDouble();
        double to = targets.stream().mapToDouble(c -> c.start + c.length).max().getAsDouble();
        beforeWrite.run();
        consolidates++;
        JsonArray replaced = new JsonArray();
        if (!applyConsolidate) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no clip over the span");
        Clip made = new Clip(from, to - from, "");
        List<Note> taken = new ArrayList<>();
        for (Clip clip : new ArrayList<>(clips))
            if (clip.start >= from && clip.start + clip.length <= to) {
                replaced.add(row(clip));
                taken.addAll(clip.notes);
                for (Note n : clip.notes) {
                    NoteFeatures f = n.features;
                    if (f.recurrence != null && !f.recurrence.plays(0)) continue;
                    NoteFeatures.Builder flat = f.toBuilder();
                    flat.recurrence = null;
                    flat.occurrence = null;
                    made.notes.add(Note.canonical(
                                    n.channel,
                                    n.pitch,
                                    n.beatValue() + clip.start - from,
                                    n.durationValue(),
                                    n.velocity)
                            .with(flat.build()));
                }
                clips.remove(clip);
            }
        clips.add(made);
        select(List.of(made));
        JsonObject out = new JsonObject();
        out.add("clip", row(made));
        out.add("replaced", replaced);
        JsonArray baked = new JsonArray();
        NoteFeatures.baked(taken, made.notes).forEach(baked::add);
        out.add("baked", baked);
        return out;
    }

    private static List<double[]> ranges(Clip clip) {
        List<double[]> out = new ArrayList<>();
        for (double[] r : clip.ranges) out.add(r.clone());
        return out;
    }

    public JsonObject row(Clip clip) {
        JsonObject row = new JsonObject();
        row.addProperty("clipIndex", clips.indexOf(clip));
        row.addProperty("start", clip.start);
        row.addProperty("length", clip.length);
        row.addProperty("end", clip.start + clip.length);
        row.addProperty("name", clip.name);
        row.addProperty("kind", clip.kind);
        row.addProperty("loopEnabled", clip.loopEnabled);
        JsonObject loop = new JsonObject();
        loop.addProperty("start", clip.loopStart);
        loop.addProperty("length", clip.loopLength);
        row.add("loop", loop);
        row.addProperty("playStart", clip.playStart);
        row.addProperty("playStop", clip.playStop);
        return row;
    }

    @Override
    public void execute(Runnable work) {
        work.run();
    }

    @Override
    public Object prior(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        return new Object[] {new ArrayList<>(selection), timeFrom, timeTo};
    }

    @Override
    public boolean restore(Object prior, Runnable check) {
        check.run();
        if (!restorable) return false;
        tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(restoreMs));
        if (restoreThrows) throw new IllegalStateException("fixture restore failure");
        Object[] p = (Object[]) prior;
        @SuppressWarnings("unchecked")
        List<Clip> before = new ArrayList<>((List<Clip>) p[0]);
        // As the native restore: a clip the step deleted is not put back, and then the selection is not as it was.
        boolean whole = before.removeIf(clip -> !clips.contains(clip));
        select(before);
        timeFrom = (Double) p[1];
        timeTo = (Double) p[2];
        return !whole;
    }

    @Override
    public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        reads++;
        return row(find(ref));
    }

    @Override
    public JsonObject select(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        Clip clip = find(ref);
        selects++;
        onSelect.accept(clip);
        if (!selectable) throw Errors.notApplied(Reason.NOT_READY, "fixture: the selection did not take the clip");
        select(List.of(clip));
        return row(clip);
    }

    @Override
    public void clear(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        find(ref);
        clears++;
        select(List.of());
    }

    @Override
    public JsonObject split(Object trackProxy, JsonObject ref, double[] at, Runnable check, Runnable beforeWrite) {
        check.run();
        Clip clip = find(ref);
        beforeWrite.run();
        splits++;
        if (!applySplit) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no clip spans the cut");
        double end = clip.start + clip.length;
        JsonArray created = new JsonArray();
        for (int i = 0; i < at.length; i++) {
            onCut.accept(at[i]);
            Clip part = add(at[i], (i + 1 < at.length ? at[i + 1] : end) - at[i], clip.name);
            created.add(row(part));
        }
        clip.length = at[0] - clip.start;
        select(List.of(clips.get(clips.size() - 1)));
        timeFrom = timeTo = at[at.length - 1];
        JsonObject out = new JsonObject();
        out.add("clip", row(clip));
        out.add("created", created);
        return out;
    }

    /**
     * Cuts the clip at {@link #sliceAt} into clips on the lane and empties the clip selection, as Slice in Place does
     * natively (X12f probe, 6.1.7: the clip cursor stays, the time selection is untouched).
     */
    @Override
    public JsonArray sliceInPlace(
            Object trackProxy, JsonObject ref, String mode, double sensitivity, Runnable check, Runnable beforeWrite) {
        check.run();
        Clip clip = find(ref);
        beforeWrite.run();
        sliceMode = mode;
        sliceSensitivity = sensitivity;
        if (!applySlice) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: the slices do not cover the clip");
        double end = clip.start + clip.length;
        JsonArray out = new JsonArray();
        List<Clip> parts = new ArrayList<>(List.of(clip));
        for (int i = 0; i < sliceAt.length; i++)
            parts.add(add(sliceAt[i], (i + 1 < sliceAt.length ? sliceAt[i + 1] : end) - sliceAt[i], clip.name));
        if (sliceAt.length > 0) clip.length = sliceAt[0] - clip.start;
        for (Clip part : parts) out.add(row(part));
        selection = new ArrayList<>();
        return out;
    }

    /** The beat markers; a marker Quantize Audio left gets its tempo after this read (X12g probe, 6.1.7). */
    @Override
    public List<double[]> markers(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        List<double[]> out = new ArrayList<>();
        for (double[] marker : find(ref).markers) {
            out.add(marker.clone());
            if (marker[1] == 0 && computeTempos) marker[1] = 60;
        }
        return out;
    }

    /** Leaves markers at {@link #quantizedAt} with their tempos not yet computed. */
    @Override
    public void quantizeAudio(
            Object trackProxy,
            JsonObject ref,
            double amount,
            String grid,
            Double sensitivity,
            JsonObject settings,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        Clip clip = find(ref);
        beforeWrite.run();
        quantizes++;
        quantizeAmount = amount;
        quantizeGrid = grid;
        quantizeSensitivity = sensitivity;
        settings.addProperty(ArrangerEdits.SETTINGS, settingsResult);
        if (settingsResult.equals("changed")) settings.add("settingsChanged", array("swing"));
        if (failQuantize) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture: the quantize call failed");
        if (quantizedAt != null) {
            clip.markers.clear();
            for (double at : quantizedAt) clip.markers.add(new double[] {at, 0});
        }
    }

    // ---- the native note binding's arranger half ----

    public NativeNotes.Observed read(JsonObject ref, Runnable check) {
        tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(readMs));
        check.run();
        if (failReadAfterWrite && cursorWrites > 0)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture: the lane changed under the readback");
        Clip clip = find(ref);
        if (!clip.kind.equals("instrument"))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "fixture: the clip is not a note clip");
        List<Note> notes = new ArrayList<>(clip.notes);
        notes.sort(Note.ORDER);
        return new NativeNotes.Observed(notes, clip.loopStart, clip.loopLength);
    }

    public NativeNotes.Observed edit(
            JsonObject ref,
            Runnable check,
            Function<NativeNotes.Observed, RangeEdit.Change<Note>> plan,
            Runnable beforeWrite) {
        NativeNotes.Observed before = read(ref, check);
        RangeEdit.Change<Note> change = plan.apply(before);
        if (change.isEmpty()) return before;
        beforeWrite.run();
        find(ref).notes.clear();
        find(ref).notes.addAll(RangeEdit.apply(before.notes, change));
        return read(ref, check);
    }

    /** The track's id, as the clips' refs carry it. */
    public String trackId() {
        return trackId.get();
    }

    private static JsonArray array(String... items) {
        JsonArray out = new JsonArray();
        for (String item : items) out.add(item);
        return out;
    }
}
