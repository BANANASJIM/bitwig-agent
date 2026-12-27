package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.RpcException;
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

    /** An applied example of each Sampler edit for the result contract. */
    public static JsonObject example(String method) {
        SamplerModuleTest test = new SamplerModuleTest();
        if (method.equals(SamplerModule.SLICING))
            return test.run(method, "mode", "divisions", "divisions", 4).result.join();
        if (method.equals(SamplerModule.LOAD)) {
            test.fake.audioFiles.add(VOCAL);
            return test.run(method, "file", VOCAL).result.join();
        }
        if (method.equals(SamplerModule.SET))
            return test.run(method, "sliceTrigger", "velocity").result.join();
        if (method.equals(SamplerModule.ZONE)) {
            test.multisample();
            return test.run(method, "index", 0, "lowKey", 12, "expect", test.zoneExpect(2))
                    .result
                    .join();
        }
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
        assertEquals(36, first.get("key").getAsInt());
        assertEquals(
                37,
                result.getAsJsonArray("slices")
                        .get(1)
                        .getAsJsonObject()
                        .get("key")
                        .getAsInt());
        assertEquals(
                38,
                result.getAsJsonArray("slices")
                        .get(2)
                        .getAsJsonObject()
                        .get("key")
                        .getAsInt());
        assertEquals(36, result.get("firstSliceKey").getAsInt());
        assertEquals(60, result.get("rootKey").getAsInt());
        assertTrue(result.get("keyTracking").getAsBoolean());
        assertEquals("key_chromatic", result.get("sliceTrigger").getAsString());
        assertEquals(target(), result.getAsJsonObject("ref"));
        assertEquals("fake", result.get("nativeVersion").getAsString());
    }

    @Test
    void sliceKeysFollowTriggerModeAndNullOutWhenUnmapped() {
        assertOutcome("applied", run(SamplerModule.SET, "sliceTrigger", "key_white"));
        JsonObject white = f.finish(run(SamplerModule.GET));
        assertEquals(36, white.get("firstSliceKey").getAsInt());
        assertArrayEquals(new Integer[] {36, 38, 40}, keys(white));

        assertOutcome("applied", run(SamplerModule.SET, "sliceTrigger", "key_black"));
        JsonObject black = f.finish(run(SamplerModule.GET));
        assertEquals(37, black.get("firstSliceKey").getAsInt());
        assertArrayEquals(new Integer[] {37, 39, 42}, keys(black));

        for (String trigger : new String[] {"select", "velocity"}) {
            assertOutcome("applied", run(SamplerModule.SET, "sliceTrigger", trigger));
            JsonObject unmapped = f.finish(run(SamplerModule.GET));
            assertTrue(unmapped.get("firstSliceKey").isJsonNull());
            assertArrayEquals(new Integer[] {null, null, null}, keys(unmapped));
        }

        FakeSampler.Resource high = fake.sliced(root, 0, 0.5, 1);
        high.firstSliceKey = 126;
        JsonObject clamped = f.finish(run(SamplerModule.GET));
        assertEquals(126, clamped.get("firstSliceKey").getAsInt());
        assertArrayEquals(new Integer[] {126, 127, null}, keys(clamped));

        fake.sliced(root);
        JsonObject empty = f.finish(run(SamplerModule.GET));
        assertTrue(empty.get("firstSliceKey").isJsonNull());
        assertEquals(0, empty.getAsJsonArray("slices").size());
    }

    private static Integer[] keys(JsonObject result) {
        JsonArray slices = result.getAsJsonArray("slices");
        Integer[] out = new Integer[slices.size()];
        for (int i = 0; i < out.length; i++) {
            var key = slices.get(i).getAsJsonObject().get("key");
            out[i] = key.isJsonNull() ? null : key.getAsInt();
        }
        return out;
    }

    @Test
    void readsASingleSampleAMultisampleAndNothing() {
        SamplerModule.Sample kick = new SamplerModule.Sample("Kick", 36, false, 0, 0.5);
        FakeSampler.Resource single = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        single.sample = kick;
        fake.sampler(root).resource = single;
        JsonObject result = f.finish(run(SamplerModule.GET));
        assertEquals("sample", result.get("kind").getAsString());
        JsonObject sample = result.getAsJsonObject("sample");
        assertEquals("Kick", sample.get("name").getAsString());
        assertEquals(36, sample.get("rootKey").getAsInt());
        assertFalse(sample.get("keyTracking").getAsBoolean());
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

    static final String VOCAL = TestPaths.absolute("/samples/vocal.wav");
    private static final SamplerModule.Sample KICK = new SamplerModule.Sample("Kick", 36, false, 0, 0.5);

    /** The Sampler plays a two-zone multisample: Kick on 0..47 and a copy on 48..127, both velocities 1..127. */
    private FakeSampler.Resource multisample() {
        FakeSampler.Resource multi = new FakeSampler.Resource(SamplerModule.Kind.MULTISAMPLE);
        multi.zones.add(new FakeSampler.Zone(new SamplerModule.Zone(0, 47, 1, 127, KICK)));
        multi.zones.add(new FakeSampler.Zone(new SamplerModule.Zone(48, 127, 1, 127, KICK)));
        fake.sampler(root).resource = multi;
        return multi;
    }

    /** The first zone of {@link #multisample} as an expect, with this zone count. */
    private JsonObject zoneExpect(int count) {
        return params(
                "count",
                count,
                "lowKey",
                0,
                "highKey",
                47,
                "lowVelocity",
                1,
                "highVelocity",
                127,
                "rootKey",
                36,
                "start",
                0,
                "end",
                0.5);
    }

    @Test
    void setsTheSlicingModeAndItsSettingInOneUndoStep() {
        JsonObject result = assertOutcome("applied", run(SamplerModule.SLICING, "mode", "divisions", "divisions", 4));
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals(4, result.getAsJsonObject("slicing").get("divisions").getAsInt());
        assertArrayEquals(new double[] {0, 0.5, 1, 1.5}, starts(result), "the computed slices of the new setting");
        assertEquals(1, fake.transactions);
        assertTrue(result.get("settled").getAsBoolean());
        JsonObject onsets = assertOutcome("applied", run(SamplerModule.SLICING, "mode", "onsets", "sensitivity", 0.4));
        assertFalse(onsets.get("settled").getAsBoolean(), "no computed slice read yet: Bitwig may still be analysing");
        assertEquals("onsets", onsets.getAsJsonObject("slicing").get("mode").getAsString());
        assertEquals(
                0.4, onsets.getAsJsonObject("slicing").get("onsetSensitivity").getAsDouble());
        assertEquals(
                0.7, onsets.getAsJsonObject("slicing").get("pitchSensitivity").getAsDouble(), "pitch keeps its own");
        JsonObject beats = assertOutcome("applied", run(SamplerModule.SLICING, "mode", "beats", "beat", "1/8T"));
        assertEquals("1/8T", beats.getAsJsonObject("slicing").get("beat").getAsString());
        assertOutcome("applied", run(SamplerModule.SLICING, "mode", "pitch", "sensitivity", 0.5));
        assertEquals(4, fake.edits);
    }

    @Test
    void slicingAlreadyAsAskedWritesNothing() {
        assertOutcome("already_matched", run(SamplerModule.SLICING, "mode", "divisions"));
        assertOutcome("already_matched", run(SamplerModule.SLICING, "mode", "divisions", "divisions", 8));
        assertEquals(0, fake.edits);
    }

    @Test
    void slicingThatDoesNotReadBackIsUnknown() {
        fake.misreport = true;
        JsonObject result = assertOutcome("unknown", run(SamplerModule.SLICING, "mode", "manual"));
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertEquals("divisions", result.getAsJsonObject("slicing").get("mode").getAsString());
    }

    @Test
    void refusesASettingOfAnotherModeAndASamplerWithoutSlices() {
        assertRpcError("invalid_params", run(SamplerModule.SLICING, "mode", "beats", "divisions", 4));
        assertRpcError("invalid_params", run(SamplerModule.SLICING, "mode", "divisions", "sensitivity", 0.5));
        fake.sampler(root).resource = new FakeSampler.Resource(SamplerModule.Kind.MULTISAMPLE);
        assertRpcError("invalid_target", run(SamplerModule.SLICING, "mode", "manual"));
        fake.sampler(root).resource = null;
        assertRpcError("invalid_target", run(SamplerModule.SLICING, "mode", "manual"));
        assertEquals(0, fake.edits);
    }

    @Test
    void aSamplerPlayingOneSampleBecomesASlicedOneInTheModeAsked() {
        fake.sampler(root).resource = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        JsonObject result = assertOutcome("applied", run(SamplerModule.SLICING, "mode", "divisions", "divisions", 2));
        assertEquals("sliced", fake.kind(fake.resource(fake.sampler(root))).wire());
        assertArrayEquals(new double[] {0, 1}, starts(result));
        assertEquals(1, fake.transactions, "the slicing and the setting in one Undo step");
    }

    @Test
    void loadsAnAudioFileInPlaceOfWhatTheSamplerPlays() {
        fake.audioFiles.add(VOCAL);
        JsonObject result = assertOutcome("applied", run(SamplerModule.LOAD, "file", VOCAL, "keyTracking", false));
        assertEquals("native_readback", result.get("verification").getAsString());
        JsonObject resource = result.getAsJsonObject("resource");
        assertEquals("sample", resource.get("kind").getAsString());
        assertEquals("vocal.wav", resource.getAsJsonObject("sample").get("name").getAsString());
        assertEquals(target(), result.getAsJsonObject("ref"));
    }

    @Test
    void aKeyTrackedLoadTakesTheRootKeyTheFileGives() {
        String named = TestPaths.absolute("/samples/tone_C5.wav");
        fake.audioFiles.add(named);
        fake.fileRootKeys.put(named, 84);
        JsonObject tracked = assertOutcome("applied", run(SamplerModule.LOAD, "file", named))
                .getAsJsonObject("resource")
                .getAsJsonObject("sample");
        assertEquals(84, tracked.get("rootKey").getAsInt());
        assertTrue(tracked.get("keyTracking").getAsBoolean());
        JsonObject fixed = assertOutcome("applied", run(SamplerModule.LOAD, "file", named, "keyTracking", false))
                .getAsJsonObject("resource")
                .getAsJsonObject("sample");
        assertEquals(60, fixed.get("rootKey").getAsInt());
        assertFalse(fixed.get("keyTracking").getAsBoolean());
    }

    @Test
    void setsASlicedSamplesKeyTrackingAndRootKeyInOneUndoStep() {
        JsonObject result = assertOutcome("applied", run(SamplerModule.SET, "keyTracking", true, "rootKey", 36));
        assertEquals("native_readback", result.get("verification").getAsString());
        JsonObject resource = result.getAsJsonObject("resource");
        assertEquals("sliced", resource.get("kind").getAsString());
        assertTrue(resource.get("keyTracking").getAsBoolean());
        assertEquals(36, resource.get("rootKey").getAsInt());
        assertEquals(1, fake.transactions);
        assertOutcome("already_matched", run(SamplerModule.SET, "keyTracking", true));
        assertEquals(1, fake.edits);
    }

    @Test
    void aSliceTriggerChangeReadsBackInTheSamplersReading() {
        JsonObject set = assertOutcome("applied", run(SamplerModule.SET, "sliceTrigger", "select"));
        assertEquals(
                "select", set.getAsJsonObject("resource").get("sliceTrigger").getAsString());
        JsonObject read = f.finish(run(SamplerModule.GET));
        assertEquals("select", read.get("sliceTrigger").getAsString());
        assertTrue(read.get("keyTracking").getAsBoolean(), "the other settings stay");
        assertEquals(60, read.get("rootKey").getAsInt());
    }

    @Test
    void setsASingleSamplesRootKey() {
        FakeSampler.Resource single = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        single.sample = KICK;
        fake.sampler(root).resource = single;
        JsonObject sample = assertOutcome("applied", run(SamplerModule.SET, "rootKey", 48))
                .getAsJsonObject("resource")
                .getAsJsonObject("sample");
        assertEquals(48, sample.get("rootKey").getAsInt());
        assertFalse(sample.get("keyTracking").getAsBoolean());
        assertEquals("Kick", sample.get("name").getAsString());
    }

    @Test
    void refusesASampleEditWithoutAFieldOrOnAMultisampleOrNothing() {
        assertRpcError("invalid_params", run(SamplerModule.SET));
        assertRpcError("invalid_params", run(SamplerModule.SET, "sliceTrigger", "pedal"));
        FakeSampler.Resource single = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        single.sample = KICK;
        fake.sampler(root).resource = single;
        assertRpcError("invalid_target", run(SamplerModule.SET, "sliceTrigger", "velocity"));
        multisample();
        assertRpcError("invalid_target", run(SamplerModule.SET, "keyTracking", true));
        fake.sampler(root).resource = null;
        assertRpcError("invalid_target", run(SamplerModule.SET, "keyTracking", true));
        assertEquals(0, fake.edits);
    }

    @Test
    void aZoneEditOnASingleSampleSaysTheSamplerDoesNotPlayAMultisample() {
        FakeSampler.Resource single = new FakeSampler.Resource(SamplerModule.Kind.SAMPLE);
        single.sample = KICK;
        fake.sampler(root).resource = single;
        RpcException refused = assertRpcError(
                "invalid_target", run(SamplerModule.ZONE, "index", 0, "lowKey", 3, "expect", zoneExpect(1)));
        assertTrue(refused.getMessage().contains("does not play a multisample"));
        assertEquals(0, fake.edits);
    }

    @Test
    void aSampleEditThatDoesNotReadBackIsUnknown() {
        fake.misreport = true;
        JsonObject result = assertOutcome("unknown", run(SamplerModule.SET, "keyTracking", false));
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertTrue(result.getAsJsonObject("resource").get("keyTracking").getAsBoolean());
    }

    @Test
    void setsAZonesKeyTrackingAndChecksItAgainstTheExpect() {
        multisample();
        JsonObject zone = assertOutcome(
                        "applied", run(SamplerModule.ZONE, "index", 0, "keyTracking", true, "expect", zoneExpect(2)))
                .getAsJsonObject("zone");
        assertTrue(zone.getAsJsonObject("sample").get("keyTracking").getAsBoolean());
        JsonObject stale = zoneExpect(2);
        stale.addProperty("keyTracking", false);
        assertRpcError("target_changed", run(SamplerModule.ZONE, "index", 0, "lowKey", 3, "expect", stale));
        JsonObject current = zoneExpect(2);
        current.addProperty("keyTracking", true);
        assertOutcome("already_matched", run(SamplerModule.ZONE, "index", 0, "keyTracking", true, "expect", current));
        assertEquals(1, fake.edits);
    }

    @Test
    void refusesARelativeOrMissingFileAndADeviceThatIsNotASampler() {
        assertRpcError("invalid_params", run(SamplerModule.LOAD, "file", "samples/vocal.wav"));
        assertRpcError(
                "invalid_params", run(SamplerModule.LOAD, "file", TestPaths.absolute("samples/vocal.multisample")));
        assertRpcError("invalid_params", run(SamplerModule.LOAD, "file", TestPaths.absolute(".wav")));
        assertRpcError("invalid_params", run(SamplerModule.LOAD, "file", TestPaths.absolute("samples/..wav")));
        assertRpcError("invalid_target", run(SamplerModule.LOAD, "file", VOCAL));
        fake.audioFiles.add(VOCAL);
        fake.samplers.clear();
        assertRpcError("invalid_target", run(SamplerModule.LOAD, "file", VOCAL));
        assertEquals(0, fake.edits);
    }

    @Test
    void aLoadThatDoesNotReadBackIsUnknown() {
        fake.audioFiles.add(VOCAL);
        fake.misreport = true;
        JsonObject result = assertOutcome("unknown", run(SamplerModule.LOAD, "file", VOCAL));
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertEquals("sliced", result.getAsJsonObject("resource").get("kind").getAsString());
    }

    @Test
    void editsAZonesRangesRootKeyAndRegionInOneUndoStep() {
        multisample();
        JsonObject result = assertOutcome(
                "applied",
                run(
                        SamplerModule.ZONE,
                        "index",
                        0,
                        "lowKey",
                        24,
                        "highKey",
                        35,
                        "lowVelocity",
                        64,
                        "rootKey",
                        30,
                        "start",
                        0.1,
                        "end",
                        0.4,
                        "expect",
                        zoneExpect(2)));
        assertEquals("native_readback", result.get("verification").getAsString());
        JsonObject zone = result.getAsJsonObject("zone");
        assertEquals(24, zone.get("lowKey").getAsInt());
        assertEquals(35, zone.get("highKey").getAsInt());
        assertEquals(64, zone.get("lowVelocity").getAsInt());
        assertEquals(30, zone.getAsJsonObject("sample").get("rootKey").getAsInt());
        assertEquals(0.4, zone.getAsJsonObject("sample").get("end").getAsDouble());
        assertEquals(1, fake.transactions);
    }

    @Test
    void aZoneAlreadyAsAskedWritesNothing() {
        multisample();
        assertOutcome("already_matched", run(SamplerModule.ZONE, "index", 0, "lowKey", 0, "expect", zoneExpect(2)));
        assertEquals(0, fake.edits);
    }

    @Test
    void refusesAZoneThatChangedARangeThatEndsBeforeItStartsAndASamplerWithoutZones() {
        multisample();
        JsonObject observed = assertRpcError(
                        "target_changed", run(SamplerModule.ZONE, "index", 0, "lowKey", 3, "expect", zoneExpect(3)))
                .observed;
        assertEquals(2, observed.get("count").getAsInt());
        assertEquals(47, observed.getAsJsonObject("zone").get("highKey").getAsInt());
        JsonObject moved = zoneExpect(2);
        moved.addProperty("highKey", 50);
        assertRpcError("target_changed", run(SamplerModule.ZONE, "index", 0, "lowKey", 3, "expect", moved));
        assertRpcError("invalid_params", run(SamplerModule.ZONE, "index", 0, "lowKey", 60, "expect", zoneExpect(2)));
        assertRpcError(
                "invalid_params",
                run(SamplerModule.ZONE, "index", 0, "lowVelocity", 128, "highVelocity", 100, "expect", zoneExpect(2)));
        assertRpcError("invalid_params", run(SamplerModule.ZONE, "index", 0, "start", 0.5, "expect", zoneExpect(2)));
        assertRpcError("invalid_params", run(SamplerModule.ZONE, "index", 2, "expect", zoneExpect(2)));
        fake.sliced(root, 0);
        assertRpcError("invalid_target", run(SamplerModule.ZONE, "index", 0, "lowKey", 3, "expect", zoneExpect(2)));
        assertEquals(0, fake.edits);
    }

    @Test
    void aZoneEditThatDoesNotReadBackIsUnknown() {
        multisample();
        fake.misreport = true;
        JsonObject result =
                assertOutcome("unknown", run(SamplerModule.ZONE, "index", 1, "highKey", 100, "expect", second()));
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertEquals(127, result.getAsJsonObject("zone").get("highKey").getAsInt());
    }

    /** The second zone of {@link #multisample} as an expect. */
    private JsonObject second() {
        JsonObject expect = zoneExpect(2);
        expect.addProperty("lowKey", 48);
        expect.addProperty("highKey", 127);
        return expect;
    }

    @Test
    void nativeSamplerWritesRecheckNotRecordingInWalkDispatch() {
        String path = TestPaths.absolute("/samples/next.wav");
        fake.audioFiles.add(path);
        // Trigger recording AFTER admission (once chains.run has already entered the document thread),
        // right before Walk.dispatch() runs.
        SamplerModule.Access midRecord = (SamplerModule.Access) java.lang.reflect.Proxy.newProxyInstance(
                SamplerModule.Access.class.getClassLoader(),
                new Class<?>[] {SamplerModule.Access.class},
                (proxy, method, args) -> {
                    if ("file".equals(method.getName()) || "requireTuning".equals(method.getName()))
                        f.host.transport.child("isArrangerRecordEnabled").emit(true);
                    return method.invoke(fake, args);
                });
        SamplerModule guarded = f.services.sampler(midRecord);

        JsonObject loadParams = params("file", path, "keyTracking", false);
        loadParams.add("target", target());
        HostOperation loadOp = f.finishOrError(f.submit(guarded, SamplerModule.LOAD, loadParams));
        assertRpcError("unsafe_state", loadOp);
        assertFalse(loadOp.dispatched());
        assertEquals(0, fake.edits);

        f.host.transport.child("isArrangerRecordEnabled").emit(false);
        JsonObject tuneParams = params("keyTracking", false);
        tuneParams.add("target", target());
        HostOperation tuneOp = f.finishOrError(f.submit(guarded, SamplerModule.SET, tuneParams));
        assertRpcError("unsafe_state", tuneOp);
        assertFalse(tuneOp.dispatched());
        assertEquals(0, fake.edits);
    }

    @Test
    void loadRefusesUnchangedPreviousSampleWrongNameOrWrongKeyTracking() {
        String aPath = TestPaths.absolute("/samples/A.wav");
        String bPath = TestPaths.absolute("/samples/B.wav");
        String otherA = TestPaths.absolute("/other/A.wav");
        fake.audioFiles.add(aPath);
        fake.audioFiles.add(bPath);
        fake.audioFiles.add(otherA);

        // First load A.wav with keyTracking: true.
        assertOutcome("applied", run(SamplerModule.LOAD, "file", aPath, "keyTracking", true));

        // Replacing A.wav (keyTracking: true) with B.wav (keyTracking: false) as a no-op must NOT verify as applied.
        fake.misreport = true;
        JsonObject unchanged = assertOutcome("unknown", run(SamplerModule.LOAD, "file", bPath, "keyTracking", false));
        assertEquals("readback_mismatch", unchanged.get("reason").getAsString());
        assertEquals(
                "A.wav",
                unchanged
                        .getAsJsonObject("resource")
                        .getAsJsonObject("sample")
                        .get("name")
                        .getAsString());

        // Replacing /samples/A.wav with /other/A.wav (same filename and keyTracking) as a no-op must also fail.
        JsonObject sameName = assertOutcome("unknown", run(SamplerModule.LOAD, "file", otherA, "keyTracking", true));
        assertEquals("readback_mismatch", sameName.get("reason").getAsString());
        fake.misreport = false;

        // A new resource object with mismatched keyTracking must also fail readback verification.
        SamplerModule.Access wrongKeyTrack = (SamplerModule.Access) java.lang.reflect.Proxy.newProxyInstance(
                SamplerModule.Access.class.getClassLoader(),
                new Class<?>[] {SamplerModule.Access.class},
                (proxy, method, args) -> {
                    if ("load".equals(method.getName())) {
                        fake.load(args[0], args[1], !(Boolean) args[2]);
                        return null;
                    }
                    return method.invoke(fake, args);
                });
        SamplerModule mismatchMod = f.services.sampler(wrongKeyTrack);
        JsonObject p = params("file", bPath, "keyTracking", false);
        p.add("target", target());
        JsonObject wrongKt = assertOutcome("unknown", f.finishOrError(f.submit(mismatchMod, SamplerModule.LOAD, p)));
        assertEquals("readback_mismatch", wrongKt.get("reason").getAsString());
    }

    @Test
    void zoneEditRefusesIntegerOverflowInIndexAndExpectCount() {
        multisample();
        JsonObject wrappedExpect = zoneExpect(2);
        wrappedExpect.addProperty("count", 4294967298L);
        JsonObject wrappedParams = params("index", 4294967296L, "lowKey", 12, "expect", wrappedExpect);
        wrappedParams.add("target", target());

        // Refused through validate() and schema path.
        assertRpcError("invalid_params", f.finishOrError(f.submit(module, SamplerModule.ZONE, wrappedParams)));
        // Also refused if ZoneEdit / dispatch() is invoked directly bypassing validate().
        HostOperation direct = new HostOperation(Long.MAX_VALUE);
        assertRpcError("invalid_params", () -> module.dispatch(direct, SamplerModule.ZONE, wrappedParams));
        assertEquals(0, fake.edits, "zone 0 must not be modified on integer overflow");
        assertEquals(0, fake.zone(fake.zones(fake.resource(fake.sampler(root))).get(0)).lowKey);
    }
}
