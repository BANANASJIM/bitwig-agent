package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import java.util.*;
import org.junit.jupiter.api.Test;

/** devices.list and chains.list against a simulated host: refs, windows, and chains read from the native document. */
public final class DeviceListModuleTest {
    private static DeviceFixture racks(DeviceFixture.Rack[] out) {
        DeviceFixture f = new DeviceFixture();
        f.top.seed("Comp", "Rack");
        DeviceFixture.Rack rack = f.rack(1);
        rack.layer(0, LAYER_A, "Pad", "Delay", "Reverb");
        rack.layer(1, LAYER_B, "Lead", "Chorus");
        f.start();
        out[0] = rack;
        return f;
    }

    private static JsonObject list(DeviceFixture f, JsonObject parent) {
        return f.finish(f.submit(f.list(), "devices.list", params("target", parent)));
    }

    private static JsonObject chains(DeviceFixture f, JsonObject parent) {
        return f.finish(f.submit(f.chains(), "chains.list", params("target", parent)));
    }

    private static JsonObject row(JsonObject result, String array, int index) {
        return result.getAsJsonArray(array).get(index).getAsJsonObject();
    }

    @Test
    void aTrackListsItsRootDevicesWithRefsThatLocateThem() {
        DeviceFixture f = DeviceFixture.twins();
        JsonObject result = list(f, f.trackRef);
        assertEquals(f.trackRef, result.getAsJsonObject("target"));
        assertEquals("top_level", result.get("scope").getAsString());
        assertEquals(2, result.getAsJsonArray("devices").size());
        for (int i = 0; i < 2; i++) {
            JsonObject item = row(result, "devices", i);
            assertEquals(f.twin(i), item.getAsJsonObject("ref"), "same-name devices are told apart by index");
            HostFixture.REF_SCHEMA.apply(item.getAsJsonObject("ref"));
            assertEquals("Twin", item.get("name").getAsString());
            assertEquals("audio-effect", item.get("type").getAsString());
            assertTrue(item.get("enabled").getAsBoolean());
            assertEquals(
                    item.getAsJsonObject("ref"),
                    f.services.sources.device(f.twin(i), true).ref());
        }
        JsonObject window = result.getAsJsonObject("window");
        assertEquals(0, window.get("offset").getAsInt());
        assertEquals(16, window.get("capacity").getAsInt());
        assertEquals(2, window.get("total").getAsInt());
        assertTrue(window.get("complete").getAsBoolean());
    }

    @Test
    void theTrackIsAnAncestorNotACompareTargetAndMustExist() {
        DeviceFixture f = DeviceFixture.twins();
        f.host.tracks[0].child("name").emit("Lead");
        JsonObject result = list(f, f.trackRef);
        assertEquals(Refs.track(HostFixture.A, "Lead"), result.getAsJsonObject("target"));
        assertEquals(
                Refs.device(Refs.track(HostFixture.A, "Lead"), 0, "Twin"),
                row(result, "devices", 0).getAsJsonObject("ref"),
                "rows carry the track as it is named now");
        assertEquals(
                "Twin", f.services.sources.device(f.twin(0), true).name, "a device ref survives its track's rename");
        RpcException gone = assertRpcError(
                "target_not_found",
                f.run(f.list(), "devices.list", params("target", Refs.track(HostFixture.C, "Gone"))));
        assertEquals("tracks.list", gone.next);
    }

    @Test
    void parentsOfTheWrongShapeAreRejectedBeforeScheduling() {
        DeviceFixture f = DeviceFixture.twins();
        assertRpcError("invalid_params", f.submit(f.list(), "devices.list", params("target", f.twin(0))));
        assertRpcError("invalid_params", f.submit(f.list(), "devices.list", new JsonObject()));
        assertRpcError("invalid_params", f.submit(f.chains(), "chains.list", params("target", f.trackRef)));
        assertTrue(f.host.tasks.isEmpty());
    }

