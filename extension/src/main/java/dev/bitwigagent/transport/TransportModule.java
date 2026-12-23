package dev.bitwigagent.transport;

import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.callback.EnumValueChangedCallback;
import com.bitwig.extension.callback.StringValueChangedCallback;
import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueInput;
import dev.bitwigagent.core.ValueMatch;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.EnumOptions;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.host.TransportSafety;
import java.util.*;
import java.util.function.DoubleConsumer;
import java.util.function.Supplier;

/**
 * Absolute transport controls, including the recording and automation-write modes. Those modes stay writable while
 * recording or automation write is on, so recording can always be turned off, and playing=false always stops; every
 * other field, playing=true included, is refused then.
 */
public final class TransportModule implements HostModule {
    static final Set<String> METHODS = Set.of("transport.get", "transport.set");
    private static final String[] ORDER = {
        "tempo",
        "timeSignature",
        "position",
        "metronome",
        "metronomeVolume",
        "loopStart",
        "loopLength",
        "loopEnabled",
        "punchInEnabled",
        "punchOutEnabled",
        "preRoll",
        "defaultLaunchQuantization",
        "recordQuantizationGrid",
        "grooveEnabled",
        "shuffleAmount",
        "shuffleRate",
        "accentAmount",
        "accentRate",
        "accentPhase",
        "resetAutomationOverrides",
        "playing",
        "arrangerRecordEnabled",
        "arrangerOverdubEnabled",
        "clipLauncherOverdubEnabled",
        "arrangerAutomationWriteEnabled",
        "automationWriteMode"
    };
    /** Fields writable while recording or automation write is on: the modes themselves. */
    static final List<String> RECORDING_FIELDS = List.of(
            "arrangerRecordEnabled",
            "arrangerOverdubEnabled",
            "clipLauncherOverdubEnabled",
            "arrangerAutomationWriteEnabled",
            "automationWriteMode");
    /**
     * The launcher automation write switch: read only, but read before a write with the recording fields, since Bitwig
     * may switch any of them along with a requested field (Global Record also turns automation write on).
     */
    private static final String LAUNCHER_AUTOMATION_WRITE = "clipLauncherAutomationWriteEnabled";

    private static final String AUTOMATION_OVERRIDE = "automationOverrideActive";
    private static final String RESET_AUTOMATION_OVERRIDES = "resetAutomationOverrides";

    /** The wire nests the project groove as groove:{enabled, ...}; one flat key per Groove parameter. */
    private static final String GROOVE = "groove", GROOVE_ENABLED = "grooveEnabled";
    /** The Groove parameters written and read as normalized values with the host's display. */
    private static final List<String> GROOVE_AMOUNTS =
            List.of("shuffleAmount", "shuffleRate", "accentAmount", "accentRate", "accentPhase");

    static final String ARMED =
            "Global Record is recording into the armed tracks in armedTracks: each records what it plays and an empty"
                    + " clip wherever it plays nothing. Disarm a track that should not record with tracks.set arm=false.";

    private static final double POSITION_TOLERANCE = 1e-6;
    private static final double POSITION_ADVANCE_SLACK_SECONDS = 0.5;
    private static final ValueMatch BEATS_AND_TEMPO = ValueMatch.raw(POSITION_TOLERANCE);
    private static final Set<String> BEATS_AND_TEMPO_KEYS = Set.of("tempo", "position", "loopStart", "loopLength");
    /** Fields every host reports at startup; a newer field that is not (yet) observed reads null instead of blocking the rest. */
    private static final Set<String> BASE = Set.of(
            "tempo", "timeSignature", "position", "metronome", "loopStart", "loopLength", "loopEnabled", "playing");

    private final Transport transport;
    private final Application application;
    private final Scheduler scheduler;
    private final TransportSafety transportSafety;
    private final ProjectState projectState;
    /** The refs of the armed tracks in the track window: Global Record records into each of them. */
    private final Supplier<JsonArray> armed;

