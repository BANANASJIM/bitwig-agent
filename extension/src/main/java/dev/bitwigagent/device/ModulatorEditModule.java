package dev.bitwigagent.device;

import com.google.gson.*;
import dev.bitwigagent.core.BoundedJson;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueInput;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.TransportSafety;
import java.util.Set;
import java.util.UUID;
import java.util.function.Consumer;

/**
 * Device-modulator edits: insert, delete, map and unmap, and the value write that parameters.set routes here for a
 * modulator control. Value writes may play; structural writes need a stopped transport. One native operation per call.
 */
public final class ModulatorEditModule implements HostModule {
    public static final Set<String> METHODS = Set.of(
            "modulators.insert", "modulators.delete", "modulators.map", "modulators.unmap", "modulators.steps.set");
    static final int MAX_RESPONSE_CHARS = HostLimits.RESPONSE_CHARS;
    private final Scheduler scheduler;
    private final DeviceSources sources;
    private final TransportSafety transportSafety;
    private final PortHandle<ModulatorEditor.Access> edits;
    private ModulatorEditor editor;

    public ModulatorEditModule(
            Scheduler scheduler,
            DeviceSources sources,
            TransportSafety transportSafety,
            PortHandle<ModulatorEditor.Access> edits) {
        this.scheduler = scheduler;
        this.sources = sources;
        this.transportSafety = transportSafety;
        this.edits = edits;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        if (method.equals("modulators.insert") && p.has("typeId") == p.has("typeName"))
            throw Errors.notApplied(Reason.INVALID_PARAMS, "Supply exactly one of typeId or typeName.");
        if (method.equals("modulators.map") && p.has("amount") == p.has("depth"))
            throw Errors.notApplied(Reason.INVALID_PARAMS, "Supply exactly one of amount or depth.");
    }

    /** Lazily bound, so a binding failure surfaces as native_unavailable on use and in the status section. */
    ModulatorEditor editor(HostOperation op) {
        if (editor == null) editor = new ModulatorEditor(edits.get(op));
        return editor;
    }

