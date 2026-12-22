package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import java.util.*;
import org.junit.jupiter.api.Test;

/** Walking from a verified root device to chains and the devices in them, and proving edits by object identity. */
public final class NativeChainsTest {
    private static final String LAYER_D = "00000000-0000-4000-8000-0000000000dd";

    /** Comp, then a rack with a Pad chain (Delay, a nested layer device Split, Reverb) and a Lead chain (Chorus). */
    private static final class Fixture {
        final DeviceFixture f = new DeviceFixture();
        final DeviceFixture.Rack rack;
        final FakeChains.Node split = FakeChains.device("Split").layered();
        final JsonObject splitRef, inner;

        Fixture() {
            f.top.seed("Comp", "Rack");
            rack = f.rack(1);
            rack.layer(0, LAYER_A, "Pad", "Delay", "Reverb");
            rack.layer(1, LAYER_B, "Lead", "Chorus");
            rack.chains.get(0).devices.add(1, split);
            split.chain(LAYER_D, "Low", FakeChains.device("Bitcrush"), FakeChains.device("Tool"));
            f.start();
            splitRef = rack.deviceRef(0, 1);
            inner = Refs.chain(splitRef, LAYER_D, "Low");
        }

        JsonObject run(JsonObject ref, java.util.function.Function<NativeChains.Walk, JsonObject> work) {
            HostOperation op = new HostOperation(Long.MAX_VALUE);
            f.services.scheduler.schedule(op, () -> f.services.chains.run(op, ref, work), 0);
            return f.finish(op);
        }

        HostOperation start(JsonObject ref, java.util.function.Function<NativeChains.Walk, JsonObject> work) {
            HostOperation op = new HostOperation(Long.MAX_VALUE);
            f.services.scheduler.schedule(op, () -> f.services.chains.run(op, ref, work), 0);
            while (!op.result.isDone()) f.host.next();
            return op;
        }

        JsonObject call(HostModule module, String method, JsonObject params) {
            return f.finish(f.submit(module, method, params));
        }
    }

    private static JsonObject name(String value) {
        JsonObject result = new JsonObject();
        result.addProperty("name", value);
        return result;
    }

    @Test
    void aChainUnderADeviceInsideAChainIsWalkedTheSameWay() {
        Fixture x = new Fixture();
        JsonObject tool = Refs.device(x.inner, 1, "Tool");
        JsonObject found = x.run(tool, walk -> name(walk.device(tool, true).name));
        assertEquals("Tool", found.get("name").getAsString());
        HostFixture.REF_SCHEMA.apply(tool);
        JsonObject listed = x.call(x.f.list(), "devices.list", params("target", x.inner));
        assertEquals(
                tool, listed.getAsJsonArray("devices").get(1).getAsJsonObject().get("ref"));
        JsonObject params = x.call(x.f.parameters(), "parameters.list", params("target", tool));
        assertEquals(tool, params.getAsJsonObject("target"));
        x.split.name = "Splitter";
        RpcException moved =
                assertRpcError("target_changed", x.start(tool, walk -> name(walk.device(tool, false).name)));
        assertEquals(
                Refs.device(x.rack.chainRef(0), 1, "Splitter"),
                moved.current,
                "a renamed ancestor device is another device: its whole subtree is re-read");
    }

    @Test
    void aChainNameCountsOnlyWhenTheChainIsTheTarget() {
        Fixture x = new Fixture();
        JsonObject renamed = Refs.chain(x.rack.ref(), LAYER_A, "Old Pad");
        assertEquals(
                "Pad",
                x.run(
                                renamed,
                                walk -> name(walk.chain(renamed, false)
                                        .ref
                                        .get("name")
                                        .getAsString()))
                        .get("name")
                        .getAsString());
        RpcException target = assertRpcError(
                "target_changed",
                x.start(renamed, walk -> name(walk.chain(renamed, true).ref.toString())));
        assertEquals(x.rack.chainRef(0), target.current);
    }

    @Test
    void aDeviceUnderAnotherRootIsNotPartOfThisWalk() {
        Fixture x = new Fixture();
        JsonObject delay = x.rack.deviceRef(0, 0);
        JsonObject elsewhere = Refs.device(Refs.chain(x.f.device(0, "Comp"), LAYER_A, "Pad"), 0, "Delay");
        assertRpcError("invalid_params", x.start(delay, walk -> name(walk.device(elsewhere, false).name)));
        assertRpcError(
                "invalid_params",
                x.f.finishOrError(x.f.submit(
                        x.f.chains(),
                        "devices.insert",
                        params(
                                "to",
                                x.rack.chainRef(0),
                                "position",
                                params("before", elsewhere),
                                "insert",
                                params("kind", "bitwig", "id", "11111111-2222-4333-8444-555555555555")))));
    }

