package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostOperation;
import org.junit.jupiter.api.Test;

/** Host-free devices.sampler.* on the simulated Sampler resource; not native acceptance. */
public final class SamplerModuleTest {
    private final DeviceFixture f = chain("Sampler", "Rack");
    private final DeviceFixture.Rack rack = f.rack(1);
    private final FakeSampler fake = new FakeSampler();
    private final SamplerModule module = f.services.sampler(fake);
    private final FakeChains.Node root = f.natives.root(0, 0, FakeChains.device("Sampler"));

    SamplerModuleTest() {
        rack.layer(0, LAYER_A, "Pad", "Sampler");
        fake.sliced(root, 0, 0.5, 1);
    }

    private JsonObject target() {
        return f.device(0, "Sampler");
    }

    private HostOperation run(String method, Object... more) {
        JsonObject params = params(more);
        params.add("target", target());
        return f.finishOrError(f.submit(module, method, params));
    }

    private static JsonObject expect(double... starts) {
        JsonArray array = new JsonArray();
        for (double start : starts) array.add(start);
        JsonObject expect = new JsonObject();
        expect.add("starts", array);
        return expect;
    }

    private static double[] starts(JsonObject result) {
        JsonArray slices = result.getAsJsonArray("slices");
        double[] out = new double[slices.size()];
        for (int i = 0; i < out.length; i++)
            out[i] = slices.get(i).getAsJsonObject().get("start").getAsDouble();
        return out;
    }

    /** An applied example of each slice edit for the result contract. */
    public static JsonObject example(String method) {
        SamplerModuleTest test = new SamplerModuleTest();
        Object[] fields = method.endsWith("insert")
                ? new Object[] {"start", 0.25}
                : method.endsWith("move") ? new Object[] {"index", 1, "start", 0.75} : new Object[] {"index", 1};
        Object[] all = new Object[fields.length + 2];
        System.arraycopy(fields, 0, all, 0, fields.length);
        all[fields.length] = "expect";
        all[fields.length + 1] = expect(0, 0.5, 1);
        return test.run(method, all).result.join();
    }

    @Test
    void readsTheSlicesOfASlicedSample() {
        JsonObject result = f.finish(run(SamplerModule.GET));
        assertEquals("sliced", result.get("kind").getAsString());
        assertEquals("divisions", result.getAsJsonObject("slicing").get("mode").getAsString());
        assertEquals(8, result.getAsJsonObject("slicing").get("divisions").getAsInt());
        assertEquals(2, result.getAsJsonObject("slicing").get("end").getAsDouble());
        assertArrayEquals(new double[] {0, 0.5, 1}, starts(result));
        JsonObject first = result.getAsJsonArray("slices").get(0).getAsJsonObject();
        assertEquals(0, first.get("index").getAsInt());
        assertEquals(1, first.get("end").getAsDouble());
        assertFalse(first.get("manual").getAsBoolean());
        assertEquals(target(), result.getAsJsonObject("ref"));
        assertEquals("fake", result.get("nativeVersion").getAsString());
    }

    @Test
    void readsASingleSampleAMultisampleAndNothing() {
        SamplerModule.Sample kick = new SamplerModule.Sample("Kick", 36, 0, 0.5);
        FakeSampler.Resource single = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        single.sample = kick;
        fake.sampler(root).resource = single;
        JsonObject result = f.finish(run(SamplerModule.GET));
        assertEquals("sample", result.get("kind").getAsString());
        JsonObject sample = result.getAsJsonObject("sample");
        assertEquals("Kick", sample.get("name").getAsString());
        assertEquals(36, sample.get("rootKey").getAsInt());
        assertEquals(0.5, sample.get("end").getAsDouble());
        assertFalse(result.has("slices"));

        FakeSampler.Resource multi = new FakeSampler.Resource(SamplerModule.Kind.MULTISAMPLE);
        multi.zones.add(new FakeSampler.Zone(new SamplerModule.Zone(0, 47, 1, 127, kick)));
        fake.sampler(root).resource = multi;
        JsonObject zone =
                f.finish(run(SamplerModule.GET)).getAsJsonArray("zones").get(0).getAsJsonObject();
        assertEquals(0, zone.get("index").getAsInt());
        assertEquals(0, zone.get("lowKey").getAsInt());
        assertEquals(47, zone.get("highKey").getAsInt());
        assertEquals(1, zone.get("lowVelocity").getAsInt());
        assertEquals(127, zone.get("highVelocity").getAsInt());
        assertEquals("Kick", zone.getAsJsonObject("sample").get("name").getAsString());

        fake.sampler(root).resource = null;
        assertEquals("empty", f.finish(run(SamplerModule.GET)).get("kind").getAsString());
    }

    @Test
    void readsASamplerInsideAChain() {
        fake.sliced(rack.chains.get(0).devices.get(0), 0.25);
        JsonObject params = params();
        params.add("target", rack.deviceRef(0, 0));
        JsonObject result = f.finish(f.submit(module, SamplerModule.GET, params));
        assertArrayEquals(new double[] {0.25}, starts(result));
    }

