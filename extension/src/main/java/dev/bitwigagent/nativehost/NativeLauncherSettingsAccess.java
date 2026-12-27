package dev.bitwigagent.nativehost;

import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.launcher.LauncherSettingsModule;
import java.lang.reflect.Method;
import java.util.*;

/** Exact bindings for a source-bound launcher slot; no cursor or GUI selection. */
public final class NativeLauncherSettingsAccess implements LauncherSettingsModule.Access {
    private static final String UNDO_LABEL = "Set Clip Launch Settings";
    private static final List<String> NEXT_ACTIONS = MethodSpecs.load().nextActions();
    private final NativeHost.Access a;
    private final NativeLauncherClip launcher;
    private final Method actionString;
    private final NativeClipTiming clipTiming;
    private final NativeClipSeed seed;
    private final LazyBinding<Transaction> transaction =
            new LazyBinding<>("Exact launcher settings transaction bindings unavailable: ");
    private final Map<String, Method> getters = new LinkedHashMap<>(), setters = new LinkedHashMap<>();
    private final Map<String, Object> actions = new LinkedHashMap<>();

    private static final class Transaction {
        final Method begin, end;

        Transaction(NativeHost.Access a) throws ReflectiveOperationException {
            begin = a.exactMethod("project.begin", void.class, false, String.class, boolean.class);
            end = a.exactMethod("project.end", void.class, false, boolean.class);
        }
    }

    public NativeLauncherSettingsAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        launcher = new NativeLauncherClip(a);
        clipTiming = new NativeClipTiming(a);
        seed = new NativeClipSeed(a);
        Class<?> action = a.type("clip.followAction");
        bind("nextAction", "clip.launch.nextAction", "clip.launch.setNextAction", action);
        bind("nextActionEnabled", "clip.launch.nextActionEnabled", "clip.launch.setNextActionEnabled", boolean.class);
        bind(
                "nextActionLinkToLoop",
                "clip.launch.nextActionLinkToLoop",
                "clip.launch.setNextActionLinkToLoop",
                boolean.class);
        bind("nextActionLoopCount", "clip.launch.nextActionLoopCount", "clip.launch.setNextActionLoopCount", int.class);
        bind(
                "nextActionDelay",
                "clip.launch.nextActionDelayBeats",
                "clip.launch.setNextActionDelayBeats",
                double.class);
        actionString = a.exactMethod("clip.followAction.wireName", String.class, false);
        for (Object value : action.getEnumConstants()) actions.put((String) a.invoke(actionString, value), value);
        if (!actions.keySet().containsAll(NEXT_ACTIONS))
            throw new NoSuchMethodException("Follow-action enum lacks a nextAction value clips.set takes");
    }

    private void bind(String field, String get, String set, Class<?> type) throws ReflectiveOperationException {
        getters.put(field, a.exactMethod(get, type, false));
        setters.put(field, a.exactMethod(set, void.class, false, type));
    }

    Object seed() {
        return seed.bind();
    }

    Transaction transaction() {
        return transaction.get(() -> new Transaction(a));
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public JsonObject apply(
            Object proxy,
            String trackId,
            String expectedName,
            JsonObject changes,
            Runnable check,
            Runnable beforeWrite) {
        NativeLauncherClip.Bound bound = launcher.clip(proxy, trackId, expectedName, check);
        if (changes.has("seed")) seed.bind();
        Object value = bound.clip;
        Object timing = a.invoke(clipTiming.timing, value), loopRange = a.invoke(clipTiming.loop, timing);
        Map<String, Object> properties = new LinkedHashMap<>();
        properties.put("playStart", a.invoke(clipTiming.position, a.invoke(clipTiming.playStart, timing)));
        properties.put("playStop", a.invoke(clipTiming.position, a.invoke(clipTiming.playStop, timing)));
        properties.put("loopStart", a.invoke(clipTiming.position, loopRange));
        properties.put("loopLength", a.invoke(clipTiming.duration, loopRange));
        properties.put("loopEnabled", a.invoke(clipTiming.loopEnabled, timing));
        JsonObject before = read(value, properties);
        Runnable guard = bound::guard;
        List<String> pending = new ArrayList<>();
        for (String key : LauncherSettingsModule.WRITE_ORDER) {
            if (changes.has(key) && !LauncherSettingsModule.matches(before.get(key), changes.get(key)))
                pending.add(key);
        }
        guard.run();
        JsonObject fields = new JsonObject();
        if (!pending.isEmpty()) {
            Transaction tx = transaction();
            beforeWrite.run();
            a.invoke(tx.begin, bound.project, UNDO_LABEL, false);
            try {
                for (String key : pending) {
                    guard.run();
                    writeField(value, key, changes.get(key));
                }
            } finally {
                a.invoke(tx.end, bound.project, false);
            }
            guard.run();
        }
        JsonObject after = read(value, properties);
        for (var e : before.entrySet())
            if (!changes.has(e.getKey()) && !LauncherSettingsModule.matches(e.getValue(), after.get(e.getKey())))
                throw Errors.unknown(Reason.SIDE_EFFECT, "Native write changed omitted setting: " + e.getKey());
        for (var e : changes.entrySet()) {
            if (!LauncherSettingsModule.matches(e.getValue(), after.get(e.getKey())))
                throw Errors.unknown(Reason.READBACK_MISMATCH, "Native clip setting readback differs: " + e.getKey());
            boolean already = LauncherSettingsModule.matches(before.get(e.getKey()), e.getValue());
            fields.add(
                    e.getKey(),
                    Results.field(
                            e.getValue(),
                            after.get(e.getKey()),
                            already ? Outcome.ALREADY_MATCHED : Outcome.APPLIED,
                            null,
                            Verification.NATIVE_READBACK));
        }
        after.addProperty("name", (String) a.invoke(launcher.name, value));
        after.add("fields", fields);
        a.provenance(after);
        after.addProperty("scope", "source_bound_launcher_clip_settings");
        after.addProperty("selectionSideEffect", "none");
        after.addProperty("verificationScope", "native_model_values_not_playback_or_save_reopen");
        return after;
    }

    private void writeField(Object value, String key, JsonElement requested) {
        if (key.equals("seed")) {
            seed.write(value, NativeClipSeed.wireToNative(requested));
            return;
        }
        Object input;
        if (key.equals("nextAction")) input = actions.get(requested.getAsString());
        else if (key.equals("nextActionLoopCount")) input = Integer.valueOf(requested.getAsInt());
        else if (key.equals("nextActionDelay")) input = Double.valueOf(requested.getAsDouble());
        else input = Boolean.valueOf(requested.getAsBoolean());
        a.invoke(setters.get(key), value, input);
    }

    private JsonObject read(Object value, Map<String, Object> properties) {
        JsonObject r = new JsonObject();
        for (var e : properties.entrySet())
            if (e.getKey().equals("loopEnabled"))
                r.addProperty(e.getKey(), (Boolean) a.invoke(clipTiming.boolGet, e.getValue()));
            else r.addProperty(e.getKey(), (Double) a.invoke(clipTiming.doubleGet, e.getValue()));
        for (var e : getters.entrySet()) {
            Object v = a.invoke(e.getValue(), value);
            if (e.getKey().equals("nextAction")) r.addProperty(e.getKey(), (String) a.invoke(actionString, v));
            else if (v instanceof Boolean) r.addProperty(e.getKey(), (Boolean) v);
            else r.addProperty(e.getKey(), (Number) v);
        }
        if (seed.available()) r.add("seed", seed.read(value));
        return r;
    }
}