    @Test
    void anEditThatTheChainDoesNotShowAsAskedIsUnknownAndNeverRetried() {
        Fixture x = new Fixture();
        x.f.natives.onEdit = () -> x.rack.chains.get(0).devices.add(FakeChains.device("Intruder"));
        JsonObject deleted = x.call(x.f.chains(), "devices.delete", params("target", x.rack.deviceRef(0, 0)));
        assertEquals("unknown", deleted.get("outcome").getAsString());
        assertEquals("readback_mismatch", deleted.get("reason").getAsString());
        assertEquals("Delay", deleted.getAsJsonObject("deleted").get("name").getAsString());
        JsonObject moved =
                x.call(x.f.chains(), "devices.move", params("target", x.rack.deviceRef(0, 0), "position", "end"));
        assertEquals("readback_mismatch", moved.get("reason").getAsString());
        assertFalse(moved.has("ref"));
        x.f.natives.onEdit = () -> x.rack.chains.get(1).devices.add(0, FakeChains.device("Intruder"));
        JsonObject inserted = x.call(
                x.f.chains(),
                "devices.insert",
                params("to", x.rack.chainRef(1), "insert", params("kind", "clap", "id", "org.example.fx")));
        assertEquals("unknown", inserted.get("outcome").getAsString());
        assertEquals("readback_mismatch", inserted.get("reason").getAsString());
        assertTrue(inserted.get("inserted").isJsonNull());
    }

    @Test
    void aDeleteOrMoveTheHostNeverCarriesOutIsUnknownNotObserved() {
        Fixture x = new Fixture();
        x.f.natives.ignoreEdits = true;
        HostOperation delete = x.f.submit(
                x.f.chains(), "devices.delete", params("target", x.rack.deviceRef(0, 0)), x.f.host.tasks.after(5000));
        JsonObject deleted = x.f.finish(delete);
        assertEquals("not_observed", deleted.get("reason").getAsString());
        assertEquals(3, deleted.get("afterCount").getAsInt());
        HostOperation move = x.f.submit(
                x.f.chains(),
                "devices.move",
                params("target", x.rack.deviceRef(0, 0), "position", "end"),
                x.f.host.tasks.after(5000));
        JsonObject moved = x.f.finish(move);
        assertEquals("not_observed", moved.get("reason").getAsString());
        assertEquals(0, moved.getAsJsonObject("moved").get("deviceIndex").getAsInt(), "moved names the device");
    }

    @Test
    void deletingAChainsOnlyDeviceLeavesTheEmptyChainListed() {
        Fixture x = new Fixture();
        JsonObject deleted = x.call(x.f.chains(), "devices.delete", params("target", x.rack.deviceRef(1, 0)));
        assertEquals("applied", deleted.get("outcome").getAsString(), "a pad keeps its chain once emptied");
        assertEquals(0, deleted.get("afterCount").getAsInt());
        JsonObject listed = x.call(x.f.chains(), "chains.list", params("target", x.rack.ref()));
        assertEquals(
                0,
                listed.getAsJsonArray("chains")
                        .get(1)
                        .getAsJsonObject()
                        .get("deviceCount")
                        .getAsInt());
    }

    @Test
    void aBrokenBindingIsNativeUnavailableBeforeDispatchAndUnknownAfter() {
        Fixture x = new Fixture();
        x.f.natives.broken = new IllegalStateException("descriptor drift");
        HostOperation read = x.f.submit(x.f.list(), "devices.list", params("target", x.rack.chainRef(0)));
        assertRpcError("native_unavailable", x.f.finishOrError(read));
        x.f.natives.broken = null;
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        x.f.services.scheduler.schedule(
                op,
                () -> x.f.services.chains.run(op, x.rack.chainRef(0), walk -> {
                    walk.chain(x.rack.chainRef(0), false);
                    walk.dispatch();
                    throw new IllegalStateException("after the native call");
                }),
                0);
        JsonObject unknown = x.f.finish(op);
        assertEquals("unknown", unknown.get("outcome").getAsString());
        assertEquals("native_unavailable", unknown.get("reason").getAsString());
    }