    /** The edit bindings as bound now: available, or the reason they are not; binding is not native acceptance. */
    @Override
    public void status(HostOperation operation, JsonObject out, boolean full) {
        if (!full) return;
        JsonObject section = new JsonObject();
        section.addProperty("scope", "primary_modulators_on_root_device_or_track_controls");
        String reason = null;
        try {
            editor(operation);
        } catch (RpcException error) {
            reason = error.getMessage();
        }
        section.addProperty("editAvailable", reason == null);
        section.addProperty("editUnavailableReason", reason);
        JsonArray methods = new JsonArray();
        METHODS.stream().sorted().forEach(methods::add);
        section.add("editMethods", methods);
        section.addProperty(
                "mappingTargets", "own_device_controls_and_other_devices_parameters_including_inside_chains");
        section.addProperty("structuralWritesRequireStoppedTransport", true);
        section.addProperty("nativeVerification", "not_established_by_binding");
        out.add("modulators", section);
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        if (method.equals("modulators.steps.set")) {
            setSteps(op, p);
            return;
        }
        ModulatorEditor edits = editor(op);
        final Runnable safety = () -> transportSafety.recheck(op);
        final boolean mapping = method.equals("modulators.map") || method.equals("modulators.unmap");
        final JsonObject modulatorRef =
                method.equals("modulators.insert") ? null : p.getAsJsonObject(mapping ? "source" : "target");
        final DeviceSources.Owner device =
                sources.owner(modulatorRef == null ? p.getAsJsonObject("to") : modulatorRef.getAsJsonObject("device"));
        final JsonObject deviceRef = device.ref();
        final DeviceSources.ReadTicket target = sources.read(device);
        final UUID modulatorId = modulatorRef == null
                ? null
                : UUID.fromString(modulatorRef.get("id").getAsString());
        final ModulatorEditor.MapRequest request =
                mapping ? place(ModulatorEditor.MapRequest.parse(p, method.equals("modulators.unmap")), device) : null;
        final ReachedRefs reached = mapping ? new ReachedRefs(sources) : null;
        final UUID typeId = p.has("typeId") ? UUID.fromString(p.get("typeId").getAsString()) : null;
        final String typeName = p.has("typeName") ? p.get("typeName").getAsString() : null;
        sources.guard(target);
        edits.execute(() -> {
            try {
                Runnable check = () -> {
                    scheduler.check(op);
                    target.check();
                    safety.run();
                };
                check.run();
                Runnable dispatch = () -> {
                    check.run();
                    op.markDispatched();
                };
                Consumer<JsonObject> complete = value -> deliver(op, target, safety, check, value);
                Consumer<Throwable> fail = error -> scheduler.fail(op, failure(error));
                switch (method) {
                    case "modulators.map":
                    case "modulators.unmap":
                        edits.map(device, deviceRef, reached, request, check, dispatch, complete, fail);
                        break;
                    case "modulators.delete":
                        edits.delete(
                                device,
                                deviceRef,
                                modulatorId,
                                modulatorRef.get("name").getAsString(),
                                check,
                                dispatch,
                                complete,
                                fail);
                        break;
                    case "modulators.insert":
                        edits.insert(device, deviceRef, typeId, typeName, check, dispatch, complete, fail);
                        break;
                    default:
                        throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown modulator edit.");
                }
            } catch (LinkageError error) {
                scheduler.fail(
                        op,
                        Errors.notApplied(
                                Reason.NATIVE_UNAVAILABLE,
                                "Native modulator operation failed; inspect the loaded host binding and current state."));
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, failure(error));
            }
        });
    }

    /**
     * Where a mapping's target control is. From a root device's modulator: a control of that same device (its own
     * parameter, a Grid module's or a modulator's), or a device parameter of another device, a root device or one
     * inside a chain (below its root device). From Track Controls: a device parameter anywhere, a track's volume or
     * pan, or a control of one of its own modulators. Bitwig's own acceptance then decides what the modulator reaches.
     */
    private ModulatorEditor.MapRequest place(ModulatorEditor.MapRequest request, DeviceSources.Owner device) {
        JsonObject targetOwner = request.target.ref.getAsJsonObject("owner");
        String kind = Refs.kind(targetOwner);
        boolean controls = device instanceof DeviceSources.Controls;
        if (ParameterRefs.DEVICE.equals(kind) && !controls) {
            if (!NativeChains.nested(targetOwner) && sources.device(targetOwner, false) == device) return request;
            return request.reached(TrackParameters.Place.of(sources, request.target.ref).root, null);
        }
        if (controls) {
            if (ParameterRefs.MODULATOR.equals(kind)
                    && Refs.matches(targetOwner.getAsJsonObject("device"), device.ref(), false)) return request;
            TrackParameters.Place place = TrackParameters.Place.of(sources, request.target.ref);
            return request.reached(place.root, place.track);
        }
        if (ParameterRefs.TRACK.equals(kind)
                || !Refs.matches(targetOwner.getAsJsonObject("device"), device.ref(), false))
            throw Errors.invalid("The target control is not on the source modulator's device.");
        return request;
    }

    /**
     * Writes one modulator control for parameters.set: the control and its owner are bound by their refs on the native
     * thread, and the value is verified by exact readback.
     */
    void setParameter(
            HostOperation op,
            ParameterResolver.ModuleParameter target,
            JsonObject ref,
            ValueInput input,
            JsonObject expect) {
        write(
                op,
                target,
                ref,
                (edits, deviceRef, check, dispatch) ->
                        edits.setValue(op, target, deviceRef, ref, input, expect, check, dispatch));
    }

    /** modulators.steps.set: the step array a parameter ref names, written like any other modulator control. */
    private void setSteps(HostOperation op, JsonObject p) {
        JsonObject ref = p.getAsJsonObject("target");
        ParameterResolver.ModuleParameter target = new ParameterResolver.ModuleParameter(
                ref, sources.owner(ref.getAsJsonObject("owner").getAsJsonObject("device")));
        JsonArray values = p.getAsJsonArray("values");
        JsonArray expect = p.has("expect") ? p.getAsJsonObject("expect").getAsJsonArray("values") : null;
        write(
                op,
                target,
                ref,
                (edits, deviceRef, check, dispatch) ->
                        edits.setSteps(op, target, deviceRef, ref, values, expect, check, dispatch));
    }

    private interface Write {
        JsonObject run(ModulatorEditor edits, JsonObject deviceRef, Runnable check, Runnable dispatch);
    }

    private void write(HostOperation op, ParameterResolver.ModuleParameter target, JsonObject ref, Write write) {
        scheduler.check(op);
        op.inspect = Refs.read(ref);
        ModulatorEditor edits = editor(op);
        final Runnable safety = transportSafety.atLeast(op, MethodSpecs.Transport.NOT_RECORDING);
        final DeviceSources.ReadTicket ticket = sources.read(target.device);
        final JsonObject deviceRef = target.device.ref();
        sources.guard(ticket);
        edits.execute(() -> {
            try {
                Runnable check = () -> {
                    scheduler.check(op);
                    ticket.check();
                    safety.run();
                };
                check.run();
                Runnable dispatch = () -> {
                    check.run();
                    op.markDispatched();
                };
                JsonObject value = write.run(edits, deviceRef, check, dispatch);
                deliver(op, ticket, safety, check, value);
            } catch (LinkageError error) {
                scheduler.fail(
                        op,
                        Errors.notApplied(
                                Reason.NATIVE_UNAVAILABLE,
                                "Native modulator operation failed; inspect the loaded host binding and current state."));
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, failure(error));
            }
        });
    }

    private static Throwable failure(Throwable error) {
        return error instanceof RpcException
                ? error
                : Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE,
                        "Modulator operation failed: " + error.getClass().getSimpleName()
                                + "; inspect the exact host binding.");
    }

    private void deliver(
            HostOperation op, DeviceSources.ReadTicket target, Runnable safety, Runnable check, JsonObject value) {
        check.run();
        final String serialized = BoundedJson.serialize(
                value,
                MAX_RESPONSE_CHARS,
                Reason.OUT_OF_BOUNDS,
                "Modulator response exceeds bounded transport size; read one modulator. Values are never truncated.");
        scheduler.schedule(
                op,
                () -> {
                    scheduler.check(op);
                    sources.guard(target);
                    safety.run();
                    JsonObject result = JsonParser.parseString(serialized).getAsJsonObject();
                    op.result.complete(Errors.withInspect(result, op.inspect));
                },
                0);
    }
}
