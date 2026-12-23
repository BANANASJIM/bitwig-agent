package dev.bitwigagent.mix;

import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.callback.EnumValueChangedCallback;
import com.bitwig.extension.callback.IntegerValueChangedCallback;
import com.bitwig.extension.callback.StringValueChangedCallback;
import com.bitwig.extension.controller.api.BooleanValue;
import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.EnumValue;
import com.bitwig.extension.controller.api.IntegerValue;
import com.bitwig.extension.controller.api.RangedValue;
import com.bitwig.extension.controller.api.Send;
import com.bitwig.extension.controller.api.SendBank;
import com.bitwig.extension.controller.api.StringValue;
import com.bitwig.extension.controller.api.Track;
import com.bitwig.extension.controller.api.Value;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.core.DisplayScale;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.host.EnumOptions;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.function.IntFunction;

final class MixState {
    final Track track;
    private final ControllerHost host;
    private final long[] sequence = new long[MixField.values().length];
    private final long[] fieldGeneration = new long[MixField.values().length];
    private final Map<String, JsonElement> metadata = new HashMap<>();
    private final Map<String, Value> metadataSources = new HashMap<>();
    private final Map<String, Long> metaSeq = new HashMap<>();

    private String identity;
    private Boolean exists;
    private boolean established;
    private boolean rebindPending;
    private long generation;
    private boolean selected;

    MixState(Track track, ControllerHost host) {
        this.track = track;
        this.host = host;
        track.channelId().addValueObserver((StringValueChangedCallback) value -> identity((String) value));
        track.exists().addValueObserver((BooleanValueChangedCallback) this::existence);
        observe("type", track.trackType());
        observe("isGroup", track.isGroup());
        observe("index", track.position());
        observe("audioInput", track.sourceSelector().hasAudioInputSelected());
        observe("noteInput", track.sourceSelector().hasNoteInputSelected());
        for (MixField field : MixField.values()) field.observe(track, this);
        observe("volumeDisplay", track.volume().displayedValue());
        observe("panDisplay", track.pan().displayedValue());
        SendBank sends = track.sendBank();
        observe("sendCount", sends.itemCount());
        observe("sendOffset", sends.scrollPosition());
        for (int j = 0; j < HostLimits.SENDS; j++) {
            Send send = (Send) sends.getItemAt(j);
            String prefix = "send" + j + ".";
            observe(prefix + "exists", send.exists());
            observe(prefix + "name", send.name());
            observe(prefix + "value", send.value());
            observe(prefix + "display", send.displayedValue());
            observe(prefix + "enabled", send.isEnabled());
            observe(prefix + "preFader", send.isPreFader());
            observe(prefix + "mode", send.sendMode());
        }
    }

    void seen(MixField field) {
        int i = field.ordinal();
        sequence[i]++;
        fieldGeneration[i] = generation;
    }

    void seenSelected(boolean value) {
        selected = value;
        seen(MixField.SELECTED);
    }

    boolean selected() {
        return selected;
    }

    long sequence(MixField field) {
        return sequence[field.ordinal()];
    }

    boolean fresh(MixField field) {
        int i = field.ordinal();
        return sequence[i] > 0 && fieldGeneration[i] == generation;
    }

    long generation() {
        return generation;
    }

    boolean rebindPending() {
        return rebindPending;
    }

    long metaSeq(String key) {
        return metaSeq.getOrDefault(key, 0L);
    }

    boolean sourceMatches() {
        return Boolean.TRUE.equals(exists)
                && track.exists().get()
                && meaningful(identity)
                && identity.equals(track.channelId().get());
    }

    boolean readable() {
        return !rebindPending && sourceMatches();
    }

    boolean isGroup() {
        JsonElement type = meta("type");
        JsonElement group = meta("isGroup");
        boolean byType = !type.isJsonNull() && "Group".equals(type.getAsString());
        boolean byFlag = !group.isJsonNull() && group.getAsBoolean();
        return byType || byFlag;
    }

    JsonElement value(MixField field) {
        return sequence[field.ordinal()] == 0 ? JsonNull.INSTANCE : raw(field);
    }

