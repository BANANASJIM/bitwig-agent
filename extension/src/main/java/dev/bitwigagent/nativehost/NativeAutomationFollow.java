package dev.bitwigagent.nativehost;

import static dev.bitwigagent.arranger.ArrangerNotes.EPS;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;

/**
 * The automation clips that follow an arranger clip, and carrying them along when the clip is moved, copied or
 * deleted on its own track. Bitwig pairs an arranger automation clip with the note or audio clip around it, and its
 * own editing takes a clip's automation clips along from every lane that follows: a lane follows on the arranger
 * ({@code automation.lane.follows(true)}) when it is set to Always follow, never when it is Always locked or Locked on
 * arranger, and with Use editor setting while the project's Global Automation Behavior is Follow. The automation clips
 * it takes are the ones inside the clip's span (6.1.10 {@code PBA}, bytecode). A carried automation clip is placed the
 * way Bitwig's own Wrap Related Automation places a new one ({@code wyE.sxw(GrV)}): the lane content's points in its
 * new range are cleared ({@code automation.laneContent.clearRange(start, end, false)}) and the clip is added ({@code
 * event.list.add}); it leaves its old range with the lane content's Delete Events ({@code timeline.delete}).
 */
final class NativeAutomationFollow {
    private final NativeHost.Access a;
    private final Method lanes, all, follows, content, events, start, length, setStart, clear, add, delete, copy;
    private final Method makeUnique, points, raw, interpolation, curve;

    NativeAutomationFollow(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        Class<?> laneContent = a.type("automation.laneContent");
        lanes = a.exactMethod("track.channel.automationLanes", a.type("automation.lanes"), false);
        all = a.exactMethod("automation.laneSet.lanes", List.class, false);
        follows = a.exactMethod("automation.lane.follows", boolean.class, false, boolean.class);
        content = a.exactMethod("automation.lane.content", laneContent, false);
        events = a.exactMethod("event.list.events", List.class, false);
        start = a.exactMethod("event.timed.start", double.class, false);
        length = a.exactMethod("event.enduring.length", double.class, false);
        setStart = a.exactMethod("event.timed.setStart", void.class, false, double.class);
        clear = a.exactMethod(
                "automation.laneContent.clearRange", void.class, false, double.class, double.class, boolean.class);
        add = a.exactMethod("event.list.add", void.class, false, a.type("event"));
        delete = a.exactMethod("timeline.delete", void.class, false, Collection.class);
        copy = a.exactMethod("event.timed.copy", a.type("event"), false);
        makeUnique = a.exactMethod("clip.event.makeUnique", void.class, false);
        points = a.exactMethod("automation.clip.points", a.type("automation.timeline"), false);
        raw = a.exactMethod("automation.value.raw", double.class, false);
        interpolation = a.exactMethod("automation.value.interpolation", a.type("automation.interpolation"), false);
        curve = a.exactMethod("automation.point.curve", double.class, false);
    }

    /** One automation clip that follows an arranger clip: its lane content, the clip, where it was and its points. */
    static final class Related {
        final Object content, clip;
        final double start, length;
        final List<List<Object>> points;
        Object carried;

        Related(Object content, Object clip, double start, double length, List<List<Object>> points) {
            this.content = content;
            this.clip = clip;
            this.start = start;
            this.length = length;
            this.points = points;
        }
    }

    /**
     * What follows an arranger clip over {@code [from, to]} on the track's following lanes: the automation clips inside
     * it ({@code inside}, which go along) and the ones that cross its edges ({@code crossing}, which do not).
     */
    static final class Found {
        final List<Related> inside = new ArrayList<>(), crossing = new ArrayList<>();
    }

    Found related(Object track, double from, double to) {
        Found out = new Found();
        for (Object lane : (List<?>) a.invoke(all, a.invoke(lanes, track))) {
            if (!(Boolean) a.invoke(follows, lane, true)) continue;
            Object laneContent = a.invoke(content, lane);
            for (Object clip : clips(laneContent)) {
                double s = (Double) a.invoke(start, clip), l = (Double) a.invoke(length, clip);
                Related r = new Related(laneContent, clip, s, l, points(clip));
                if (s >= from - EPS && s + l <= to + EPS) out.inside.add(r);
                else if (s < to - EPS && s + l > from + EPS) out.crossing.add(r);
            }
        }
        return out;
    }

