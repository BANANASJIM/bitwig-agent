package dev.bitwigagent.arranger;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.util.*;

/**
 * arranger.selection.get and arranger.selection.set: the arranger editor's model clip selection and time selection,
 * read and set natively. Bitwig's selection-based commands run on the selection of the panel that has keyboard focus,
 * not on this one, and the Inspector need not show a selection set here (6.1.10 native probe); the clip edits take refs
 * and never need it. Selection is not part of the project or its Undo history.
 */
public final class ArrangerSelection implements HostModule {
    static final Set<String> METHODS = Set.of("arranger.selection.get", "arranger.selection.set");

    /** The native selections; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The selections over the main lanes of the tracks behind {@code proxies}: see {@link Selected}. */
        Selected selection(List<Object> proxies, List<String> ids, Runnable check);

        /**
         * Sets the clip selection to the clips {@code clipRefs} name (on those tracks; the time selection is emptied
         * first, as a time selection keeps a clip selection from taking), or, with {@code clipRefs} null, the time
         * selection to [start, end) on the lanes of the tracks at {@code timeTracks}; then reads both back.
         */
        Selected select(
                List<Object> proxies,
                List<String> ids,
                JsonArray clipRefs,
                int[] timeTracks,
                double start,
                double end,
                Runnable check);
    }

    /**
     * What is selected: each selected clip as {track index, its arranger.list row}, in track then time order, and the
     * time selection's range and the indexes of its main lanes; selected clips and time-selection lanes outside these
     * main lanes (automation, take lanes) are counted.
     */
    public static final class Selected {
        final List<Integer> clipTracks;
        final List<JsonObject> clipRows;
        final List<Integer> timeTracks;
        final double start, end;
        final int elsewhere, timeElsewhere;

        public Selected(
                List<Integer> clipTracks,
                List<JsonObject> clipRows,
                List<Integer> timeTracks,
                double start,
                double end,
                int elsewhere,
                int timeElsewhere) {
            this.clipTracks = clipTracks;
            this.clipRows = clipRows;
            this.timeTracks = timeTracks;
            this.start = start;
            this.end = end;
            this.elsewhere = elsewhere;
            this.timeElsewhere = timeElsewhere;
        }
    }

    private final Scheduler scheduler;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;

    public ArrangerSelection(Scheduler scheduler, ArrangerModule arranger, PortHandle<Access> port) {
        this.scheduler = scheduler;
        this.arranger = arranger;
        this.port = port;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        if (!method.equals("arranger.selection.set")) return;
        if (p.has("clips") == p.has("time")) throw Errors.invalid("give clips or time");
        if (p.has("time")) ArrangerTime.validateRange(p.getAsJsonObject("time"));
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        List<JsonObject> refs = arranger.laneTracks();
        Map<String, Integer> index = new HashMap<>();
        for (int i = 0; i < refs.size(); i++) index.put(refs.get(i).get("id").getAsString(), i);
        boolean set = method.equals("arranger.selection.set");
        JsonArray clips = set && p.has("clips") ? p.getAsJsonArray("clips") : null;
        JsonObject time = set && p.has("time") ? p.getAsJsonObject("time") : null;
        int[] timeTracks = new int[0];
        if (clips != null)
            for (JsonElement clip : clips) track(index, clip.getAsJsonObject().getAsJsonObject("track"), "clips");
        if (time != null) {
            JsonArray tracks = time.getAsJsonArray("tracks");
            timeTracks = new int[tracks.size()];
            for (int i = 0; i < timeTracks.length; i++)
                timeTracks[i] = track(index, tracks.get(i).getAsJsonObject(), "time.tracks");
        }
        if (set && refs.isEmpty())
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "The window has no audio, instrument or hybrid tracks with a main clip lane.");
        ArrangerModule.Session s = arranger.open(op, refs, false);
        List<Object> proxies = new ArrayList<>(s.tracks);
        Access access = port.get(op);
        int[] lanes = timeTracks;
        scheduler.afterNative(
                op,
                access::execute,
                () -> set
                        ? access.select(
                                proxies,
                                s.ids,
                                clips,
                                lanes,
                                time != null ? time.get("start").getAsDouble() : 0,
                                time != null ? time.get("end").getAsDouble() : 0,
                                s.check)
                        : access.selection(proxies, s.ids, s.check),
                selected -> {
                    JsonObject out = json(s, selected);
                    if (set) {
                        boolean matched = took(out, clips, time);
                        JsonObject result = Results.outcome(
                                matched ? Outcome.APPLIED : Outcome.UNKNOWN, Verification.NATIVE_READBACK);
                        if (!matched) {
                            result.addProperty("reason", Reason.READBACK_MISMATCH.wire());
                            result.addProperty("note", "the selection did not read back as set; nothing is held");
                        }
                        for (Map.Entry<String, JsonElement> e : out.entrySet()) result.add(e.getKey(), e.getValue());
                        out = result;
                    }
                    op.result.complete(out);
                });
    }

    private static int track(Map<String, Integer> index, JsonObject ref, String field) {
        Integer i = index.get(ref.get("id").getAsString());
        if (i == null)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, field + " names a track without an arranger clip lane in the window");
        return i;
    }

    private static JsonObject json(ArrangerModule.Session s, Selected selected) {
        JsonObject out = new JsonObject();
        JsonArray clips = new JsonArray();
        for (int i = 0; i < selected.clipRows.size(); i++)
            clips.add(s.row(selected.clipTracks.get(i), selected.clipRows.get(i)));
        out.add("clips", clips);
        if (selected.timeTracks.isEmpty() && selected.timeElsewhere == 0) out.add("time", null);
        else {
            JsonObject time = new JsonObject();
            JsonArray tracks = new JsonArray();
            for (int i : selected.timeTracks) tracks.add(s.trackRefs.get(i));
            time.add("tracks", tracks);
            time.addProperty("start", selected.start);
            time.addProperty("end", selected.end);
            if (selected.timeElsewhere > 0) time.addProperty("lanesElsewhere", selected.timeElsewhere);
            out.add("time", time);
        }
        if (selected.elsewhere > 0) out.addProperty("selectedElsewhere", selected.elsewhere);
        return out;
    }

    /** Whether the read-back selection is what was set: the same clip refs, or the same range and tracks. */
    private static boolean took(JsonObject out, JsonArray clips, JsonObject time) {
        if (clips != null) return sameClips(clips, out.getAsJsonArray("clips"));
        if (out.get("time").isJsonNull()) return false;
        JsonObject read = out.getAsJsonObject("time");
        return near(read.get("start").getAsDouble(), time.get("start").getAsDouble())
                && near(read.get("end").getAsDouble(), time.get("end").getAsDouble())
                && trackIds(read.getAsJsonArray("tracks")).equals(trackIds(time.getAsJsonArray("tracks")));
    }

    private static boolean sameClips(JsonArray requested, JsonArray readRows) {
        List<JsonObject> wanted = new ArrayList<>();
        for (JsonElement element : requested) {
            JsonObject ref = element.getAsJsonObject();
            if (wanted.stream().noneMatch(existing -> sameClip(existing, ref))) wanted.add(ref);
        }
        List<JsonObject> got = new ArrayList<>();
        for (JsonElement row : readRows) got.add(row.getAsJsonObject().getAsJsonObject("ref"));
        if (wanted.size() != got.size()) return false;
        boolean[] matched = new boolean[got.size()];
        for (JsonObject w : wanted) {
            int found = -1;
            for (int i = 0; i < got.size(); i++)
                if (!matched[i] && sameClip(w, got.get(i))) {
                    found = i;
                    break;
                }
            if (found < 0) return false;
            matched[found] = true;
        }
        return true;
    }

    private static boolean sameClip(JsonObject a, JsonObject b) {
        return trackId(a.getAsJsonObject("track")).equals(trackId(b.getAsJsonObject("track")))
                && a.get("name").getAsString().equals(b.get("name").getAsString())
                && near(a.get("start").getAsDouble(), b.get("start").getAsDouble());
    }

    private static boolean near(double a, double b) {
        return Math.abs(a - b) <= ArrangerNotes.EPS;
    }

    private static Set<String> trackIds(JsonArray tracks) {
        Set<String> ids = new HashSet<>();
        for (JsonElement track : tracks) ids.add(trackId(track.getAsJsonObject()));
        return ids;
    }

    private static String trackId(JsonObject track) {
        return track.get("id").getAsString();
    }
}
