package dev.bitwigagent.nativehost;

import static dev.bitwigagent.arranger.ArrangerNotes.EPS;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.TimeEdit;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.launcher.LauncherCopies;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;

/**
 * Exact bindings for copies from the arranger into the Clip Launcher. Bitwig's paste of arranger clips into a slot
 * only takes its clips and anchor from the clipboard and calls a model method ({@code launcher.arrangerCopy.clips});
 * that method is called here with the clip itself, its copy context ({@code render.bouncer.clipsContext}), no
 * selection and no completion, the one place its paste would select the new slot. On the clip's own lane it runs in
 * its own "copy arranger clips to clip launcher" transaction, and the copy is in the slot when it returns; the
 * launcher and arranger selections and the scene count read unchanged (C1 native probe, 6.1.4 and 6.1.7). The call
 * does not use the clipboard (code path).
 * The copy turns the clip's loop on, so loopEnabled is not compared.
 *
 * <p>A part of the arranger goes into one scene through the model method behind Bitwig's "copy arranger time selection
 * to clip launcher" ({@code launcher.arrangerCopy.range}), given the lanes and the range, no selection: each lane's
 * clips in the range become one clip as long as the range (two clips on a lane make one, named ""), a lane with
 * nothing in the range gets no clip, and with the target lane as its own anchor each lane maps onto itself (C1 native
 * probe, 6.1.4 and 6.1.7). How a clip crossing a range edge is copied was not probed, so such a clip is refused
 * before anything changes, as arranger.time refuses it.
 */
public final class NativeLauncherCopyAccess implements LauncherCopies.Access {
    static final String RANGE_LABEL = "Copy Arranger Time Selection to Clip Launcher";

    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final Class<?> slotType;
    private final Method slotTarget, slotClip, slotLane, clipSlot, copy, context, rangeCopy, rangeContext;

    NativeLauncherCopyAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        lanes = new NativeArrangerAccess(a);
        slotType = a.type("launcher.laneSlot");
        Class<?> lane = a.type("arranger.lane"), copyContext = a.type("clip.copyContext");
        slotTarget = a.exactMethod("proxy.controlSurface.target", Object.class, false);
        slotClip = a.exactMethod("proxy.clipSlot.clip", a.type("clip"), false);
        slotLane = a.exactMethod("launcher.laneSlot.lane", lane, false);
        clipSlot = a.exactMethod("clip.slot", a.type("launcher.slot"), false);
        copy = a.exactMethod(
                "launcher.arrangerCopy.clips",
                void.class,
                true,
                List.class,
                a.type("arranger.event"),
                copyContext,
                lane,
                int.class,
                boolean.class,
                boolean.class,
                a.type("note.selection"),
                a.type("async.completion"));
        context = a.exactMethod("render.bouncer.clipsContext", copyContext, true, List.class);
        rangeCopy = a.exactMethod(
                "launcher.arrangerCopy.range",
                void.class,
                true,
                a.type("project"),
                lane,
                int.class,
                List.class,
                lane,
                double.class,
                double.class,
                copyContext,
                boolean.class,
                a.type("note.selection"),
                a.type("async.completion"),
                a.type("launcher.copyPreview"));
        rangeContext = a.exactMethod("render.bouncer.lanesContext", copyContext, true, List.class);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public JsonObject fromArranger(
            Object trackProxy, JsonObject ref, Object slotProxy, int scene, Runnable check, Runnable beforeWrite) {
        NativeArrangerAccess.Located source = lanes.locate(trackProxy, ref, check);
        Object slot = emptySlot(slotProxy, source.lane);
        JsonObject before = source.row();
        List<Object> clips = new ArrayList<>(List.of(source.clip));
        Object copyContext = a.invoke(context, null, clips);
        beforeWrite.run();
        a.invoke(copy, null, clips, source.clip, copyContext, source.lane.lane, scene, false, false, null, null);
        source.guard();
        Object clip = a.invoke(slotClip, slotProxy);
        if (clip == null || a.invoke(clipSlot, clip) != slot)
            throw NativeArrangerAccess.mismatch("no new clip in the slot");
        JsonObject made = launcherRow(clip);
        if (!before.get("name").equals(made.get("name"))) throw NativeArrangerAccess.mismatch("name");
        if (!before.get("kind").equals(made.get("kind"))) throw NativeArrangerAccess.mismatch("kind");
        if (Math.abs(before.get("length").getAsDouble() - made.get("length").getAsDouble()) > EPS)
            throw NativeArrangerAccess.mismatch("length");
        JsonObject out = new JsonObject();
        out.add("clip", made);
        a.provenance(out);
        return out;
    }

