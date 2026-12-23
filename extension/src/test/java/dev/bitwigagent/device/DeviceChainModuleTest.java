package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.TimeUnit;
import org.junit.jupiter.api.Test;

/**
 * devices.insert/delete/move against a root chain that renders the host's observer traffic and chains in a simulated
 * native document; never native evidence.
 */
public final class DeviceChainModuleTest {
    private static final String NATIVE = "11111111-2222-4333-8444-555555555555";
    private static final Path FILES;

    static {
        try {
            FILES = Files.createTempDirectory("device-chain-files");
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }

    /** An existing file named as the literal's last element: a root file insertion refuses a missing one. */
    private static String existing(String literal) {
        Path file = FILES.resolve(Path.of(literal).getFileName().toString());
        try {
            if (!Files.exists(file)) Files.createFile(file);
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
        return file.toString();
    }

    private static JsonObject insert(JsonObject parent, String kind, String id) {
        return params("to", parent, "insert", params("kind", kind, "id", id));
    }

    private static JsonObject insertAt(JsonObject parent, Object position) {
        JsonObject p = insert(parent, "bitwig", NATIVE);
        p.add(
                "position",
                position instanceof JsonElement ? (JsonElement) position : new JsonPrimitive((String) position));
        return p;
    }

    private static JsonObject before(JsonObject ref) {
        return params("before", ref);
    }

    private static JsonObject after(JsonObject ref) {
        return params("after", ref);
    }

    private static JsonObject file(JsonObject parent, String path) {
        return params("to", parent, "insert", params("kind", "file", "path", path));
    }

    private static JsonObject delete(JsonObject ref) {
        return params("target", ref);
    }

    private static JsonObject move(JsonObject ref, Object position) {
        return params(
                "target",
                ref,
                "position",
                position instanceof JsonElement ? (JsonElement) position : new JsonPrimitive((String) position));
    }

    private static JsonObject item(JsonObject result, String array, int index) {
        return result.getAsJsonArray(array).get(index).getAsJsonObject();
    }

    private static DeviceFixture abc() {
        return DeviceFixture.chain("A", "B", "C");
    }

    private static DeviceFixture racks(DeviceFixture.Rack[] out, String... padDevices) {
        DeviceFixture f = new DeviceFixture();
        f.top.seed("Comp", "Rack");
        DeviceFixture.Rack rack = f.rack(1);
        rack.layer(0, LAYER_A, "Pad", padDevices);
        rack.layer(1, LAYER_B, "Lead", "Chorus");
        f.start();
        out[0] = rack;
        return f;
    }

    @Test
    void invalidShapesRejectBeforeSchedulingOrMutating() {
        DeviceFixture f = DeviceFixture.twins();
        DeviceChainModule module = f.chains();
        List<JsonObject> bad = new ArrayList<>();
        bad.add(insert(f.trackRef, "bitwig", "1-1-1-1-1"));
        bad.add(insert(f.trackRef, "vst2", "2147483648"));
        bad.add(insert(f.trackRef, "vst2", "1.5"));
        bad.add(insert(f.trackRef, "vst3", "1234"));
        bad.add(insert(f.trackRef, "clap", "plugin id"));
        bad.add(insert(f.trackRef, "shell", "echo hi"));
        for (String path : List.of("relative.bwpreset", "/tmp/../bad.bwpreset", "/tmp/bad\nfile.bwpreset"))
            bad.add(file(f.trackRef, path));
        JsonObject both = file(f.trackRef, TestPaths.absolute("/tmp/device.bwpreset"));
        both.getAsJsonObject("insert").addProperty("id", NATIVE);
        bad.add(both);
        bad.add(insert(f.twin(0), "bitwig", NATIVE));
        bad.add(insertAt(f.trackRef, "sideways"));
        bad.add(insertAt(f.trackRef, new JsonObject()));
        bad.add(insertAt(f.trackRef, new JsonPrimitive(2)));
        JsonObject twoAnchors = before(f.twin(0));
        twoAnchors.add("after", f.twin(1));
        bad.add(insertAt(f.trackRef, twoAnchors));
        JsonObject counted = insert(f.trackRef, "bitwig", NATIVE);
        counted.addProperty("expectedDeviceCount", 2);
        bad.add(counted);
        for (JsonObject p : bad) assertRpcError("invalid_params", f.submit(module, "devices.insert", p));
        assertRpcError("invalid_params", f.submit(module, "devices.delete", delete(f.trackRef)));
        assertRpcError("invalid_params", f.submit(module, "devices.move", params("target", f.twin(0))));
        assertRpcError("invalid_params", f.submit(module, "chains.list", params("target", f.trackRef)));
        assertTrue(f.host.tasks.isEmpty() && f.top.insertions == 0 && f.top.deletions == 0, "nothing was scheduled");
        assertInvalidParams(() -> DeviceChainModule.validateInsertion(params("kind", "shell", "id", "echo hi")));
        assertInvalidParams(() -> DeviceChainModule.validateInsertion(params("kind", "bitwig")));
        assertInvalidParams(
                () -> DeviceChainModule.validateInsertion(params("kind", "file", "path", "/a/b", "id", NATIVE)));
    }

    @Test
    void anInsertionAppendsAndReportsTheObservedDelta() {
        DeviceFixture f = DeviceFixture.twins();
        DeviceChainModule module = f.chains();
        JsonObject result = f.call(module, "devices.insert", insert(f.trackRef, "bitwig", NATIVE));
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals(1, f.top.insertions);
        assertEquals(
                UUID.fromString(NATIVE), f.top.lastArgument, "the native id reaches the public insertion API once");
        assertEquals(2, result.get("beforeCount").getAsInt());
        assertEquals(3, result.get("afterCount").getAsInt());
        assertEquals(2, result.getAsJsonObject("inserted").get("deviceIndex").getAsInt(), "the new final slot");
        assertEquals(f.device(2, "Inserted"), result.getAsJsonObject("ref"));
        HostFixture.REF_SCHEMA.apply(result.getAsJsonObject("ref"));
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals(2, result.getAsJsonArray("before").size());
        assertEquals(3, result.getAsJsonArray("after").size());
        assertFalse(result.get("requestedIdentifierVerified").getAsBoolean(), "name and type are not proof of the id");
        assertEquals(f.trackRef, result.getAsJsonObject("parent"));

        DeviceFixture delayed = DeviceFixture.twins();
        delayed.top.insertMode = "countOnly";
        HostOperation pending =
                delayed.submit(delayed.chains(), "devices.insert", insert(delayed.trackRef, "bitwig", NATIVE));
        delayed.host.next();
        assertFalse(pending.result.isDone(), "count and existence alone cannot relabel an empty slot as the device");
        delayed.devices[2].child("name").emit("Fresh inserted name");
        delayed.host.next();
        assertEquals(
                "Fresh inserted name",
                pending.result.join().getAsJsonObject("inserted").get("name").getAsString());
    }

    @Test
    void everyKindPassesItsExactArgumentToItsOwnInsertionMethod() {
        String[][] cases = {
            {"bitwig", NATIVE, "insertBitwigDevice"},
            {"vst2", "-123456", "insertVST2Device"},
            {"vst3", "00112233445566778899AABBCCDDEEFF", "insertVST3Device"},
            {"clap", "org.example.effect", "insertCLAPDevice"}
        };
        for (String[] item : cases) {
            DeviceFixture f = DeviceFixture.twins();
            f.call(f.chains(), "devices.insert", insert(f.trackRef, item[0], item[1]));
            assertEquals(item[2], f.top.lastInsertion, "public insertion method for " + item[0]);
            assertEquals(
                    item[1], f.top.lastArgument.toString(), "the identifier is passed without guessing or expansion");
        }
        DeviceFixture f = DeviceFixture.twins();
        String literal = existing("/tmp/Device $(not-a-command).bwpreset");
        f.call(f.chains(), "devices.insert", file(f.trackRef, literal));
        assertEquals("insertFile", f.top.lastInsertion);
        assertEquals(literal, f.top.lastArgument, "a file path is literal host API input, never a shell command");
    }

    @Test
    void aMissingFileIsRefusedBeforeDispatch() {
        String missing = FILES.resolve("Missing.bwpreset").toString();
        DeviceFixture f = DeviceFixture.twins();
        assertRpcError("invalid_target", f.run(f.chains(), "devices.insert", file(f.trackRef, missing)));
        assertNull(f.top.lastInsertion, "nothing is inserted");
        DeviceFixture r = abc();
        assertRpcError(
                "invalid_target",
                r.run(
                        r.chains(),
                        "devices.replace",
                        params("target", r.device(1, "B"), "insert", params("kind", "file", "path", missing))));
        assertTrue(r.top.points.isEmpty(), "nothing replaces the device");
    }

    @Test
    void ambiguousOrUnobservedInsertionsStayUnknownAndAreNeverRetried() {
        for (String mode : List.of("double", "prefix")) {
            DeviceFixture f = DeviceFixture.twins();
            f.top.insertMode = mode;
            JsonObject result = f.call(f.chains(), "devices.insert", insert(f.trackRef, "bitwig", NATIVE));
            assertEquals("unknown", result.get("outcome").getAsString());
            assertEquals("readback_mismatch", result.get("reason").getAsString(), "concurrent chain edits: " + mode);
            assertTrue(result.get("inserted").isJsonNull(), "an ambiguous result never labels a device as inserted");
            assertFalse(result.has("ref"));
            assertEquals(1, f.top.insertions);
        }
        DeviceFixture f = DeviceFixture.twins();
        f.top.insertMode = "none";
        HostOperation op =
                f.run(f.chains(), "devices.insert", insert(f.trackRef, "bitwig", NATIVE), f.host.tasks.after(20));
        JsonObject result = assertUnknown("not_observed", op);
        assertTrue(result.get("inserted").isJsonNull());
        assertEquals(1, f.top.insertions, "a no-op is reported honestly and never retried");

        DeviceFixture shifted = DeviceFixture.twins();
        shifted.bank.child("scrollPosition").emit(1);
        assertRpcError(
                "not_ready",
                shifted.run(shifted.chains(), "devices.insert", insert(shifted.trackRef, "bitwig", NATIVE)));
        assertEquals(
                0, shifted.top.insertions, "a scrolled window cannot silently append without observing the prefix");
    }

    @Test
    void positionedInsertionShiftsTheSuffix() {
        DeviceFixture f = abc();
        JsonObject result = f.call(f.chains(), "devices.insert", insertAt(f.trackRef, before(f.device(1, "B"))));
        assertEquals(List.of("before:1:insertBitwigDevice"), f.top.points, "before anchors on the named device only");
        assertEquals(List.of("A", "Inserted", "B", "C"), f.top.names());
        assertEquals(1, result.getAsJsonObject("inserted").get("deviceIndex").getAsInt());
        assertEquals(f.device(1, "Inserted"), result.getAsJsonObject("ref"));
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals(4, result.getAsJsonArray("after").size(), "the whole shifted chain is reported");

        for (Object[] c : new Object[][] {{"start", "start:-1", 0}, {"after", "after:2", 3}}) {
            DeviceFixture g = abc();
            Object position = c[0].equals("start") ? "start" : after(g.device(2, "C"));
            JsonObject r = g.call(g.chains(), "devices.insert", insertAt(g.trackRef, position));
            assertEquals(1, g.top.points.size());
            assertTrue(g.top.points.get(0).startsWith(c[1] + ":insertBitwigDevice"), g.top.points.toString());
            assertEquals(c[2], r.getAsJsonObject("inserted").get("deviceIndex").getAsInt(), c[0] + " final slot");
        }

        DeviceFixture end = DeviceFixture.chain("A", "B");
        JsonObject explicit = end.call(end.chains(), "devices.insert", insertAt(end.trackRef, "end"));
        assertEquals("api_readback", explicit.get("verification").getAsString());
        assertEquals(1, end.top.insertions);
        assertTrue(end.top.points.isEmpty(), "an explicit end is the end-of-chain insertion point");

        DeviceFixture guards = abc();
        RpcException renamed = assertRpcError(
                "target_changed",
                guards.run(
                        guards.chains(), "devices.insert", insertAt(guards.trackRef, before(guards.device(1, "A")))));
        assertEquals(guards.device(1, "B"), renamed.current, "an anchor is compared by name");
        assertRpcError(
                "target_not_found",
                guards.run(guards.chains(), "devices.insert", insertAt(guards.trackRef, after(guards.device(3, "D")))));
        assertTrue(guards.top.points.isEmpty(), "a wrong anchor never reaches the host");

        DeviceFixture none = DeviceFixture.chain("A", "B");
        none.top.insertMode = "none";
        HostOperation missed =
                none.run(none.chains(), "devices.insert", insertAt(none.trackRef, "start"), none.host.tasks.after(20));
        JsonObject unknown = assertUnknown("not_observed", missed);
        assertTrue(unknown.get("inserted").isJsonNull());
        assertEquals(1, none.top.points.size(), "an unobserved positioned insert is not retried");
    }

    @Test
    void deletionComparesTheNameAndObservesTheShift() {
        DeviceFixture f = abc();
        JsonObject result = f.call(f.chains(), "devices.delete", delete(f.device(1, "B")));
        assertEquals(1, f.top.deletions);
        assertEquals(List.of("A", "C"), f.top.names(), "the delete removes exactly the named device");
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals(3, result.get("beforeCount").getAsInt());
        assertEquals(2, result.get("afterCount").getAsInt());
        assertEquals("B", result.getAsJsonObject("deleted").get("name").getAsString());
        assertEquals(1, result.getAsJsonObject("deleted").get("deviceIndex").getAsInt());
        assertEquals(2, result.getAsJsonArray("after").size());
        RpcException stale =
                assertRpcError("target_changed", f.run(f.chains(), "devices.delete", delete(f.device(1, "B"))));
        assertEquals(f.device(1, "C"), stale.current);
        assertRpcError("target_not_found", f.run(f.chains(), "devices.delete", delete(f.device(5, "B"))));
        assertEquals(1, f.top.deletions, "a stale name or an absent index never deletes");

        DeviceFixture last = DeviceFixture.chain("A", "B");
        assertEquals(
                "applied",
                last.call(last.chains(), "devices.delete", delete(last.device(1, "B")))
                        .get("outcome")
                        .getAsString());
        assertEquals(List.of("A"), last.top.names(), "deleting the last device observes the empty tail");

        DeviceFixture wide = DeviceFixture.chain("A", "B");
        wide.bank.child("itemCount").emit(17);
        assertRpcError("outside_window", wide.run(wide.chains(), "devices.delete", delete(wide.device(0, "A"))));
        assertEquals(0, wide.top.deletions, "a chain beyond the 16-device window is never edited blind");

        DeviceFixture unsafe = DeviceFixture.chain("A", "B");
        unsafe.host.transport.child("isArrangerRecordEnabled").emit(true);
        assertRpcError("unsafe_state", unsafe.run(unsafe.chains(), "devices.delete", delete(unsafe.device(0, "A"))));
        assertEquals(0, unsafe.top.deletions, "recording blocks deletion");

        DeviceFixture silent = DeviceFixture.chain("A", "B");
        silent.top.deleteMode = "none";
        HostOperation op = silent.run(
                silent.chains(), "devices.delete", delete(silent.device(0, "A")), silent.host.tasks.after(20));
        assertUnknown("not_observed", op);
        assertEquals(1, silent.top.deletions, "an unobserved deletion is reported and never retried");

        DeviceFixture changed = abc();
        changed.top.deleteMode = "prefix";
        assertEquals(
                "readback_mismatch",
                changed.call(changed.chains(), "devices.delete", delete(changed.device(2, "C")))
                        .get("reason")
                        .getAsString(),
                "a changed prefix during deletion is ambiguous");
    }

    /** Device B of A, B, C duplicated: an applied example. */
    public static JsonObject duplicateExample() {
        DeviceFixture f = abc();
        return f.call(f.chains(), "devices.duplicate", delete(f.device(1, "B")));
    }

    /** Device B of A, B, C replaced with a preset: an applied example. */
    public static JsonObject replaceExample() {
        DeviceFixture f = abc();
        return f.call(f.chains(), "devices.replace", replace(f.device(1, "B")));
    }

    private static JsonObject replace(JsonObject ref) {
        return replace(ref, "/presets/Warm Pad.bwpreset");
    }

    private static JsonObject replace(JsonObject ref, String file) {
        return params("target", ref, "insert", params("kind", "file", "path", existing(file)));
    }

    @Test
    void aDuplicateIsTheSourcesCopyRightAfterIt() {
        DeviceFixture f = abc();
        JsonObject result = f.call(f.chains(), "devices.duplicate", delete(f.device(1, "B")));
        assertEquals(List.of("after:1:copyDevices"), f.top.points, "copied after itself through the public API");
        assertEquals(List.of("A", "B", "B", "C"), f.top.names());
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals(f.device(2, "B"), result.getAsJsonObject("ref"));
        assertEquals("B", result.getAsJsonObject("source").get("name").getAsString());
        assertEquals(2, result.getAsJsonObject("inserted").get("deviceIndex").getAsInt());

        DeviceFixture other = abc();
        other.top.moveMode = "other";
        HostOperation op = other.run(
                other.chains(), "devices.duplicate", delete(other.device(1, "B")), other.host.tasks.after(20));
        assertUnknown("not_observed", op);
        assertEquals(1, other.top.points.size(), "a device that is not the copy is never accepted nor retried");

        String[] sixteen = new String[16];
        for (int i = 0; i < 16; i++) sixteen[i] = "D" + i;
        DeviceFixture full = DeviceFixture.chain(sixteen);
        assertRpcError("outside_window", full.run(full.chains(), "devices.duplicate", delete(full.device(0, "D0"))));
        assertTrue(full.top.points.isEmpty(), "a copy that would leave the window is refused");
    }

    @Test
    void aReplacementKeepsEveryOtherDeviceAndShowsTheNewOne() {
        DeviceFixture f = abc();
        JsonObject result = f.call(f.chains(), "devices.replace", replace(f.device(1, "B")));
        assertEquals(List.of("replace:1:insertFile"), f.top.points);
        assertEquals(existing("/presets/Warm Pad.bwpreset"), f.top.lastArgument);
        assertEquals(List.of("A", "Replaced", "C"), f.top.names());
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals(f.device(1, "Replaced"), result.getAsJsonObject("ref"));
        assertEquals("B", result.getAsJsonObject("replaced").get("name").getAsString());
        assertFalse(result.get("requestedIdentifierVerified").getAsBoolean());
        assertEquals(3, result.get("afterCount").getAsInt());

        DeviceFixture same = abc();
        same.top.replacement = new String[] {"B", "audio-effect"};
        HostOperation unseen =
                same.run(same.chains(), "devices.replace", replace(same.device(1, "B")), same.host.tasks.after(20));
        assertUnknown("not_observed", unseen);
        assertEquals(1, same.top.points.size(), "an unobservable replacement is reported, never retried");

        DeviceFixture paged = abc();
        paged.pages[1].child("pageNames").emit(new String[] {"Main"});
        paged.top.replacement = new String[] {"B", "audio-effect"};
        paged.top.replacementPages = new String[] {"Perform", "Wavetable"};
        JsonObject preset = paged.finish(paged.run(
                paged.chains(), "devices.replace", replace(paged.device(1, "B")), paged.host.tasks.after(20)));
        assertEquals(
                "applied",
                preset.get("outcome").getAsString(),
                "a preset of the same device shows itself by its Remote Controls pages");

        DeviceFixture report = abc();
        report.top.insertMode = "none";
        HostOperation late = report.run(
                report.chains(), "devices.replace", replace(report.device(1, "B")), report.host.tasks.after(20));
        report.top.slots[1].child("name").emit("B");
        assertUnknown("not_observed", report.finishOrError(late));

        DeviceFixture unrelated = abc();
        unrelated.top.replacement = new String[] {"Renamed", "audio-effect"};
        HostOperation other = unrelated.run(
                unrelated.chains(),
                "devices.replace",
                replace(unrelated.device(1, "B")),
                unrelated.host.tasks.after(20));
        assertUnknown("not_observed", unrelated.finishOrError(other));

        DeviceFixture named = abc();
        named.top.replacement = new String[] {"Warm Pad", "audio-effect"};
        assertEquals(
                "applied",
                named.finish(named.run(
                                named.chains(),
                                "devices.replace",
                                replace(named.device(1, "B")),
                                named.host.tasks.after(20)))
                        .get("outcome")
                        .getAsString(),
                "the requested preset's name is evidence");
        assertEquals("Warm Pad", Params.stem("/presets/Warm Pad.bwpreset"));

        DeviceFixture sampled = abc();
        sampled.top.replacement = new String[] {"Sampler", "audio-effect"};
        assertEquals(
                "applied",
                sampled.finish(sampled.run(
                                sampled.chains(),
                                "devices.replace",
                                replace(sampled.device(1, "B"), "/samples/Kick.wav"),
                                sampled.host.tasks.after(20)))
                        .get("outcome")
                        .getAsString(),
                "an audio file loads a Sampler, which is not named after the file");
        DeviceFixture resampled = abc();
        resampled.top.replacement = new String[] {"B", "audio-effect"};
        assertUnknown(
                "not_observed",
                resampled.finishOrError(resampled.run(
                        resampled.chains(),
                        "devices.replace",
                        replace(resampled.device(1, "B"), "/samples/Kick.wav"),
                        resampled.host.tasks.after(20))));

        DeviceFixture bad = abc();
        assertRpcError(
                "invalid_params",
                bad.run(
                        bad.chains(),
                        "devices.replace",
                        params("target", bad.device(1, "B"), "insert", params("kind", "vst3", "id", "short"))));
        DeviceFixture recording = abc();
        recording.host.transport.child("isArrangerRecordEnabled").emit(true);
        assertRpcError(
                "unsafe_state",
                recording.run(recording.chains(), "devices.replace", replace(recording.device(0, "A"))));
        assertTrue(bad.top.points.isEmpty() && recording.top.points.isEmpty());
    }

    @Test
    void aDeviceInsideAChainIsCopiedNativelyInPlaceIntoAnotherChainButNotOntoATrack() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        JsonObject copied = finish(f, f.chains(), "devices.duplicate", delete(rack.deviceRef(0, 0)));
        assertEquals("applied", copied.get("outcome").getAsString(), copied.toString());
        assertEquals("native_readback", copied.get("verification").getAsString());
        assertEquals(List.of("Delay", "Delay", "Reverb"), rack.names(0), "the copy lands right after its source");
        assertNotSame(
                rack.chains.get(0).devices.get(0), rack.chains.get(0).devices.get(1), "a new device object");
        assertEquals(Refs.device(rack.chainRef(0), 1, "Delay"), copied.getAsJsonObject("ref"));
        assertEquals("Delay", copied.getAsJsonObject("source").get("name").getAsString());

        JsonObject across = finish(
                f,
                f.chains(),
                "devices.duplicate",
                params("target", rack.deviceRef(0, 2), "to", rack.chainRef(1), "position", "start"));
        assertEquals(List.of("Reverb", "Chorus"), rack.names(1));
        assertEquals(Refs.device(rack.chainRef(1), 0, "Reverb"), across.getAsJsonObject("ref"));
        assertEquals(rack.chainRef(1), across.getAsJsonObject("parent"));

        JsonObject root = finish(
                f, f.chains(), "devices.duplicate", params("target", f.device(0, "Comp"), "to", rack.chainRef(1)));
        assertEquals(List.of("Reverb", "Chorus", "Comp"), rack.names(1), "a root device copied to a chain's end");
        assertEquals(List.of("Comp", "Rack"), f.top.names(), "the root chain is untouched");
        assertEquals("native_readback", root.get("verification").getAsString());

        assertRpcError(
                "unsupported_scope",
                f.run(f.chains(), "devices.duplicate", params("target", rack.deviceRef(0, 0), "to", f.trackRef)));
        f.natives.insertDelay = Integer.MAX_VALUE;
        JsonObject never = f.finish(
                f.submit(f.chains(), "devices.duplicate", delete(rack.deviceRef(1, 0)), f.host.tasks.after(5000)));
        assertEquals("not_observed", never.get("reason").getAsString(), never.toString());
        assertTrue(never.get("inserted").isJsonNull());
    }

    @Test
    void aRootDeviceIsCopiedToAPositionOfATracksChain() {
        DeviceFixture f = abc();
        JsonObject result = f.call(
                f.chains(),
                "devices.duplicate",
                params("target", f.device(1, "B"), "to", f.trackRef, "position", "start"));
        assertEquals(List.of("start:-1:copyDevices"), f.top.points);
        assertEquals(List.of("B", "A", "B", "C"), f.top.names());
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals(f.device(0, "B"), result.getAsJsonObject("ref"));
    }

    @Test
    void aDeviceInsideAChainIsReplacedNativelyByANewDeviceObject() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        JsonObject result = finish(
                f,
                f.chains(),
                "devices.replace",
                params(
                        "target",
                        rack.deviceRef(0, 1),
                        "insert",
                        params("kind", "file", "path", TestPaths.absolute("/presets/Wide Delay.bwpreset"))));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals(List.of("Delay", "Wide Delay"), rack.names(0));
        assertEquals("Reverb", result.getAsJsonObject("replaced").get("name").getAsString());
        assertEquals(Refs.device(rack.chainRef(0), 1, "Wide Delay"), result.getAsJsonObject("ref"));
        assertFalse(result.get("requestedIdentifierVerified").getAsBoolean());

        f.natives.presets.put("Dark Delay", "Delay");
        FakeChains.Node delay = rack.chains.get(0).devices.get(0);
        JsonObject loaded = finish(
                f,
                f.chains(),
                "devices.replace",
                params(
                        "target",
                        rack.deviceRef(0, 0),
                        "insert",
                        params("kind", "file", "path", TestPaths.absolute("/presets/Dark Delay.bwpreset"))));
        assertEquals("applied", loaded.get("outcome").getAsString(), loaded.toString());
        assertSame(delay, rack.chains.get(0).devices.get(0), "a preset of the device loads into the same device");
        assertEquals("Dark Delay", delay.preset);
        JsonObject again = f.finish(f.submit(
                f.chains(),
                "devices.replace",
                params(
                        "target",
                        rack.deviceRef(0, 0),
                        "insert",
                        params("kind", "file", "path", TestPaths.absolute("/presets/Dark Delay.bwpreset"))),
                f.host.tasks.after(5000)));
        assertEquals("not_observed", again.get("reason").getAsString(), "the same preset again shows nothing new");

        f.natives.ignoreEdits = true;
        JsonObject never = f.finish(
                f.submit(f.chains(), "devices.replace", replace(rack.deviceRef(0, 0)), f.host.tasks.after(5000)));
        assertEquals("not_observed", never.get("reason").getAsString(), never.toString());
        assertEquals(List.of("Delay", "Wide Delay"), rack.names(0), "an unobserved replacement is never retried");
    }

