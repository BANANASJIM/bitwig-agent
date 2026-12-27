package dev.bitwigagent.device;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * devices.sampler.get and the Sampler edits: what a Sampler plays, read natively from its sample resource; the slices
 * of a sliced sample inserted, moved and deleted through the Sampler's own slice operations (Bitwig 6.1: "in every mode
 * slices can be adjusted, created and deleted by hand"), each one Undo step of Bitwig's own; the slicing mode and its
 * setting ({@link SlicingSettings}); an audio file loaded in place of what the Sampler plays; a multisample zone's key
 * and velocity ranges, root key, key tracking and played region; and the root key and key tracking of a single or
 * sliced sample. Every edit is one Undo step and is read back natively.
 */
public final class SamplerModule implements HostModule {
    static final String GET = "devices.sampler.get";
    static final String INSERT = "devices.sampler.slices.insert";
    static final String MOVE = "devices.sampler.slices.move";
    static final String DELETE = "devices.sampler.slices.delete";
    static final String SLICING = "devices.sampler.slicing.set";
    static final String LOAD = "devices.sampler.load";
    static final String ZONE = "devices.sampler.zones.set";
    static final String SET = "devices.sampler.set";
    private static final Map<String, SliceEdit.Op> OPS =
            Map.of(INSERT, SliceEdit.Op.INSERT, MOVE, SliceEdit.Op.MOVE, DELETE, SliceEdit.Op.DELETE);

    /** The kinds of sample resource a Sampler plays. */
    public enum Kind {
        SLICED,
        MULTISAMPLE,
        SAMPLE;

        String wire() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    /**
     * How a sliced sample's notes pick a slice (Bitwig 6.1 release notes, Sampler): by key from the First Slice Note on
     * every key, the white keys or the black keys, by the Select parameter at note-on, or by velocity. Only a slice
     * picked by Select or velocity is transposed by its key and the transpose expression, with key tracking on.
     */
    public enum SliceTrigger {
        KEY_CHROMATIC("key_chromatic"),
        KEY_WHITE("key_white"),
        KEY_BLACK("key_black"),
        SELECT_KNOB("select"),
        VELOCITY("velocity");

        public final String wire;

        SliceTrigger(String wire) {
            this.wire = wire;
        }

        static SliceTrigger of(String wire) {
            for (SliceTrigger each : values()) if (each.wire.equals(wire)) return each;
            throw Errors.invalid("Unknown sliceTrigger " + wire + ".");
        }
    }

    /**
     * The root key and key tracking of a single or sliced sample as read now, and a sliced sample's slice trigger
     * (null for a single sample). Key tracking is Bitwig's Keytrack toggle: on, the sample follows the keys from its
     * root key; off, every key plays it at its own pitch.
     */
    public static final class Tuning {
        public final int rootKey;
        public final boolean keyTracking;
        public final SliceTrigger trigger;

        public Tuning(int rootKey, boolean keyTracking, SliceTrigger trigger) {
            this.rootKey = rootKey;
            this.keyTracking = keyTracking;
            this.trigger = trigger;
        }

        @Override
        public boolean equals(Object other) {
            return other instanceof Tuning
                    && ((Tuning) other).rootKey == rootKey
                    && ((Tuning) other).keyTracking == keyTracking
                    && ((Tuning) other).trigger == trigger;
        }

        @Override
        public int hashCode() {
            return java.util.Objects.hash(rootKey, keyTracking, trigger);
        }
    }

    /** A sliced sample's slicing settings as read now; the range is the part of the sample that is sliced. */
    public static final class Slicing {
        public final SlicingSettings settings;
        final double start, end;

        public Slicing(SlicingSettings settings, double start, double end) {
            this.settings = settings;
            this.start = start;
            this.end = end;
        }
    }

    /** One slice as read now. */
    public static final class Slice {
        final double start, end;
        final boolean manual;

        public Slice(double start, double end, boolean manual) {
            this.start = start;
            this.end = end;
            this.manual = manual;
        }
    }

    /** One sample as read now: its name, root key, key tracking and played region. */
    public static final class Sample {
        public final String name;
        public final int rootKey;
        public final boolean keyTracking;
        public final double start, end;

        public Sample(String name, int rootKey, boolean keyTracking, double start, double end) {
            this.name = name;
            this.rootKey = rootKey;
            this.keyTracking = keyTracking;
            this.start = start;
            this.end = end;
        }
    }

    /** One multisample zone as read now: its key and velocity ranges and its sample. */
    public static final class Zone {
        public final int lowKey, highKey, lowVelocity, highVelocity;
        public final Sample sample;

