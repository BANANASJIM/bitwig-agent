package dev.bitwigagent.mix;

import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.ColorValueChangedCallback;
import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.callback.EnumValueChangedCallback;
import com.bitwig.extension.callback.StringValueChangedCallback;
import com.bitwig.extension.controller.api.EnumValue;
import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.core.DisplayScale;
import dev.bitwigagent.core.HexColor;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.ValueMatch;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.function.BiConsumer;
import java.util.function.BiFunction;
import java.util.function.Function;

enum MixField {
    NAME(
            "name",
            true,
            true,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.name().addValueObserver((StringValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.name().get()),
            (t, v) -> t.name().set(v.getAsString())),
    VOLUME(
            "volume",
            true,
            true,
            ValueMatch.NORMALIZED,
            "volumeDisplay",
            DisplayScale.Kind.DB,
            null,
            (t, s, f) -> t.volume().value().addValueObserver((DoubleValueChangedCallback) v -> s.seen(f)),
            (s, f) -> MixState.finite(s.track.volume().value().get()),
            (t, v) -> t.volume().value().setImmediately(v.getAsDouble())),
    PAN(
            "pan",
            true,
            true,
            ValueMatch.NORMALIZED,
            "panDisplay",
            DisplayScale.Kind.PERCENT,
            null,
            (t, s, f) -> t.pan().value().addValueObserver((DoubleValueChangedCallback) v -> s.seen(f)),
            (s, f) -> MixState.finite(s.track.pan().value().get()),
            (t, v) -> t.pan().value().setImmediately(v.getAsDouble())),
    MUTE(
            "mute",
            true,
            true,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.mute().addValueObserver((BooleanValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.mute().get()),
            (t, v) -> t.mute().set(v.getAsBoolean())),
    SOLO(
            "solo",
            true,
            true,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.solo().addValueObserver((BooleanValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.solo().get()),
            (t, v) -> t.solo().set(v.getAsBoolean())),
    ARM(
            "arm",
            true,
            true,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.arm().addValueObserver((BooleanValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.arm().get()),
            (t, v) -> t.arm().set(v.getAsBoolean())),
    SELECTED(
            "selected",
            false,
            true,
            null,
            null,
            null,
            null,
            (t, s, f) -> t.addIsSelectedInEditorObserver(s::seenSelected),
            (s, f) -> s.fresh(f) ? new JsonPrimitive(s.selected()) : JsonNull.INSTANCE,
            null),
    COLOR(
            "color",
            true,
            false,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.color().addValueObserver((ColorValueChangedCallback) (r, g, b) -> s.seen(f)),
            (s, f) -> new JsonPrimitive(HexColor.of(s.track.color())),
            (t, v) -> HexColor.set(t.color(), v.getAsString())),
    ACTIVATED(
            "activated",
            true,
            false,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.isActivated().addValueObserver((BooleanValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.isActivated().get()),
            (t, v) -> t.isActivated().set(v.getAsBoolean())),
    MONITOR_MODE(
            "monitorMode",
            true,
            false,
            ValueMatch.EXACT,
            null,
            null,
            Track::monitorMode,
            (t, s, f) -> t.monitorMode().addValueObserver((EnumValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.monitorMode().get()),
            (t, v) -> t.monitorMode().set(v.getAsString())),
    CROSS_FADE_MODE(
            "crossFadeMode",
            true,
            false,
            ValueMatch.EXACT,
            null,
            null,
            Track::crossFadeMode,
            (t, s, f) -> t.crossFadeMode().addValueObserver((EnumValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.crossFadeMode().get()),
            (t, v) -> t.crossFadeMode().set(v.getAsString())),
    GROUP_EXPANDED(
            "groupExpanded",
            true,
            false,
            ValueMatch.EXACT,
            null,
            null,
            null,
            (t, s, f) -> t.isGroupExpanded().addValueObserver((BooleanValueChangedCallback) v -> s.seen(f)),
            (s, f) -> new JsonPrimitive(s.track.isGroupExpanded().get()),
            (t, v) -> t.isGroupExpanded().set(v.getAsBoolean()));

    @FunctionalInterface
    interface Observer {
        void register(Track track, MixState state, MixField field);
    }

    static final List<MixField> DISPLAY_FIELDS = List.of(VOLUME, PAN);
    static final List<MixField> ENUM_FIELDS = List.of(MONITOR_MODE, CROSS_FADE_MODE);
    static final List<MixField> COLUMN_TOGGLES = List.of(MUTE, SOLO, ARM);
    static final Map<String, MixField> BY_KEY;
    static final Set<String> WRITABLE;
    static final Map<String, ValueMatch> TRACK_RULES;

    static {
        Map<String, MixField> byKey = new LinkedHashMap<>();
        Map<String, ValueMatch> rules = new LinkedHashMap<>();
        for (MixField field : values()) {
            byKey.put(field.key, field);
            if (field.writable) rules.put(field.key, field.expectRule);
        }
        BY_KEY = Collections.unmodifiableMap(byKey);
        WRITABLE = Collections.unmodifiableSet(rules.keySet());
        TRACK_RULES = Collections.unmodifiableMap(rules);
    }

    final String key;
    final boolean writable;
    final boolean base;
    final ValueMatch expectRule;
    final String displayKey;
    final DisplayScale.Kind displayKind;
    final Function<Track, EnumValue> enumSource;
    private final Observer observer;
    private final BiFunction<MixState, MixField, JsonElement> reader;
    private final BiConsumer<Track, JsonElement> writer;

    MixField(
            String key,
            boolean writable,
            boolean base,
            ValueMatch expectRule,
            String displayKey,
            DisplayScale.Kind displayKind,
            Function<Track, EnumValue> enumSource,
            Observer observer,
            BiFunction<MixState, MixField, JsonElement> reader,
            BiConsumer<Track, JsonElement> writer) {
        this.key = key;
        this.writable = writable;
        this.base = base;
        this.expectRule = expectRule;
        this.displayKey = displayKey;
        this.displayKind = displayKind;
        this.enumSource = enumSource;
        this.observer = observer;
        this.reader = reader;
        this.writer = writer;
    }

    static MixField byKey(String key) {
        return BY_KEY.get(key);
    }

    void observe(Track track, MixState state) {
        observer.register(track, state, this);
    }

    JsonElement readRaw(MixState state) {
        return reader.apply(state, this);
    }

    void write(Track track, JsonElement value) {
        writer.accept(track, value);
    }

    boolean matches(JsonElement observed, JsonElement expected) {
        if (this == COLOR && !observed.isJsonNull())
            return HexColor.withinOneStep(observed.getAsString(), expected.getAsString());
        return matchesValue(observed, expected);
    }

    static boolean matchesValue(JsonElement observed, JsonElement expected) {
        if (observed.isJsonNull()) return false;
        if (observed.getAsJsonPrimitive().isNumber())
            return Math.abs(observed.getAsDouble() - expected.getAsDouble()) <= HostLimits.TOLERANCE;
        return observed.equals(expected);
    }
}