    @Test
    void aMoveObservesTheExpectedArrangement() {
        DeviceFixture f = DeviceFixture.chain("A", "B", "C", "D");
        JsonObject result = f.call(f.chains(), "devices.move", move(f.device(0, "A"), after(f.device(2, "C"))));
        assertEquals(List.of("after:2:moveDevices"), f.top.points, "moving later lands after the anchor");
        assertEquals(List.of("B", "C", "A", "D"), f.top.names());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertEquals(2, result.getAsJsonObject("moved").get("toIndex").getAsInt());
        assertEquals(0, result.getAsJsonObject("moved").get("deviceIndex").getAsInt());
        assertEquals(4, result.get("beforeCount").getAsInt());
        assertEquals(4, result.get("afterCount").getAsInt());
        assertEquals(f.device(2, "A"), result.getAsJsonObject("ref"), "the ref is the device's new location");
        HostFixture.REF_SCHEMA.apply(result.getAsJsonObject("ref"));

        f.call(f.chains(), "devices.move", move(f.device(3, "D"), before(f.device(1, "C"))));
        assertEquals("before:1:moveDevices", f.top.points.get(1), "moving earlier lands before the anchor");
        assertEquals(List.of("B", "D", "C", "A"), f.top.names());
        f.call(f.chains(), "devices.move", move(f.device(0, "B"), "end"));
        assertEquals(List.of("D", "C", "A", "B"), f.top.names());
        assertEquals("after:3:moveDevices", f.top.points.get(2), "the end is after the last device");
        f.call(f.chains(), "devices.move", move(f.device(3, "B"), "start"));
        assertEquals(List.of("B", "D", "C", "A"), f.top.names());
        assertEquals("before:0:moveDevices", f.top.points.get(3));

        JsonObject same = f.call(f.chains(), "devices.move", move(f.device(0, "B"), "start"));
        assertEquals("already_matched", same.get("outcome").getAsString());
        assertEquals(f.device(0, "B"), same.getAsJsonObject("ref"));
        assertEquals(
                "already_matched",
                f.call(f.chains(), "devices.move", move(f.device(0, "B"), before(f.device(1, "D"))))
                        .get("outcome")
                        .getAsString(),
                "just before its successor is where it already is");
        RpcException wrongName = assertRpcError(
                "target_changed", f.run(f.chains(), "devices.move", move(f.device(0, "Z"), after(f.device(1, "D")))));
        assertEquals(f.device(0, "B"), wrongName.current);
        assertRpcError(
                "target_not_found", f.run(f.chains(), "devices.move", move(f.device(0, "B"), after(f.device(4, "X")))));
        assertEquals(4, f.top.points.size(), "rejected and already-matched moves never reach the host");
    }