    JsonElement raw(MixField field) {
        return readable() ? field.readRaw(this) : JsonNull.INSTANCE;
    }

    JsonElement send(String prefix, String key) {
        JsonElement value = meta(prefix + key);
        if (!key.equals("value") || !value.isJsonNull()) return value;
        JsonElement display = meta(prefix + "display");
        boolean minusInf = !display.isJsonNull()
                && DisplayScale.parse(DisplayScale.Kind.DB, display.getAsString()) <= DisplayScale.MINUS_INF;
        return minusInf ? new JsonPrimitive(0.0) : value;
    }

    JsonElement meta(String key) {
        return readable() ? metadata.getOrDefault(key, JsonNull.INSTANCE) : JsonNull.INSTANCE;
    }

    void flush() {
        if (!rebindPending || !sourceMatches()) return;
        metadata.replaceAll((key, old) -> current(metadataSources.get(key)));
        rebindPending = false;
    }

    JsonObject brief(JsonObject ref) {
        JsonObject out = new JsonObject();
        out.add("ref", ref);
        out.add("index", meta("index"));
        out.add("name", value(MixField.NAME));
        out.add("type", meta("type"));
        out.add("selected", value(MixField.SELECTED));
        return out;
    }

    void columns(JsonObject ref, JsonObject row) {
        for (MixField field : MixField.DISPLAY_FIELDS)
            row.add(field.key, Results.unit(value(field), text(meta(field.displayKey)), null));
        for (MixField field : MixField.COLUMN_TOGGLES) row.add(field.key, value(field));
        JsonElement offset = meta("sendOffset");
        JsonArray sends = new JsonArray();
        for (int i = 0; i < HostLimits.SENDS; i++) {
            String prefix = "send" + i + ".";
            if (!meta(prefix + "exists").equals(new JsonPrimitive(true))) continue;
            JsonObject send = new JsonObject();
            JsonElement name = meta(prefix + "name");
            if (!offset.isJsonNull() && !name.isJsonNull())
                send.add("ref", Refs.send(ref, offset.getAsInt() + i, name.getAsString()));
            for (String key : List.of("name", "display", "enabled")) send.add(key, meta(prefix + key));
            sends.add(send);
        }
        row.add("sends", sends);
    }

    JsonObject snapshot(JsonObject ref, List<Integer> effects, IntFunction<JsonObject> trackRef) {
        JsonObject result = new JsonObject();
        result.add("ref", ref);
        result.add("controls", Refs.controls(ref));
        boolean complete = true;
        for (MixField field : MixField.values()) {
            JsonElement observed = value(field);
            if (field.displayKey != null) {
                JsonObject unit = Results.unit(observed, text(meta(field.displayKey)), null);
                unit.add("ref", Refs.parameter(ref, field.key, null));
                result.add(field.key, unit);
                complete &= !meta(field.displayKey).isJsonNull();
            } else if (field.enumSource != null) {
                result.add(field.key, Results.unit(observed, null, EnumOptions.json(field.enumSource.apply(track))));
            } else if (field == MixField.GROUP_EXPANDED) {
                result.add(field.key, isGroup() ? observed : JsonNull.INSTANCE);
            } else result.add(field.key, observed);
            if (field.base) complete &= !observed.isJsonNull();
        }
        for (String key : List.of("index", "type")) {
            JsonElement observed = meta(key);
            result.add(key, observed);
            complete &= !observed.isJsonNull();
        }
        JsonElement offset = meta("sendOffset"), count = meta("sendCount");
        boolean sendsComplete = !offset.isJsonNull() && !count.isJsonNull();
        JsonArray sends = new JsonArray();
        for (int i = 0; i < HostLimits.SENDS; i++) {
            String prefix = "send" + i + ".";
            JsonElement exists = meta(prefix + "exists");
            if (exists.isJsonNull()) {
                sendsComplete = false;
                continue;
            }
            if (!exists.getAsBoolean()) continue;
            JsonObject item = new JsonObject();
            JsonElement name = meta(prefix + "name");
            if (!offset.isJsonNull() && !name.isJsonNull())
                item.add("ref", Refs.send(ref, offset.getAsInt() + i, name.getAsString()));
            else sendsComplete = false;
            item.add("name", name);
            item.add("value", Results.unit(send(prefix, "value"), text(meta(prefix + "display")), null));
            for (String key : List.of("enabled", "preFader")) item.add(key, meta(prefix + key));
            Send send = (Send) track.sendBank().getItemAt(i);
            item.add("mode", Results.unit(meta(prefix + "mode"), null, EnumOptions.json(send.sendMode())));
            sendsComplete &= !send(prefix, "value").isJsonNull()
                    && !meta(prefix + "enabled").isJsonNull()
                    && !meta(prefix + "preFader").isJsonNull()
                    && !meta(prefix + "mode").isJsonNull();
            int sendIndex = offset.isJsonNull() ? -1 : offset.getAsInt() + i;
            JsonObject effect =
                    sendIndex >= 0 && sendIndex < effects.size() ? trackRef.apply(effects.get(sendIndex)) : null;
            item.add("effectTrack", effect == null ? JsonNull.INSTANCE : effect);
            sends.add(item);
        }
        result.add("sends", sends);
        result.add(
                "sendWindow",
                offset.isJsonNull() || count.isJsonNull()
                        ? JsonNull.INSTANCE
                        : Results.window(offset.getAsInt(), HostLimits.SENDS, count.getAsInt()));
        result.addProperty("sendObservationsComplete", sendsComplete);
        result.addProperty("observationsComplete", complete && sendsComplete);
        return result;
    }