    @Test
    void aDisplayWriteWhoseParameterIsReplacedMidwayIsUnknown() {
        Fixture x = new Fixture();
        FakeChains.Node delay = x.rack.chains.get(0).devices.get(0);
        FakeChains.Param freq = delay.param("FREQ", "Frequency", .25);
        int[] shown = {0};
        freq.display = v -> {
            if (++shown[0] == 3) delay.param("FREQ", "Frequency", v);
            return String.format(Locale.ROOT, "%.0f Hz", 20 * Math.pow(1000, v));
        };
        JsonObject set = params("target", Refs.parameter(x.rack.deviceRef(0, 0), "FREQ", null));
        set.add("value", JsonParser.parseString("{\"display\":\"800 Hz\"}"));
        JsonObject result = x.call(x.f.parameters(), "parameters.set", set);
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("target_changed", result.get("reason").getAsString());
        JsonObject loud = params("target", Refs.parameter(x.rack.deviceRef(0, 0), "FREQ", null));
        loud.add("value", JsonParser.parseString("{\"display\":\"loud\"}"));
        assertRpcError("unsupported_unit", x.f.finishOrError(x.f.submit(x.f.parameters(), "parameters.set", loud)));
    }

    @Test
    void slotChainDeviceSupportsDeviceAndParameterOperationsInsideBands() {
        DeviceFixture f = new DeviceFixture();
        f.top.seed("Multiband FX-3");
        FakeChains.Node multiband = f.natives.root(0, 0, FakeChains.device("Multiband FX-3"));
        FakeChains.Node eq = FakeChains.device("EQ-5");
        FakeChains.Param freq = eq.param("FREQ", "Frequency", .25);
        multiband.slotChain(LAYER_A, "Low");
        multiband.slotChain(LAYER_B, "Mid", eq, FakeChains.device("Tool"));
        multiband.slotChain(LAYER_C, "High");
        f.start();

        JsonObject mbRef = f.device(0, "Multiband FX-3");
        JsonObject midRef = Refs.chain(mbRef, LAYER_B, "Mid");

        JsonObject devices = f.finish(f.submit(f.list(), "devices.list", params("target", midRef)));
        JsonArray listed = devices.getAsJsonArray("devices");
        assertEquals(2, listed.size());
        JsonObject eqRef = Refs.device(midRef, 0, "EQ-5");
        assertEquals(eqRef, listed.get(0).getAsJsonObject().get("ref"));
        assertEquals(
                Refs.device(midRef, 1, "Tool"), listed.get(1).getAsJsonObject().get("ref"));

        JsonObject paramList = f.finish(f.submit(f.parameters(), "parameters.list", params("target", eqRef)));
        assertEquals(eqRef, paramList.getAsJsonObject("target"));
        assertEquals(
                "FREQ",
                paramList
                        .getAsJsonArray("parameters")
                        .get(0)
                        .getAsJsonObject()
                        .getAsJsonObject("ref")
                        .get("id")
                        .getAsString());

        JsonObject paramSet = f.finish(f.submit(
                f.parameters(), "parameters.set", params("target", Refs.parameter(eqRef, "FREQ", null), "value", .6)));
        assertEquals("applied", paramSet.get("outcome").getAsString());
        assertEquals(.6, freq.value, 1e-4);

        JsonObject inserted = f.finish(f.submit(
                f.chains(),
                "devices.insert",
                params("to", midRef, "insert", params("kind", "clap", "id", "org.example.comp"))));
        assertEquals("applied", inserted.get("outcome").getAsString());
        assertEquals("native_readback", inserted.get("verification").getAsString());
        assertEquals(3, inserted.get("afterCount").getAsInt());

        JsonObject moved = f.finish(f.submit(
                f.chains(), "devices.move", params("target", Refs.device(midRef, 2, "Inserted"), "position", "start")));
        assertEquals("applied", moved.get("outcome").getAsString());
        assertEquals(Refs.device(midRef, 0, "Inserted"), moved.get("ref"));

        JsonObject deleted =
                f.finish(f.submit(f.chains(), "devices.delete", params("target", Refs.device(midRef, 0, "Inserted"))));
        assertEquals("applied", deleted.get("outcome").getAsString());
        assertEquals(2, deleted.get("afterCount").getAsInt());
    }