    @Test
    void identicalNeighboursCannotProveAMove() {
        DeviceFixture twins = DeviceFixture.twins();
        JsonObject r = twins.call(twins.chains(), "devices.move", move(twins.twin(0), after(twins.twin(1))));
        assertEquals("unknown", r.get("outcome").getAsString());
        assertEquals("readback_mismatch", r.get("reason").getAsString());
        assertEquals(
                "devices.list " + params("target", twins.trackRef),
                r.get("next").getAsString());
        assertTrue(r.get("hint").getAsString().contains("parameters.list"));
        assertEquals(1, twins.top.points.size());

        DeviceFixture silent = abc();
        silent.top.moveMode = "none";
        HostOperation op = silent.run(
                silent.chains(),
                "devices.move",
                move(silent.device(0, "A"), after(silent.device(1, "B"))),
                silent.host.tasks.after(20));
        assertUnknown("not_observed", op);
        assertEquals(1, silent.top.points.size(), "an unobserved move is reported and not retried");
    }

    @Test
    void movesAreRefusedWhileRecordingOrBeyondTheWindowOrAcrossParents() {
        DeviceFixture unsafe = abc();
        unsafe.host.transport.child("isArrangerRecordEnabled").emit(true);
        assertRpcError("unsafe_state", unsafe.run(unsafe.chains(), "devices.move", move(unsafe.device(0, "A"), "end")));
        assertTrue(unsafe.top.points.isEmpty());

        DeviceFixture wide = abc();
        wide.bank.child("itemCount").emit(17);
        assertRpcError("outside_window", wide.run(wide.chains(), "devices.move", move(wide.device(0, "A"), "end")));

        DeviceFixture f = abc();
        JsonObject elsewhere = move(f.device(0, "A"), "end");
        elsewhere.add("to", Refs.track(HostFixture.B, "Track 1"));
        assertRpcError("unsupported_scope", f.run(f.chains(), "devices.move", elsewhere));
        JsonObject own = move(f.device(0, "A"), "end");
        own.add("to", f.trackRef);
        assertEquals(
                "applied",
                f.call(f.chains(), "devices.move", own).get("outcome").getAsString());
        assertEquals(List.of("B", "C", "A"), f.top.names());
    }

