package dev.bitwigagent.device;

import static dev.bitwigagent.core.HostLimits.*;
import static dev.bitwigagent.core.Results.*;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import java.util.*;

/** devices.list: the root devices of a track or the devices of one chain, each with its ref. */
public final class DeviceListModule implements HostModule {
    static final Set<String> METHODS = Set.of("devices.list");
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final NativeChains chains;

    public DeviceListModule(TrackWindow window, TrackRefs trackRefs, NativeChains chains) {
        this.window = window;
        this.trackRefs = trackRefs;
        this.chains = chains;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {}

    @Override
    public void dispatch(HostOperation operation, String method, JsonObject params) {
        JsonObject parent = params.getAsJsonObject("target");
        boolean presets = params.has("presetNames") && params.get("presetNames").getAsBoolean();
        if ("chain".equals(Refs.kind(parent))) listChain(operation, parent, presets);
        else if (presets) listTrackPresets(operation, listTrack(parent));
        else operation.result.complete(listTrack(parent));
    }

    private JsonObject listTrack(JsonObject parent) {
        int slot = trackRefs.resolve(parent, false);
        JsonObject trackRef = trackRefs.ref(slot);
        DeviceBank bank = window.devices(slot);
        JsonArray items = new JsonArray();
        for (int i = 0; i < DEVICES; i++) {
            Device device = (Device) bank.getItemAt(i);
            if (!device.exists().get()) continue;
            items.add(row(
                    Refs.device(trackRef, device.position().get(), device.name().get()),
                    device.name().get(),
                    device.deviceType().get(),
                    device.isEnabled().get()));
        }
        JsonObject result = new JsonObject();
        result.add("target", trackRef);
        result.add("devices", items);
        result.add(
                "window",
                window(bank.scrollPosition().get(), DEVICES, bank.itemCount().get()));
        result.addProperty("scope", "top_level");
        return result;
    }

    /** The root rows with each device's preset name, read natively in one pass (none without a root device). */
    private void listTrackPresets(HostOperation operation, JsonObject result) {
        JsonArray rows = result.getAsJsonArray("devices");
        if (rows.isEmpty()) {
            operation.result.complete(result);
            return;
        }
        List<JsonObject> refs = new ArrayList<>();
        for (JsonElement row : rows) refs.add(row.getAsJsonObject().getAsJsonObject("ref"));
        chains.presetNames(operation, refs, names -> {
            for (int i = 0; i < names.size(); i++)
                rows.get(i).getAsJsonObject().addProperty("presetName", preset(names.get(i)));
            return result;
        });
    }

    /** Every device of the chain, read natively in one pass. */
    private void listChain(HostOperation operation, JsonObject parent, boolean presets) {
        chains.run(operation, parent, walk -> {
            NativeChains.Chain chain = walk.chain(parent, false);
            JsonArray items = new JsonArray();
            int shown = Math.min(chain.devices.size(), NativeChains.MAX_ITEMS);
            for (int i = 0; i < shown; i++) {
                NativeChains.Device device = walk.at(chain, i);
                JsonObject row = row(device.ref, device.name, walk.a.deviceType(device.device), walk.enabled(device));
                row.addProperty("available", true);
                if (presets) row.addProperty("presetName", preset(walk.a.presetName(device.device)));
                items.add(row);
            }
            JsonObject result = new JsonObject();
            result.add("target", chain.ref);
            result.add("devices", items);
            result.add("window", nativeWindow(chain.devices.size()));
            result.addProperty("scope", "chain");
            return result;
        });
    }

    /** A natively read container: everything up to {@link NativeChains#MAX_ITEMS} rows, at once. */
    static JsonObject nativeWindow(int total) {
        JsonObject result = window(0, NativeChains.MAX_ITEMS, total);
        result.addProperty("exists", true);
        result.addProperty("readiness", "ready");
        return result;
    }

    /** A preset name as rows report it: null for a device loaded from no preset (the host's empty name). */
    static String preset(String name) {
        return name == null || name.isEmpty() ? null : name;
    }

    private static JsonObject row(JsonObject ref, String name, String type, boolean enabled) {
        JsonObject item = new JsonObject();
        item.add("ref", ref);
        item.addProperty("name", name);
        item.addProperty("type", type);
        item.addProperty("enabled", enabled);
        return item;
    }
}