    private final Map<String, Sample> values = new LinkedHashMap<>();
    private final Map<String, SettableEnumValue> enums = new LinkedHashMap<>();
    /** Normalized host parameters (metronome volume, the Groove) and their displays. */
    private final Map<String, SettableRangedValue> ranged = new LinkedHashMap<>();

    private final Map<String, Sample> displays = new LinkedHashMap<>();

    public TransportModule(
            Transport transport,
            Groove groove,
            Application application,
            Scheduler scheduler,
            TransportSafety transportSafety,
            ProjectState projectState,
            Supplier<JsonArray> armed) {
        this.transport = transport;
        this.armed = armed;
        this.application = application;
        this.scheduler = scheduler;
        this.transportSafety = transportSafety;
        this.projectState = projectState;
        observe("playing", transport.isPlaying());
        Sample tempo = sample("tempo");
        transport.tempo().value().addRawValueObserver((DoubleValueChangedCallback) v -> tempo.number(v));
        Sample signature = sample("timeSignature");
        transport.timeSignature().markInterested();
        transport.timeSignature().addValueObserver((StringValueChangedCallback)
                v -> signature.set(new JsonPrimitive((String) v)));
        observe("position", transport.playPosition());
        observe("metronome", transport.isMetronomeEnabled());
        observe("loopEnabled", transport.isArrangerLoopEnabled());
        observe("loopStart", transport.arrangerLoopStart());
        observe("loopLength", transport.arrangerLoopDuration());
        observeRanged("metronomeVolume", transport.metronomeVolume());
        observe("punchInEnabled", transport.isPunchInEnabled());
        observe("punchOutEnabled", transport.isPunchOutEnabled());
        observe("preRoll", transport.preRoll());
        observe("defaultLaunchQuantization", transport.defaultLaunchQuantization());
        observe("recordQuantizationGrid", application.recordQuantizationGrid());
        observe("arrangerRecordEnabled", transport.isArrangerRecordEnabled());
        observe("arrangerOverdubEnabled", transport.isArrangerOverdubEnabled());
        observe("clipLauncherOverdubEnabled", transport.isClipLauncherOverdubEnabled());
        observe("arrangerAutomationWriteEnabled", transport.isArrangerAutomationWriteEnabled());
        observe(LAUNCHER_AUTOMATION_WRITE, launcherAutomationWrite());
        BooleanValue automationOverride = transport.isAutomationOverrideActive();
        automationOverride.markInterested();
        observe(AUTOMATION_OVERRIDE, automationOverride);
        observe("automationWriteMode", transport.automationWriteMode());
        observeRanged(GROOVE_ENABLED, groove.getEnabled().value());
        Parameter[] amounts = {
            groove.getShuffleAmount(),
            groove.getShuffleRate(),
            groove.getAccentAmount(),
            groove.getAccentRate(),
            groove.getAccentPhase()
        };
        for (int i = 0; i < amounts.length; i++) observeRanged(GROOVE_AMOUNTS.get(i), amounts[i].value());
    }

    /**
     * A normalized parameter; grooveEnabled reads as a boolean. Measured on 6.1.10: a Groove parameter still at 0 gets
     * no value callback, only its display one, so the display's first callback seeds the value from the host.
     */
    private void observeRanged(String key, SettableRangedValue source) {
        Sample value = sample(key), display = new Sample();
        DoubleConsumer set = v -> value.set(key.equals(GROOVE_ENABLED) ? new JsonPrimitive(v > 0) : number(v));
        ranged.put(key, source);
        if (!key.equals(GROOVE_ENABLED)) displays.put(key, display);
        source.addValueObserver((DoubleValueChangedCallback) set::accept);
        source.displayedValue().markInterested();
        source.displayedValue().addValueObserver((StringValueChangedCallback) v -> {
            display.set(new JsonPrimitive((String) v));
            if (value.sequence == 0) set.accept(source.get());
        });
    }

