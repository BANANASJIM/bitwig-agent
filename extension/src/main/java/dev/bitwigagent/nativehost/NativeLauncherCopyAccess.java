package dev.bitwigagent.nativehost;

import static dev.bitwigagent.arranger.ArrangerNotes.EPS;

import com.google.gson.JsonObject;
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
 */
public final class NativeLauncherCopyAccess implements LauncherCopies.Access {
    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final Class<?> slotType;
    private final Method slotTarget, slotClip, slotLane, clipSlot, copy, context;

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
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public JsonObject fromArranger(
            Object trackProxy, JsonObject ref, Object slotProxy, int scene, Runnable check, Runnable beforeWrite) {
        NativeArrangerAccess.Located source = lanes.locate(trackProxy, ref, check);
        Object slot = a.invoke(slotTarget, slotProxy);
        if (!slotType.isInstance(slot) || a.invoke(slotLane, slot) != source.lane.lane)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The slot is not on the arranger clip's main lane.");
        if (a.invoke(slotClip, slotProxy) != null)
            throw Errors.notApplied(Reason.TARGET_EXISTS, "clips.copy only accepts an empty target slot");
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

    /** A launcher clip's values as arranger.list reads an arranger clip's, without its timeline place. */
    private JsonObject launcherRow(Object clip) {
        JsonObject row = lanes.describe(clip, 0);
        for (String key : List.of("clipIndex", "start", "end")) row.remove(key);
        return row;
    }
}
