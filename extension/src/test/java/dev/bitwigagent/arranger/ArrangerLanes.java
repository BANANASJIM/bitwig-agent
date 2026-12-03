package dev.bitwigagent.arranger;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import java.util.*;

/**
 * The main clip lanes of several tracks in memory, by track id, with the pattern each clip uses, the arranger time
 * selection and clip selection: a stand-in for the native copy and time adapters, for consumer tests. It answers as the
 * adapters' contracts say (refusals before a write, the lanes read back after it) and as the PR 182 native E2E observed:
 * a plain copy gets its own pattern, an alias shares it, a moved clip does not keep the pattern object (6.1.4, 6.1.7);
 * the Time menu changes only the listed lanes, as {@link TimeEdit} expects, and moves the play position to the range
 * (6.1.4).
 */
final class ArrangerLanes implements ArrangerCopies.Access, ArrangerTime.Access, ArrangerSelection.Access {
    /** A pattern, shared by its alias clips. */
    static final class Pattern {}

    static final class Clip {
        double start, length;
        final String name;
        String kind = "instrument";
        Pattern pattern = new Pattern();

        Clip(double start, double length, String name) {
            this.start = start;
            this.length = length;
            this.name = name;
        }
    }

    final Map<String, List<Clip>> lanes = new LinkedHashMap<>();
    /** Whether a write lands, whether a copy keeps sharing the pattern, and a failure after the write. */
    boolean applyWrites = true, copiesShare = false, failAfterWrite;
    /** Whether the time selection takes a range, whether the user's selections are put back, a restore that throws. */
    boolean timeSelectable = true, restorable = true, restoreThrows;

    int writes, restores;
    /** Runs with the range start and end when a Time menu command runs: where the play position goes. */
    java.util.function.BiConsumer<Double, Double> onCommand = (start, end) -> {};

    String lastCommand;
    Object selection = "user selection";
    /** The clips the user selected. */
    List<Clip> selected = new ArrayList<>();

    Clip add(String track, double start, double length, String name) {
        Clip clip = new Clip(start, length, name);
        lanes.computeIfAbsent(track, k -> new ArrayList<>()).add(clip);
        return clip;
    }

    List<Clip> lane(String track) {
        return lanes.computeIfAbsent(track, k -> new ArrayList<>());
    }

    int users(Pattern pattern) {
        int n = 0;
        for (List<Clip> lane : lanes.values()) for (Clip clip : lane) if (clip.pattern == pattern) n++;
        return n;
    }

    private Clip find(JsonObject ref) {
        double start = ref.get("start").getAsDouble();
        for (Clip clip : lane(ref.getAsJsonObject("track").get("id").getAsString())) {
            if (clip.start != start) continue;
            if (!clip.name.equals(ref.get("name").getAsString()))
                throw Errors.targetChanged(
                        "fixture: another clip starts there",
                        Refs.arrangerClip(ref.getAsJsonObject("track"), clip.start, clip.name));
            return clip;
        }
        throw Errors.targetNotFound(ref, "fixture: no arranger clip starts there");
    }

    private JsonObject row(List<Clip> lane, Clip clip) {
        JsonObject row = new JsonObject();
        row.addProperty("clipIndex", lane.indexOf(clip));
        row.addProperty("start", clip.start);
        row.addProperty("length", clip.length);
        row.addProperty("end", clip.start + clip.length);
        row.addProperty("name", clip.name);
        row.addProperty("kind", clip.kind);
        return row;
    }

    @Override
    public void execute(Runnable work) {
        work.run();
    }

    // ---- selection ----

    /** The time selection: its lanes by track id, lanes elsewhere (automation, takes) and its range. */
    final List<String> timeTracks = new ArrayList<>();

    int timeElsewhere;

    double timeStart, timeEnd;
    /** Whether a selection write lands. */
    boolean selectable = true;