    @SuppressWarnings("deprecation")
    private SettableBooleanValue launcherAutomationWrite() {
        return transport.isClipLauncherAutomationWriteEnabled();
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {
        validateParams(method, params);
    }

    static void validateParams(String method, JsonObject p) {
        if (method.equals("transport.get")) return;
        if (!method.equals("transport.set"))
            throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown transport method.");
        if (p.size() == 0) throw Errors.notApplied(Reason.INVALID_PARAMS, "At least one transport field is required.");
        if (p.has("timeSignature") && !validSignature(Params.string(p, "timeSignature")))
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "timeSignature must be numerator/denominator: numerator 1..32, denominator 1, 2, 4, 8, 16 or 32.");
        if (p.has(GROOVE) && p.getAsJsonObject(GROOVE).size() == 0)
            throw Errors.notApplied(Reason.INVALID_PARAMS, "groove needs at least one field.");
        if (!p.has("loop")) return;
        JsonObject loop = p.getAsJsonObject("loop");
        if (loop.size() == 0) throw Errors.notApplied(Reason.INVALID_PARAMS, "loop needs start or length.");
        if (loop.has("length") && loop.get("length").getAsDouble() == 0)
            throw Errors.notApplied(Reason.INVALID_PARAMS, "loop.length must be positive.");
        if (loop.has("start")
                && loop.has("length")
                && !Double.isFinite(
                        loop.get("start").getAsDouble() + loop.get("length").getAsDouble()))
            throw Errors.notApplied(Reason.INVALID_PARAMS, "Loop end must be finite.");
    }

    /** Wire key of each nested sample key: loop:{start, length} and groove:{enabled, shuffleAmount, ...}. */
    private static final Map<String, String[]> NESTED = nested();

    private static Map<String, String[]> nested() {
        Map<String, String[]> out = new LinkedHashMap<>();
        out.put("loopStart", new String[] {"loop", "start"});
        out.put("loopLength", new String[] {"loop", "length"});
        out.put(GROOVE_ENABLED, new String[] {GROOVE, "enabled"});
        for (String key : GROOVE_AMOUNTS) out.put(key, new String[] {GROOVE, key});
        return out;
    }

    /** The samples keep one key per host value. */
    private static JsonObject flat(JsonObject params) {
        JsonObject out = new JsonObject();
        for (Map.Entry<String, JsonElement> entry : params.entrySet())
            if (!entry.getKey().equals("loop") && !entry.getKey().equals(GROOVE))
                out.add(entry.getKey(), entry.getValue());
        for (Map.Entry<String, String[]> key : NESTED.entrySet()) {
            JsonElement group = params.get(key.getValue()[0]);
            if (group != null && group.getAsJsonObject().has(key.getValue()[1]))
                out.add(key.getKey(), group.getAsJsonObject().get(key.getValue()[1]));
        }
        return out;
    }

    private static void nest(JsonObject result) {
        for (Map.Entry<String, String[]> key : NESTED.entrySet()) {
            if (!result.has(key.getKey())) continue;
            String group = key.getValue()[0];
            if (!result.has(group)) result.add(group, new JsonObject());
            result.getAsJsonObject(group).add(key.getValue()[1], result.remove(key.getKey()));
        }
    }

