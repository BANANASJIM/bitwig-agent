package dev.bitwigagent.arranger;

import com.bitwig.extension.controller.api.*;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.RangeEdit;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.launcher.NativeNotes;
import dev.bitwigagent.launcher.Note;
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
        public boolean loopEnabled = true;
        public final List<Note> notes = new ArrayList<>();

        Clip(double start, double length, String name) {
            this.start = start;
            this.length = length;
            this.name = name;
            loopLength = length;
            playStop = length;
        }
    }

    public final List<Clip> clips = new ArrayList<>();
    public List<Clip> selection = new ArrayList<>();
    public double timeFrom, timeTo;
    /** Whether the cursor clip follows the selection, the selection takes a clip, and writes land. */
    public boolean follow = true, selectable = true, restorable = true, applyCursor = true, applySplit = true;

    public int selects, splits, cursorWrites, reads;
    public Runnable onSelect = () -> {};
    private final Supplier<String> trackId;
    private final FakeHost cursor = FakeHost.of(com.bitwig.extension.controller.api.Clip.class, "arrangerCursor");

    public ArrangerTimeline(Supplier<String> trackId) {
        this.trackId = trackId;
        FakeHost track = FakeHost.of(Track.class, "arrangerCursorTrack");
        track.live("channelId", () -> followed() == null ? "" : trackId.get());
        cursor.on("getTrack", a -> track.proxy(Track.class));
        cursor.live("exists", () -> followed() != null);
        cursor.on(
                "isLoopEnabled",
                a -> setting(SettableBooleanValue.class, c -> c.loopEnabled, (c, v) -> c.loopEnabled = (Boolean) v));
        cursor.on(
                "getLoopStart",
                a -> setting(SettableBeatTimeValue.class, c -> c.loopStart, (c, v) -> c.loopStart = (Double) v));
        cursor.on(
                "getLoopLength",
                a -> setting(SettableBeatTimeValue.class, c -> c.loopLength, (c, v) -> c.loopLength = (Double) v));
        cursor.on(
                "getPlayStart",
                a -> setting(SettableBeatTimeValue.class, c -> c.playStart, (c, v) -> c.playStart = (Double) v));
        cursor.on(
                "getPlayStop",
                a -> setting(SettableBeatTimeValue.class, c -> c.playStop, (c, v) -> c.playStop = (Double) v));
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

    private Clip followed() {
        return follow && selection.size() == 1 ? selection.get(0) : null;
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
        Object[] p = (Object[]) prior;
        @SuppressWarnings("unchecked")
        List<Clip> before = (List<Clip>) p[0];
        selection = new ArrayList<>(before);
        timeFrom = (Double) p[1];
        timeTo = (Double) p[2];
        return true;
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
        onSelect.run();
        if (!selectable) throw Errors.notApplied(Reason.NOT_READY, "fixture: the selection did not take the clip");
        selection = new ArrayList<>(List.of(clip));
        return row(clip);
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
            Clip part = add(at[i], (i + 1 < at.length ? at[i + 1] : end) - at[i], clip.name);
            created.add(row(part));
        }
        clip.length = at[0] - clip.start;
        selection = new ArrayList<>(List.of(clips.get(clips.size() - 1)));
        timeFrom = timeTo = at[at.length - 1];
        JsonObject out = new JsonObject();
        out.add("clip", row(clip));
        out.add("created", created);
        return out;
    }

    // ---- the native note binding's arranger half ----

    public NativeNotes.Observed read(JsonObject ref, Runnable check) {
        check.run();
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
}
