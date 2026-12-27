package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import java.util.List;

/**
 * devices.sampler.zones.set: one multisample zone's key and velocity ranges and its sample's root key, key tracking and
 * played region (seconds), compare-and-set against the zone as read, in one Undo step, read back natively.
 */
final class ZoneEdit {
    private final int index, expectCount;
    private final JsonObject p, expect;

    ZoneEdit(JsonObject p) {
        this.p = p;
        expect = p.getAsJsonObject("expect");
        index = Params.integer(p, "index", 0, Integer.MAX_VALUE);
        expectCount = Params.integer(expect, "count", 1, Integer.MAX_VALUE);
    }

    void run(HostOperation op, NativeChains chains, SamplerModule.Access bridge, JsonObject target) {
        chains.run(op, target, walk -> {
            Object device = walk.owner(target);
            Object multisample = bridge.resource(SamplerModule.sampler(bridge, device));
            if (multisample == null || bridge.kind(multisample) != SamplerModule.Kind.MULTISAMPLE)
                throw Errors.notApplied(Reason.INVALID_TARGET, "The Sampler does not play a multisample.");
            List<Object> zones = bridge.zones(multisample);
            SamplerModule.Zone before = index < zones.size() ? bridge.zone(zones.get(index)) : null;
            if (zones.size() != expectCount || !matches(before, expect)) {
                JsonObject observed = new JsonObject();
                observed.addProperty("count", zones.size());
                if (before != null) observed.add("zone", SamplerModule.zone(index, before));
                throw Errors.expectMismatch("The zones changed since they were read.", observed);
            }
            SamplerModule.Zone after = after(before);
            JsonObject result;
            if (matches(after, row(before))) result = Results.alreadyMatched();
            else {
                bridge.requireZoneEdits();
                walk.dispatch();
                bridge.transaction(device, "Edit Zone", () -> bridge.zone(zones.get(index), before, after));
                result = matches(bridge.zone(zones.get(index)), row(after))
                        ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                        : Errors.unknownResult(
                                Errors.unknown(Reason.READBACK_MISMATCH, "The zone read back differs from the edit."));
            }
            result.add("ref", target);
            result.add("zone", SamplerModule.zone(index, bridge.zone(zones.get(index))));
            bridge.provenance(result);
            return result;
        });
    }

    /** The zone with the requested fields; invalid_params when a range would end before it starts. */
    private SamplerModule.Zone after(SamplerModule.Zone z) {
        SamplerModule.Zone out = new SamplerModule.Zone(
                integer("lowKey", z.lowKey),
                integer("highKey", z.highKey),
                integer("lowVelocity", z.lowVelocity),
                integer("highVelocity", z.highVelocity),
                new SamplerModule.Sample(
                        z.sample.name,
                        integer("rootKey", z.sample.rootKey),
                        p.has("keyTracking") ? p.get("keyTracking").getAsBoolean() : z.sample.keyTracking,
                        number("start", z.sample.start),
                        number("end", z.sample.end)));
        if (out.lowKey > out.highKey) throw Errors.invalid("lowKey must not be above highKey.");
        if (out.lowVelocity > out.highVelocity) throw Errors.invalid("lowVelocity must not be above highVelocity.");
        if (out.sample.start >= out.sample.end) throw Errors.invalid("start must be before end.");
        return out;
    }

    private int integer(String key, int current) {
        return p.has(key) ? Params.integer(p, key, 0, 127) : current;
    }

    private double number(String key, double current) {
        return p.has(key) ? p.get(key).getAsDouble() : current;
    }

    /** The zone's fields as an expect would name them. */
    private static JsonObject row(SamplerModule.Zone z) {
        JsonObject out = new JsonObject();
        out.addProperty("lowKey", z.lowKey);
        out.addProperty("highKey", z.highKey);
        out.addProperty("lowVelocity", z.lowVelocity);
        out.addProperty("highVelocity", z.highVelocity);
        out.addProperty("rootKey", z.sample.rootKey);
        out.addProperty("keyTracking", z.sample.keyTracking);
        out.addProperty("start", z.sample.start);
        out.addProperty("end", z.sample.end);
        return out;
    }

    /** Whether the zone has every field {@code fields} names; an expect may leave out keyTracking. */
    private static boolean matches(SamplerModule.Zone z, JsonObject fields) {
        if (z == null) return false;
        JsonObject read = row(z);
        for (String key : fields.keySet()) {
            if (!read.has(key)) continue;
            JsonPrimitive now = read.getAsJsonPrimitive(key), wanted = fields.getAsJsonPrimitive(key);
            if (now.isBoolean()
                    ? now.getAsBoolean() != wanted.getAsBoolean()
                    : now.getAsDouble() != wanted.getAsDouble()) return false;
        }
        return true;
    }
}