    @Test
    void absentSlotsAreNotListedAndTheWindowSaysHowManyThereAre() {
        DeviceFixture f = DeviceFixture.twins();
        f.bank.child("itemCount").emit(17);
        JsonObject wide = list(f, f.trackRef).getAsJsonObject("window");
        assertEquals(17, wide.get("total").getAsInt());
        assertEquals(16, wide.get("capacity").getAsInt());
        assertFalse(wide.get("complete").getAsBoolean(), "more devices than the window is never complete");
        assertEquals(2, list(f, f.trackRef).getAsJsonArray("devices").size(), "only present devices have rows");
        f.bank.child("itemCount").emit(2);
        f.top.render(Collections.singletonList(new String[] {"Twin", "audio-effect"}));
        JsonObject one = list(f, f.trackRef);
        assertEquals(1, one.getAsJsonArray("devices").size());
        assertEquals(1, one.getAsJsonObject("window").get("total").getAsInt());
    }

    @Test
    void aChainListsItsDevicesWithRefsUnderTheChain() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        JsonObject root = list(f, f.trackRef);
        assertEquals(List.of("Comp", "Rack"), names(root));
        JsonObject result = list(f, rack[0].chainRef(0));
        assertEquals(rack[0].chainRef(0), result.getAsJsonObject("target"));
        assertEquals("chain", result.get("scope").getAsString());
        assertEquals(List.of("Delay", "Reverb"), names(result));
        for (int i = 0; i < 2; i++) {
            JsonObject item = row(result, "devices", i);
            assertEquals(rack[0].deviceRef(0, i), item.getAsJsonObject("ref"));
            HostFixture.REF_SCHEMA.apply(item.getAsJsonObject("ref"));
            assertEquals("audio-effect", item.get("type").getAsString());
            assertTrue(item.get("enabled").getAsBoolean());
            assertTrue(item.get("available").getAsBoolean());
        }
        JsonObject window = result.getAsJsonObject("window");
        assertEquals(2, window.get("total").getAsInt());
        assertEquals(NativeChains.MAX_ITEMS, window.get("capacity").getAsInt());
        assertTrue(window.get("complete").getAsBoolean());
        assertEquals("ready", window.get("readiness").getAsString());
        assertEquals(List.of("Chorus"), names(list(f, rack[0].chainRef(1))));
    }

    @Test
    void aChainListsEveryDeviceWithoutAWindow() {
        DeviceFixture f = new DeviceFixture();
        f.top.seed("Rack");
        DeviceFixture.Rack rack = f.rack(0);
        rack.layer(0, LAYER_A, "Pad", "Delay", "Reverb", "Chorus", "Twin", "Twin");
        f.start();
        JsonObject result = list(f, rack.chainRef(0));
        assertEquals(List.of("Delay", "Reverb", "Chorus", "Twin", "Twin"), names(result));
        assertEquals(rack.deviceRef(0, 4), row(result, "devices", 4).getAsJsonObject("ref"));
        JsonObject window = result.getAsJsonObject("window");
        assertEquals(5, window.get("total").getAsInt());
        assertTrue(window.get("complete").getAsBoolean());
        JsonObject listed =
                chains(f, rack.ref()).getAsJsonArray("chains").get(0).getAsJsonObject();
        assertEquals(5, listed.get("deviceCount").getAsInt());
    }

    @Test
    void aChainRefIsTheLayerUuidSoItsParentsAreNamesNotLocations() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        JsonObject stale = Refs.chain(rack[0].ref(), LAYER_A, "Old Pad");
        JsonObject result = list(f, stale);
        assertEquals(rack[0].chainRef(0), result.getAsJsonObject("target"), "the chain's current name is reported");
        f.top.slots[1].child("name").emit("Drum Rack");
        RpcException renamed = assertRpcError(
                "target_changed", f.run(f.list(), "devices.list", params("target", rack[0].chainRef(0))));
        assertEquals(f.device(1, "Drum Rack"), renamed.current, "a chain under a renamed device is another chain");
        RpcException other = assertRpcError(
                "target_not_found",
                f.run(
                        f.list(),
                        "devices.list",
                        params("target", Refs.chain(f.device(1, "Drum Rack"), LAYER_C, "Pad"))));
        assertEquals("chains.list", other.next, "a layer UUID from another session is not found; read chains.list");
    }

    @Test
    void aChainRefSurvivesTheHostReorderingItsLayers() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        JsonObject pad = rack[0].chainRef(0), lead = rack[0].chainRef(1);
        Collections.reverse(rack[0].node.chains);
        JsonObject listed = chains(f, rack[0].ref());
        assertEquals(lead, row(listed, "chains", 0).getAsJsonObject("ref"), "the Lead chain is listed first now");
        assertEquals(pad, row(listed, "chains", 1).getAsJsonObject("ref"));
        assertEquals(List.of("Delay", "Reverb"), names(list(f, pad)), "the ref still lists the Pad chain's devices");
        assertEquals(List.of("Chorus"), names(list(f, lead)));
    }

    @Test
    void chainsListNamesEveryChainWithItsDeviceCount() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        rack[0].layer(2, LAYER_C, "Bass", "Tool", "EQ", "Filter");
        JsonObject result = chains(f, rack[0].ref());
        assertEquals(rack[0].ref(), result.getAsJsonObject("target"));
        assertEquals("one_chain_hop", result.get("scope").getAsString());
        assertEquals(3, result.getAsJsonObject("window").get("total").getAsInt(), "no two-chain window");
        assertEquals(3, result.getAsJsonArray("chains").size());
        int[] counts = {2, 1, 3};
        String[] names = {"Pad", "Lead", "Bass"};
        for (int i = 0; i < 3; i++) {
            JsonObject chain = row(result, "chains", i);
            assertEquals(rack[0].chainRef(i), chain.getAsJsonObject("ref"));
            HostFixture.REF_SCHEMA.apply(chain.getAsJsonObject("ref"));
            assertEquals(i, chain.get("channelIndex").getAsInt());
            assertEquals("ready", chain.get("readiness").getAsString());
            assertEquals(counts[i], chain.get("deviceCount").getAsInt());
            assertTrue(chain.get("devicesAvailable").getAsBoolean());
            assertEquals(names[i], chain.get("name").getAsString());
            assertEquals(counts[i], chain.getAsJsonObject("window").get("total").getAsInt());
        }
    }

    @Test
    void twoChainsWithOneIdAreNotAddressable() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        rack[0].chains.get(1).id = UUID.fromString(LAYER_A);
        assertRpcError("not_ready", f.run(f.list(), "devices.list", params("target", rack[0].chainRef(0))));
    }

    @Test
    void aLayerDeviceInsideAChainListsItsOwnChains() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        FakeChains.Node inner = rack[0].chains.get(0).devices.get(1);
        inner.chain(LAYER_C, "Inner", FakeChains.device("Bitcrush"));
        JsonObject reverb = rack[0].deviceRef(0, 1);
        JsonObject listed = chains(f, reverb);
        assertEquals(reverb, listed.getAsJsonObject("target"));
        JsonObject innerRef = row(listed, "chains", 0).getAsJsonObject("ref");
        assertEquals(Refs.chain(reverb, LAYER_C, "Inner"), innerRef);
        HostFixture.REF_SCHEMA.apply(innerRef);
        JsonObject devices = list(f, innerRef);
        assertEquals(List.of("Bitcrush"), names(devices));
        assertEquals(
                Refs.device(innerRef, 0, "Bitcrush"), row(devices, "devices", 0).getAsJsonObject("ref"));
    }

    @Test
    void chainsBelongToDevicesThatHaveThem() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        assertRpcError("unsupported_scope", f.run(f.chains(), "chains.list", params("target", f.device(0, "Comp"))));
        assertRpcError(
                "unsupported_scope", f.run(f.chains(), "chains.list", params("target", rack[0].deviceRef(0, 0))));
        assertRpcError(
                "unsupported_scope",
                f.run(
                        f.list(),
                        "devices.list",
                        params("target", Refs.chain(rack[0].deviceRef(0, 0), LAYER_C, "Nested"))));
        assertRpcError("target_not_found", f.run(f.chains(), "chains.list", params("target", f.device(5, "Missing"))));
        assertRpcError(
                "target_not_found",
                f.run(f.chains(), "chains.list", params("target", Refs.device(rack[0].chainRef(0), 2, "Gone"))));
    }

    private static List<String> names(JsonObject result) {
        List<String> names = new ArrayList<>();
        for (JsonElement item : result.getAsJsonArray("devices"))
            names.add(item.getAsJsonObject().get("name").getAsString());
        return names;
    }

    private static JsonObject listPresets(DeviceFixture f, JsonObject parent) {
        return f.finish(f.submit(f.list(), "devices.list", params("target", parent, "presetNames", true)));
    }

    @Test
    void presetNamesAddsEachRootDevicesPresetReadNativelyInOnePass() {
        DeviceFixture f = DeviceFixture.twins();
        f.natives.root(0, 0, FakeChains.device("Twin")).preset = "Warm Tape";
        f.natives.root(0, 1, FakeChains.device("Twin")).preset = "";
        int before = f.natives.executions;
        JsonObject result = listPresets(f, f.trackRef);
        assertEquals("Warm Tape", row(result, "devices", 0).get("presetName").getAsString());
        assertTrue(row(result, "devices", 1).get("presetName").isJsonNull(), "an empty preset name reads as null");
        assertEquals(before + 1, f.natives.executions, "one document-thread pass for every root device");
        assertFalse(row(list(f, f.trackRef), "devices", 0).has("presetName"), "only when asked");
    }

    @Test
    void presetNamesOnATrackWithoutDevicesReadsNothingNatively() {
        DeviceFixture f = new DeviceFixture();
        f.top.seed();
        f.start();
        int before = f.natives.executions;
        assertEquals(0, listPresets(f, f.trackRef).getAsJsonArray("devices").size());
        assertEquals(before, f.natives.executions);
    }

    @Test
    void presetNamesOnAChainReadsEachDevicesPreset() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        rack[0].chains.get(0).devices.get(0).preset = null;
        rack[0].chains.get(0).devices.get(1).preset = "Big Room";
        JsonObject result = listPresets(f, rack[0].chainRef(0));
        assertTrue(row(result, "devices", 0).get("presetName").isJsonNull(), "no preset reads as null");
        assertEquals("Big Room", row(result, "devices", 1).get("presetName").getAsString());
    }

    @Test
    void aPresetReadThatFailsNativelyFailsTheCall() {
        DeviceFixture f = DeviceFixture.twins();
        f.natives.broken = new IllegalStateException("gone");
        HostOperation read = f.submit(f.list(), "devices.list", params("target", f.trackRef, "presetNames", true));
        assertRpcError("native_unavailable", f.finishOrError(read));
    }

    @Test
    void devicesListReportsBypassedRootAndChainDevices() {
        DeviceFixture.Rack[] rack = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(rack);
        f.devices[0].child("isEnabled").emit(false);
        JsonObject root = list(f, f.trackRef);
        assertFalse(row(root, "devices", 0).get("enabled").getAsBoolean());
        assertTrue(row(root, "devices", 1).get("enabled").getAsBoolean());
        rack[0].chains.get(0).devices.get(1).enabled.value = 0;
        JsonObject chain = list(f, rack[0].chainRef(0));
        assertTrue(row(chain, "devices", 0).get("enabled").getAsBoolean());
        assertFalse(row(chain, "devices", 1).get("enabled").getAsBoolean());
    }
}
