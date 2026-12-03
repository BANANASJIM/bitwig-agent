package dev.bitwigagent.nativehost;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerNotes;
import dev.bitwigagent.arranger.ArrangerSelection;
import dev.bitwigagent.arranger.SplitReadback;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import java.lang.reflect.Method;
import java.util.*;

/**
 * Exact bindings for the arranger's own selection (S2): the clip selection an arranger clip command and the arranger
 * cursor clip follow, and the time selection Bitwig's Split cuts at.
 *
 * <p>The project's selection state ({@code project.state.selections}) holds the arranger editor selection ({@code
 * selection.document.arranger}); its {@code selection.panel.objects} is the arranger clip selection and {@code
 * selection.panel.time} the time selection. Setting the clip selection to one clip ({@code selection.editable.set})
 * moves its clip cursor ({@code selection.base.clipCursor}) there, and the API's arranger cursor clip follows the clip
 * cursor (S2 native probe, 6.1.4). The time selection takes a range ({@code selection.timeBase.setRange}) and its lanes
 * ({@code selection.editable.set}); {@code selection.timeBase.split} cuts every lane of it at both ends of the range,
 * once when they are equal, and the play-head plays no part (S2 native probe). Undo clears the lane list, so the lanes
 * are set before every cut. Selection is not part of the undo history; the cuts run in one outer transaction. A
 * cursor-clip edit first empties the clip selection and sets the clip cursor to none ({@code
 * selection.base.setClipCursor(null)}, which the cursor setter accepts), so the API cursor clip is observed empty before
 * it is observed on the target.
 */
public final class NativeArrangerEditAccess implements ArrangerEdits.Access, ArrangerSelection.Access {
    static final String SPLIT_LABEL = "Split";
    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final Method selections, arranger, objects, time, items, set, clipCursor, setClipCursor, setRange, split;
    private final Method from, to;
    private final Method start, length;
    /** The item handler's {@code strict} flag: an item it cannot handle is an error, not skipped. */
    private static final boolean STRICT = true;

    private final LazyBinding<Slicing> slicing = new LazyBinding<>("Exact slice in place bindings unavailable: ");
    private final LazyBinding<Quantizing> quantizing = new LazyBinding<>("Exact Quantize Audio bindings unavailable: ");
    private final LazyBinding<Method> consolidating = new LazyBinding<>("Exact Consolidate bindings unavailable: ");

    public NativeArrangerEditAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        lanes = new NativeArrangerAccess(a);
        selections = a.exactMethod("project.state.selections", a.type("selection.document"), false);
        arranger = a.exactMethod("selection.document.arranger", a.type("selection.arranger"), false);
        objects = a.exactMethod("selection.panel.objects", a.type("selection.arrangerObjects"), false);
        time = a.exactMethod("selection.panel.time", a.type("selection.time"), false);
        items = a.exactMethod("selection.base.items", List.class, false);
        set = a.exactMethod("selection.editable.set", void.class, false, Collection.class);
        clipCursor = a.exactMethod("selection.base.clipCursor", a.type("clip.event"), false);
        setClipCursor = a.exactMethod("selection.base.setClipCursor", void.class, false, a.type("clip.event"));
        setRange = a.exactMethod("selection.timeBase.setRange", void.class, false, double.class, double.class);
        split = a.exactMethod("selection.timeBase.split", void.class, false);
        from = a.exactMethod("selection.timeBase.from", double.class, false);
        to = a.exactMethod("selection.timeBase.to", double.class, false);
        start = a.exactMethod("event.timed.start", double.class, false);
        length = a.exactMethod("event.enduring.length", double.class, false);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /** The arranger editor, its clip selection and its time selection, of the project the clip belongs to. */
    private final class Selections {
        final Object editor, objects, time;

        Selections(Object project) {
            editor = a.invoke(arranger, a.invoke(selections, project));
            objects = a.invoke(NativeArrangerEditAccess.this.objects, editor);
            time = a.invoke(NativeArrangerEditAccess.this.time, editor);
        }

        List<Object> selected(Object selection) {
            return new ArrayList<>((List<?>) a.invoke(items, selection));
        }
    }

    /**
     * What {@link #restore} puts back: the clip selection and its clip cursor (which the API cursor clip follows), the
     * time range and the time selection's lanes.
     */
    private static final class Prior {
        final Selections selections;
        final List<Object> objects, lanes;
        final Object cursor;
        final double from, to;
        /** The clip lanes the step works on, and the clips each held before it. */
        final List<NativeArrangerAccess.Lane> watched;