    static boolean validSignature(String text) {
        if (!text.matches("[1-9][0-9]?/(1|2|4|8|16|32)")) return false;
        return Integer.parseInt(text.substring(0, text.indexOf('/'))) <= 32;
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        scheduler.check(op);
        if (method.equals("transport.get")) {
            JsonObject result = snapshot();
            result.add("armedTracks", armed.get());
            op.result.complete(result);
            return;
        }
        JsonObject p = flat(params);
        if (p.has("metronomeVolume"))
            ValueInput.parse("metronomeVolume", p.get("metronomeVolume")).normalized("metronomeVolume");
        for (String key : BASE) require(key);
        for (String key : p.keySet()) require(sampleKey(key));
        for (String key : p.keySet()) guard(key, p.get(key));
        for (Map.Entry<String, SettableEnumValue> entry : enums.entrySet())
            if (p.has(entry.getKey()))
                EnumOptions.require(
                        entry.getKey(),
                        entry.getValue(),
                        p.get(entry.getKey()).getAsString(),
                        observedString(entry.getKey()));
        double start = p.has("loopStart")
                ? p.get("loopStart").getAsDouble()
                : values.get("loopStart").value.getAsDouble();
        double duration = p.has("loopLength")
                ? p.get("loopLength").getAsDouble()
                : values.get("loopLength").value.getAsDouble();
        if (!Double.isFinite(start + duration))
            throw Errors.notApplied(Reason.INVALID_PARAMS, "Loop end must be finite.");
        Request request = new Request(
                op,
                p,
                scheduler.now(),
                scheduler.observeUntil(op),
                p.has("playing") && p.get("playing").getAsBoolean() && !projectState.engineActive());
        for (String key : RECORDING_FIELDS) request.before.put(key, values.get(key).value);
        request.before.put(LAUNCHER_AUTOMATION_WRITE, values.get(LAUNCHER_AUTOMATION_WRITE).value);
        boolean stopping = p.has("playing") && !p.get("playing").getAsBoolean();
        boolean seekingBeforePlay = !stopping
                && p.has("position")
                && p.has("playing")
                && p.get("playing").getAsBoolean()
                && !Boolean.TRUE.equals(bool("playing"));
        String staged = stopping ? "playing" : seekingBeforePlay ? "position" : null;
        try {
            if (staged != null) write(request, staged);
        } catch (RpcException error) {
            if (!op.dispatched()) throw error;
            finish(request, error.reason);
            return;
        }
        if (staged != null && p.size() > 1) awaitStage(request, staged);
        else writeRemaining(request);
    }

    private static final class Request {
        final HostOperation op;
        final JsonObject p;
        final Map<String, Long> writes = new LinkedHashMap<>();
        final Map<String, JsonElement> before = new LinkedHashMap<>();
        final long startedAt;
        final long until;
        final boolean silentEngine;

        Request(HostOperation op, JsonObject p, long startedAt, long until, boolean silentEngine) {
            this.op = op;
            this.p = p;
            this.startedAt = startedAt;
            this.until = until;
            this.silentEngine = silentEngine;
        }
    }

    private void awaitStage(Request request, String key) {
        scheduler.poll(
                request.op,
                request.until,
                () -> !scheduler.expired(request.until) && verified(request, key),
                () -> writeRemaining(request),
                () -> finish(request, null));
    }

    private void writeRemaining(Request request) {
        try {
            for (String key : ORDER) if (request.p.has(key) && !request.writes.containsKey(key)) write(request, key);
        } catch (RpcException error) {
            if (!request.op.dispatched()) throw error;
            finish(request, error.reason);
            return;
        }
        await(request);
    }