    @Test
    void onlyOneChainEditAwaitsObservationsAtATime() {
        DeviceFixture f = abc();
        f.top.insertMode = "none";
        HostOperation first = f.submit(f.chains(), "devices.insert", insert(f.trackRef, "bitwig", NATIVE));
        f.host.next();
        assertFalse(first.result.isDone());
        assertRpcError("busy", f.run(f.chains(), "devices.delete", delete(f.device(0, "A"))));
        assertEquals(0, f.top.deletions);
    }

    private static JsonObject finish(DeviceFixture f, HostModule module, String method, JsonObject params) {
        return f.finish(f.submit(module, method, params));
    }

    @Test
    void aChainEditsItsDevicesNativelyAndNamesTheInsertedOne() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        JsonObject lone = finish(f, f.chains(), "devices.insert", insert(rack.chainRef(1), "clap", "org.example.fx"));
        assertEquals("applied", lone.get("outcome").getAsString());
        assertEquals(rack.chainRef(1), lone.getAsJsonObject("parent"));
        assertEquals(1, lone.getAsJsonObject("inserted").get("deviceIndex").getAsInt());
        assertEquals(Refs.device(rack.chainRef(1), 1, "Inserted"), lone.getAsJsonObject("ref"));
        HostFixture.REF_SCHEMA.apply(lone.getAsJsonObject("ref"));
        assertEquals("native_readback", lone.get("verification").getAsString());
        assertEquals("simulated", lone.get("nativeVersion").getAsString());
        assertEquals(2, lone.get("afterCount").getAsInt());
        assertFalse(lone.get("requestedIdentifierVerified").getAsBoolean());
        assertEquals(List.of("Chorus", "Inserted"), rack.names(1));
        assertEquals(List.of("Delay", "Reverb"), rack.names(0), "the other chain is untouched");

