package dev.bitwigagent.device;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;

/**
 * devices.sampler.get and the slice edits: what a Sampler plays, read natively from its sample resource, and the
 * slices of a sliced sample inserted, moved and deleted through the Sampler's own slice operations (Bitwig 6.1: "in
 * every mode slices can be adjusted, created and deleted by hand"), each one Undo step of Bitwig's own.
 */
public final class SamplerModule implements HostModule {
    static final String GET = "devices.sampler.get";
    static final String INSERT = "devices.sampler.slices.insert";
    static final String MOVE = "devices.sampler.slices.move";
    static final String DELETE = "devices.sampler.slices.delete";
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

    /** The slicing modes of a sliced sample, as the Sampler's Slicing menu names them. */
    public enum Mode {
        DIVISIONS,
        BEATS,
        ONSETS,
        PITCH,
        MANUAL
    }

    /** A sliced sample's slicing settings as read now; the range is the part of the sample that is sliced. */
    public static final class Slicing {
        final Mode mode;
        final int divisions;
        final double onsetSensitivity, start, end;

        public Slicing(Mode mode, int divisions, double onsetSensitivity, double start, double end) {
            this.mode = mode;
            this.divisions = divisions;
            this.onsetSensitivity = onsetSensitivity;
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

    /** One sample as read now: its name, root key and played region. */
    public static final class Sample {
        final String name;
        final int rootKey;
        final double start, end;

        public Sample(String name, int rootKey, double start, double end) {
            this.name = name;
            this.rootKey = rootKey;
            this.start = start;
            this.end = end;
        }
    }

    /** One multisample zone as read now: its key and velocity ranges and its sample. */
    public static final class Zone {
        final int lowKey, highKey, lowVelocity, highVelocity;
        final Sample sample;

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
        return Set.of(GET, INSERT, MOVE, DELETE);
    }

    @Override
    public void validate(String method, JsonObject params) {
        if (!params.has("index")) return;
        int slices = params.getAsJsonObject("expect").getAsJsonArray("starts").size();
        if (params.get("index").getAsInt() >= slices) throw Errors.invalid("index must name one of expect.starts.");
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
        SliceEdit edit = new SliceEdit(
                OPS.get(method),
                params.has("index") ? params.get("index").getAsInt() : -1,
                params.has("start") ? params.get("start").getAsDouble() : Double.NaN);
        List<Double> expected = new ArrayList<>();
        for (JsonElement start : params.getAsJsonObject("expect").getAsJsonArray("starts"))
            expected.add(start.getAsDouble());
        chains.run(op, target, walk -> {
            Object sliced = bridge.resource(sampler(bridge, walk.owner(target)));
            if (sliced == null || bridge.kind(sliced) != Kind.SLICED)
                throw Errors.notApplied(Reason.INVALID_TARGET, "The Sampler does not play a sliced sample.");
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
            result.add("slices", rows(bridge, bridge.slices(sliced)));
            bridge.provenance(result);
            return result;
        });
    }

    private static Object sampler(Access bridge, Object device) {
        Object sampler = bridge.sampler(device);
        if (sampler == null) throw Errors.notApplied(Reason.INVALID_TARGET, "The device is not a Sampler.");
        return sampler;
    }

    private static JsonObject read(Access bridge, Object resource) {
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
            settings.addProperty("mode", slicing.mode.name().toLowerCase(Locale.ROOT));
            settings.addProperty("divisions", slicing.divisions);
            settings.addProperty("onsetSensitivity", slicing.onsetSensitivity);
            settings.addProperty("start", slicing.start);
            settings.addProperty("end", slicing.end);
            out.add("slicing", settings);
            out.add("slices", rows(bridge, bridge.slices(resource)));
        } else if (kind == Kind.SAMPLE) out.add("sample", sample(bridge.sample(resource)));
        else {
            JsonArray zones = new JsonArray();
            List<Object> all = bridge.zones(resource);
            for (int i = 0; i < all.size(); i++) {
                Zone zone = bridge.zone(all.get(i));
                JsonObject row = new JsonObject();
                row.addProperty("index", i);
                row.addProperty("lowKey", zone.lowKey);
                row.addProperty("highKey", zone.highKey);
                row.addProperty("lowVelocity", zone.lowVelocity);
                row.addProperty("highVelocity", zone.highVelocity);
                row.add("sample", sample(zone.sample));
                zones.add(row);
            }
            out.add("zones", zones);
        }
        return out;
    }

    private static JsonObject sample(Sample sample) {
        JsonObject out = new JsonObject();
        out.addProperty("name", sample.name);
        out.addProperty("rootKey", sample.rootKey);
        out.addProperty("start", sample.start);
        out.addProperty("end", sample.end);
        return out;
    }

    private static JsonArray rows(Access bridge, List<Object> slices) {
        JsonArray rows = new JsonArray();
        for (int i = 0; i < slices.size(); i++) {
            Slice slice = bridge.slice(slices.get(i));
            JsonObject row = new JsonObject();
            row.addProperty("index", i);
            row.addProperty("start", slice.start);
            row.addProperty("end", slice.end);
            row.addProperty("manual", slice.manual);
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