    /** An automation clip's points as compared: beat, raw value, interpolation and curve of each, in order. */
    private List<List<Object>> points(Object clip) {
        List<List<Object>> out = new ArrayList<>();
        for (Object point : (List<?>) a.invoke(events, a.invoke(points, clip)))
            out.add(List.of(
                    a.invoke(start, point),
                    a.invoke(raw, point),
                    a.invoke(interpolation, point),
                    a.invoke(curve, point)));
        return out;
    }

    /**
     * Before anything is written: each automation clip's new place on its lane, {@code shift} beats on, overlaps no
     * other automation clip there (Bitwig's own placement would cut it).
     */
    void requireFree(List<Related> related, double shift) {
        for (Related r : related)
            for (Object other : clips(r.content)) {
                if (related.stream().anyMatch(x -> x.clip == other)) continue;
                double s = (Double) a.invoke(start, other), e = s + (Double) a.invoke(length, other);
                if (s < r.start + shift + r.length - EPS && e > r.start + shift + EPS)
                    throw Errors.notApplied(
                            Reason.OVERLAP,
                            "The clip's automation clip would land on another automation clip at " + s
                                    + "; nothing was written.");
            }
    }

    /** Inside the open transaction: each automation clip moves {@code shift} beats on its lane. */
    void move(List<Related> related, double shift) {
        for (Related r : related) a.invoke(delete, r.content, new ArrayList<>(List.of(r.clip)));
        for (Related r : related) {
            place(r, r.clip, shift);
            r.carried = r.clip;
        }
    }

    /** Inside the open transaction: each automation clip is copied {@code shift} beats on, an alias when asked. */
    void copy(List<Related> related, double shift, boolean alias) {
        for (Related r : related) {
            Object made = a.invoke(copy, r.clip);
            place(r, made, shift);
            if (!alias) a.invoke(makeUnique, made);
            r.carried = made;
        }
    }

    /** Inside the open transaction: each automation clip is deleted from its lane. */
    void delete(List<Related> related) {
        for (Related r : related) a.invoke(delete, r.content, new ArrayList<>(List.of(r.clip)));
    }

    private void place(Related r, Object clip, double shift) {
        double at = r.start + shift;
        a.invoke(setStart, clip, at);
        a.invoke(clear, r.content, at, at + r.length, false);
        a.invoke(add, r.content, clip);
    }

    /**
     * Each automation clip read back where the edit put it ({@code shift} beats on, or gone when {@code deleted}), as
     * {@code automationClips: [{from {start, length}, to {start, length}}]} or {@code [{from, deleted: true}]}; one that is not is a mismatch.
     */
    JsonArray readBack(Found found, double shift, boolean deleted, boolean sourceKept) {
        JsonArray out = new JsonArray();
        for (Related r : found.inside) {
            List<?> now = clips(r.content);
            boolean ok = deleted
                    ? !now.contains(r.clip)
                    : now.contains(r.carried)
                            && Math.abs((Double) a.invoke(start, r.carried) - (r.start + shift)) <= EPS
                            && Math.abs((Double) a.invoke(length, r.carried) - r.length) <= EPS
                            && points(r.carried).equals(r.points)
                            && (r.carried == r.clip || now.contains(r.clip) == sourceKept);
            if (!ok) throw NativeArrangerAccess.mismatch("an automation clip did not go along with the clip");
            JsonObject row = new JsonObject();
            row.add("from", span(r.start, r.length));
            if (deleted) row.addProperty("deleted", true);
            else row.add("to", span(r.start + shift, r.length));
            out.add(row);
        }
        crossing(out, found);
        return out;
    }

    /**
     * A copy onto another track: the source keeps its automation clips and the copy gets none, as {@code [{from,
     * copied: false}]} (lanes do not map across tracks).
     */
    static JsonArray notCopied(Found found) {
        JsonArray out = new JsonArray();
        for (Related r : found.inside) {
            JsonObject row = new JsonObject();
            row.add("from", span(r.start, r.length));
            row.addProperty("copied", false);
            out.add(row);
        }
        crossing(out, found);
        return out;
    }

    /** The automation clips that cross the clip's edges stay where they are, as {@code [{from, crossing: true}]}. */
    private static void crossing(JsonArray out, Found found) {
        for (Related r : found.crossing) {
            JsonObject row = new JsonObject();
            row.add("from", span(r.start, r.length));
            row.addProperty("crossing", true);
            out.add(row);
        }
    }

    private List<?> clips(Object laneContent) {
        return (List<?>) a.invoke(events, laneContent);
    }

    private static JsonObject span(double start, double length) {
        JsonObject out = new JsonObject();
        out.addProperty("start", start);
        out.addProperty("length", length);
        return out;
    }
}
