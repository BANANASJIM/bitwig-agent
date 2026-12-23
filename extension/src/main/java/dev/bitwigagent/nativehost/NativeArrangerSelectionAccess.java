package dev.bitwigagent.nativehost;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerSelection;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.util.ArrayList;
import java.util.List;

/**
 * Exact bindings for the arranger editor's model selections (S2): the project's selection state ({@code
 * project.state.selections}) holds the arranger editor ({@code selection.document.arranger}), whose {@code
 * selection.panel.objects} is the clip selection (its items: clips) and {@code selection.panel.time} the time selection
 * (its items: lanes; its range {@code selection.timeBase.from/to}). Both are set with {@code selection.editable.set} and
 * {@code selection.timeBase.setRange} and read back. This is the model selection the arranger draws; Bitwig's
 * selection-based commands run on the focused panel's selection instead (6.1.10 native probe).
 */
public final class NativeArrangerSelectionAccess implements ArrangerSelection.Access {
    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final NativeArrangerSelections b;

    NativeArrangerSelectionAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        lanes = new NativeArrangerAccess(a);
        b = new NativeArrangerSelections(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** The arranger editor's clip selection and time selection of the project the lanes belong to. */
    private Object[] panels(List<NativeArrangerAccess.Lane> all) {
        Object editor = a.invoke(b.arranger, a.invoke(b.selections, all.get(0).project));
        return new Object[] {a.invoke(b.objects, editor), a.invoke(b.time, editor)};
    }

    private List<NativeArrangerAccess.Lane> lanes(List<Object> proxies, List<String> ids, Runnable check) {
        List<NativeArrangerAccess.Lane> out = new ArrayList<>();
        for (int i = 0; i < proxies.size(); i++) out.add(lanes.lane(proxies.get(i), ids.get(i), check));
        return out;
    }

    /** Both selections, mapped onto the main lanes by identity; anything else selected is counted. */
    private ArrangerSelection.Selected read(List<NativeArrangerAccess.Lane> all) {
        Object[] panels = panels(all);
        List<?> picked = (List<?>) a.invoke(b.items, panels[0]), timeLanes = (List<?>) a.invoke(b.items, panels[1]);
        List<Integer> clipTracks = new ArrayList<>(), timeTracks = new ArrayList<>();
        List<JsonObject> rows = new ArrayList<>();
        for (int i = 0; i < all.size(); i++) {
            List<Object> clips = all.get(i).clips();
            for (int j = 0; j < clips.size(); j++)
                if (NativeArrangerAccess.contains(picked, clips.get(j))) {
                    clipTracks.add(i);
                    rows.add(lanes.describe(clips.get(j), j));
                }
            if (NativeArrangerAccess.contains(timeLanes, all.get(i).lane)) timeTracks.add(i);
        }
        return new ArrangerSelection.Selected(
                clipTracks,
                rows,
                timeTracks,
                (Double) a.invoke(b.from, panels[1]),
                (Double) a.invoke(b.to, panels[1]),
                picked.size() - rows.size(),
                timeLanes.size() - timeTracks.size());
    }

    @Override
    public ArrangerSelection.Selected selection(List<Object> proxies, List<String> ids, Runnable check) {
        if (proxies.isEmpty()) {
            a.documentThread();
            check.run();
            return new ArrangerSelection.Selected(List.of(), List.of(), List.of(), 0.0, 0.0, 0, 0);
        }
        return read(lanes(proxies, ids, check));
    }

    @Override
    public ArrangerSelection.Selected select(
            List<Object> proxies,
            List<String> ids,
            JsonArray clipRefs,
            int[] timeTracks,
            double start,
            double end,
            Runnable check) {
        if (proxies.isEmpty()) {
            a.documentThread();
            check.run();
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "The window has no audio, instrument or hybrid tracks with a main clip lane.");
        }
        List<NativeArrangerAccess.Lane> all = lanes(proxies, ids, check);
        Object[] panels = panels(all);
        if (clipRefs != null) {
            List<Object> clips = new ArrayList<>();
            for (JsonElement ref : clipRefs) {
                JsonObject clip = ref.getAsJsonObject();
                int track = ids.indexOf(clip.getAsJsonObject("track").get("id").getAsString());
                clips.add(lanes.locate(proxies.get(track), clip, check).clip);
            }
            a.invoke(b.set, panels[1], new ArrayList<>());
            a.invoke(b.setRange, panels[1], 0.0, 0.0);
            a.invoke(b.set, panels[0], clips);
        } else {
            List<Object> chosen = new ArrayList<>();
            for (int track : timeTracks) chosen.add(all.get(track).lane);
            a.invoke(b.set, panels[1], chosen);
            a.invoke(b.setRange, panels[1], start, end);
        }
        return read(all);
    }
}