    private void write(Request request, String key) {
        HostOperation op = request.op;
        JsonObject p = request.p;
        Map<String, Long> writes = request.writes;
        scheduler.check(op);
        guard(key, p.get(key));
        Sample before = values.get(sampleKey(key));
        if (matches(key, before.value, expectedValue(key, p.get(key)))) {
            writes.put(key, -1L);
            return;
        }
        writes.put(key, before.sequence);
        scheduler.check(op);
        op.markDispatched();
        JsonElement value = p.get(key);
        switch (key) {
            case RESET_AUTOMATION_OVERRIDES:
                transport.resetAutomationOverrides();
                break;
            case "playing":
                if (value.getAsBoolean()) transport.play();
                else transport.stop();
                break;
            case "tempo":
                transport.tempo().value().setRaw(value.getAsDouble());
                break;
            case "timeSignature":
                transport.timeSignature().set(value.getAsString());
                break;
            case "position":
                transport.setPosition(value.getAsDouble());
                break;
            case "metronome":
                transport.isMetronomeEnabled().set(value.getAsBoolean());
                break;
            case "loopEnabled":
                transport.isArrangerLoopEnabled().set(value.getAsBoolean());
                break;
            case GROOVE_ENABLED:
                ranged.get(key).setImmediately(value.getAsBoolean() ? 1 : 0);
                break;
            case "punchInEnabled":
                transport.isPunchInEnabled().set(value.getAsBoolean());
                break;
            case "punchOutEnabled":
                transport.isPunchOutEnabled().set(value.getAsBoolean());
                break;
            case "preRoll":
            case "defaultLaunchQuantization":
            case "recordQuantizationGrid":
            case "automationWriteMode":
                enums.get(key).set(value.getAsString());
                break;
            case "arrangerRecordEnabled":
                transport.isArrangerRecordEnabled().set(value.getAsBoolean());
                break;
            case "arrangerOverdubEnabled":
                transport.isArrangerOverdubEnabled().set(value.getAsBoolean());
                break;
            case "clipLauncherOverdubEnabled":
                transport.isClipLauncherOverdubEnabled().set(value.getAsBoolean());
                break;
            case "arrangerAutomationWriteEnabled":
                transport.isArrangerAutomationWriteEnabled().set(value.getAsBoolean());
                break;
            case "loopStart":
                transport.arrangerLoopStart().set(value.getAsDouble());
                break;
            case "loopLength":
                transport.arrangerLoopDuration().set(value.getAsDouble());
                break;
            default:
                // Absolute RPC target: no physical-controller pickup.
                ranged.get(key).setImmediately(value.getAsDouble());
        }
    }

    /**
     * Stopping playback or turning a recording mode off is always allowed; turning a mode on or changing the write mode
     * needs the recording state observed (it may be on); starting playback and every other field need recording and
     * automation write observed off, as for launches.
     */
    private void guard(String key, JsonElement value) {
        boolean off = value.isJsonPrimitive() && value.getAsJsonPrimitive().isBoolean() && !value.getAsBoolean();
        if (RECORDING_FIELDS.contains(key)) {
            if (!off) transportSafety.requireObserved();
        } else if (!(key.equals("playing") && off)) transportSafety.requirePlaybackSafe();
    }

    private void await(Request request) {
        scheduler.poll(
                request.op,
                request.until,
                () -> {
                    boolean done = true;
                    for (String key : request.p.keySet()) done &= verified(request, key);
                    return done;
                },
                done -> finish(request, null));
    }

    private boolean verified(Request request, String key) {
        Long before = request.writes.get(key);
        Sample actual = values.get(sampleKey(key));
        return before != null
                && (before == -1 || actual.sequence > before)
                && matchesReadback(request, key, actual.value, expectedValue(key, request.p.get(key)));
    }

    private boolean matchesReadback(Request request, String key, JsonElement observed, JsonElement requested) {
        if (matches(key, observed, requested)) return true;
        if (!"position".equals(key) || !Boolean.TRUE.equals(bool("playing")) || !observed.isJsonPrimitive())
            return false;
        double actual = observed.getAsDouble();
        double target = requested.getAsDouble();
        return actual >= target - POSITION_TOLERANCE && actual <= target + maxPositionAdvance(request);
    }

    private double maxPositionAdvance(Request request) {
        double bpm = values.get("tempo").value.getAsDouble();
        if (request.p.has("tempo")) bpm = Math.max(bpm, request.p.get("tempo").getAsDouble());
        double elapsed = Math.max(0.0, (scheduler.now() - request.startedAt) / 1e9);
        return (bpm / 60.0) * (elapsed + POSITION_ADVANCE_SLACK_SECONDS);
    }

    private static String sampleKey(String key) {
        return RESET_AUTOMATION_OVERRIDES.equals(key) ? AUTOMATION_OVERRIDE : key;
    }

    private static JsonElement expectedValue(String key, JsonElement requested) {
        return RESET_AUTOMATION_OVERRIDES.equals(key) ? new JsonPrimitive(false) : requested;
    }