    @Override
    public ArrangerSelection.Selected selection(List<Object> proxies, List<String> ids, Runnable check) {
        check.run();
        List<Integer> clipTracks = new ArrayList<>(), time = new ArrayList<>();
        List<JsonObject> rows = new ArrayList<>();
        int found = 0;
        for (int i = 0; i < ids.size(); i++) {
            for (Clip clip : lane(ids.get(i)))
                if (selected.contains(clip)) {
                    clipTracks.add(i);
                    rows.add(row(lane(ids.get(i)), clip));
                    found++;
                }
            if (timeTracks.contains(ids.get(i))) time.add(i);
        }
        return new ArrangerSelection.Selected(
                clipTracks, rows, time, timeStart, timeEnd, selected.size() - found, timeElsewhere);
    }

    @Override
    public ArrangerSelection.Selected select(
            List<Object> proxies,
            List<String> ids,
            JsonArray clipRefs,
            int[] tracks,
            double start,
            double end,
            Runnable check) {
        check.run();
        if (selectable) {
            if (clipRefs != null) {
                timeTracks.clear();
                selected = new ArrayList<>();
                for (com.google.gson.JsonElement ref : clipRefs) selected.add(find(ref.getAsJsonObject()));
            } else {
                // Natively (6.1.10 and 6.1.7) setting the time selection empties the clip selection.
                selected = new ArrayList<>();
                timeTracks.clear();
                for (int track : tracks) timeTracks.add(ids.get(track));
                timeStart = start;
                timeEnd = end;
            }
        }
        return selection(proxies, ids, check);
    }

    // ---- copies ----