        public Zone(int lowKey, int highKey, int lowVelocity, int highVelocity, Sample sample) {
            this.lowKey = lowKey;
            this.highKey = highKey;
            this.lowVelocity = lowVelocity;
            this.highVelocity = highVelocity;
            this.sample = sample;
        }
    }

    /** The document-thread reads and slice edits of a Sampler's sample resource; one binding per host version. */
    public interface Access {
        /** The Sampler model of a native device, or null when the device is not a Sampler. */
        Object sampler(Object device);

        /** The sample resource the Sampler plays now, or null when it has none. */
        Object resource(Object sampler);

        /** The resource's kind; a resource of any other class is refused (unsupported_scope). */
        Kind kind(Object resource);

        Slicing slicing(Object sliced);

        /** The slices of a sliced resource, in start order; a snapshot the caller may keep. */
        List<Object> slices(Object sliced);

        Slice slice(Object slice);

        int sliceKey(Object sliced, Object slice);

        /** A single-sample resource. */
        Sample sample(Object single);

        /** The zones of a multisample resource, in its order; a snapshot the caller may keep. */
        List<Object> zones(Object multisample);

        Zone zone(Object zone);

        /** Binds the slice edits before anything is written; native_unavailable when the host lacks them. */
        void requireEdits();

        /** Bitwig's insert manual slice: a slice starting at {@code start}; one Undo step. */
        void insert(Object sliced, double start);

        /** Bitwig's move manual slice: {@code slice} now starts at {@code start}; one Undo step. */
        void move(Object sliced, Object slice, double start);

        /** Bitwig's remove manual slice; one Undo step. */
        void delete(Object sliced, Object slice);

        /**
         * Runs {@code work} in one Undo step named {@code label} of the device's document; the Sampler's own edits
         * inside it merge into it.
         */
        void transaction(Object device, String label, Runnable work);

        /** Binds the slicing setters before anything is written; native_unavailable when the host lacks them. */
        void requireSlicing();

        /**
         * Bitwig's Insert sliced Sampler on a Sampler playing a single sample (what a Ctrl-drop of a sample makes): the
         * sample becomes a sliced one in Bitwig's default slicing, played one-shot; one Undo step.
         */
        void sliceSample(Object device);

        /** Sets the slicing mode, then that mode's setting, where {@code to} differs from {@code from}. */
        void slicing(Object sliced, SlicingSettings from, SlicingSettings to);

        /** Opens an audio file; invalid_target when it is not one the host reads. */
        Object file(String path);

        /** Bitwig's Load Sample: the Sampler now plays the whole file as a single sample; one Undo step. */
        void load(Object sampler, Object file, boolean keyTracking);

        /** Binds the zone setters before anything is written; native_unavailable when the host lacks them. */
        void requireZoneEdits();

        /**
         * Sets the zone's ranges, its sample's root key, key tracking and played region where {@code to} differs from
         * {@code from}.
         */
        void zone(Object zone, Zone from, Zone to);

        /** The root key and key tracking of a single or sliced sample resource, and a sliced one's slice trigger. */
        Tuning tuning(Object resource);

        /** Binds the root key, key tracking and slice trigger setters before anything is written. */
        void requireTuning();

        /** Sets what differs between {@code from} and {@code to}: root key, key tracking, a sliced sample's trigger. */
        void tune(Object resource, Tuning from, Tuning to);

        void provenance(JsonObject out);
    }

    private final Scheduler scheduler;
    private final NativeChains chains;
    private final PortHandle<Access> access;

    public SamplerModule(Scheduler scheduler, NativeChains chains, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.chains = chains;
        this.access = access;
    }

    @Override
    public Set<String> methods() {
        return Set.of(GET, INSERT, MOVE, DELETE, SLICING, LOAD, ZONE, SET);
    }

    /** Each slicing setting and the modes it belongs to. */
    private static final Map<String, Set<String>> SETTINGS =
            Map.of("divisions", Set.of("divisions"), "beat", Set.of("beats"), "sensitivity", Set.of("onsets", "pitch"));

    private static final int MAX_KEY = 127;
    private static final Set<String> AUDIO_FILES = Set.of(".wav", ".aif", ".aiff", ".flac", ".mp3", ".ogg");

