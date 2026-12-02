package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerTime;
import java.lang.reflect.Method;
import java.util.*;

/**
 * Exact bindings for Bitwig's arranger Time menu. The time selection ({@code selection.panel.time}) runs Insert Silence
 * ({@code selection.timeBase.insertSilence}), Remove Time ({@code selection.base.deleteAndPull}) and Duplicate Time
 * ({@code selection.base.duplicateAndPush}) on its lanes over its range, each in one named transaction of its own
 * ("Insert Empty Arranger Time Range", "Delete Arranger Time Range", "Duplicate Time"); these are the calls Bitwig's
 * own insert_silence, delete_and_pull and duplicate_and_push actions make for the arranger time selection (both jars).
 * Cut and Paste Time go through the clipboard and are not bound.
 */
public final class NativeArrangerTimeAccess implements ArrangerTime.Access {
    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final NativeArrangerEditAccess selections;
    private final Map<String, Method> commands = new HashMap<>();

    public NativeArrangerTimeAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        lanes = new NativeArrangerAccess(a);
        selections = new NativeArrangerEditAccess(a);
        commands.put("insertSilence", a.exactMethod("selection.timeBase.insertSilence", void.class, false));
        commands.put("remove", a.exactMethod("selection.base.deleteAndPull", void.class, false));
        commands.put("duplicate", a.exactMethod("selection.base.duplicateAndPush", void.class, false));
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    private List<NativeArrangerAccess.Lane> resolve(List<Object> trackProxies, List<String> ids, Runnable check) {
        List<NativeArrangerAccess.Lane> out = new ArrayList<>();
        for (int i = 0; i < trackProxies.size(); i++) out.add(lanes.lane(trackProxies.get(i), ids.get(i), check));
        return out;
    }

    private List<List<JsonObject>> rows(List<NativeArrangerAccess.Lane> resolved, Runnable check) {
        List<List<JsonObject>> out = new ArrayList<>();
        for (NativeArrangerAccess.Lane lane : resolved) {
            lane.guard(check);
            List<Object> clips = lane.clips();
            List<JsonObject> rows = new ArrayList<>();
            for (int i = 0; i < clips.size(); i++) rows.add(lanes.describe(clips.get(i), i));
            out.add(rows);
        }
        return out;
    }

    @Override
    public List<List<JsonObject>> rows(List<Object> trackProxies, List<String> ids, Runnable check) {
        return rows(resolve(trackProxies, ids, check), check);
    }

    @Override
    public Object prior(List<Object> trackProxies, List<String> ids, Runnable check) {
        List<NativeArrangerAccess.Lane> resolved = resolve(trackProxies, ids, check);
        return selections.prior(resolved.get(0).project, resolved);
    }

    @Override
    public boolean restore(Object prior, Runnable check) {
        return selections.restore(prior, check);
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
        List<NativeArrangerAccess.Lane> resolved = resolve(trackProxies, ids, check);
        List<Object> timeLanes = new ArrayList<>();
        for (NativeArrangerAccess.Lane lane : resolved) timeLanes.add(lane.lane);
        Object time = selections.timeSelection(resolved.get(0).project, timeLanes, start, end);
        for (NativeArrangerAccess.Lane lane : resolved) lane.guard(check);
        beforeWrite.run();
        a.invoke(commands.get(op), time);
        return rows(resolved, check);
    }
}
