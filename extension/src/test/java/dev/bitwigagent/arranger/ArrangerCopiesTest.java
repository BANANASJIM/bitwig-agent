package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.launcher.ClipModule;
import org.junit.jupiter.api.Test;

/**
 * Copies, moves and make unique of arranger clips through clips.copy, clips.move and clips.transform on two simulated
 * tracks; consumer tests of the orchestration, never native evidence (see {@link ArrangerLanes}).
 */
final class ArrangerCopiesTest {
    private static final String A = HostFixture.A, B = HostFixture.B;
    private final HostFixture f = new HostFixture();
    private final ArrangerLanes lanes = new ArrangerLanes();
    private final ClipModule clips;
    private final ArrangerLanes.Clip verse = lanes.add(A, 8, 4, "Verse");

    ArrangerCopiesTest() {
        f.tracks[0].child("trackType").data = "Instrument";
        f.tracks[1].child("trackType").data = "Instrument";
        clips = f.services.clips(null, null, null, null, null, lanes);
        f.tasks.advance(ProjectState.SETTLE_NANOS);
    }

    private static JsonObject ref(String track, double start, String name) {
        return Refs.arrangerClip(HostFixture.track(track), start, name);
    }

    private HostOperation start(String method, JsonObject p) {
        HostOperation op = f.submit(clips, method, p);
        f.drain();
        return op;
    }

    private JsonObject call(String method, JsonObject p) {
        return start(method, p).result.join();
    }

    private static JsonObject to(String track, double start) {
        return params("track", HostFixture.track(track), "start", start);
    }

    private void held() {
        assertFalse(f.services.holds.list().isEmpty(), "the unknown write holds arranger writes");
        assertRpcError("unresolved", start("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 40))));
    }

    // ---- a scene onto the arranger ----

    private HostOperation scene(double start, ArrangerLanes.Clip... slots) {
        ArrangerCopies copies =
                new ArrangerCopies(f.services.scheduler, f.services.arranger(null), op -> lanes, op -> null);
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        copies.fromScene(
                op,
                java.util.List.of(HostFixture.track(A), HostFixture.track(B)),
                java.util.List.of(slots),
                -1,
                Refs.scene(2, null),
                start,
                op.result::complete);
        f.drain();
        return op;
    }

    @Test
    void aSceneLandsOnEachTrackAtTheStart() {
        JsonObject out = scene(32, new ArrangerLanes.Clip(0, 4, "Kick"), new ArrangerLanes.Clip(0, 8, "Bass"))
                .result
                .join();
        assertVerified(out);
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(Refs.scene(2, null), out.get("scene"));
        JsonArray clips = out.getAsJsonArray("clips");
        assertEquals(ref(A, 32, "Kick"), clips.get(0).getAsJsonObject().get("ref"));
        assertEquals(ref(B, 32, "Bass"), clips.get(1).getAsJsonObject().get("ref"));
        for (int i = 0; i < 2; i++)
            assertEquals(
                    8,
                    clips.get(i)
                            .getAsJsonObject()
                            .getAsJsonObject("clip")
                            .get("length")
                            .getAsDouble(),
                    "every clip is laid at the scene's longest length");
        assertEquals("none", out.get("selectionSideEffect").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aSceneThatOverlapsOnAnyTrackWritesNothing() {
        lanes.add(B, 30, 4, "Taken");
        assertRpcError(
                "overlap", scene(32, new ArrangerLanes.Clip(0, 4, "Kick"), new ArrangerLanes.Clip(0, 4, "Bass")));
        assertEquals(0, lanes.writes);
        assertEquals(1, lanes.lane(A).size(), "only Verse is on track A");
    }

    @Test
    void theOverlapCheckUsesTheScenesLongestLengthOnEveryTrack() {
        lanes.add(B, 34, 4, "Next");
        assertRpcError(
                "overlap", scene(32, new ArrangerLanes.Clip(0, 4, "Kick"), new ArrangerLanes.Clip(0, 2, "Bass")));
        assertEquals(0, lanes.writes, "Bass would reach Next only at Kick's length");
    }

    @Test
    void aSceneCopyThatDoesNotReadBackIsUnknownAndHoldsArrangerWrites() {
        lanes.applyWrites = false;
        JsonObject out = scene(32, new ArrangerLanes.Clip(0, 4, "Kick"), new ArrangerLanes.Clip(0, 4, "Bass"))
                .result
                .join();
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        held();
    }

    // ---- copy ----

    @Test
    void aCopyLandsOnAnotherTrackWithAPatternOfItsOwn() {
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16)));
        assertVerified(out);
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(ref(B, 16, "Verse"), out.get("ref"));
        assertEquals(4, out.getAsJsonObject("clip").get("length").getAsDouble());
        assertEquals(1, out.getAsJsonObject("pattern").get("clips").getAsInt());
        assertEquals("none", out.get("selectionSideEffect").getAsString());
        assertFalse(out.has("aliasOf"));
        assertEquals(1, lanes.lane(B).size());
        assertNotSame(verse.pattern, lanes.lane(B).get(0).pattern);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aCopyReportsTheAutomationClipsTheAdapterCarried() {
        JsonObject carried = new JsonObject();
        carried.add("from", com.google.gson.JsonParser.parseString("{\"start\":8,\"length\":4}"));
        carried.add("to", com.google.gson.JsonParser.parseString("{\"start\":24,\"length\":4}"));
        lanes.automationClips.add(carried);
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(A, 24)));
        assertEquals(lanes.automationClips, out.get("automationClips"), out.toString());
    }