    @Override
    public void validate(String method, JsonObject params) {
        if (method.equals(LOAD)) {
            Path fileName = Params.absoluteFilePath(params, "file").getFileName();
            String name = fileName == null ? "" : fileName.toString().toLowerCase(Locale.ROOT);
            int dot = name.lastIndexOf('.');
            if (dot <= 0
                    || name.substring(0, dot).chars().allMatch(c -> c == '.')
                    || !AUDIO_FILES.contains(name.substring(dot)))
                throw Errors.invalid("file must be an audio file (.wav, .aif, .aiff, .flac, .mp3, .ogg).");
        }
        if (method.equals(SET) && !params.has("rootKey") && !params.has("keyTracking") && !params.has("sliceTrigger"))
            throw Errors.invalid("Give rootKey, keyTracking or sliceTrigger.");
        if (method.equals(SLICING))
            for (Map.Entry<String, Set<String>> setting : SETTINGS.entrySet())
                if (params.has(setting.getKey())
                        && !setting.getValue().contains(params.get("mode").getAsString()))
                    throw Errors.invalid(
                            setting.getKey() + " goes with mode " + String.join(" or ", setting.getValue()));
        if (method.equals(ZONE)) {
            int index = Params.integer(params, "index", 0, Integer.MAX_VALUE);
            int count = Params.integer(params.getAsJsonObject("expect"), "count", 1, Integer.MAX_VALUE);
            if (index >= count) throw Errors.invalid("index must be below expect.count.");
        }
        if (!OPS.containsKey(method) || !params.has("index")) return;
        int slices = params.getAsJsonObject("expect").getAsJsonArray("starts").size();
        if (Params.integer(params, "index", 0, Integer.MAX_VALUE) >= slices)
            throw Errors.invalid("index must name one of expect.starts.");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        scheduler.check(op);
        JsonObject target = params.getAsJsonObject("target");
        Access bridge = access.get(op);
        if (method.equals(GET)) {
            chains.run(op, target, walk -> {
                JsonObject result = read(bridge, bridge.resource(sampler(bridge, walk.owner(target))));
                result.add("ref", target);
                bridge.provenance(result);
                return result;
            });
            return;
        }
        if (method.equals(SLICING)) {
            setSlicing(op, bridge, target, params);
            return;
        }
        if (method.equals(LOAD)) {
            load(op, bridge, target, params);
            return;
        }
        if (method.equals(ZONE)) {
            new ZoneEdit(params).run(op, chains, bridge, target);
            return;
        }
        if (method.equals(SET)) {
            tune(op, bridge, target, params);
            return;
        }
        SliceEdit edit = new SliceEdit(
                OPS.get(method),
                params.has("index") ? Params.integer(params, "index", 0, Integer.MAX_VALUE) : -1,
                params.has("start") ? params.get("start").getAsDouble() : Double.NaN);
        List<Double> expected = new ArrayList<>();
        for (JsonElement start : params.getAsJsonObject("expect").getAsJsonArray("starts"))
            expected.add(start.getAsDouble());
        chains.run(op, target, walk -> {
            Object sliced = sliced(bridge, walk.owner(target));
            List<Object> slices = bridge.slices(sliced);
            List<Double> before = starts(bridge, slices);
            if (!before.equals(expected)) {
                JsonObject observed = new JsonObject();
                observed.add("starts", numbers(before));
                throw Errors.expectMismatch("The slices changed since they were read.", observed);
            }
            Slicing slicing = bridge.slicing(sliced);
            List<Double> after = edit.after(before, slicing.start, slicing.end);
            JsonObject result;
            if (after == null) result = Results.alreadyMatched();
            else {
                bridge.requireEdits();
                walk.dispatch();
                switch (edit.op) {
                    case INSERT:
                        bridge.insert(sliced, edit.start);
                        break;
                    case MOVE:
                        bridge.move(sliced, slices.get(edit.index), edit.start);
                        break;
                    default:
                        bridge.delete(sliced, slices.get(edit.index));
                }
                result = starts(bridge, bridge.slices(sliced)).equals(after)
                        ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                        : Errors.unknownResult(
                                Errors.unknown(Reason.READBACK_MISMATCH, "The slices read back differ from the edit."));
            }
            result.add("ref", target);
            result.add("slices", rows(bridge, sliced, bridge.slices(sliced)));
            bridge.provenance(result);
            return result;
        });
    }