    private static JsonElement observedForField(String key, JsonElement actual) {
        if (!RESET_AUTOMATION_OVERRIDES.equals(key) || !actual.isJsonPrimitive()) return actual;
        return new JsonPrimitive(!actual.getAsBoolean());
    }

    private void finish(Request request, Reason reason) {
        HostOperation op = request.op;
        JsonObject p = request.p;
        Map<String, Long> writes = request.writes;
        JsonObject result = snapshot();
        JsonObject fields = new JsonObject();
        Outcome worst = Outcome.ALREADY_MATCHED;
        Reason worstReason = null;
        for (String key : p.keySet()) {
            Long before = writes.get(key);
            Sample actual = values.get(sampleKey(key));
            Outcome outcome;
            Reason why = null;
            if (before == null) {
                outcome = Outcome.NOT_APPLIED;
                why = Reason.NOT_REACHED;
            } else if (before == -1) outcome = Outcome.ALREADY_MATCHED;
            else if (actual.sequence <= before) {
                outcome = Outcome.UNKNOWN;
                why = Reason.NOT_OBSERVED;
            } else if (verified(request, key)) outcome = Outcome.APPLIED;
            else {
                outcome = Outcome.UNKNOWN;
                why = Reason.READBACK_MISMATCH;
            }
            fields.add(
                    key,
                    Results.field(
                            p.get(key), observedForField(key, actual.value), outcome, why, Verification.API_READBACK));
            if (outcome.compareTo(worst) > 0 && why != null) worstReason = why;
            worst = worst.worst(outcome);
        }
        Results.stamp(result, worst, fields.asMap().values());
        if (!worst.succeeded()) result.addProperty("reason", (reason != null ? reason : worstReason).wire());
        nest(fields);
        result.add("fields", fields);
        JsonObject effects = new JsonObject();
        for (Map.Entry<String, JsonElement> seen : request.before.entrySet()) {
            JsonElement now = values.get(seen.getKey()).value;
            if (p.has(seen.getKey()) || now.equals(seen.getValue())) continue;
            JsonObject change = new JsonObject();
            change.add("before", seen.getValue());
            change.add("after", now);
            effects.add(seen.getKey(), change);
        }
        if (effects.size() > 0) result.add("observedSideEffects", effects);
        warnArmed(result, p);
        if (request.silentEngine)
            Results.addWarning(
                    result,
                    "Playback was started with an inactive audio engine: nothing will sound and captures will be silent. Run project.activateEngine and confirm status.engineActive=true.");
        op.result.complete(result);
    }

    /**
     * A call that leaves the transport playing with Global Record on records into every armed track, and an armed track
     * records an empty clip wherever it plays nothing (observed on 6.1.10): the result names them, changing nothing.
     */
    private void warnArmed(JsonObject result, JsonObject p) {
        if (!(p.has("playing") || p.has("arrangerRecordEnabled"))
                || !Boolean.TRUE.equals(bool("playing"))
                || !Boolean.TRUE.equals(bool("arrangerRecordEnabled"))) return;
        JsonArray tracks = armed.get();
        if (tracks.size() == 0) return;
        result.add("armedTracks", tracks);
        Results.addWarning(result, ARMED);
    }

    private Boolean bool(String key) {
        JsonElement value = values.get(key).value;
        return value.isJsonPrimitive() ? value.getAsBoolean() : null;
    }

    public JsonObject basics() {
        JsonObject out = new JsonObject();
        out.addProperty("projectName", application.projectName().get());
        out.add("playing", values.get("playing").value);
        out.add("tempo", values.get("tempo").value);
        out.add(AUTOMATION_OVERRIDE, values.get(AUTOMATION_OVERRIDE).value);
        return out;
    }