        final List<List<Object>> held;

        Prior(
                Selections selections,
                List<Object> objects,
                Object cursor,
                List<Object> lanes,
                double from,
                double to,
                List<NativeArrangerAccess.Lane> watched) {
            this.selections = selections;
            this.objects = objects;
            this.cursor = cursor;
            this.lanes = lanes;
            this.from = from;
            this.to = to;
            this.watched = watched;
            held = new ArrayList<>();
            for (NativeArrangerAccess.Lane lane : watched) held.add(lane.clips());
        }

        /** Whether the step deleted {@code clip}: it was on a lane the step works on and is not there now. */
        boolean deleted(Object clip) {
            for (int i = 0; i < watched.size(); i++)
                if (held.get(i).contains(clip) && !watched.get(i).clips().contains(clip)) return true;
            return false;
        }
    }

    @Override
    public Object prior(Object trackProxy, JsonObject ref, Runnable check) {
        NativeArrangerAccess.Lane lane = lanes.locate(trackProxy, ref, check).lane;
        return prior(lane.project, List.of(lane));
    }

    /**
     * The clip selection, its clip cursor and the time selection of {@code project}, and the clips of the lanes the
     * step works on ({@code watched}), for {@link #restore}.
     */
    Object prior(Object project, List<NativeArrangerAccess.Lane> watched) {
        Selections now = new Selections(project);
        return new Prior(
                now,
                now.selected(now.objects),
                a.invoke(clipCursor, now.objects),
                now.selected(now.time),
                (Double) a.invoke(from, now.time),
                (Double) a.invoke(to, now.time),
                watched);
    }

    @Override
    public boolean restore(Object prior, Runnable check) {
        a.documentThread();
        check.run();
        Prior p = (Prior) prior;
        // A clip the step deleted (Remove Time) is not put back into the selection.
        List<Object> objects = new ArrayList<>(p.objects);
        objects.removeIf(p::deleted);
        Object cursor = p.cursor != null && p.deleted(p.cursor) ? null : p.cursor;
        a.invoke(set, p.selections.time, p.lanes);
        a.invoke(setRange, p.selections.time, p.from, p.to);
        a.invoke(set, p.selections.objects, objects);
        // Setting the selection moves the clip cursor; it is put back after, as it was.
        a.invoke(setClipCursor, p.selections.objects, cursor);
        return objects.size() == p.objects.size()
                && cursor == p.cursor
                && same(p.selections.selected(p.selections.objects), objects)
                && a.invoke(clipCursor, p.selections.objects) == cursor
                && same(p.selections.selected(p.selections.time), p.lanes)
                && (Double) a.invoke(from, p.selections.time) == p.from
                && (Double) a.invoke(to, p.selections.time) == p.to;
    }