    @Override
    public JsonObject fromRange(
            List<? extends Object> trackProxies,
            List<String> trackIds,
            List<? extends Object> slotProxies,
            int scene,
            double start,
            double end,
            Runnable check,
            Runnable beforeWrite) {
        List<NativeArrangerAccess.Lane> lanes = new ArrayList<>();
        List<Object> models = new ArrayList<>(), slots = new ArrayList<>();
        boolean[] content = new boolean[trackProxies.size()];
        for (int i = 0; i < content.length; i++) {
            NativeArrangerAccess.Lane lane = this.lanes.lane(trackProxies.get(i), trackIds.get(i), check);
            lanes.add(lane);
            models.add(lane.lane);
            slots.add(emptySlot(slotProxies.get(i), lane));
            for (Object clip : lane.clips()) {
                double from = this.lanes.start(clip), to = from + this.lanes.length(clip);
                TimeEdit.crossing(this.lanes.name(clip), from, to, start);
                TimeEdit.crossing(this.lanes.name(clip), from, to, end);
                content[i] |= from < end - EPS && to > start + EPS;
            }
        }
        if (!contains(content))
            throw Errors.notApplied(
                    Reason.TARGET_NOT_FOUND,
                    "No listed track has an arranger clip between " + start + " and " + end + ".");
        NativeArrangerAccess.Lane first = lanes.get(0);
        Object copyContext = a.invoke(rangeContext, null, models);
        for (NativeArrangerAccess.Lane lane : lanes) lane.guard(check);
        beforeWrite.run();
        // Bitwig's call has no transaction of its own; one Undo removes every clip it made (C1 native probe).
        first.transaction(
                RANGE_LABEL,
                () -> a.invoke(
                        rangeCopy,
                        null,
                        first.project,
                        first.lane,
                        scene,
                        models,
                        first.lane,
                        start,
                        end,
                        copyContext,
                        false,
                        null,
                        null,
                        null));
        JsonArray rows = new JsonArray();
        for (int i = 0; i < content.length; i++) {
            lanes.get(i).guard(check);
            Object clip = a.invoke(slotClip, slotProxies.get(i));
            if (!content[i]) {
                if (clip != null)
                    throw NativeArrangerAccess.mismatch("a clip appeared on a track with nothing in range");
                rows.add(JsonNull.INSTANCE);
                continue;
            }
            if (clip == null || a.invoke(clipSlot, clip) != slots.get(i))
                throw NativeArrangerAccess.mismatch("no new clip in the slot of track " + trackIds.get(i));
            JsonObject made = launcherRow(clip);
            if (Math.abs(made.get("length").getAsDouble() - (end - start)) > EPS)
                throw NativeArrangerAccess.mismatch("the clip's length is not the range's");
            rows.add(made);
        }
        JsonObject out = new JsonObject();
        out.add("clips", rows);
        a.provenance(out);
        return out;
    }

    private static boolean contains(boolean[] values) {
        for (boolean value : values) if (value) return true;
        return false;
    }

    /** The empty slot behind {@code slotProxy} on {@code lane}; refused before anything changes otherwise. */
    private Object emptySlot(Object slotProxy, NativeArrangerAccess.Lane lane) {
        Object slot = a.invoke(slotTarget, slotProxy);
        if (!slotType.isInstance(slot) || a.invoke(slotLane, slot) != lane.lane)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The slot is not on the track's main lane.");
        if (a.invoke(slotClip, slotProxy) != null)
            throw Errors.notApplied(Reason.TARGET_EXISTS, "clips.copy only accepts an empty target slot");
        return slot;
    }

    /** A launcher clip's values as arranger.list reads an arranger clip's, without its timeline place. */
    private JsonObject launcherRow(Object clip) {
        JsonObject row = lanes.describe(clip, 0);
        for (String key : List.of("clipIndex", "start", "end")) row.remove(key);
        return row;
    }
}