    @Test
    void refusesADeviceThatIsNotASampler() {
        fake.samplers.clear();
        assertRpcError("invalid_target", run(SamplerModule.GET));
    }

    @Test
    void insertsMovesAndDeletesSlices() {
        JsonObject inserted =
                assertOutcome("applied", run(SamplerModule.INSERT, "start", 0.25, "expect", expect(0, 0.5, 1)));
        assertEquals("native_readback", inserted.get("verification").getAsString());
        double placed = 0.25 - SliceEdit.INSERT_LEAD;
        assertArrayEquals(new double[] {0, placed, 0.5, 1}, starts(inserted));
        assertTrue(inserted.getAsJsonArray("slices")
                .get(1)
                .getAsJsonObject()
                .get("manual")
                .getAsBoolean());
        JsonObject moved = assertOutcome(
                "applied", run(SamplerModule.MOVE, "index", 1, "start", 0.75, "expect", expect(0, placed, 0.5, 1)));
        assertArrayEquals(new double[] {0, 0.5, 0.75, 1}, starts(moved));
        JsonObject deleted =
                assertOutcome("applied", run(SamplerModule.DELETE, "index", 0, "expect", expect(0, 0.5, 0.75, 1)));
        assertArrayEquals(new double[] {0.5, 0.75, 1}, starts(deleted));
        assertEquals(3, fake.edits);
    }

    @Test
    void writesNothingWhenTheSlicesAreAlreadyThere() {
        assertOutcome("already_matched", run(SamplerModule.INSERT, "start", 0.5, "expect", expect(0, 0.5, 1)));
        assertOutcome(
                "already_matched", run(SamplerModule.MOVE, "index", 1, "start", 0.5, "expect", expect(0, 0.5, 1)));
        assertEquals(0, fake.edits);
    }

    @Test
    void refusesSlicesThatChangedSinceTheyWereRead() {
        JsonObject observed = assertRpcError(
                        "target_changed", run(SamplerModule.DELETE, "index", 0, "expect", expect(0, 0.5)))
                .observed;
        assertEquals(expect(0, 0.5, 1), observed);
        assertRpcError("invalid_params", run(SamplerModule.DELETE, "index", 3, "expect", expect(0, 0.5, 1)));
        assertEquals(0, fake.edits);
    }

    @Test
    void refusesAnEditOnASamplerThatPlaysNoSlicedSample() {
        for (SamplerModule.Kind kind :
                new SamplerModule.Kind[] {SamplerModule.Kind.SAMPLE, SamplerModule.Kind.MULTISAMPLE}) {
            fake.sampler(root).resource = new FakeSampler.Resource(kind);
            assertRpcError("invalid_target", run(SamplerModule.INSERT, "start", 0.25, "expect", expect(0)));
        }
        fake.sampler(root).resource = null;
        assertRpcError("invalid_target", run(SamplerModule.DELETE, "index", 0, "expect", expect(0)));
        assertEquals(0, fake.edits);
    }

    @Test
    void refusesAnInsertOrMoveOutsideTheSlicingRange() {
        FakeSampler.Resource sliced = fake.sliced(root, 0.5, 1);
        sliced.rangeStart = 0.5;
        sliced.rangeEnd = 1.5;
        assertRpcError("invalid_params", run(SamplerModule.INSERT, "start", 0.25, "expect", expect(0.5, 1)));
        assertRpcError("invalid_params", run(SamplerModule.INSERT, "start", 1.6, "expect", expect(0.5, 1)));
        assertRpcError("invalid_params", run(SamplerModule.INSERT, "start", 0.5 + 0.00001, "expect", expect(0.5, 1)));
        assertRpcError("invalid_params", run(SamplerModule.MOVE, "index", 1, "start", 1.5, "expect", expect(0.5, 1)));
        assertRpcError("invalid_params", run(SamplerModule.MOVE, "index", 1, "start", 0.4, "expect", expect(0.5, 1)));
        assertEquals(0, fake.edits);
        assertOutcome("applied", run(SamplerModule.MOVE, "index", 1, "start", 1.4, "expect", expect(0.5, 1)));
    }

    @Test
    void refusesAMoveOntoAnotherSlicesStart() {
        assertRpcError("invalid_params", run(SamplerModule.MOVE, "index", 0, "start", 1, "expect", expect(0, 0.5, 1)));
        assertRpcError(
                "invalid_params", run(SamplerModule.MOVE, "index", 2, "start", 0.5, "expect", expect(0, 0.5, 1)));
        assertEquals(0, fake.edits);
    }

    @Test
    void anEditThatDoesNotReadBackIsUnknown() {
        fake.misreport = true;
        JsonObject result =
                assertOutcome("unknown", run(SamplerModule.DELETE, "index", 0, "expect", expect(0, 0.5, 1)));
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertArrayEquals(new double[] {0, 0.5, 1}, starts(result));
    }
}
