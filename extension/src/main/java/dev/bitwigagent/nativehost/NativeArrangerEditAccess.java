package dev.bitwigagent.nativehost;

import static dev.bitwigagent.arranger.ArrangerNotes.EPS;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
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
 * are set before every cut. Selection is not part of the undo history; the cuts run in one outer transaction.
 */
public final class NativeArrangerEditAccess implements ArrangerEdits.Access {
    static final String SPLIT_LABEL = "Split";
    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final Method selections, arranger, objects, time, items, set, clipCursor, setRange, split, from, to;
    private final Method start, length;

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

    /** The arranger clip selection and time selection of the project the clip belongs to. */
    private final class Selections {
        final Object objects, time;

        Selections(Object project) {
            Object editor = a.invoke(arranger, a.invoke(selections, project));
            objects = a.invoke(NativeArrangerEditAccess.this.objects, editor);
            time = a.invoke(NativeArrangerEditAccess.this.time, editor);
        }

        List<Object> selected(Object selection) {
            return new ArrayList<>((List<?>) a.invoke(items, selection));
        }
    }

    /** What {@link #restore} puts back: the clip selection, the time range and the time selection's lanes. */
    private static final class Prior {
        final Selections selections;
        final List<Object> objects, lanes;
        final double from, to;

        Prior(Selections selections, List<Object> objects, List<Object> lanes, double from, double to) {
            this.selections = selections;
            this.objects = objects;
            this.lanes = lanes;
            this.from = from;
            this.to = to;
        }
    }

    @Override
    public Object prior(Object trackProxy, JsonObject ref, Runnable check) {
        Selections now = new Selections(lanes.locate(trackProxy, ref, check).lane.project);
        return new Prior(
                now, now.selected(now.objects), now.selected(now.time), (Double) a.invoke(from, now.time), (Double)
                        a.invoke(to, now.time));
    }

    @Override
    public boolean restore(Object prior, Runnable check) {
        a.documentThread();
        check.run();
        Prior p = (Prior) prior;
        a.invoke(set, p.selections.time, p.lanes);
        a.invoke(setRange, p.selections.time, p.from, p.to);
        a.invoke(set, p.selections.objects, p.objects);
        return same(p.selections.selected(p.selections.objects), p.objects)
                && same(p.selections.selected(p.selections.time), p.lanes)
                && (Double) a.invoke(from, p.selections.time) == p.from
                && (Double) a.invoke(to, p.selections.time) == p.to;
    }

    @Override
    public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
        return lanes.locate(trackProxy, ref, check).row();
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
                    Reason.NOT_READY, "The arranger clip selection did not take the clip; nothing was sent.");
        return clip.row();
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
        double[] edges = new double[at.length + 2];
        edges[0] = s;
        System.arraycopy(at, 0, edges, 1, at.length);
        edges[edges.length - 1] = e;
        JsonArray created = new JsonArray();
        for (int i = 0; i + 1 < edges.length; i++) {
            Object part = spanning(after, edges[i], edges[i + 1]);
            if (part == null)
                throw Errors.unknown(
                        Reason.READBACK_MISMATCH,
                        "No clip spans " + edges[i] + ".." + edges[i + 1] + " after the split; inspect arranger.list.");
            if (i > 0) created.add(lanes.describe(part, after.indexOf(part)));
        }
        if (after.size() != before.size() + at.length)
            throw Errors.unknown(
                    Reason.READBACK_MISMATCH,
                    "The lane holds " + after.size() + " clips after the split, not " + (before.size() + at.length)
                            + "; inspect arranger.list.");
        Object first = spanning(after, edges[0], edges[1]);
        JsonObject out = new JsonObject();
        out.add("clip", lanes.describe(first, after.indexOf(first)));
        out.add("created", created);
        a.provenance(out);
        return out;
    }

    /** The clip on the lane that starts at {@code from} and ends at {@code to}; null when there is none. */
    private Object spanning(List<Object> clips, double from, double to) {
        for (Object clip : clips) {
            double s = (Double) a.invoke(start, clip), e = s + (Double) a.invoke(length, clip);
            if (Math.abs(s - from) <= EPS && Math.abs(e - to) <= EPS) return clip;
        }
        return null;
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