    @Test
    void anAliasCopySharesTheSourcePattern() {
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(A, 24), "alias", true));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(ref(A, 8, "Verse"), out.get("aliasOf"));
        assertEquals(2, out.getAsJsonObject("pattern").get("clips").getAsInt());
        assertSame(verse.pattern, lanes.lane(A).get(1).pattern);
    }

    @Test
    void anAliasOntoAnotherTrackIsRefusedBeforeAnyWrite() {
        assertRpcError(
                "unsupported_scope",
                start("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16), "alias", true)));
        assertEquals(0, lanes.writes);
        assertTrue(f.services.holds.list().isEmpty());
        JsonObject plain = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16), "alias", false));
        assertEquals("applied", plain.get("outcome").getAsString(), "alias:false is a plain copy");
    }

    @Test
    void everyTargetIsCheckedBeforeTheCopy() {
        lanes.add(B, 14, 4, "Bass");
        assertRpcError("overlap", start("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16))));
        f.tracks[1].child("trackType").data = "Audio";
        JsonObject kind = lanes.locate(null, ref(A, 8, "Verse"), () -> {});
        assertEquals("instrument", kind.get("kind").getAsString());
        assertRpcError("unsupported_scope", start("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 40))));
        lanes.add(A, 64, 4, "Loop").kind = "audio";
        assertRpcError("unsupported_scope", start("clips.copy", params("from", ref(A, 64, "Loop"), "to", to(A, 80))));
        lanes.add(A, 96, 4, "Odd").kind = "other";
        f.tracks[1].child("trackType").data = "Hybrid";
        assertRpcError("unsupported_scope", start("clips.copy", params("from", ref(A, 96, "Odd"), "to", to(B, 80))));
        assertRpcError("target_changed", start("clips.copy", params("from", ref(A, 8, "Chorus"), "to", to(B, 80))));
        assertEquals(0, lanes.writes);
        assertTrue(f.services.holds.list().isEmpty());
        JsonObject audio = call("clips.copy", params("from", ref(A, 64, "Loop"), "to", to(B, 80)));
        assertEquals("applied", audio.get("outcome").getAsString(), "an audio clip lands on a hybrid track");
    }

    @Test
    void aCopyThatDoesNotReadBackIsUnknownAndHoldsArrangerWrites() {
        lanes.applyWrites = false;
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16)));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertTrue(out.get("next").getAsString().contains("ack"));
        held();
    }

    @Test
    void aCopyThatKeepsSharingThePatternIsUnknown() {
        lanes.copiesShare = true;
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16)));
        assertEquals("unknown", out.get("outcome").getAsString());
        held();
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownNotNotApplied() {
        lanes.failAfterWrite = true;
        JsonObject out = call("clips.copy", params("from", ref(A, 8, "Verse"), "to", to(B, 16)));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("target_changed", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("ack"));
        held();
    }

    @Test
    void aLauncherClipStillCopiesThroughTheLauncherPath() {
        assertRpcError(
                "unsupported_scope",
                start(
                        "clips.copy",
                        params(
                                "from",
                                Refs.launcherClip(HostFixture.track(A), Refs.scene(0, null), "Riff"),
                                "to",
                                to(B, 16))));
        assertEquals(0, lanes.writes);
    }

    // ---- move ----

    @Test
    void aMoveToAnotherTrackKeepsTheClipAndLeavesTheTrack() {
        JsonObject out = call("clips.move", params("target", ref(A, 8, "Verse"), "to", to(B, 32)));
        assertVerified(out);
        assertEquals("move", out.get("op").getAsString());
        assertEquals(ref(B, 32, "Verse"), out.get("ref"));
        JsonObject previous = out.getAsJsonObject("previous");
        assertEquals(ref(A, 8, "Verse"), previous.get("ref"), "the clip's record before the move, as a same-lane move");
        assertEquals(4, previous.get("length").getAsDouble());
        assertFalse(previous.has("clipIndex"));
        assertTrue(lanes.lane(A).isEmpty());
        assertEquals(4, lanes.lane(B).get(0).length);
        assertTrue(f.services.holds.list().isEmpty(), "a moved clip need not keep the pattern object");
    }

    @Test
    void aMoveOnItsOwnTrackStaysTheSameLaneMove() {
        assertFalse(ArrangerCopies.crossTrack(params("target", ref(A, 8, "Verse"), "to", to(A, 32))));
        assertFalse(ArrangerCopies.crossTrack(params("target", ref(A, 8, "Verse"), "to", params("start", 32))));
        assertTrue(ArrangerCopies.crossTrack(params("target", ref(A, 8, "Verse"), "to", to(B, 32))));
        // The same-lane move goes to the arranger lane binding, which the test host does not have.
        assertRpcError("host_mismatch", start("clips.move", params("target", ref(A, 8, "Verse"), "to", to(A, 32))));
        assertEquals(0, lanes.writes);
    }

    // ---- make unique ----

    private static JsonArray refs(JsonObject... items) {
        JsonArray out = new JsonArray();
        for (JsonObject item : items) out.add(item);
        return out;
    }

    @Test
    void makeUniqueGivesASharedClipItsOwnPatternAndLeavesAnUnsharedOneAlone() {
        ArrangerLanes.Clip alias = lanes.add(B, 8, 4, "Verse");
        alias.pattern = verse.pattern;
        ArrangerLanes.Clip solo = lanes.add(A, 32, 4, "Solo");
        JsonObject out = call(
                "clips.transform", params("targets", refs(ref(A, 8, "Verse"), ref(A, 32, "Solo")), "op", "makeUnique"));
        JsonArray entries = out.getAsJsonArray("entries");
        JsonObject first = entries.get(0).getAsJsonObject(),
                second = entries.get(1).getAsJsonObject();
        assertEquals("applied", first.get("outcome").getAsString(), out.toString());
        assertEquals(1, first.getAsJsonObject("pattern").get("clips").getAsInt());
        assertNotSame(alias.pattern, verse.pattern);
        assertEquals("already_matched", second.get("outcome").getAsString());
        assertFalse(second.get("nativeUndo").getAsBoolean());
        assertEquals(1, lanes.writes);
        assertNotNull(solo.pattern);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void makeUniqueRefusesAClipThatIsNeitherANoteNorAnAudioClipBeforeAnyWrite() {
        lanes.add(B, 8, 4, "Verse").pattern = verse.pattern;
        lanes.add(A, 32, 4, "Odd").kind = "other";
        JsonObject refused = assertRpcError(
                        "unsupported_scope",
                        start(
                                "clips.transform",
                                params("targets", refs(ref(A, 8, "Verse"), ref(A, 32, "Odd")), "op", "makeUnique")))
                .entries
                .get(0)
                .getAsJsonObject();
        assertEquals(1, refused.get("index").getAsInt());
        assertEquals(0, lanes.writes);
    }

    @Test
    void aTargetOnATrackThatIsGoneRefusesTheBatch() {
        JsonObject refused = assertRpcError(
                        "target_not_found",
                        start(
                                "clips.transform",
                                params(
                                        "targets",
                                        refs(ref(A, 8, "Verse"), ref(HostFixture.C, 8, "Verse")),
                                        "op",
                                        "makeUnique")))
                .entries
                .get(0)
                .getAsJsonObject();
        assertEquals(1, refused.get("index").getAsInt());
        assertEquals(0, lanes.writes);
    }

    @Test
    void makeUniqueChecksEveryTargetFirstAndHoldsOnAnUnobservedWrite() {
        lanes.add(B, 8, 4, "Verse").pattern = verse.pattern;
        JsonObject refused = assertRpcError(
                        "target_changed",
                        start(
                                "clips.transform",
                                params("targets", refs(ref(A, 8, "Verse"), ref(A, 8, "Gone")), "op", "makeUnique")))
                .entries
                .get(0)
                .getAsJsonObject();
        assertEquals(1, refused.get("index").getAsInt());
        assertEquals(0, lanes.writes);
        lanes.applyWrites = false;
        JsonObject entry = call("clips.transform", params("targets", refs(ref(A, 8, "Verse")), "op", "makeUnique"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("unknown", entry.get("outcome").getAsString(), entry.toString());
        assertTrue(entry.get("next").getAsString().contains("ack"));
        held();
    }
}