    @Test
    void nestedSlotChainDeviceInsideALayerChainWorks() {
        Fixture x = new Fixture();
        String lowId = "00000000-0000-4000-8000-0000000000e1";
        String midId = "00000000-0000-4000-8000-0000000000e2";
        String highId = "00000000-0000-4000-8000-0000000000e3";
        FakeChains.Node multiband = FakeChains.device("Multiband FX-3");
        FakeChains.Node limiter = FakeChains.device("Peak Limiter");
        FakeChains.Param ceiling = limiter.param("CEIL", "Ceiling", .8);
        multiband.slotChain(lowId, "Low");
        multiband.slotChain(midId, "Mid");
        multiband.slotChain(highId, "High", limiter);
        x.rack.chains.get(1).devices.add(multiband);

        JsonObject nestedMb = Refs.device(x.rack.chainRef(1), 1, "Multiband FX-3");
        JsonObject listed = x.call(x.f.chains(), "chains.list", params("target", nestedMb));
        JsonArray bands = listed.getAsJsonArray("chains");
        assertEquals(3, bands.size());
        JsonObject highRow = bands.get(2).getAsJsonObject();
        assertEquals("High", highRow.get("name").getAsString());
        assertTrue(highRow.get("volume").isJsonNull());
        assertTrue(highRow.get("mute").isJsonNull());

        JsonObject highRef = Refs.chain(nestedMb, highId, "High");
        JsonObject limiterRef = Refs.device(highRef, 0, "Peak Limiter");
        JsonObject devices = x.call(x.f.list(), "devices.list", params("target", highRef));
        assertEquals(
                limiterRef,
                devices.getAsJsonArray("devices").get(0).getAsJsonObject().get("ref"));

        JsonObject set = x.call(
                x.f.parameters(),
                "parameters.set",
                params("target", Refs.parameter(limiterRef, "CEIL", null), "value", .4));
        assertEquals("applied", set.get("outcome").getAsString());
        assertEquals(.4, ceiling.value, 1e-4);

        JsonObject inserted = x.call(
                x.f.chains(),
                "devices.insert",
                params("to", highRef, "insert", params("kind", "clap", "id", "org.example.sat")));
        assertEquals("applied", inserted.get("outcome").getAsString());
        assertEquals(2, inserted.get("afterCount").getAsInt());

        ChainModule chainModule = x.f.services.chainEdits();
        assertRpcError(
                "unsupported_scope",
                x.f.finishOrError(x.f.submit(chainModule, "chains.set", params("target", highRef, "mute", true))));
        assertRpcError(
                "unsupported_scope",
                x.f.finishOrError(x.f.submit(chainModule, "chains.insert", params("to", nestedMb))));
    }

    @Test
    void nonLinkageErrorsOnDocumentThreadFailOperationsInsteadOfHanging() {
        Fixture x = new Fixture();
        JsonObject chainRef = x.rack.chainRef(0);

        HostOperation runOp = new HostOperation(x.f.host.tasks.after(5000));
        x.f.services.scheduler.schedule(
                runOp,
                () -> x.f.services.chains.run(runOp, chainRef, walk -> {
                    throw new AssertionError("run error");
                }),
                0);
        assertRpcError("native_unavailable", x.f.finishOrError(runOp));

        HostOperation editOp = new HostOperation(x.f.host.tasks.after(5000));
        x.f.services.scheduler.schedule(
                editOp,
                () -> x.f.services.chains.edit(editOp, chainRef, walk -> {
                    throw new AssertionError("edit error");
                }),
                0);
        assertRpcError("native_unavailable", x.f.finishOrError(editOp));

        HostOperation pollOp = new HostOperation(x.f.host.tasks.after(5000));
        int[] pollCalls = {0};
        x.f.services.scheduler.schedule(
                pollOp,
                () -> x.f.services.chains.edit(pollOp, chainRef, walk -> new NativeChains.Verify() {
                    @Override
                    public JsonObject done(NativeChains.Walk w) {
                        if (++pollCalls[0] == 1) return null;
                        throw new AssertionError("poll error");
                    }

                    @Override
                    public JsonObject timeout(NativeChains.Walk w) {
                        return new JsonObject();
                    }
                }),
                0);
        assertRpcError("native_unavailable", x.f.finishOrError(pollOp));

        HostOperation presetOp = new HostOperation(x.f.host.tasks.after(5000));
        x.f.services.scheduler.schedule(
                presetOp,
                () -> x.f.services.chains.presetNames(presetOp, List.of(x.rack.ref()), names -> {
                    throw new AssertionError("presetNames error");
                }),
                0);
        assertRpcError("native_unavailable", x.f.finishOrError(presetOp));

        HostOperation asyncOp = new HostOperation(x.f.host.tasks.after(5000));
        List<RuntimeException> asyncFailed = new ArrayList<>();
        x.f.services.chains.async(
                asyncOp,
                chainRef,
                walk -> {
                    throw new AssertionError("async error");
                },
                asyncFailed::add);
        x.f.host.drain();
        assertEquals(1, asyncFailed.size());
        assertInstanceOf(RpcException.class, asyncFailed.get(0));
        assertEquals("native_unavailable", ((RpcException) asyncFailed.get(0)).reason.wire());
    }
}
