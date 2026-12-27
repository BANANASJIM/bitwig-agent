package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.LauncherStructureLock;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Consumer tests against API-shaped in-memory host proxies; never native-host evidence. */
public final class ClipEditTest {

    private static JsonObject loop(double length) {
        return obj("{\"length\":" + length + "}");
    }

    private static LauncherFake riff() {
        return LauncherFake.riff();
    }

    private static JsonObject arrangerRef(LauncherFake f, double start, String name) {
        return Refs.arrangerClip(f.track(), start, name);
    }

    private static LauncherFake lane() {
        LauncherFake f = new LauncherFake();
        f.lane.clips.add(new double[] {8, 4});
        f.lane.names.add("Verse");
        return f;
    }

    private static JsonObject set(LauncherFake f, Object... pairs) {
        JsonObject p = params("target", f.clip(0));
        for (int i = 0; i < pairs.length; i += 2) p.add((String) pairs[i], toJson(pairs[i + 1]));
        return p;
    }

    private static String outcomeOf(JsonObject result, String field) {
        return result.getAsJsonObject("fields")
                .getAsJsonObject(field)
                .get("outcome")
                .getAsString();
    }

    private static String reasonOf(JsonObject result, String field) {
        return result.getAsJsonObject("fields")
                .getAsJsonObject(field)
                .get("reason")
                .getAsString();
    }

    private static HostOperation run(LauncherFake f, String method, JsonObject p) {
        return f.startAndDrain(method, p);
    }

    // ---- request rules ----

    @Test
    void invalidClipEditsAreRefusedBeforeAnythingIsScheduled() {
        LauncherFake f = riff();
        JsonObject ref = f.clip(0);
        for (JsonObject bad : List.of(
                params("target", ref),
                params("target", ref, "name", ""),
                params("target", ref, "name", "a".repeat(129)),
                params("target", ref, "color", "ff0000"),
                params("target", ref, "color", "#ff00"),
                params("target", ref, "color", "#gg0000"),
                params("target", ref, "loop", loop(0)),
                params("target", ref, "loop", loop(4097)),
                params("target", ref, "nextAction", "random"),
                params("target", ref, "nextActionLoopCount", 65),
                params("target", ref, "nextActionDelay", -1),
                params("target", ref, "launchMode", ""),
                params("target", ref, "launchQuantization", 1),
                params("target", ref, "useLoopStartAsQuantizationReference", "yes"),
                params("target", ref, "seed", 0),
                params("target", ref, "seed", 2147483648L),
                params("target", ref, "seed", -2147483649L),
                params("target", ref, "seed", 1.5),
                params("target", ref, "seed", "42"),
                params("target", ref, "seed", true),
                params("target", ref, "force", true))) assertRpcError("invalid_params", f.start("clips.set", bad));
        for (String[] ok : List.of(new String[] {"name", "a".repeat(128)}, new String[] {"color", "#aB09fF"})) {
            LauncherFake fresh = riff();
            HostOperation op = fresh.start("clips.set", params("target", fresh.clip(0), ok[0], ok[1]));
            assertFalse(op.result.isCompletedExceptionally(), ok[0]);
        }
        for (double length : new double[] {4096, 1.0 / 128}) {
            LauncherFake fresh = riff();
            HostOperation op = fresh.start("clips.set", params("target", fresh.clip(0), "loop", loop(length)));
            assertFalse(op.result.isCompletedExceptionally(), "loop " + length);
        }
        assertRpcError("invalid_params", f.start("clips.transpose", params("target", ref, "semitones", 0)));
        assertRpcError("invalid_params", f.start("clips.transpose", params("target", ref, "semitones", 49)));
        assertRpcError("invalid_params", f.start("clips.transpose", params("target", ref, "semitones", -49)));
        assertRpcError("invalid_params", f.start("clips.quantize", params("target", ref, "amount", 0)));
        assertRpcError("invalid_params", f.start("clips.quantize", params("target", ref, "amount", 1.01)));
        assertRpcError(
                "invalid_params",
                f.start("clips.transform", params("targets", new JsonArray(), "op", "doubleContent")));
        assertRpcError(
                "invalid_params",
                f.start("clips.transform", params("targets", JsonParser.parseString("[" + ref + "]"), "op", "bogus")));
        JsonArray many = new JsonArray();
        for (int i = 0; i < 1025; i++) many.add(ref);
        assertRpcError("invalid_params", f.start("clips.transform", params("targets", many, "op", "doubleContent")));
    }