    /** Sets the slicing mode and its setting in one Undo step and reads them back with the slices. */
    private void setSlicing(HostOperation op, Access bridge, JsonObject target, JsonObject params) {
        chains.run(op, target, walk -> {
            Object device = walk.owner(target), sampler = sampler(bridge, device);
            Object resource = bridge.resource(sampler);
            boolean single = resource != null && bridge.kind(resource) == Kind.SAMPLE;
            Object sliced = single ? null : sliced(bridge, device);
            SlicingSettings before = single ? null : bridge.slicing(sliced).settings;
            JsonObject result;
            if (!single && before.with(params).equals(before)) result = Results.alreadyMatched();
            else {
                bridge.requireSlicing();
                walk.dispatch();
                SlicingSettings[] after = new SlicingSettings[1];
                bridge.transaction(device, "Set Slicing", () -> {
                    if (single) bridge.sliceSample(device);
                    Object now = bridge.resource(sampler);
                    SlicingSettings from = bridge.slicing(now).settings;
                    after[0] = from.with(params);
                    bridge.slicing(now, from, after[0]);
                });
                result = bridge.slicing(bridge.resource(sampler)).settings.equals(after[0])
                        ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                        : Errors.unknownResult(Errors.unknown(
                                Reason.READBACK_MISMATCH, "The slicing settings read back differ from the edit."));
            }
            Object now = bridge.resource(sampler);
            result.add("ref", target);
            JsonObject settings = new JsonObject();
            bridge.slicing(now).settings.write(settings);
            result.add("slicing", settings);
            JsonArray slices = rows(bridge, now, bridge.slices(now));
            result.add("slices", slices);
            result.addProperty("settled", settled(bridge.slicing(now).settings.mode, slices));
            bridge.provenance(result);
            return result;
        });
    }

    /**
     * Whether the slices read are the slicing's own: false while an Onsets, Beats or Pitch slicing reads no computed
     * slice, as when Bitwig is still analysing a newly loaded file (6.1.10: 0 onset slices at once, 104 three seconds
     * later) or the setting finds none.
     */
    static boolean settled(SlicingSettings.Mode mode, JsonArray slices) {
        if (mode == SlicingSettings.Mode.DIVISIONS || mode == SlicingSettings.Mode.MANUAL) return true;
        for (JsonElement slice : slices)
            if (!slice.getAsJsonObject().get("manual").getAsBoolean()) return true;
        return false;
    }

    /** Loads an audio file into the Sampler and reads back the single sample it plays. */
    private void load(HostOperation op, Access bridge, JsonObject target, JsonObject params) {
        String path = params.get("file").getAsString();
        String expectedName = Path.of(path).getFileName().toString();
        boolean keyTracking =
                !params.has("keyTracking") || params.get("keyTracking").getAsBoolean();
        chains.run(op, target, walk -> {
            Object sampler = sampler(bridge, walk.owner(target));
            Object file = bridge.file(path);
            Object before = bridge.resource(sampler);
            walk.dispatch();
            bridge.load(sampler, file, keyTracking);
            Object resource = bridge.resource(sampler);
            Sample sample = resource != null && bridge.kind(resource) == Kind.SAMPLE ? bridge.sample(resource) : null;
            boolean loaded = sample != null
                    && resource != before
                    && expectedName.equals(sample.name)
                    && sample.keyTracking == keyTracking;
            JsonObject result = loaded
                    ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                    : Errors.unknownResult(
                            Errors.unknown(
                                    Reason.READBACK_MISMATCH,
                                    sample == null
                                            ? "The Sampler does not play a single sample after the load."
                                            : "The Sampler read back does not match the requested file or keyTracking after the load."));
            result.add("ref", target);
            result.add("resource", read(bridge, resource));
            bridge.provenance(result);
            return result;
        });
    }

    /**
     * Sets the root key and key tracking of the single or sliced sample the Sampler plays, and a sliced one's slice
     * trigger, in one Undo step and reads them back; a multisample's are its zones' (devices.sampler.zones.set).
     */
    private void tune(HostOperation op, Access bridge, JsonObject target, JsonObject params) {
        chains.run(op, target, walk -> {
            Object device = walk.owner(target), sampler = sampler(bridge, device);
            Object resource = bridge.resource(sampler);
            if (resource == null || bridge.kind(resource) == Kind.MULTISAMPLE)
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        resource == null
                                ? "The Sampler plays nothing."
                                : "The Sampler plays a multisample: set each zone's with devices.sampler.zones.set.");
            if (params.has("sliceTrigger") && bridge.kind(resource) != Kind.SLICED)
                throw Errors.notApplied(Reason.INVALID_TARGET, "sliceTrigger takes a Sampler playing a sliced sample.");
            Tuning before = bridge.tuning(resource);
            Tuning after = new Tuning(
                    params.has("rootKey") ? params.get("rootKey").getAsInt() : before.rootKey,
                    params.has("keyTracking") ? params.get("keyTracking").getAsBoolean() : before.keyTracking,
                    params.has("sliceTrigger")
                            ? SliceTrigger.of(params.get("sliceTrigger").getAsString())
                            : before.trigger);
            JsonObject result;
            if (after.equals(before)) result = Results.alreadyMatched();
            else {
                bridge.requireTuning();
                walk.dispatch();
                bridge.transaction(device, "Edit Sample", () -> bridge.tune(resource, before, after));
                result = bridge.tuning(resource).equals(after)
                        ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                        : Errors.unknownResult(Errors.unknown(
                                Reason.READBACK_MISMATCH,
                                "The root key, key tracking or slice trigger read back differs."));
            }
            result.add("ref", target);
            result.add("resource", read(bridge, resource));
            bridge.provenance(result);
            return result;
        });
    }