    private JsonObject snapshot() {
        JsonObject result = new JsonObject();
        result.addProperty("projectName", application.projectName().get());
        result.addProperty("scope", "project_transport_observed_values");
        for (Map.Entry<String, Sample> entry : values.entrySet()) {
            String key = entry.getKey();
            if (BASE.contains(key)) require(key);
            result.add(key, unit(key, entry.getValue().value));
        }
        JsonObject units = new JsonObject();
        units.addProperty("tempo", "bpm_raw");
        units.addProperty(
                "timeSignature",
                "numerator/denominator as the host reports it; time-signature change markers are not in the public API");
        units.addProperty("position", "quarter_note_beats_current_play_position");
        units.addProperty("metronomeVolume", "normalized_0_1_not_db");
        units.addProperty("loop", "quarter_note_beats");
        units.addProperty(GROOVE, "enabled boolean; the others normalized_0_1 with the host's display");
        nest(result);
        result.add("units", units);
        JsonArray outside = new JsonArray();
        for (Map.Entry<String, SettableEnumValue> entry : enums.entrySet())
            if (EnumOptions.outsideOptions(entry.getValue(), observedString(entry.getKey())))
                outside.add(entry.getKey());
        result.add("observedOutsideOptions", outside);
        JsonObject tempoRange = new JsonObject();
        tempoRange.addProperty("minimum", 20);
        tempoRange.addProperty("maximum", 666);
        tempoRange.addProperty("scope", "toolkit_supported_shipped_controller_range_not_api_raw_limit");
        result.add("tempoRange", tempoRange);
        return result;
    }

    /** A host-parameter read unit: the bare value, with its display or its option list. */
    private JsonElement unit(String key, JsonElement value) {
        boolean display = displays.containsKey(key);
        if (!display && !enums.containsKey(key)) return value;
        JsonObject unit = new JsonObject();
        unit.add("value", value);
        if (display) unit.add("display", displays.get(key).value);
        else unit.add("options", EnumOptions.json(enums.get(key)));
        return unit;
    }

    private void require(String key) {
        if (values.get(key).value.isJsonNull())
            throw Errors.notApplied(Reason.NOT_READY, "Transport field not observed: " + key);
    }

    /** The last observed value of a transport.get field ("position", "tempo", ...), or null before its first report. */
    public JsonElement observed(String key) {
        JsonElement value = values.get(key).value;
        return value.isJsonNull() ? null : value;
    }

    private String observedString(String key) {
        Sample sample = values.get(key);
        return sample != null && sample.value.isJsonPrimitive() ? sample.value.getAsString() : null;
    }

    private Sample sample(String key) {
        Sample value = new Sample();
        values.put(key, value);
        return value;
    }

    private void observe(String key, BooleanValue source) {
        Sample value = sample(key);
        source.addValueObserver((BooleanValueChangedCallback) v -> value.set(new JsonPrimitive(v)));
    }

    private void observe(String key, DoubleValue source) {
        Sample value = sample(key);
        source.addValueObserver((DoubleValueChangedCallback) value::number);
    }

    private void observe(String key, SettableEnumValue source) {
        Sample value = sample(key);
        enums.put(key, source);
        source.addValueObserver(
                (EnumValueChangedCallback) v -> value.set(new JsonPrimitive(EnumOptions.listed(source, (String) v))));
    }

    static ValueMatch rule(String key) {
        if (key.equals("metronomeVolume") || GROOVE_AMOUNTS.contains(key)) return ValueMatch.NORMALIZED;
        if (BEATS_AND_TEMPO_KEYS.contains(key)) return BEATS_AND_TEMPO;
        return ValueMatch.EXACT;
    }

    private static boolean matches(String key, JsonElement observed, JsonElement requested) {
        return rule(key).matches(requested, observed);
    }

    private static JsonElement number(double value) {
        return Double.isFinite(value) ? new JsonPrimitive(value) : JsonNull.INSTANCE;
    }

    private static final class Sample {
        JsonElement value = JsonNull.INSTANCE;
        long sequence;

        void set(JsonElement next) {
            value = next;
            sequence++;
        }

        void number(double next) {
            set(TransportModule.number(next));
        }
    }
}