    @Test
    void aFieldTheClipKindDoesNotTakeIsUnsupportedScope() {
        LauncherFake f = lane();
        JsonObject launcherRef = f.clip(0);
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", launcherRef, "length", 8)));
        JsonObject arranger = arrangerRef(f, 8, "Verse");
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", launcherRef, "loopEnabled", true)));
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", launcherRef, "muted", true)));
        assertRpcError(
                "unsupported_scope",
                f.start("clips.set", params("target", launcherRef, "loop", obj("{\"start\":1,\"length\":4}"))));
        assertRpcError(
                "unsupported_scope",
                f.start(
                        "clips.set",
                        params("target", arranger, "name", "X", "expect", obj("{\"loop\":{\"length\":4}}"))));
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", arranger, "color", "#ff8800")));
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", arranger, "nextAction", "stop")));
        assertRpcError("unsupported_scope", f.start("clips.set", params("target", arranger, "launchMode", "gate")));
        assertRpcError(
                "unsupported_scope",
                f.start("clips.set", params("target", arranger, "useLoopStartAsQuantizationReference", true)));
        assertRpcError(
                "unsupported_scope", f.start("clips.move", params("target", launcherRef, "to", obj("{\"start\":4}"))));
        assertEquals(0, f.lane.edited, "nothing reached the arranger lane");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void anArrangerTimingStepAfterTheLengthReportsItsOwnFailureOnItsFields() {
        LauncherFake f = lane();
        f.arranger.add(8, 4, "Verse");
        f.arranger.follow = false;
        JsonObject out =
                f.call("clips.set", params("target", arrangerRef(f, 8, "Verse"), "length", 6, "loopEnabled", false));
        assertEquals("not_applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("applied", outcomeOf(out, "length"));
        assertEquals(
                "not_ready",
                out.getAsJsonObject("fields")
                        .getAsJsonObject("loopEnabled")
                        .get("reason")
                        .getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(6, f.lane.clips.get(0)[1]);
    }

    // ---- name, color, loop on a launcher clip ----

    @Test
    void aWrongClipNameIsStaleBeforeTheCursorMovesOrAnythingIsWritten() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject wrong = Refs.launcherClip(f.track(), f.scene(0), "Wrong");
        RpcException error = assertRpcError(
                "target_changed", f.startAndDrain("clips.set", params("target", wrong, "name", "Verse")));
        assertEquals("Riff", error.current.get("name").getAsString(), "current names what sits there now");
        assertEquals(0, f.nameWrites);
        assertEquals(5, f.selected, "the cursor did not move");
        HostOperation gone = run(f, "clips.set", params("target", f.clip(3), "name", "Verse"));
        assertRpcError("target_not_found", gone);
        assertEquals(5, f.selected);
    }

    @Test
    void aRenameIsVerifiedByReadbackAndTheRefCarriesTheNewName() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.set", set(f, "name", "Verse"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(r, "name"));
        assertEquals("Verse", f.slots[0].name);
        assertEquals(1, f.nameWrites);
        assertEquals("Verse", r.getAsJsonObject("ref").get("name").getAsString());
        assertEquals(f.clip(0), r.getAsJsonObject("ref"));
        assertTrue(f.services.holds.list().isEmpty(), "a rename does not quarantine");

        f = riff();
        r = f.call("clips.set", set(f, "name", "Riff"));
        assertEquals("already_matched", r.get("outcome").getAsString());
        assertEquals("already_matched", outcomeOf(r, "name"));
        assertEquals(0, f.nameWrites, "a matching name is not rewritten");

        f = riff();
        f.applyName = false;
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "name", "Verse")));
        assertEquals("readback_mismatch", reasonOf(r, "name"));
        assertEquals(
                "Riff",
                r.getAsJsonObject("fields")
                        .getAsJsonObject("name")
                        .get("observed")
                        .getAsString());
        assertTrue(f.services.holds.list().isEmpty(), "an idempotent rename leaves no hold");
    }

    @Test
    void aLoopResizeMovesThePlayStopAndEachStepIsReadBack() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.set", set(f, "loop", loop(8)));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(r, "loop"));
        assertEquals(8, f.slots[0].length);
        assertEquals(8, f.slots[0].playStop);

        f = riff();
        r = f.call("clips.set", set(f, "loop", loop(4)));
        assertEquals("already_matched", r.get("outcome").getAsString());
        assertEquals(0, f.loopSets, "the same length is not rewritten");

        f = riff();
        f.applyLoop = false;
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "loop", loop(8))));
        assertEquals("readback_mismatch", reasonOf(r, "loop"));

        f = riff();
        f.applyStop = false;
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "loop", loop(8))));
        assertEquals("unknown", outcomeOf(r, "loop"));
    }

    @Test
    void shuffleAndAccentAreWrittenOnTheCursorClipAndReadBack() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject r = f.call("clips.set", set(f, "shuffle", false, "accent", 0.25));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(r, "shuffle"));
        assertEquals("applied", outcomeOf(r, "accent"));
        assertEquals(0, f.selected, "the clip was selected on the cursor");
        assertEquals(false, f.shuffle.data);
        assertEquals(0.25, f.accent.data);
        r = f.call("clips.set", set(f, "shuffle", false, "accent", 0.25));
        assertEquals("already_matched", r.get("outcome").getAsString());
        assertEquals(2, f.shuffle.writes + f.accent.writes, "matching values are not rewritten");
    }

    @Test
    void aColorIsVerifiedByReadbackAndAnUnreadColorIsUnknown() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.set", set(f, "color", "#ff8800"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(1, f.colorSets);
        assertEquals("applied", outcomeOf(r, "color"));
        r = f.call("clips.set", set(f, "color", "#ff8800"));
        assertEquals("already_matched", r.get("outcome").getAsString());
        assertEquals(1, f.colorSets, "a matching color is not rewritten");

        f = riff();
        f.applyColor = false;
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "color", "#ff8800")));
        assertEquals(
                "#000000",
                r.getAsJsonObject("fields")
                        .getAsJsonObject("color")
                        .get("observed")
                        .getAsString());
    }

    @Test
    void aColorStoredOneStepOffIsAppliedAndAFurtherSnapIsUnknown() {
        // Native 6.1.7: #ff8800 is stored as #fe8800, #000000 as #515151.
        LauncherFake f = riff();
        f.storedColor = new float[] {254 / 255f, 136 / 255f, 0f};
        JsonObject r = f.call("clips.set", set(f, "color", "#ff8800"));
        assertEquals("applied", outcomeOf(r, "color"));
        assertEquals(
                "#fe8800",
                r.getAsJsonObject("fields")
                        .getAsJsonObject("color")
                        .get("observed")
                        .getAsString(),
                "the stored color is reported");
        r = f.call("clips.set", set(f, "color", "#ff8800"));
        assertEquals("already_matched", outcomeOf(r, "color"));
        assertEquals(1, f.colorSets);

        f = riff();
        f.storedColor = new float[] {81 / 255f, 81 / 255f, 81 / 255f};
        f.color = new float[] {1f, 1f, 1f};
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "color", "#000000")));
        assertEquals(
                "#515151",
                r.getAsJsonObject("fields")
                        .getAsJsonObject("color")
                        .get("observed")
                        .getAsString());
    }

    @Test
    void aClipThatLeftTheSlotMidWriteIsUnknown() {
        LauncherFake f = riff();
        f.slots[1].content = true;
        f.onSetName = () -> f.selected = 1;
        f.applyName = false;
        HostOperation op = f.startAndDrain("clips.set", set(f, "name", "Verse"));
        assertTrue(op.result.isDone());
        JsonObject result = op.result.join();
        assertEquals("unknown", result.get("outcome").getAsString(), result.toString());
    }

    // ---- launch fields ----

    @Test
    void launchFieldsAreWrittenAndEachReadBackFromItsOwnObserver() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject r =
                f.call("clips.set", set(f, "launchQuantization", "1/4", "useLoopStartAsQuantizationReference", true));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("1/4", f.launchQuant);
        assertTrue(f.useLoopStart);
        assertEquals(2, f.launchSets);
        assertEquals(0, f.selected, "the clip was selected on the cursor");
        assertEquals("applied", outcomeOf(r, "launchQuantization"));
        assertEquals("applied", outcomeOf(r, "useLoopStartAsQuantizationReference"));
        JsonObject options = r.getAsJsonObject("options");
        assertEquals(3, options.getAsJsonArray("launchMode").size(), "options come from the host's own enum");
        assertEquals(3, options.getAsJsonArray("launchQuantization").size());
        assertTrue(f.services.holds.list().isEmpty(), "absolute setters do not quarantine");
    }

    @Test
    void onlyDifferingLaunchFieldsAreWritten() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.set", set(f, "launchMode", "gate", "launchQuantization", "default"));
        assertEquals(1, f.launchSets);
        assertEquals("applied", outcomeOf(r, "launchMode"));
        assertEquals("already_matched", outcomeOf(r, "launchQuantization"));
        assertEquals("applied", r.get("outcome").getAsString());

        f = riff();
        r = f.call("clips.set", set(f, "launchMode", "from_group", "launchQuantization", "default"));
        assertEquals("already_matched", r.get("outcome").getAsString());
        assertEquals(0, f.launchSets);
    }

    @Test
    void aLaunchWriteWithoutItsObserverIsNotObservedAndAnUnreadOneIsUnknown() {
        LauncherFake f = riff();
        f.emitLaunch = false;
        JsonObject r = assertUnknown("not_observed", f.startAndDrain("clips.set", set(f, "launchMode", "gate")));
        assertEquals("gate", f.launchMode);
        assertEquals("not_observed", reasonOf(r, "launchMode"));

        f = riff();
        f.applyLaunch = false;
        r = assertUnknown("readback_mismatch", f.startAndDrain("clips.set", set(f, "launchMode", "gate")));
        assertEquals("readback_mismatch", reasonOf(r, "launchMode"));
    }

    @Test
    void anOptionTheHostDoesNotListIsRefusedBeforeTheSelectionMoves() {
        LauncherFake f = riff();
        f.selected = 5;
        RpcException error =
                assertRpcError("invalid_params", f.startAndDrain("clips.set", set(f, "launchMode", "bogus")));
        assertTrue(error.getMessage().contains("launchMode"), error.getMessage());
        assertEquals(0, f.launchSets);
        assertEquals(5, f.selected, "refused before selecting or writing");
        assertRpcError("invalid_params", f.startAndDrain("clips.set", set(f, "launchQuantization", "1/3")));
        assertEquals(5, f.selected);
    }

    @Test
    void aRecordingTransportBlocksLaunchAndNextActionWrites() {
        LauncherFake f = new LauncherFake(true, true, false);
        f.slots[0].content = true;
        f.slots[0].name = "Riff";
        assertRpcError("unsafe_state", f.startAndDrain("clips.set", set(f, "launchMode", "gate")));
        assertEquals(0, f.launchSets);
        assertRpcError("unsafe_state", f.startAndDrain("clips.set", set(f, "nextAction", "stop")));
        assertEquals(0, f.settings.calls, "refused before native access");
        JsonObject renamed = f.call("clips.set", set(f, "name", "Verse"));
        assertEquals("applied", renamed.get("outcome").getAsString(), "a rename needs no stopped transport");
    }

    @Test
    void seedIsWrittenAndReadBackOnLauncherClipsWithoutCursorSelection() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject fixed = f.call("clips.set", set(f, "seed", 42));
        assertEquals("applied", fixed.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(fixed, "seed"));
        assertEquals(5, f.selected);
        assertEquals(1, f.settings.writes);
        JsonObject read = f.call("clips.get", params("target", f.clip(0)));
        assertEquals(42, read.get("seed").getAsInt());

        JsonObject same = f.call("clips.set", set(f, "seed", 42));
        assertEquals("already_matched", same.get("outcome").getAsString());
        assertEquals(1, f.settings.writes);

        JsonObject negative = f.call("clips.set", set(f, "seed", Integer.MIN_VALUE));
        assertEquals("applied", negative.get("outcome").getAsString());
        assertEquals(
                Integer.MIN_VALUE,
                f.call("clips.get", params("target", f.clip(0))).get("seed").getAsInt());

        JsonObject resetParams = params("target", f.clip(0));
        resetParams.add("seed", JsonNull.INSTANCE);
        JsonObject cleared = f.call("clips.set", resetParams);
        assertEquals("applied", cleared.get("outcome").getAsString());
        assertTrue(f.call("clips.get", params("target", f.clip(0))).get("seed").isJsonNull());

        JsonObject alreadyRandom = f.call("clips.set", resetParams);
        assertEquals("already_matched", alreadyRandom.get("outcome").getAsString());

        f.base.transport.live("isPlaying", () -> true);
        f.base.transport.child("isPlaying").emit(true);
        assertRpcError("unsafe_state", f.startAndDrain("clips.set", set(f, "seed", 7)));
    }

    // ---- Next Action, native settings ----

    private static JsonObject nextAction(LauncherFake f) {
        return set(f, "nextAction", "play_next", "nextActionLoopCount", 1);
    }

    @Test
    void aNextActionWriteIsReadBackAndReadsDoNotWrite() {
        LauncherFake f = riff();
        JsonObject written = f.call("clips.set", nextAction(f));
        assertEquals("applied", written.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(written, "nextAction"));
        assertEquals("applied", outcomeOf(written, "nextActionLoopCount"));
        assertEquals(2, f.settings.writes);
        assertEquals(0, f.selected);
        assertEquals(0, f.nameWrites);

        JsonObject read = f.call("clips.get", params("target", f.clip(0)));
        assertEquals("play_next", read.get("nextAction").getAsString());
        assertEquals(2, f.settings.writes, "a read does not write");
        assertFalse(read.has("outcome"), "a read carries no outcome");

        JsonObject again = f.call("clips.set", nextAction(f));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals(2, f.settings.writes, "matching fields are not rewritten");
    }

    @Test
    void aWrongNameIsRefusedBeforeNativeAccess() {
        LauncherFake f = riff();
        JsonObject wrong = Refs.launcherClip(f.track(), f.scene(0), "Wrong");
        assertRpcError("target_changed", f.startAndDrain("clips.set", params("target", wrong, "nextAction", "stop")));
        assertEquals(0, f.settings.calls);
    }

    @Test
    void anUnknownNextActionWriteStaysQuarantinedWhileReadsAreAllowed() {
        LauncherFake f = riff();
        f.settings.failWrite = true;
        assertUnknown("internal", f.startAndDrain("clips.set", nextAction(f)));
        assertEquals(1, f.settings.writes);
        RpcException blocked = assertRpcError("unresolved", f.startAndDrain("clips.set", nextAction(f)));
        assertTrue(blocked.next.contains("ack " + LauncherStructureLock.SETTINGS), blocked.next);
        f.call("clips.get", params("target", f.clip(0)));
        assertEquals(1, f.settings.writes, "no retry; reads are allowed");
        assertEquals(1, f.services.holds.list().size());
    }

    @Test
    void aCancelledOperationDoesNotWrite() {
        LauncherFake f = riff();
        HostOperation op = new HostOperation(f.tasks.after(2000));
        op.result.completeExceptionally(new RuntimeException("cancel"));
        f.start(op, "clips.set", nextAction(f));
        assertEquals(0, f.settings.writes);
        assertEquals(0, f.settings.calls);
    }

    @Test
    void aPlayingTransportBlocksTheNextActionWrite() {
        LauncherFake f = riff();
        f.base.transport.live("isPlaying", () -> true);
        f.base.transport.child("isPlaying").emit(true);
        assertRpcError("unsafe_state", f.startAndDrain("clips.set", nextAction(f)));
        assertEquals(0, f.settings.calls, "playback blocks the settings write");
    }

    @Test
    void aPendingSettingsOperationMakesSettingsAccessBusy() {
        LauncherFake f = riff();
        f.services.holds.inFlight(LauncherStructureLock.SETTINGS_PENDING, "pending");
        assertRpcError("busy", f.startAndDrain("clips.set", nextAction(f)));
        assertRpcError("busy", f.startAndDrain("clips.get", params("target", f.clip(0))));
        f.services.holds.release(LauncherStructureLock.SETTINGS_PENDING);
        assertEquals(
                "applied", f.call("clips.set", nextAction(f)).get("outcome").getAsString());
    }

    @Test
    void withoutTheNativeSettingsAccessANextActionWriteIsRefused() {
        LauncherFake f = riff();
        ClipModule bare = f.services.clips(null, f.lane);
        for (String method : bare.methods()) f.modules.put(method, bare);
        assertRpcError("host_mismatch", f.startAndDrain("clips.set", nextAction(f)));
        assertEquals(0, f.settings.calls);
    }

    // ---- mixed fields ----

    @Test
    void mixedFieldsRunNextActionThenLaunchThenClip() {
        LauncherFake f = riff();
        JsonObject r = f.call(
                "clips.set",
                set(
                        f,
                        "color",
                        "#ff8800",
                        "name",
                        "Verse",
                        "loop",
                        loop(8),
                        "launchMode",
                        "gate",
                        "seed",
                        99,
                        "nextAction",
                        "stop"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(
                List.of("nextAction", "seed", "launchMode", "name", "color", "loop"),
                List.copyOf(r.getAsJsonObject("fields").keySet()));
        assertEquals("Verse", f.slots[0].name);
        assertEquals(8, f.slots[0].length);
        assertEquals("gate", f.launchMode);
        assertEquals("Verse", r.getAsJsonObject("ref").get("name").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void theFirstFieldThatDoesNotSucceedStopsTheRest() {
        LauncherFake f = riff();
        f.applyLaunch = false;
        JsonObject r = f.call(
                "clips.set",
                set(
                        f,
                        "name",
                        "Verse",
                        "color",
                        "#ff8800",
                        "loop",
                        loop(8),
                        "launchMode",
                        "gate",
                        "nextAction",
                        "stop"));
        assertEquals("unknown", r.get("outcome").getAsString(), "the worst outcome of the fields");
        assertEquals("readback_mismatch", r.get("reason").getAsString(), "the reason of the failing field");
        assertEquals("applied", outcomeOf(r, "nextAction"));
        assertEquals("unknown", outcomeOf(r, "launchMode"));
        for (String key : List.of("name", "color", "loop")) {
            assertEquals("not_applied", outcomeOf(r, key));
            assertEquals("not_reached", reasonOf(r, key));
        }
        assertEquals("Riff", f.slots[0].name);
        assertEquals(0, f.nameWrites + f.colorSets + f.loopSets, "nothing after the failing field was written");
        assertTrue(f.services.holds.list().isEmpty(), "the settled next action write released its hold");
    }

    @Test
    void aFailingFieldInTheClipStageStopsTheLaterOnes() {
        LauncherFake f = riff();
        f.applyName = false;
        JsonObject r =
                f.call("clips.set", set(f, "name", "Verse", "color", "#ff8800", "loop", loop(8), "nextAction", "stop"));
        assertEquals("unknown", r.get("outcome").getAsString());
        assertEquals("readback_mismatch", r.get("reason").getAsString());
        assertEquals("applied", outcomeOf(r, "nextAction"));
        assertEquals("not_reached", reasonOf(r, "color"));
        assertEquals("not_reached", reasonOf(r, "loop"));
        assertEquals(0, f.colorSets + f.loopSets);
    }

    @Test
    void anUnknownNextActionWriteStopsBeforeLaunchAndClipFieldsAndKeepsItsHold() {
        LauncherFake f = riff();
        f.settings.failWrite = true;
        assertUnknown(
                "internal",
                f.startAndDrain("clips.set", set(f, "launchMode", "gate", "name", "Verse", "nextAction", "stop")));
        assertEquals(0, f.launchSets + f.nameWrites, "later paths did not run");
        assertEquals(1, f.services.holds.list().size(), "the unresolved settings hold stays");
        assertEquals(LauncherStructureLock.SETTINGS, f.services.holds.list().get(0).id);
    }

    // ---- expect ----

    @Test
    void anExpectThatMatchesLetsTheWriteThrough() {
        LauncherFake f = riff();
        JsonObject r = f.call(
                "clips.set", set(f, "name", "Verse", "expect", obj("{\"name\":\"Riff\",\"loop\":{\"length\":4}}")));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("Verse", f.slots[0].name);

        f = riff();
        f.call("clips.set", nextAction(f));
        r = f.call(
                "clips.set",
                set(f, "loop", loop(8), "expect", obj("{\"nextAction\":\"play_next\",\"nextActionLoopCount\":1}")));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(8, f.slots[0].length);
    }

    @Test
    void anExpectMismatchIsStaleWithTheObservedValuesAndNothingIsWritten() {
        LauncherFake f = riff();
        f.selected = 5;
        RpcException error = assertRpcError(
                "target_changed",
                f.startAndDrain("clips.set", set(f, "name", "Verse", "expect", obj("{\"name\":\"Other\"}"))));
        assertEquals("Riff", error.observed.get("name").getAsString());
        assertEquals(0, f.nameWrites);
        assertEquals(5, f.selected);

        error = assertRpcError(
                "target_changed",
                f.startAndDrain("clips.set", set(f, "name", "Verse", "expect", obj("{\"loop\":{\"length\":8}}"))));
        assertEquals(
                4.0,
                error.observed.getAsJsonObject("loop").get("length").getAsDouble(),
                "the loop length is read natively without selecting");
        assertEquals(5, f.selected);

        f.call("clips.set", nextAction(f));
        int writes = f.settings.writes;
        error = assertRpcError(
                "target_changed",
                f.startAndDrain("clips.set", set(f, "nextAction", "stop", "expect", obj("{\"nextAction\":\"stop\"}"))));
        assertEquals("play_next", error.observed.get("nextAction").getAsString());
        assertEquals(writes, f.settings.writes, "nothing was written");
        assertEquals(5, f.selected);
        assertEquals(0, f.nameWrites);
    }

    // ---- arranger clips ----

    @Test
    void anArrangerClipIsResizedThenRenamedAndTheRefCarriesTheNewName() {
        LauncherFake f = lane();
        JsonObject r =
                f.call("clips.set", params("target", arrangerRef(f, 8, "Verse"), "length", 16, "name", "Chorus"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(r, "length"));
        assertEquals("applied", outcomeOf(r, "name"));
        assertEquals(16, f.lane.clips.get(0)[1]);
        assertEquals("Chorus", f.lane.names.get(0));
        assertEquals(arrangerRef(f, 8, "Chorus"), r.getAsJsonObject("ref"));
        assertEquals(2, f.lane.edited);

        JsonObject renamed = f.call("clips.set", params("target", r.get("ref"), "name", "Bridge"));
        assertEquals(arrangerRef(f, 8, "Bridge"), renamed.getAsJsonObject("ref"));
        assertEquals(
                List.of("name"), List.copyOf(renamed.getAsJsonObject("fields").keySet()));
    }

    @Test
    void anArrangerClipSeedIsSetRenamedAndResetToRandom() {
        LauncherFake f = lane();
        JsonObject ref = arrangerRef(f, 8, "Verse");
        assertRpcError("invalid_params", f.start("clips.set", params("target", ref, "seed", 0)));

        JsonObject combined = f.call("clips.set", params("target", ref, "name", "Chorus", "seed", -12345));
        assertEquals("applied", combined.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(combined, "name"));
        assertEquals("applied", outcomeOf(combined, "seed"));
        assertEquals(-12345, f.lane.seeds.get(0).getAsInt());
        JsonObject nextRef = combined.getAsJsonObject("ref");
        assertEquals(arrangerRef(f, 8, "Chorus"), nextRef);

        JsonObject same = f.call("clips.set", params("target", nextRef, "seed", -12345));
        assertEquals("already_matched", same.get("outcome").getAsString());
        assertEquals("already_matched", outcomeOf(same, "seed"));

        JsonObject reset = params("target", nextRef);
        reset.add("seed", JsonNull.INSTANCE);
        JsonObject cleared = f.call("clips.set", reset);
        assertEquals("applied", cleared.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(cleared, "seed"));
        assertTrue(f.lane.seeds.get(0).isJsonNull());
    }

    @Test
    void anArrangerSetOnAWrongNameIsStaleAndNothingIsWritten() {
        LauncherFake f = lane();
        RpcException error = assertRpcError(
                "target_changed",
                f.startAndDrain("clips.set", params("target", arrangerRef(f, 8, "Wrong"), "length", 16)));
        assertEquals("Verse", error.current.get("name").getAsString());
        assertEquals(4, f.lane.clips.get(0)[1]);
        assertRpcError(
                "target_not_found",
                f.startAndDrain("clips.set", params("target", arrangerRef(f, 40, "Verse"), "length", 16)));
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void anArrangerClipIsMovedOnItsOwnTrack() {
        LauncherFake f = lane();
        JsonObject r = f.call("clips.move", params("target", arrangerRef(f, 8, "Verse"), "to", obj("{\"start\":32}")));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(32, f.lane.clips.get(0)[0]);
        assertEquals(4, f.lane.clips.get(0)[1], "the length is kept");
        assertEquals(arrangerRef(f, 32, "Verse"), r.getAsJsonObject("ref"));

        RpcException error = assertRpcError(
                "target_changed",
                f.startAndDrain(
                        "clips.move", params("target", arrangerRef(f, 32, "Wrong"), "to", obj("{\"start\":0}"))));
        assertEquals("Verse", error.current.get("name").getAsString());
        assertEquals(32, f.lane.clips.get(0)[0], "a stale move writes nothing");
    }

    // ---- note-content edits ----

    @Test
    void transposeShiftsTheCellsAndReportsWhatWasCompared() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject r = f.call("clips.transpose", params("target", f.clip(0), "semitones", 2));
        JsonObject c = r.getAsJsonObject("compared");
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(1, f.transposes);
        assertNotNull(f.at(0, 0, 0, 62));
        assertNull(f.at(0, 0, 0, 60));
        assertEquals(3, c.get("notesBefore").getAsInt());
        assertEquals(3, c.get("notesAfter").getAsInt());
        assertEquals(60, c.get("pitchMinBefore").getAsInt());
        assertEquals(62, c.get("pitchMinAfter").getAsInt());
        assertEquals(69, c.get("pitchMaxAfter").getAsInt());
        assertEquals(f.clip(0), r.getAsJsonObject("ref"));
        assertTrue(f.services.holds.list().isEmpty(), "an observed transpose releases its mutation");
        assertEquals(0, f.selected, "the clip was selected on the cursor");
    }

    @Test
    void transposeMovesAndVerifiesEveryChannel() {
        // Native 6.1.7: a launcher transpose moved the notes of channels 0, 1 and 3 alike.
        LauncherFake f = riff();
        f.put(0, 1, 2, 70, 90, 1);
        JsonObject r = f.call("clips.transpose", params("target", f.clip(0), "semitones", -3));
        assertEquals("applied", r.get("outcome").getAsString());
        assertNotNull(f.at(0, 1, 2, 67));
        assertEquals(4, r.getAsJsonObject("compared").get("notesBefore").getAsInt());
        assertEquals(70 - 3, r.getAsJsonObject("compared").get("pitchMaxAfter").getAsInt());

        LauncherFake only = new LauncherFake();
        only.slots[0].content = true;
        only.slots[0].name = "Bass";
        only.put(0, 2, 0, 40, 100, 1);
        r = only.call("clips.transpose", params("target", only.clip(0), "semitones", 5));
        assertEquals("applied", r.get("outcome").getAsString(), "a clip without channel-0 notes is verified too");
        assertNotNull(only.at(0, 2, 0, 45));

        f = riff();
        f.put(0, 5, 2, 126, 90, 1);
        assertRpcError("invalid_params", run(f, "clips.transpose", params("target", f.clip(0), "semitones", 2)));
        assertEquals(0, f.transposes, "a note of any channel leaving 0..127 is refused");
    }

    @Test
    void transposeRefusalsChangeNothing() {
        LauncherFake f = riff();
        f.put(0, 0, 2, 120, 90, 2);
        assertRpcError("invalid_params", run(f, "clips.transpose", params("target", f.clip(0), "semitones", 12)));
        assertEquals(0, f.transposes);
        assertTrue(f.services.holds.list().isEmpty());

        LauncherFake empty = new LauncherFake();
        empty.slots[0].content = true;
        empty.slots[0].name = "Riff";
        assertRpcError("no_notes", run(empty, "clips.transpose", params("target", empty.clip(0), "semitones", 2)));

        f = riff();
        f.slots[0].length = 64;
        assertRpcError("unverifiable_clip", run(f, "clips.transpose", params("target", f.clip(0), "semitones", 2)));
        assertEquals(0, f.transposes, "an unverifiable clip is refused before dispatch");

        f = riff();
        f.unreadableFromStep = 0;
        assertRpcError("not_ready", run(f, "clips.transpose", params("target", f.clip(0), "semitones", 2)));
        assertEquals(0, f.transposes);

        f = riff();
        assertRpcError(
                "target_changed",
                run(
                        f,
                        "clips.quantize",
                        params("target", Refs.launcherClip(f.track(), f.scene(0), "Wrong"), "amount", 1)));
        assertRpcError("target_not_found", run(f, "clips.transpose", params("target", f.clip(2), "semitones", 2)));
    }

    @Test
    void anUnobservedTransposeHoldsTheSlot() {
        LauncherFake f = riff();
        f.applyClipOp = false;
        assertUnknown("not_observed", run(f, "clips.transpose", params("target", f.clip(0), "semitones", 2)));
        assertEquals(1, f.transposes);
        assertEquals(1, f.services.holds.list().size(), "the unresolved mutation is listed");
        RpcException held = assertRpcError("unresolved", run(f, "clips.set", set(f, "name", "Verse")));
        assertTrue(held.getMessage().contains("clips.transpose"), held.getMessage());
        assertTrue(held.next.contains("ack " + LauncherStructureLock.MUTATION), held.next);
        assertRpcError("unresolved", run(f, "clips.quantize", params("target", f.clip(0), "amount", 1)));
        assertRpcError(
                "unresolved",
                run(
                        f,
                        "clips.transform",
                        params("targets", JsonParser.parseString("[" + f.clip(0) + "]"), "op", "doubleContent")));
        assertEquals(1, f.transposes, "no retry");
        assertEquals(0, f.nameWrites);
        assertEquals(0, f.quantizes);
    }

    @Test
    void quantizeIsObservedByMovedCellsWithCountAndPitchesKept() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.quantize", params("target", f.clip(0), "amount", 1));
        JsonObject c = r.getAsJsonObject("compared");
        assertEquals("applied", r.get("outcome").getAsString());
        assertNotNull(f.at(0, 0, .5, 67));
        assertEquals(1, f.quantizes);
        assertEquals(3, c.get("notesBefore").getAsInt());
        assertEquals(3, c.get("notesAfter").getAsInt());
    }

    @Test
    void anUnobservedPartialQuantizeAndAChangedCountHoldTheSlot() {
        LauncherFake f = riff();
        f.quantizeMoves = false;
        assertUnknown("not_observed", run(f, "clips.quantize", params("target", f.clip(0), "amount", 0.5)));
        assertEquals(1, f.services.holds.list().size());

        f = riff();
        f.put(0, 0, .875, 64, 80, .125); // quantizes onto 64@1: two onsets in one cell
        assertUnknown("readback_mismatch", run(f, "clips.quantize", params("target", f.clip(0), "amount", 1)));
        assertEquals(1, f.services.holds.list().size(), "a changed onset count is unknown and holds");
    }

    @Test
    void quantizeAmountOneWithNoMovementIsIdempotentUnknownWithoutAHold() {
        LauncherFake f = riff();
        f.quantizeMoves = false;
        JsonObject r = f.call("clips.quantize", params("target", f.clip(0), "amount", 1));
        assertEquals("unknown", r.get("outcome").getAsString());
        assertEquals("not_observed", r.get("reason").getAsString());
        assertEquals("notes.get " + params("target", f.clip(0)), r.get("next").getAsString());
        assertTrue(r.get("note").getAsString().contains("exact"));
        assertTrue(f.services.holds.list().isEmpty(), "idempotent, so no hold");
        assertEquals(1, f.quantizes);
    }

    @Test
    void quantizeRefusesAClipItCannotVerify() {
        LauncherFake f = riff();
        f.slots[0].length = 64;
        assertRpcError("unverifiable_clip", run(f, "clips.quantize", params("target", f.clip(0), "amount", 1)));
        LauncherFake empty = new LauncherFake();
        empty.slots[0].content = true;
        empty.slots[0].name = "Riff";
        assertRpcError("no_notes", run(empty, "clips.quantize", params("target", empty.clip(0), "amount", 1)));
        assertEquals(0, f.quantizes + empty.quantizes);
    }

    @Test
    void doubleContentIsVerifiedByTheDoubledLoop() {
        LauncherFake f = riff();
        JsonObject r = f.call("clips.transform", params("targets", clips(f, 0), "op", "doubleContent"));
        assertEquals("applied", r.get("outcome").getAsString());
        JsonObject entry = r.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString());
        assertEquals(8, f.slots[0].length);
        assertEquals(
                8, entry.getAsJsonObject("compared").get("loopLengthBeatsAfter").getAsDouble());
        assertEquals(f.clip(0), entry.getAsJsonObject("ref"));
        assertTrue(f.services.holds.list().isEmpty());

        f = riff();
        f.applyClipOp = false;
        r = f.call("clips.transform", params("targets", clips(f, 0), "op", "doubleContent"));
        assertEquals("unknown", r.get("outcome").getAsString());
        assertEquals(
                "not_observed",
                r.getAsJsonArray("entries")
                        .get(0)
                        .getAsJsonObject()
                        .get("reason")
                        .getAsString());
        assertEquals(1, f.services.holds.list().size(), "an unobserved double holds the slot");
    }

    @Test
    void doubleContentIgnoresCopiedNotesInBoundaryStep() {
        for (double length : new double[] {4.0 / 3.0, 16.125, 0.0625}) {
            LauncherFake f = new LauncherFake();
            f.slots[0].content = true;
            f.slots[0].name = "OddLoop";
            f.slots[0].length = length;
            f.put(0, 0, 0, 60, 100, 0.05);
            if (length > 0.5) f.put(0, 0, 0.5, 64, 90, 0.25);
            JsonObject r = f.call("clips.transform", params("targets", clips(f, 0), "op", "doubleContent"));
            assertEquals("applied", r.get("outcome").getAsString(), "length=" + length);
            JsonObject entry = r.getAsJsonArray("entries").get(0).getAsJsonObject();
            assertEquals("applied", entry.get("outcome").getAsString(), "length=" + length);
            assertEquals(length * 2, f.slots[0].length, 1e-9);
            assertNotNull(f.at(0, 0, length, 60));
            assertTrue(f.services.holds.list().isEmpty());
        }
    }

    private static JsonArray clips(LauncherFake f, int... scenes) {
        JsonArray out = new JsonArray();
        for (int scene : scenes) out.add(f.clip(scene));
        return out;
    }

    // ---- transform across windows ----

    private static LauncherFake twoWindows() {
        LauncherFake f = new LauncherFake();
        f.scenes = 40;
        f.sceneNames[33] = "Drop";
        for (int scene : new int[] {3, 33}) {
            f.slots[scene].content = true;
            f.slots[scene].name = "Clip" + scene;
            f.put(scene, 0, 0, 60, 100, 1);
        }
        return f;
    }

    @Test
    void transformWritesEveryTargetInOrderAcrossTwoWindows() {
        LauncherFake f = twoWindows();
        JsonObject r = f.call("clips.transform", params("targets", clips(f, 3, 33), "op", "doubleContent"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals(2, r.getAsJsonArray("entries").size());
        for (JsonElement entry : r.getAsJsonArray("entries"))
            assertEquals("applied", entry.getAsJsonObject().get("outcome").getAsString());
        assertEquals(2, f.duplicates);
        assertEquals(8, f.slots[3].length);
        assertEquals(8, f.slots[33].length);
        assertEquals(
                f.clip(3), r.getAsJsonArray("entries").get(0).getAsJsonObject().get("ref"));
        assertEquals(
                f.clip(33), r.getAsJsonArray("entries").get(1).getAsJsonObject().get("ref"));
        assertEquals(24, f.bankOffset, "the second window is held for the last write");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void transformBatchKeepsSelectionLeaseBetweenEntries() {
        LauncherFake f = twoWindows();
        f.scrollEchoMs = 50;
        f.slots[2].content = true;
        f.slots[2].name = "Other";
        HostOperation op = f.start("clips.transform", params("targets", clips(f, 3, 33), "op", "doubleContent"));
        boolean checkedBetweenEntries = false;
        while (!op.result.isDone()) {
            f.next();
            if (f.duplicates == 1 && !op.result.isDone()) {
                assertTrue(f.services.selection.held());
                assertRpcError("busy", () -> f.services.selection.requireFree());
                if (f.slots[3].length == 8 && !checkedBetweenEntries) {
                    HostOperation concurrent = f.start("clips.delete", params("target", f.clip(2)));
                    f.next();
                    assertRpcError("busy", concurrent);
                    checkedBetweenEntries = true;
                }
            }
        }
        assertTrue(checkedBetweenEntries);
        assertEquals("applied", op.result.join().get("outcome").getAsString());
        assertEquals(2, f.duplicates);
        assertEquals(8, f.slots[3].length);
        assertEquals(8, f.slots[33].length);
        assertFalse(f.services.selection.held());
    }

    @Test
    void oneStaleTargetRefusesTheWholeBatchBeforeAnythingIsWritten() {
        LauncherFake f = twoWindows();
        JsonArray targets = clips(f, 3);
        targets.add(Refs.launcherClip(f.track(), f.scene(33), "Renamed"));
        RpcException error = assertRpcError(
                "target_changed", run(f, "clips.transform", params("targets", targets, "op", "doubleContent")));
        assertEquals(1, error.entries.size());
        JsonObject entry = error.entries.get(0).getAsJsonObject();
        assertEquals(1, entry.get("index").getAsInt(), "the entry names the failing target");
        assertEquals("target_changed", entry.get("reason").getAsString());
        assertEquals("Clip33", entry.getAsJsonObject("current").get("name").getAsString());
        assertEquals(0, f.duplicates, "nothing was written");
        assertEquals(4, f.slots[3].length);

        JsonArray beyond = clips(f, 3);
        beyond.add(Refs.launcherClip(f.track(), Refs.scene(50, null), "Clip50"));
        RpcException missing = assertRpcError(
                "target_not_found", run(f, "clips.transform", params("targets", beyond, "op", "doubleContent")));
        assertEquals(1, missing.entries.get(0).getAsJsonObject().get("index").getAsInt());
        JsonArray both = clips(f, 3, 33);
        both.add(f.clip(9));
        RpcException empty = assertRpcError(
                "target_not_found", run(f, "clips.transform", params("targets", both, "op", "doubleContent")));
        assertEquals(2, empty.entries.get(0).getAsJsonObject().get("index").getAsInt());
        assertEquals(0, f.duplicates);
    }

    @Test
    void theFirstFailedEntryStopsTheRestAsNotReached() {
        LauncherFake f = twoWindows();
        f.applyClipOp = false;
        JsonObject r = f.call("clips.transform", params("targets", clips(f, 3, 33), "op", "doubleContent"));
        assertEquals("unknown", r.get("outcome").getAsString());
        JsonArray entries = r.getAsJsonArray("entries");
        assertEquals(2, entries.size());
        assertEquals("unknown", entries.get(0).getAsJsonObject().get("outcome").getAsString());
        assertEquals(
                "not_applied", entries.get(1).getAsJsonObject().get("outcome").getAsString());
        assertEquals(
                "not_reached", entries.get(1).getAsJsonObject().get("reason").getAsString());
        assertEquals(1, f.duplicates, "the second target was never written");
        assertEquals(4, f.slots[33].length);
        assertEquals(1, f.services.holds.list().size(), "only the failed first clip is held");
    }

    // ---- a clip deep in the scene list ----

    @Test
    void aSetOnASceneInTheThirdWindowHoldsTheLeaseAtTheRightOffset() {
        LauncherFake f = new LauncherFake();
        f.scenes = 40;
        f.sceneNames[33] = "Drop";
        f.slots[33].content = true;
        f.slots[33].name = "Hook";
        JsonObject r = f.call("clips.set", params("target", f.clip(33), "name", "Hook2", "nextAction", "stop"));
        assertEquals("applied", r.get("outcome").getAsString());
        assertEquals("Hook2", f.slots[33].name);
        assertEquals("stop", f.slots[33].nextAction.get("nextAction").getAsString());
        assertEquals(33, f.selected);
        assertEquals(24, f.bankOffset, "scene 33 of 40 sits in the window at 24");
        assertEquals(f.clip(33), r.getAsJsonObject("ref"));
        assertEquals(
                33,
                r.getAsJsonObject("ref")
                        .getAsJsonObject("slot")
                        .getAsJsonObject("scene")
                        .get("index")
                        .getAsInt());
    }

    @Test
    void aWriteAfterAScrollResolvesAgainstTheSettledWindow() {
        LauncherFake f = new LauncherFake();
        f.scenes = 40;
        f.scrollEchoMs = 200;
        f.slots[3].content = true;
        f.slots[3].name = "Near";
        f.slots[33].content = true;
        f.slots[33].name = "Far";
        JsonObject far = f.call("clips.set", params("target", f.clip(33), "nextAction", "stop"));
        assertEquals("applied", far.get("outcome").getAsString());
        assertEquals(24, f.bankOffset);
        JsonObject near = f.call("clips.set", params("target", f.clip(3), "nextAction", "stop"));
        assertEquals("applied", near.get("outcome").getAsString());
        assertEquals(0, f.bankOffset);
        assertEquals(
                f.clip(3),
                near.get("ref").getAsJsonObject(),
                "the ref is the near clip's, not a clip of the old window");
        assertTrue(f.slots[3].nextAction.has("nextAction") && f.slots[33].nextAction.has("nextAction"));
    }

    @Test
    void aFailureBetweenTransformEntriesReleasesTheSelection() {
        LauncherFake f = twoWindows();
        f.onSelect = () -> f.scrollStuck = true;
        HostOperation op =
                f.startAndDrain("clips.transform", params("targets", clips(f, 3, 33), "op", "doubleContent"));
        JsonObject out = op.result.join();
        JsonArray entries = out.getAsJsonArray("entries");
        assertEquals("applied", entries.get(0).getAsJsonObject().get("outcome").getAsString());
        assertEquals(
                "not_ready", entries.get(1).getAsJsonObject().get("reason").getAsString(), "the move is the entry's");
        f.scrollStuck = false;
        f.onSelect = () -> {};
        HostOperation read = f.startAndDrain("notes.get", params("target", f.clip(3)));
        assertTrue(read.result.join().has("notes"), "the next cursor operation is admitted");
    }

    @Test
    void anExpectKeyTheClipKindCannotHaveIsRefusedAsUnsupportedScope() {
        LauncherFake f = twoWindows();
        f.lane.clips.add(new double[] {8, 4});
        f.lane.names.add("Verse");
        RpcException arranger = assertRpcError(
                "unsupported_scope",
                f.start(
                        "clips.set",
                        params(
                                "target",
                                arrangerRef(f, 8, "Verse"),
                                "name",
                                "x",
                                "expect",
                                obj("{\"nextAction\":\"stop\"}"))));
        assertTrue(arranger.getMessage().contains("expect.nextAction"));
        assertRpcError(
                "unsupported_scope",
                f.start("clips.set", params("target", f.clip(3), "name", "x", "expect", obj("{\"length\":4}"))));
        assertEquals(0, f.lane.edited);
    }

    @Test
    void arrangerSetKeepsCompletedRenameAndRefWhenLaterSeedStepFails() {
        LauncherFake f = twoWindows();
        f.lane.clips.add(new double[] {8, 4});
        f.lane.names.add("Verse");
        f.lane.seedUnavailable = true;
        assertRpcError(
                "native_unavailable",
                f.startAndDrain("clips.set", params("target", arrangerRef(f, 8, "Verse"), "seed", 42)));

        JsonObject out =
                f.call("clips.set", params("target", arrangerRef(f, 8, "Verse"), "name", "Chorus", "seed", 42));
        assertEquals("not_applied", out.get("outcome").getAsString());
        assertEquals("applied", outcomeOf(out, "name"));
        assertEquals("not_applied", outcomeOf(out, "seed"));
        assertEquals(
                "native_unavailable",
                out.getAsJsonObject("fields")
                        .getAsJsonObject("seed")
                        .get("reason")
                        .getAsString());
        assertEquals("Chorus", out.getAsJsonObject("ref").get("name").getAsString());
    }

    @Test
    void slowCursorBindAndGridEditsSucceedPastObserveWindowWithoutHoldingSlot() {
        LauncherFake transpose = riff();
        transpose.selected = 5;
        transpose.selectDelayMs = 560;
        transpose.clipOpDelayMs = 500;
        long tStart = transpose.tasks.now();
        JsonObject tOut = transpose
                .startAndDrain(
                        new HostOperation(transpose.tasks.after(5000)),
                        "clips.transpose",
                        params("target", transpose.clip(0), "semitones", 2))
                .result
                .join();
        assertEquals("applied", tOut.get("outcome").getAsString(), tOut.toString());
        assertNotNull(transpose.at(0, 0, 0, 62));
        assertTrue(transpose.tasks.now() - tStart >= 1_200_000_000L);
        assertTrue(transpose.services.holds.list().isEmpty(), "transpose past 750ms leaves no hold");

        LauncherFake quantize = riff();
        quantize.selected = 5;
        quantize.selectDelayMs = 600;
        quantize.clipOpDelayMs = 500;
        long qStart = quantize.tasks.now();
        JsonObject qOut = quantize.startAndDrain(
                        new HostOperation(quantize.tasks.after(5000)),
                        "clips.quantize",
                        params("target", quantize.clip(0), "amount", 1))
                .result
                .join();
        assertEquals("applied", qOut.get("outcome").getAsString(), qOut.toString());
        assertNotNull(quantize.at(0, 0, .5, 67));
        assertTrue(quantize.tasks.now() - qStart >= 1_200_000_000L);
        assertTrue(quantize.services.holds.list().isEmpty(), "quantize past 750ms leaves no hold");

        LauncherFake dbl = riff();
        dbl.selected = 5;
        dbl.selectDelayMs = 600;
        dbl.clipOpDelayMs = 500;
        long dStart = dbl.tasks.now();
        JsonObject dOut = dbl.startAndDrain(
                        new HostOperation(dbl.tasks.after(5000)),
                        "clips.transform",
                        params("targets", clips(dbl, 0), "op", "doubleContent"))
                .result
                .join();
        assertEquals("applied", dOut.get("outcome").getAsString(), dOut.toString());
        assertEquals(8, dbl.slots[0].length);
        assertTrue(dbl.tasks.now() - dStart >= 1_200_000_000L);
        assertTrue(dbl.services.holds.list().isEmpty(), "doubleContent past 750ms leaves no hold");

        // Binding + settle that consumes the request up to deadlineUntil refuses before dispatching or holding.
        LauncherFake tight = riff();
        tight.selected = 5;
        tight.selectDelayMs = 800;
        HostOperation expired = tight.startAndDrain(
                new HostOperation(tight.tasks.after(1000)),
                "clips.transpose",
                params("target", tight.clip(0), "semitones", 2));
        assertRpcError("deadline", expired);
        assertEquals(0, tight.transposes, "no blind dispatch when observation budget is already exhausted");
        assertTrue(tight.services.holds.list().isEmpty());
    }

    @Test
    void gridOpAndTransformRefuseBeforeDispatchIfSlotIsReplacedEmptiedOrRenamedDuringBind() {
        LauncherFake replaced = riff();
        replaced.selected = 5;
        replaced.selectDelayMs = 400;
        HostOperation repOp = replaced.start(
                new HostOperation(replaced.tasks.after(5000)),
                "clips.transpose",
                params("target", replaced.clip(0), "semitones", 2));
        replaced.tasks.schedule(
                () -> {
                    replaced.observeContent(0, false);
                    replaced.observeContent(0, true);
                },
                150);
        replaced.drain(repOp);
        assertRpcError("target_changed", repOp);
        assertEquals(0, replaced.transposes);
        assertTrue(replaced.services.holds.list().isEmpty());

        LauncherFake renamed = riff();
        renamed.selected = 5;
        renamed.selectDelayMs = 400;
        HostOperation renOp = renamed.start(
                new HostOperation(renamed.tasks.after(5000)),
                "clips.quantize",
                params("target", renamed.clip(0), "amount", 1));
        renamed.tasks.schedule(() -> renamed.slots[0].name = "Other", 150);
        renamed.drain(renOp);
        assertRpcError("target_changed", renOp);
        assertEquals(0, renamed.quantizes);
        assertTrue(renamed.services.holds.list().isEmpty());

        LauncherFake emptied = riff();
        emptied.selected = 5;
        emptied.selectDelayMs = 400;
        HostOperation empOp = emptied.start(
                new HostOperation(emptied.tasks.after(5000)),
                "clips.transpose",
                params("target", emptied.clip(0), "semitones", 2));
        emptied.tasks.schedule(() -> emptied.observeContent(0, false), 150);
        emptied.drain(empOp);
        assertRpcError("target_changed", empOp);
        assertEquals(0, emptied.transposes);
        assertTrue(emptied.services.holds.list().isEmpty());

        LauncherFake dbl = riff();
        dbl.selected = 5;
        dbl.selectDelayMs = 400;
        HostOperation dblOp = dbl.start(
                new HostOperation(dbl.tasks.after(5000)),
                "clips.transform",
                params("targets", clips(dbl, 0), "op", "doubleContent"));
        dbl.tasks.schedule(
                () -> {
                    dbl.observeContent(0, false);
                    dbl.observeContent(0, true);
                },
                150);
        dbl.drain(dblOp);
        JsonObject batch = dblOp.result.join();
        assertEquals("not_applied", batch.get("outcome").getAsString(), batch.toString());
        assertEquals(
                "target_changed",
                batch.getAsJsonArray("entries")
                        .get(0)
                        .getAsJsonObject()
                        .get("reason")
                        .getAsString());
        assertEquals(0, dbl.duplicates);
        assertTrue(dbl.services.holds.list().isEmpty());
    }

    @Test
    void clipsCopyAndInsertRecheckNotRecordingAfterSceneScroll() {
        // clips.copy onto off-window scene: recording enabled mid-scroll must refuse before dispatch.
        LauncherFake copyFake = new LauncherFake();
        copyFake.scenes = 40;
        copyFake.scrollEchoMs = 200;
        copyFake.slots[30].content = true;
        copyFake.slots[30].name = "Hook";
        HostOperation copyOp = copyFake.start(
                new HostOperation(copyFake.tasks.after(5000)),
                "clips.copy",
                params("from", copyFake.clip(30), "to", copyFake.slot(31)));
        copyFake.recordNode.emit(true);
        copyFake.drain(copyOp);
        assertRpcError("unsafe_state", copyOp);
        assertFalse(copyOp.dispatched());
        assertEquals(0, copyFake.copies);

        // clips.insert (public path) onto off-window slot: recording enabled mid-scroll refuses before dispatch.
        LauncherFake insertPub = new LauncherFake();
        insertPub.scenes = 40;
        insertPub.scrollEchoMs = 200;
        HostOperation pubOp = insertPub.start(
                new HostOperation(insertPub.tasks.after(5000)),
                "clips.insert",
                params("to", insertPub.slot(30), "loop", obj("{\"length\":4}"), "name", "Lead"));
        insertPub.recordNode.emit(true);
        insertPub.drain(pubOp);
        assertRpcError("unsafe_state", pubOp);
        assertFalse(pubOp.dispatched());
        assertEquals(0, insertPub.creates);

        // clips.insert (native path) onto in-window slot: recording enabled after admission before native beforeWrite.
        LauncherFake insertNat = LauncherFake.withNativeNotes();
        insertNat.nativeNotes.defer = true;
        HostOperation natOp = insertNat.start(
                new HostOperation(insertNat.tasks.after(5000)),
                "clips.insert",
                params("to", insertNat.slot(0), "loop", obj("{\"length\":4}"), "name", "Lead"));
        insertNat.recordNode.emit(true);
        insertNat.nativeNotes.runQueued();
        insertNat.drain(natOp);
        assertRpcError("unsafe_state", natOp);
        assertFalse(natOp.dispatched());
        assertEquals(0, insertNat.nativeNotes.transactions);
        assertFalse(insertNat.slots[0].content);
    }
}