    /** The sliced resource the Sampler of {@code device} plays; invalid_target when it plays no sliced sample. */
    private static Object sliced(Access bridge, Object device) {
        Object sliced = bridge.resource(sampler(bridge, device));
        if (sliced == null || bridge.kind(sliced) != Kind.SLICED)
            throw Errors.notApplied(Reason.INVALID_TARGET, "The Sampler does not play a sliced sample.");
        return sliced;
    }

    static Object sampler(Access bridge, Object device) {
        Object sampler = bridge.sampler(device);
        if (sampler == null) throw Errors.notApplied(Reason.INVALID_TARGET, "The device is not a Sampler.");
        return sampler;
    }

    static JsonObject read(Access bridge, Object resource) {
        JsonObject out = new JsonObject();
        if (resource == null) {
            out.addProperty("kind", "empty");
            return out;
        }
        Kind kind = bridge.kind(resource);
        out.addProperty("kind", kind.wire());
        if (kind == Kind.SLICED) {
            Slicing slicing = bridge.slicing(resource);
            JsonObject settings = new JsonObject();
            slicing.settings.write(settings);
            settings.addProperty("start", slicing.start);
            settings.addProperty("end", slicing.end);
            out.add("slicing", settings);
            Tuning tuning = bridge.tuning(resource);
            out.addProperty("rootKey", tuning.rootKey);
            out.addProperty("keyTracking", tuning.keyTracking);
            out.addProperty("sliceTrigger", tuning.trigger.wire);
            JsonArray slices = rows(bridge, resource, bridge.slices(resource));
            out.add("firstSliceKey", firstSliceKey(slices));
            out.add("slices", slices);
        } else if (kind == Kind.SAMPLE) out.add("sample", sample(bridge.sample(resource)));
        else {
            JsonArray zones = new JsonArray();
            List<Object> all = bridge.zones(resource);
            for (int i = 0; i < all.size(); i++) zones.add(zone(i, bridge.zone(all.get(i))));
            out.add("zones", zones);
        }
        return out;
    }

    static JsonObject zone(int index, Zone zone) {
        JsonObject row = new JsonObject();
        row.addProperty("index", index);
        row.addProperty("lowKey", zone.lowKey);
        row.addProperty("highKey", zone.highKey);
        row.addProperty("lowVelocity", zone.lowVelocity);
        row.addProperty("highVelocity", zone.highVelocity);
        row.add("sample", sample(zone.sample));
        return row;
    }

    private static JsonObject sample(Sample sample) {
        JsonObject out = new JsonObject();
        out.addProperty("name", sample.name);
        out.addProperty("rootKey", sample.rootKey);
        out.addProperty("keyTracking", sample.keyTracking);
        out.addProperty("start", sample.start);
        out.addProperty("end", sample.end);
        return out;
    }

    private static JsonElement firstSliceKey(JsonArray slices) {
        for (JsonElement each : slices) {
            JsonElement key = each.getAsJsonObject().get("key");
            if (!key.isJsonNull()) return key;
        }
        return JsonNull.INSTANCE;
    }

    private static JsonArray rows(Access bridge, Object sliced, List<Object> slices) {
        JsonArray rows = new JsonArray();
        for (int i = 0; i < slices.size(); i++) {
            Object raw = slices.get(i);
            Slice slice = bridge.slice(raw);
            int key = bridge.sliceKey(sliced, raw);
            JsonObject row = new JsonObject();
            row.addProperty("index", i);
            row.addProperty("start", slice.start);
            row.addProperty("end", slice.end);
            row.addProperty("manual", slice.manual);
            row.add("key", key >= 0 && key <= MAX_KEY ? new JsonPrimitive(key) : JsonNull.INSTANCE);
            rows.add(row);
        }
        return rows;
    }

    private static List<Double> starts(Access bridge, List<Object> slices) {
        List<Double> starts = new ArrayList<>();
        for (Object slice : slices) starts.add(bridge.slice(slice).start);
        return starts;
    }

    private static JsonArray numbers(List<Double> values) {
        JsonArray out = new JsonArray();
        for (double value : values) out.add(value);
        return out;
    }
}