    @Override
    public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
        check.run();
        Clip clip = find(ref);
        return row(lane(ref.getAsJsonObject("track").get("id").getAsString()), clip);
    }

    @Override
    public JsonObject copy(
            Object fromProxy,
            JsonObject ref,
            Object toProxy,
            String toId,
            double start,
            ArrangerCopies.Mode mode,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        Clip source = find(ref);
        List<Clip> to = lane(toId);
        for (Clip clip : to)
            if (start < clip.start + clip.length && clip.start < start + source.length)
                throw Errors.notApplied(Reason.OVERLAP, "fixture: the range overlaps " + clip.name);
        beforeWrite.run();
        writes++;
        if (!applyWrites) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no new arranger clip");
        Clip copy = new Clip(start, source.length, source.name);
        copy.kind = source.kind;
        copy.pattern = mode == ArrangerCopies.Mode.ALIAS || copiesShare ? source.pattern : new Pattern();
        to.add(copy);
        if (mode == ArrangerCopies.Mode.MOVE)
            lane(ref.getAsJsonObject("track").get("id").getAsString()).remove(source);
        if (failAfterWrite) throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture: the lane changed after the copy");
        if (mode == ArrangerCopies.Mode.COPY && copy.pattern == source.pattern)
            throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: the copy did not get a pattern of its own");
        JsonObject out = new JsonObject();
        out.add("clip", row(to, copy));
        out.addProperty("patternClips", users(copy.pattern));
        out.add("automationClips", automationClips);
        return out;
    }

    /** What the adapter reads back of the automation clips that follow the source clip. */
    com.google.gson.JsonArray automationClips = new com.google.gson.JsonArray();

    @Override
    public ArrangerCopies.Reversed reverse(
            Object trackProxy, JsonObject ref, Runnable check, java.util.function.Consumer<JsonObject> admit) {
        throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture: reverse is simulated by ArrangerTimeline");
    }

    @Override
    public JsonObject makeUnique(Object trackProxy, JsonObject ref, Runnable check, Runnable beforeWrite) {
        check.run();
        Clip clip = find(ref);
        boolean shared = users(clip.pattern) > 1;
        if (shared) {
            beforeWrite.run();
            writes++;
            if (applyWrites) clip.pattern = new Pattern();
            else throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: the clip still shares its pattern");
        }
        JsonObject out = new JsonObject();
        out.add("clip", row(lane(ref.getAsJsonObject("track").get("id").getAsString()), clip));
        out.addProperty("patternClips", users(clip.pattern));
        out.addProperty("changed", shared);
        return out;
    }

    /**
     * A scene's launcher clips (each slot proxy is the {@link Clip} it holds) land at start on their own tracks in one
     * call, each as long as the scene's longest clip, as Bitwig's copy of launcher clips to the arranger did with a
     * scene's slots (C1 native probe; PR 191 native E2E: 4 and 2 beats beside 8 became 8, 6.1.4 and 6.1.7).
     */
    @Override
    public JsonObject fromScene(
            List<? extends Object> trackProxies,
            List<String> trackIds,
            List<? extends Object> slotProxies,
            double start,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        double longest = 0;
        for (Object slot : slotProxies) longest = Math.max(longest, ((Clip) slot).length);
        for (String id : trackIds)
            for (Clip clip : lane(id))
                if (start < clip.start + clip.length && clip.start < start + longest)
                    throw Errors.notApplied(Reason.OVERLAP, "fixture: the range overlaps " + clip.name);
        beforeWrite.run();
        writes++;
        if (!applyWrites) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no new arranger clip");
        JsonArray rows = new JsonArray();
        for (int i = 0; i < trackIds.size(); i++) {
            Clip source = (Clip) slotProxies.get(i);
            rows.add(row(lane(trackIds.get(i)), add(trackIds.get(i), start, longest, source.name)));
        }
        if (failAfterWrite) throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture: the lane changed after the copy");
        JsonObject out = new JsonObject();
        out.add("clips", rows);
        return out;
    }

    // ---- time ----

    @Override
    public List<List<JsonObject>> rows(List<Object> trackProxies, List<String> ids, Runnable check) {
        check.run();
        List<List<JsonObject>> out = new ArrayList<>();
        for (String id : ids) {
            List<JsonObject> rows = new ArrayList<>();
            for (Clip clip : lane(id)) rows.add(row(lane(id), clip));
            out.add(rows);
        }
        return out;
    }

    @Override
    public Object prior(List<Object> trackProxies, List<String> ids, Runnable check) {
        check.run();
        return new Object[] {selection, new ArrayList<>(selected)};
    }

    /**
     * Puts the selection back; a selected clip no longer on its lane (the command deleted it) is left out and the
     * selection reads back replaced, as the native adapter's lane membership check does.
     */
    @Override
    public boolean restore(Object prior, Runnable check) {
        check.run();
        restores++;
        if (restoreThrows) throw new IllegalStateException("fixture restore failure");
        if (!restorable) return false;
        Object[] p = (Object[]) prior;
        selection = p[0];
        @SuppressWarnings("unchecked")
        List<Clip> before = (List<Clip>) p[1];
        selected = new ArrayList<>(before);
        selected.removeIf(clip -> lanes.values().stream().noneMatch(lane -> lane.contains(clip)));
        return selected.size() == before.size();
    }

    @Override
    public List<List<JsonObject>> run(
            String op,
            List<Object> trackProxies,
            List<String> ids,
            double start,
            double end,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        selection = "time selection " + start + ".." + end;
        if (!timeSelectable)
            throw Errors.notApplied(Reason.NOT_READY, "fixture: the time selection did not take the range");
        beforeWrite.run();
        writes++;
        lastCommand = op;
        onCommand.accept(start, end);
        double length = end - start;
        if (applyWrites)
            for (String id : ids) {
                List<Clip> lane = lane(id);
                for (Clip clip : new ArrayList<>(lane)) {
                    boolean inside = clip.start >= start && clip.start < end;
                    if (op.equals("insertSilence") && clip.start >= start) clip.start += length;
                    else if (!op.equals("insertSilence") && clip.start >= end)
                        clip.start += op.equals("remove") ? -length : length;
                    else if (op.equals("remove") && inside) lane.remove(clip);
                    else if (op.equals("duplicate") && inside) add(id, clip.start + length, clip.length, clip.name);
                }
            }
        if (failAfterWrite)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture: the lane changed after the command");
        return rows(trackProxies, ids, check);
    }
}