    @Override
    public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
        return lanes.locate(trackProxy, ref, check).row();
    }

    @Override
    public void clear(Object trackProxy, JsonObject ref, Runnable check) {
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        Selections selections = new Selections(clip.lane.project);
        a.invoke(set, selections.objects, new ArrayList<>());
        a.invoke(setClipCursor, selections.objects, (Object) null);
        if (!selections.selected(selections.objects).isEmpty() || a.invoke(clipCursor, selections.objects) != null)
            throw Errors.notApplied(Reason.NOT_READY, "The arranger clip selection did not empty; nothing was sent.");
    }

    @Override
    public JsonObject select(Object trackProxy, JsonObject ref, Runnable check) {
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        Selections selections = new Selections(clip.lane.project);
        a.invoke(set, selections.objects, new ArrayList<>(List.of(clip.clip)));
        clip.guard();
        if (!same(selections.selected(selections.objects), List.of(clip.clip))
                || a.invoke(clipCursor, selections.objects) != clip.clip)
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "The arranger clip selection did not take the clip; nothing was sent. A time selection in the "
                            + "arranger blocks it: click a clip (clearing the time selection) and retry.");
        return clip.row();
    }

    /**
     * Sets the time selection of {@code project} to [from, to) on {@code timeLanes} and reads it back; the time
     * selection, on which Bitwig's Time menu commands run. A time selection that does not read back is not_ready with
     * nothing sent.
     */
    Object timeSelection(Object project, List<Object> timeLanes, double from, double to) {
        Selections selections = new Selections(project);
        a.invoke(set, selections.time, new ArrayList<>(timeLanes));
        a.invoke(setRange, selections.time, from, to);
        if (!same(selections.selected(selections.time), timeLanes)
                || (Double) a.invoke(this.from, selections.time) != from
                || (Double) a.invoke(this.to, selections.time) != to)
            throw Errors.notApplied(
                    Reason.NOT_READY, "The arranger time selection did not take the range; nothing was sent.");
        return selections.time;
    }

    @Override
    public JsonObject split(Object trackProxy, JsonObject ref, double[] at, Runnable check, Runnable beforeWrite) {
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        double s = (Double) a.invoke(start, clip.clip), e = s + (Double) a.invoke(length, clip.clip);
        Selections selections = new Selections(clip.lane.project);
        List<Object> before = clip.lane.clips();
        clip.guard();
        beforeWrite.run();
        clip.lane.transaction(SPLIT_LABEL, () -> {
            for (double point : at) {
                a.invoke(set, selections.time, new ArrayList<>(List.of(clip.lane.lane)));
                a.invoke(setRange, selections.time, point, point);
                a.invoke(split, selections.time);
            }
        });
        clip.lane.guard(check);
        List<Object> after = clip.lane.clips();
        List<double[]> spans = new ArrayList<>();
        for (Object part : after) {
            double from = (Double) a.invoke(start, part);
            spans.add(new double[] {from, from + (Double) a.invoke(length, part)});
        }
        int[] parts = SplitReadback.parts(spans, before.size(), s, e, at);
        JsonArray created = new JsonArray();
        for (int i = 1; i < parts.length; i++) created.add(lanes.describe(after.get(parts[i]), parts[i]));
        JsonObject out = new JsonObject();
        out.add("clip", lanes.describe(after.get(parts[0]), parts[0]));
        out.add("created", created);
        a.provenance(out);
        return out;
    }

    /**
     * Slice in Place without its dialog or a selection (X12f probe, 6.1.7): the arranger clip selection's item handler
     * for the clip ({@code selection.editable.itemHandler}) runs the slice the dialog's OK runs ({@code
     * selection.itemHandler.sliceInPlace}) on the clip alone, with the mode, straight subdivision, the arranger editor
     * and the sensitivity as values, so the dialog's slice settings are neither read nor written. It cuts the clip into
     * clips on its lane in one undo step and empties the arranger clip selection (its clip cursor stays); a time
     * selection plays no part. Bound on first use, so a host without these keys fails only this feature.
     */
    final class Slicing {
        final Method handler, slice;
        final Map<String, Object> modes;
        final Object straight;

        Slicing() throws ReflectiveOperationException {
            Class<?> mode = a.type("slice.inPlaceMode"), subdivision = a.type("quantize.subdivision");
            handler = itemHandler();
            slice = a.exactMethod(
                    "selection.itemHandler.sliceInPlace",
                    void.class,
                    false,
                    Collection.class,
                    mode,
                    subdivision,
                    a.type("selection.editor"),
                    double.class);
            modes = NativeHost.constants(mode, ArrangerEdits.IN_PLACE_MODES.values());
            straight = NativeHost.constant(subdivision, "STRAIGHT");
        }
    }

    /** The arranger clip selection's item handler for some clips ({@code selection.editable.itemHandler}). */
    private Method itemHandler() throws ReflectiveOperationException {
        return a.exactMethod(
                "selection.editable.itemHandler",
                a.type("selection.itemHandler"),
                false,
                Collection.class,
                boolean.class);
    }

    Slicing slicing() {
        return slicing.get(Slicing::new);
    }

    @Override
    public JsonArray sliceInPlace(
            Object trackProxy, JsonObject ref, String mode, double sensitivity, Runnable check, Runnable beforeWrite) {
        Slicing bound = slicing();
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        double s = (Double) a.invoke(start, clip.clip), e = s + (Double) a.invoke(length, clip.clip);
        Selections selections = new Selections(clip.lane.project);
        Set<Object> others = Collections.newSetFromMap(new IdentityHashMap<>());
        others.addAll(clip.lane.clips());
        others.remove(clip.clip);
        List<Object> target = new ArrayList<>(List.of(clip.clip));
        Object handler = a.invoke(bound.handler, selections.objects, target, STRICT);
        clip.guard();
        beforeWrite.run();
        a.invoke(bound.slice, handler, target, bound.modes.get(mode), bound.straight, selections.editor, sensitivity);
        clip.lane.guard(check);
        List<Object> after = clip.lane.clips();
        List<Integer> parts = new ArrayList<>();
        List<double[]> spans = new ArrayList<>();
        for (int i = 0; i < after.size(); i++)
            if (!others.contains(after.get(i))) {
                double from = (Double) a.invoke(start, after.get(i));
                parts.add(i);
                spans.add(new double[] {from, from + (Double) a.invoke(length, after.get(i))});
            }
        JsonArray out = new JsonArray();
        for (int i : SplitReadback.tiling(spans, s, e)) out.add(lanes.describe(after.get(parts.get(i)), parts.get(i)));
        return out;
    }

    /**
     * Quantize Audio without its dialog (X12g probe, 6.1.7). The item handler's Quantize Audio ({@code
     * selection.itemHandler.quantizeAudio}, the dialog's OK) reads the project's Quantize Audio settings ({@code
     * selection.documentBase.quantizeAudio}) and runs in its own "Quantize Audio" Undo step, synchronously, leaving the
     * arranger selection as it was (X12g native run). The public path that takes settings as values needs a
     * non-public adapter, so the project's settings take the values of fresh settings ({@code
     * audio.quantizeSettings.create}, Bitwig's defaults) with the request's overrides, property by property, for that
     * one call, and are put back right after it in the same task, also when it fails; they are outside the Undo history
     * and leave the project unmodified (probe). The clip's beat markers are the committed points of its audio events'
     * warp maps ({@code event.list.events}); {@code audio.warpMap.points}, which Set Event Tempo counts, also merges in
     * points an unfinished GUI drag previews, which are not the clip's state.
     */
    final class Quantizing {
        final NativeAudioClip clips;
        final Method handler, settings, create, get, set, quantize, list, time, tempo;
        final Method amount, grid, sensitivity;
        final List<Method> properties = new ArrayList<>();
        final List<String> names = new ArrayList<>();
        final Map<String, Object> grids;

        Quantizing() throws ReflectiveOperationException {
            clips = new NativeAudioClip(a);
            clips.model();
            handler = itemHandler();
            Class<?> settingsType = a.type("audio.quantizeSettings"),
                    real = a.type("model.floatProperty"),
                    bool = a.type("model.booleanProperty"),
                    choice = a.type("model.enum");
            settings = a.exactMethod("selection.documentBase.quantizeAudio", settingsType, false);
            create = a.exactMethod("audio.quantizeSettings.create", settingsType, true);
            sensitivity = property("audio.quantizeSettingsBase.onsetSensitivity", real);
            property("audio.quantizeSettingsBase.keepBeatMarkers", bool);
            property("quantize.settings.useEditorGrid", bool);
            grid = property("quantize.settings.grid", choice);
            property("quantize.settings.subdivision", choice);
            property("quantize.settings.startAmount", real);
            property("quantize.settings.endAmount", real);
            amount = property("quantize.settings.positionAmount", real);
            property("quantize.settings.humanize", real);
            property("quantize.settings.swing", real);
            property("quantize.settings.endQuantization", choice);
            property("quantize.settings.overlapCorrection", bool);
            get = a.exactMethod("model.property.get", Object.class, false);
            set = a.exactMethod("model.propertyBase.set", void.class, false, Object.class);
            quantize = a.exactMethod(
                    "selection.itemHandler.quantizeAudio",
                    void.class,
                    false,
                    Collection.class,
                    a.type("selection.editor"));
            list = a.exactMethod("event.list.events", List.class, false);
            time = a.exactMethod("audio.warpPoint.sampleTime", double.class, false);
            tempo = a.exactMethod("audio.warpPoint.tempo", double.class, false);
            grids = NativeHost.constants(a.type("quantize.grid"), ArrangerEdits.GRIDS.values());
        }

        private Method property(String key, Class<?> type) throws ReflectiveOperationException {
            Method method = a.exactMethod(key, type, false);
            properties.add(method);
            names.add(key.substring(key.lastIndexOf('.') + 1));
            return method;
        }

        Object[] values(Object of) {
            Object[] out = new Object[properties.size()];
            for (int i = 0; i < out.length; i++) out[i] = a.invoke(get, a.invoke(properties.get(i), of));
            return out;
        }

        void put(Object into, Object[] values) {
            for (int i = 0; i < values.length; i++) put(into, properties.get(i), values[i]);
        }

        void put(Object into, Method property, Object value) {
            a.invoke(set, a.invoke(property, into), value);
        }

        /**
         * Puts {@code saved} back property by property and reads them back, never throwing: {@code settingsSideEffect}
         * restored, changed (with {@code settingsChanged}, the properties that differ) or unknown (unreadable).
         */
        void restore(Object live, Object[] saved, JsonObject out) {
            for (int i = 0; i < saved.length; i++) {
                try {
                    put(live, properties.get(i), saved[i]);
                } catch (RpcException failure) {
                    // Read back below: a property that did not go back is reported as changed.
                }
            }
            Object[] now;
            try {
                now = values(live);
            } catch (RpcException failure) {
                out.addProperty(ArrangerEdits.SETTINGS, "unknown");
                return;
            }
            JsonArray changed = new JsonArray();
            for (int i = 0; i < saved.length; i++) if (!Objects.equals(now[i], saved[i])) changed.add(names.get(i));
            out.addProperty(ArrangerEdits.SETTINGS, changed.size() == 0 ? "restored" : "changed");
            if (changed.size() > 0) out.add("settingsChanged", changed);
        }
    }

    Quantizing quantizing() {
        return quantizing.get(Quantizing::new);
    }

    @Override
    public List<double[]> markers(Object trackProxy, JsonObject ref, Runnable check) {
        Quantizing bound = quantizing();
        Object clip = lanes.locate(trackProxy, ref, check).clip;
        List<double[]> out = new ArrayList<>();
        for (Object event : bound.clips.events(clip))
            for (Object point : (List<?>) a.invoke(bound.list, bound.clips.warpMap(event)))
                out.add(new double[] {(Double) a.invoke(bound.time, point), (Double) a.invoke(bound.tempo, point)});
        return out;
    }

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
        Quantizing bound = quantizing();
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        Object project = clip.lane.project;
        List<Object> target = new ArrayList<>(List.of(clip.clip));
        Object handler = a.invoke(bound.handler, bound.clips.arrangerObjects(project), target, STRICT);
        Object live = a.invoke(bound.settings, bound.clips.selections(project)), fresh = a.invoke(bound.create, null);
        bound.put(fresh, bound.amount, amount);
        if (grid != null) bound.put(fresh, bound.grid, bound.grids.get(grid));
        if (sensitivity != null) bound.put(fresh, bound.sensitivity, sensitivity);
        Object[] saved = bound.values(live);
        clip.guard();
        beforeWrite.run();
        try {
            bound.put(live, bound.values(fresh));
            a.invoke(bound.quantize, handler, target, bound.clips.arrangerEditor(project));
        } finally {
            bound.restore(live, saved, settings);
        }
    }

    /**
     * Consolidate without a selection (6.1.10 static analysis): Bitwig's Consolidate runs the arranger clip
     * functions' consolidate ({@code arranger.clipFunctions.consolidate(project, clips, editor)}) on the clip
     * selection, which in its own "Consolidate" transaction groups the clips by lane and, per lane, builds one clip
     * over the first clip's start to the last clip's end from the lane's content, clears that range and inserts the
     * clip, then empties the editor's clip selection and selects the new clip. Here it runs on the clips the refs
     * name, with the project's arranger editor; the caller puts the user's selection back.
     */
    @Override
    public JsonObject consolidate(Object trackProxy, JsonArray refs, Runnable check, Runnable beforeWrite) {
        Method bound = consolidating.get(() -> a.exactMethod(
                "arranger.clipFunctions.consolidate",
                void.class,
                true,
                a.type("project"),
                Collection.class,
                a.type("selection.editor")));
        List<NativeArrangerAccess.Located> located = new ArrayList<>();
        for (JsonElement ref : refs) located.add(lanes.locate(trackProxy, ref.getAsJsonObject(), check));
        NativeArrangerAccess.Lane lane = located.get(0).lane;
        List<Object> targets = new ArrayList<>();
        double from = Double.MAX_VALUE, to = -Double.MAX_VALUE;
        for (NativeArrangerAccess.Located clip : located) {
            double s = (Double) a.invoke(start, clip.clip);
            from = Math.min(from, s);
            to = Math.max(to, s + (Double) a.invoke(length, clip.clip));
            targets.add(clip.clip);
        }
        List<Object> before = lane.clips();
        Selections selections = new Selections(lane.project);
        for (NativeArrangerAccess.Located clip : located) clip.guard();
        beforeWrite.run();
        a.invoke(bound, null, lane.project, targets, selections.editor);
        lane.guard(check);
        List<Object> after = lane.clips();
        List<Object> made = new ArrayList<>(after), gone = new ArrayList<>(before);
        made.removeIf(clip -> contains(before, clip));
        gone.removeIf(clip -> contains(after, clip));
        if (made.size() != 1
                || !targets.stream().allMatch(clip -> contains(gone, clip))
                || Math.abs((Double) a.invoke(start, made.get(0)) - from) > ArrangerNotes.EPS
                || Math.abs((Double) a.invoke(start, made.get(0)) + (Double) a.invoke(length, made.get(0)) - to)
                        > ArrangerNotes.EPS)
            throw NativeArrangerAccess.mismatch("the lane does not hold one clip over the consolidated span");
        JsonArray replaced = new JsonArray();
        for (Object clip : gone) replaced.add(lanes.describe(clip, before.indexOf(clip)));
        JsonObject out = new JsonObject();
        out.add("clip", lanes.describe(made.get(0), after.indexOf(made.get(0))));
        out.add("replaced", replaced);
        a.provenance(out);
        return out;
    }

    /** The main lanes of the tracks behind {@code proxies}, all in one project. */
    private List<NativeArrangerAccess.Lane> lanes(List<Object> proxies, List<String> ids, Runnable check) {
        List<NativeArrangerAccess.Lane> out = new ArrayList<>();
        for (int i = 0; i < proxies.size(); i++) out.add(lanes.lane(proxies.get(i), ids.get(i), check));
        return out;
    }

    /**
     * The arranger clip selection ({@code selection.panel.objects}, its items) and time selection ({@code
     * selection.panel.time}: its items are clip lanes, its range {@code selection.timeBase.from/to}), mapped onto the
     * lanes by identity.
     */
    private ArrangerSelection.Selected read(List<NativeArrangerAccess.Lane> all) {
        Selections now = new Selections(all.get(0).project);
        List<Object> objects = now.selected(now.objects), timeLanes = now.selected(now.time);
        List<Integer> clipTracks = new ArrayList<>(), timeTracks = new ArrayList<>();
        List<JsonObject> rows = new ArrayList<>();
        int found = 0;
        for (int i = 0; i < all.size(); i++) {
            List<Object> clips = all.get(i).clips();
            for (int j = 0; j < clips.size(); j++)
                if (contains(objects, clips.get(j))) {
                    clipTracks.add(i);
                    rows.add(lanes.describe(clips.get(j), j));
                    found++;
                }
            if (contains(timeLanes, all.get(i).lane)) timeTracks.add(i);
        }
        return new ArrangerSelection.Selected(
                clipTracks,
                rows,
                timeTracks,
                (Double) a.invoke(from, now.time),
                (Double) a.invoke(to, now.time),
                objects.size() - found);
    }

    @Override
    public ArrangerSelection.Selected selection(List<Object> proxies, List<String> ids, Runnable check) {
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
        List<NativeArrangerAccess.Lane> all = lanes(proxies, ids, check);
        Selections now = new Selections(all.get(0).project);
        if (clipRefs != null) {
            List<Object> clips = new ArrayList<>();
            for (JsonElement ref : clipRefs) {
                JsonObject clip = ref.getAsJsonObject();
                int track = ids.indexOf(clip.getAsJsonObject("track").get("id").getAsString());
                clips.add(lanes.locate(proxies.get(track), clip, check).clip);
            }
            a.invoke(set, now.time, new ArrayList<>());
            a.invoke(setRange, now.time, 0.0, 0.0);
            a.invoke(set, now.objects, clips);
        } else {
            List<Object> chosen = new ArrayList<>();
            for (int track : timeTracks) chosen.add(all.get(track).lane);
            a.invoke(set, now.time, chosen);
            a.invoke(setRange, now.time, start, end);
        }
        return read(all);
    }

    private static boolean contains(List<?> list, Object item) {
        for (Object o : list) if (o == item) return true;
        return false;
    }

    /** Whether the two lists hold the same objects, by identity. */
    private static boolean same(List<?> now, List<?> wanted) {
        Set<Object> seen = Collections.newSetFromMap(new IdentityHashMap<>());
        Set<Object> expected = Collections.newSetFromMap(new IdentityHashMap<>());
        seen.addAll(now);
        expected.addAll(wanted);
        return seen.equals(expected);
    }
}