        JsonObject start = finish(f, f.chains(), "devices.insert", insertAt(rack.chainRef(0), "start"));
        assertEquals(List.of("Inserted", "Delay", "Reverb"), rack.names(0));
        assertEquals(0, start.getAsJsonObject("inserted").get("deviceIndex").getAsInt());
        assertEquals(3, start.getAsJsonArray("after").size(), "every device is shown");

        JsonObject beyond = finish(f, f.chains(), "devices.insert", insertAt(rack.chainRef(0), "end"));
        assertEquals("applied", beyond.get("outcome").getAsString());
        assertEquals(Refs.device(rack.chainRef(0), 3, "Inserted"), beyond.getAsJsonObject("ref"));
        assertEquals(4, beyond.get("afterCount").getAsInt(), "no window limits the chain");
        JsonObject file = finish(
                f,
                f.chains(),
                "devices.insert",
                params(
                        "to",
                        rack.chainRef(0),
                        "position",
                        after(rack.deviceRef(0, 1)),
                        "insert",
                        params("kind", "file", "path", TestPaths.absolute("/presets/Wide Delay.bwpreset"))));
        assertEquals(Refs.device(rack.chainRef(0), 2, "Wide Delay"), file.getAsJsonObject("ref"));
    }

    @Test
    void aChainDeviceIsDeletedAndMovedByItsRefAndNeverToAnotherParent() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        JsonObject moved =
                finish(f, f.chains(), "devices.move", move(rack.deviceRef(0, 1), before(rack.deviceRef(0, 0))));
        assertEquals(List.of("Reverb", "Delay"), rack.names(0));
        assertEquals("native_readback", moved.get("verification").getAsString());
        assertEquals(Refs.device(rack.chainRef(0), 0, "Reverb"), moved.getAsJsonObject("ref"));
        assertEquals(1, moved.getAsJsonObject("moved").get("deviceIndex").getAsInt());
        assertEquals(0, moved.getAsJsonObject("moved").get("toIndex").getAsInt());
        assertEquals(
                "already_matched",
                finish(f, f.chains(), "devices.move", move(Refs.device(rack.chainRef(0), 0, "Reverb"), "start"))
                        .get("outcome")
                        .getAsString());
        assertRpcError(
                "unsupported_scope",
                f.run(
                        f.chains(),
                        "devices.move",
                        params(
                                "target",
                                Refs.device(rack.chainRef(0), 0, "Reverb"),
                                "to",
                                f.trackRef,
                                "position",
                                "end")));
        assertRpcError(
                "unsupported_scope",
                f.run(
                        f.chains(),
                        "devices.move",
                        params("target", f.device(0, "Comp"), "to", rack.chainRef(0), "position", "end")));

        JsonObject deleted =
                finish(f, f.chains(), "devices.delete", delete(Refs.device(rack.chainRef(0), 0, "Reverb")));
        assertEquals("applied", deleted.get("outcome").getAsString());
        assertEquals("Reverb", deleted.getAsJsonObject("deleted").get("name").getAsString());
        assertEquals(1, deleted.get("afterCount").getAsInt());
        assertEquals(List.of("Delay"), rack.names(0));
        assertEquals("native_readback", deleted.get("verification").getAsString());
    }

    @Test
    void aLongChainMovesAndDeletesAnyDeviceEvenAmongTwins() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Twin", "Delay", "Twin", "Reverb", "Twin");
        DeviceFixture.Rack rack = out[0];
        FakeChains.Node first = rack.chains.get(0).devices.get(0);
        JsonObject toEnd = finish(f, f.chains(), "devices.move", move(rack.deviceRef(0, 0), "end"));
        assertEquals("applied", toEnd.get("outcome").getAsString(), "objects prove a move among same-name devices");
        assertSame(first, rack.chains.get(0).devices.get(4));
        assertEquals(Refs.device(rack.chainRef(0), 4, "Twin"), toEnd.getAsJsonObject("ref"));
        JsonObject toStart = finish(f, f.chains(), "devices.move", move(rack.deviceRef(0, 2), "start"));
        assertEquals("applied", toStart.get("outcome").getAsString());
        assertEquals(List.of("Reverb", "Delay", "Twin", "Twin", "Twin"), rack.names(0));
        JsonObject later =
                finish(f, f.chains(), "devices.move", move(rack.deviceRef(0, 1), after(rack.deviceRef(0, 3))));
        assertEquals(List.of("Reverb", "Twin", "Twin", "Delay", "Twin"), rack.names(0));
        assertEquals(3, later.getAsJsonObject("moved").get("toIndex").getAsInt());
        JsonObject deleted = finish(f, f.chains(), "devices.delete", delete(rack.deviceRef(0, 4)));
        assertEquals("applied", deleted.get("outcome").getAsString());
        assertEquals(5, deleted.get("beforeCount").getAsInt());
        assertEquals(List.of("Reverb", "Twin", "Twin", "Delay"), rack.names(0));
        assertFalse(rack.chains.get(0).devices.contains(first), "the device the ref named is the one deleted");
    }

    @Test
    void anAnchorMustBeADeviceOfTheParentBeingEdited() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        assertRpcError(
                "invalid_params",
                f.run(f.chains(), "devices.insert", insertAt(f.trackRef, before(rack.deviceRef(0, 0)))));
        assertRpcError(
                "invalid_params",
                f.run(f.chains(), "devices.insert", insertAt(rack.chainRef(1), after(rack.deviceRef(0, 0)))));
        assertRpcError(
                "invalid_params",
                f.run(f.chains(), "devices.insert", insertAt(rack.chainRef(0), before(f.device(0, "Comp")))));
        assertRpcError(
                "invalid_params",
                f.run(f.chains(), "devices.move", move(rack.deviceRef(0, 0), after(rack.deviceRef(1, 0)))));
        assertEquals(List.of("Delay", "Reverb"), rack.names(0));
        assertEquals(List.of("Chorus"), rack.names(1));
        assertEquals(0, f.top.insertions);
    }

    @Test
    void aChainInsertIsPolledUntilItAppearsAndUnknownWhenItNeverDoes() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay");
        DeviceFixture.Rack rack = out[0];
        f.natives.insertDelay = 3;
        HostOperation late = f.submit(f.chains(), "devices.insert", insert(rack.chainRef(0), "bitwig", NATIVE));
        JsonObject appeared = f.finish(late);
        assertEquals("applied", appeared.get("outcome").getAsString(), "a device that appears after the call");
        assertEquals(List.of("Delay", "Inserted"), rack.names(0));

        f.natives.insertDelay = Integer.MAX_VALUE;
        HostOperation never = f.submit(
                f.chains(), "devices.insert", insert(rack.chainRef(0), "bitwig", NATIVE), f.host.tasks.after(5000));
        JsonObject unknown = f.finish(never);
        assertEquals("unknown", unknown.get("outcome").getAsString());
        assertEquals("not_observed", unknown.get("reason").getAsString());
        assertTrue(unknown.get("inserted").isJsonNull());
        assertEquals(List.of("Delay", "Inserted"), rack.names(0), "nothing is retried");
    }

    @Test
    void anInsertTheHostDoesNotKnowIsRefusedBeforeDispatch() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay");
        DeviceFixture.Rack rack = out[0];
        f.natives.unknownIds.add(NATIVE);
        HostOperation op = f.run(f.chains(), "devices.insert", insert(rack.chainRef(0), "bitwig", NATIVE));
        assertRpcError("invalid_target", op);
        assertFalse(op.dispatched());
        assertEquals(List.of("Delay"), rack.names(0));
    }

    @Test
    void aChainEditWhoseContextChangesAfterDispatchIsUnknown() {
        DeviceFixture top = abc();
        top.top.insertMode = "none";
        HostOperation rooted = top.submit(top.chains(), "devices.insert", insert(top.trackRef, "bitwig", NATIVE));
        top.host.next();
        assertFalse(rooted.result.isDone());
        top.bank.child("scrollPosition").emit(1);
        top.host.next();
        assertUnknown("target_changed", rooted);
        assertEquals(1, top.top.insertions);
    }

    @Test
    void aChainRefIsLocatedByItsLayerUuidSoEditsFollowAReorderedLayer() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];
        JsonObject pad = rack.chainRef(0);
        Collections.reverse(rack.node.chains);
        JsonObject result = finish(f, f.chains(), "devices.insert", insert(pad, "clap", "org.example.fx"));
        assertEquals(List.of("Delay", "Reverb", "Inserted"), rack.names(0), "the edit went to the Pad chain");
        assertEquals(List.of("Chorus"), rack.names(1));
        assertEquals(pad, result.getAsJsonObject("parent"));
        assertEquals(3, result.get("afterCount").getAsInt());
    }

    @Test
    void aDeviceStaysAddressableAfterItsNeighboursChange() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb", "Chorus");
        DeviceFixture.Rack rack = out[0];
        JsonObject delay = rack.deviceRef(0, 0), chorus = rack.deviceRef(0, 2);
        assertEquals(
                "applied",
                finish(f, f.chains(), "devices.delete", delete(delay))
                        .get("outcome")
                        .getAsString());
        RpcException shifted = assertRpcError("target_changed", f.run(f.chains(), "devices.delete", delete(delay)));
        assertEquals(Refs.device(rack.chainRef(0), 0, "Reverb"), shifted.current, "another device is at index 0 now");
        assertRpcError("target_not_found", f.run(f.chains(), "devices.delete", delete(chorus)));
        JsonObject moved =
                finish(f, f.chains(), "devices.move", move(Refs.device(rack.chainRef(0), 1, "Chorus"), "start"));
        assertEquals("applied", moved.get("outcome").getAsString(), "no reload is needed after an edit");
        assertEquals(List.of("Chorus", "Reverb"), rack.names(0));
    }

    @Test
    void aChainWhoseLayerIdIsAmbiguousIsNotEdited() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay");
        DeviceFixture.Rack rack = out[0];
        rack.chains.get(1).id = UUID.fromString(LAYER_A);
        assertRpcError("not_ready", f.run(f.chains(), "devices.insert", insert(rack.chainRef(0), "bitwig", NATIVE)));
        assertEquals(List.of("Delay"), rack.names(0));
    }

    @Test
    void slowRootInsertReplaceAndDuplicateObserveUntilDeadline() {
        DeviceFixture inserted = abc();
        inserted.top.insertMode = "none";
        HostOperation insertOp = inserted.submit(
                inserted.chains(),
                "devices.insert",
                insert(inserted.trackRef, "bitwig", NATIVE),
                inserted.host.tasks.after(5000));
        inserted.host.next();
        inserted.host.tasks.schedule(
                () -> inserted.top.render(List.of(
                        new String[] {"A", "audio-effect"},
                        new String[] {"B", "audio-effect"},
                        new String[] {"C", "audio-effect"},
                        new String[] {"Inserted", "audio-effect"})),
                1500);
        JsonObject insertResult = inserted.finish(insertOp);
        assertEquals("applied", insertResult.get("outcome").getAsString());
        assertEquals(inserted.device(3, "Inserted"), insertResult.getAsJsonObject("ref"));
        assertTrue(inserted.host.tasks.now() >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(inserted.host.tasks.now() < TimeUnit.MILLISECONDS.toNanos(5000));

        DeviceFixture replaced = abc();
        replaced.top.insertMode = "none";
        HostOperation replaceOp = replaced.submit(
                replaced.chains(),
                "devices.replace",
                replace(replaced.device(1, "B")),
                replaced.host.tasks.after(5000));
        replaced.host.next();
        replaced.host.tasks.schedule(
                () -> replaced.top.render(List.of(
                        new String[] {"A", "audio-effect"},
                        new String[] {"Warm Pad", "instrument"},
                        new String[] {"C", "audio-effect"})),
                1500);
        JsonObject replaceResult = replaced.finish(replaceOp);
        assertEquals("applied", replaceResult.get("outcome").getAsString());
        assertEquals(replaced.device(1, "Warm Pad"), replaceResult.getAsJsonObject("ref"));
        assertTrue(replaced.host.tasks.now() >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(replaced.host.tasks.now() < TimeUnit.MILLISECONDS.toNanos(5000));

        DeviceFixture duplicated = abc();
        duplicated.top.moveMode = "none";
        HostOperation duplicateOp = duplicated.submit(
                duplicated.chains(),
                "devices.duplicate",
                delete(duplicated.device(1, "B")),
                duplicated.host.tasks.after(5000));
        duplicated.host.next();
        duplicated.host.tasks.schedule(
                () -> duplicated.top.render(List.of(
                        new String[] {"A", "audio-effect"},
                        new String[] {"B", "audio-effect"},
                        new String[] {"B", "audio-effect"},
                        new String[] {"C", "audio-effect"})),
                1500);
        JsonObject duplicateResult = duplicated.finish(duplicateOp);
        assertEquals("applied", duplicateResult.get("outcome").getAsString());
        assertEquals(duplicated.device(2, "B"), duplicateResult.getAsJsonObject("ref"));
        assertTrue(duplicated.host.tasks.now() >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(duplicated.host.tasks.now() < TimeUnit.MILLISECONDS.toNanos(5000));
    }

    @Test
    void rootDeleteAndMoveKeepTheObserveWindow() {
        DeviceFixture deleted = abc();
        deleted.top.deleteMode = "none";
        HostOperation deleteOp = deleted.submit(
                deleted.chains(), "devices.delete", delete(deleted.device(1, "B")), deleted.host.tasks.after(5000));
        assertUnknown("not_observed", deleted.finishOrError(deleteOp));
        assertTrue(deleted.host.tasks.now() >= Scheduler.OBSERVE_WINDOW_NANOS);
        assertTrue(deleted.host.tasks.now() < TimeUnit.MILLISECONDS.toNanos(1500));

        DeviceFixture moved = abc();
        moved.top.moveMode = "none";
        HostOperation moveOp = moved.submit(
                moved.chains(),
                "devices.move",
                move(moved.device(0, "A"), after(moved.device(1, "B"))),
                moved.host.tasks.after(5000));
        assertUnknown("not_observed", moved.finishOrError(moveOp));
        assertTrue(moved.host.tasks.now() >= Scheduler.OBSERVE_WINDOW_NANOS);
        assertTrue(moved.host.tasks.now() < TimeUnit.MILLISECONDS.toNanos(1500));
    }

    @Test
    void slowNativeChainPlacementsObserveUntilDeadlineWhileDeleteAndMoveKeepObserveWindow() {
        DeviceFixture.Rack[] out = new DeviceFixture.Rack[1];
        DeviceFixture f = racks(out, "Delay", "Reverb");
        DeviceFixture.Rack rack = out[0];

        f.natives.insertDelay = 75;
        long start = f.host.tasks.now();
        JsonObject inserted = f.finish(f.submit(
                f.chains(), "devices.insert", insert(rack.chainRef(0), "bitwig", NATIVE), f.host.tasks.after(5000)));
        assertEquals("applied", inserted.get("outcome").getAsString());
        assertTrue(f.host.tasks.now() - start >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(f.host.tasks.now() - start < TimeUnit.MILLISECONDS.toNanos(5000));

        start = f.host.tasks.now();
        JsonObject duplicated = f.finish(
                f.submit(f.chains(), "devices.duplicate", delete(rack.deviceRef(0, 0)), f.host.tasks.after(5000)));
        assertEquals("applied", duplicated.get("outcome").getAsString());
        assertTrue(f.host.tasks.now() - start >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(f.host.tasks.now() - start < TimeUnit.MILLISECONDS.toNanos(5000));

        f.natives.insertDelay = 0;
        f.natives.ignoreEdits = true;
        start = f.host.tasks.now();
        HostOperation replaceOp =
                f.submit(f.chains(), "devices.replace", replace(rack.deviceRef(0, 0)), f.host.tasks.after(5000));
        f.host.next();
        f.host.tasks.schedule(() -> rack.chains.get(0).devices.set(0, FakeChains.device("Warm Pad")), 1500);
        JsonObject replaced = f.finish(replaceOp);
        assertEquals("applied", replaced.get("outcome").getAsString());
        assertTrue(f.host.tasks.now() - start >= TimeUnit.MILLISECONDS.toNanos(1500));
        assertTrue(f.host.tasks.now() - start < TimeUnit.MILLISECONDS.toNanos(5000));

        start = f.host.tasks.now();
        HostOperation deleteOp =
                f.submit(f.chains(), "devices.delete", delete(rack.deviceRef(0, 0)), f.host.tasks.after(5000));
        assertUnknown("not_observed", f.finishOrError(deleteOp));
        assertTrue(f.host.tasks.now() - start >= Scheduler.OBSERVE_WINDOW_NANOS);
        assertTrue(f.host.tasks.now() - start < TimeUnit.MILLISECONDS.toNanos(1500));

        start = f.host.tasks.now();
        HostOperation moveOp =
                f.submit(f.chains(), "devices.move", move(rack.deviceRef(0, 0), "end"), f.host.tasks.after(5000));
        assertUnknown("not_observed", f.finishOrError(moveOp));
        assertTrue(f.host.tasks.now() - start >= Scheduler.OBSERVE_WINDOW_NANOS);
        assertTrue(f.host.tasks.now() - start < TimeUnit.MILLISECONDS.toNanos(1500));
    }
}