    static JsonElement finite(double v) {
        return Double.isFinite(v) ? new JsonPrimitive(v) : JsonNull.INSTANCE;
    }

    private static String text(JsonElement element) {
        return element.isJsonNull() ? null : element.getAsString();
    }

    private void recordMeta(String key, JsonElement value) {
        metadata.put(key, value);
        metaSeq.merge(key, 1L, Long::sum);
    }

    private void observe(String key, StringValue source) {
        metadataSources.put(key, source);
        source.addValueObserver((StringValueChangedCallback) v -> recordMeta(key, new JsonPrimitive((String) v)));
    }

    private void observe(String key, BooleanValue source) {
        metadataSources.put(key, source);
        source.addValueObserver((BooleanValueChangedCallback) v -> recordMeta(key, new JsonPrimitive(v)));
    }

    private void observe(String key, IntegerValue source) {
        metadataSources.put(key, source);
        source.addValueObserver((IntegerValueChangedCallback) v -> recordMeta(key, new JsonPrimitive(v)));
    }

    private void observe(String key, EnumValue source) {
        metadataSources.put(key, source);
        source.addValueObserver((EnumValueChangedCallback)
                v -> recordMeta(key, new JsonPrimitive(EnumOptions.canonical(source, (String) v))));
    }

    private void observe(String key, RangedValue source) {
        metadataSources.put(key, source);
        source.addValueObserver((DoubleValueChangedCallback) v -> recordMeta(key, finite(v)));
    }

    private static JsonElement current(Value source) {
        if (source instanceof StringValue) return new JsonPrimitive(((StringValue) source).get());
        if (source instanceof BooleanValue) return new JsonPrimitive(((BooleanValue) source).get());
        if (source instanceof IntegerValue) return new JsonPrimitive(((IntegerValue) source).get());
        if (source instanceof EnumValue)
            return new JsonPrimitive(EnumOptions.canonical((EnumValue) source, ((EnumValue) source).get()));
        return finite(((RangedValue) source).get());
    }

    private void identity(String next) {
        if ((established || meaningful(identity)) && !Objects.equals(identity, next)) invalidate();
        identity = next;
        established |= meaningful(identity) && Boolean.TRUE.equals(exists);
        if (rebindPending && sourceMatches()) host.requestFlush();
    }

    private void existence(boolean next) {
        if (established && exists != null && exists != next) invalidate();
        exists = next;
        established |= meaningful(identity) && next;
        if (rebindPending && sourceMatches()) host.requestFlush();
    }

    private static boolean meaningful(String id) {
        return id != null && !id.isEmpty();
    }

    private void invalidate() {
        generation++;
        rebindPending = true;
    }
}
