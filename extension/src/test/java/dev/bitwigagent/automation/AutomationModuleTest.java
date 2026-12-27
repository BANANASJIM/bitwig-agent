package dev.bitwigagent.automation;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.callback.*;
import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostBridge;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.ScheduledTasks;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.launcher.LauncherFake;
import java.lang.reflect.*;
import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.Test;

/** Validation, lane planning, safety and quarantine around a simulated native automation adapter; not native binding evidence. */
public final class AutomationModuleTest {
    static final String ID = "11111111-1111-1111-1111-111111111111";
    static final String MODULE = "22222222-2222-2222-2222-222222222222";
    static final JsonObject TRACK = Refs.track(ID, "Track 0");
    static final String EMPTY = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855";

    @Test
    void validation() {
        accepted("automation.points.get", get("volume"));
        accepted("automation.points.get", gridGet("CUTOFF"));
        JsonObject ranged = get("pan");
        ranged.add("range", range(4, 4));
        accepted("automation.points.get", ranged);
        JsonObject mute = get("volume");
        mute.getAsJsonObject("target").addProperty("id", "mute");
        bad("automation.points.get", mute);
        JsonObject deviceOwned = get("volume");
        deviceOwned.add("target", Refs.parameter(Refs.device(TRACK, 0, "EQ+"), "gain", "Gain"));
        accepted("automation.points.get", deviceOwned);
        accepted("automation.points.get", nestedGet());
        JsonObject device = Refs.device(TRACK, 0, "Poly Grid");
        for (JsonObject owner :
                new JsonObject[] {Refs.modulator(device, MODULE, "LFO"), Refs.remotePage(device, 0, "Main")}) {
            JsonObject other = get("volume");
            other.add("target", Refs.parameter(owner, "0", null));
            bad("automation.points.get", other);
        }
        JsonObject legacy = get("volume");
        legacy.addProperty("trackId", ID);
        bad("automation.points.get", legacy);
        JsonObject reversed = get("pan");
        reversed.add("range", range(5, 4));
        bad("automation.points.get", reversed);
        accepted("automation.points.set", set(points(point(0, 0.25, "linear"), point(4, 1, "hold"))));
        accepted("automation.points.set", set(new JsonArray()));
        JsonObject spreadPoint = point(0, 0.5, "linear");
        spreadPoint.addProperty("spread", 1);
        accepted("automation.points.set", set(points(spreadPoint)));
        for (double wrong : new double[] {-0.1, 1.5}) {
            JsonObject outside = point(0, 0.5, "linear");
            outside.addProperty("spread", wrong);
            bad("automation.points.set", set(points(outside)));
            assertRpcError("invalid_params", () -> AutomationModule.points(set(points(outside))));
        }
        JsonObject omitted = point(0, 0.5, "linear");
        omitted.remove("interpolation");
        accepted("automation.points.set", set(points(omitted)));
        JsonObject all = set(points(point(8, 0.5, "hold")));
        all.addProperty("range", "all");
        accepted("automation.points.set", all);
        JsonObject everything = set(new JsonArray());
        everything.addProperty("range", "everything");
        bad("automation.points.set", everything);
        JsonObject snapped = set(points(point(1.0000001, 0.5, "hold")));
        snapped.add("range", range(1.0000001, 2));
        accepted("automation.points.set", snapped);
        assertEquals(
                1.0,
                AutomationModule.points(snapped).get(0).beat,
                "a beat inside range snaps inside the snapped range");
        JsonObject snappedStep = set(points(point(1, 0.5, "hold"), point(1.0000003, 0.7, "hold")));
        accepted("automation.points.set", snappedStep);
        List<AutomationPlan.Request> step = AutomationModule.points(snappedStep);
        assertTrue(
                step.get(0).beat == step.get(1).beat && step.get(0).ordinal == 0 && step.get(1).ordinal == 1,
                "two beats that snap together are a step, in array order");
        List<AutomationPlan.Request> three = AutomationModule.points(
                set(points(point(2, 0.1, "hold"), point(2, 0.2, "hold"), point(2, 0.3, "hold"))));
        assertEquals(2, three.get(2).ordinal, "a beat holds any number of points, in array order");
        assertEquals(
                0,
                AutomationModule.points(set(points(point(1, 0.5, "hold"), point(2, 0.5, "hold"))))
                        .get(1)
                        .ordinal,
                "a new beat starts again");
        JsonObject allGet = get("pan");
        allGet.addProperty("range", "all");
        bad("automation.points.get", allGet);
        bad("automation.points.set", set(points(point(4, 0.25, "linear"), point(0, 1, "hold"))));
        accepted("automation.points.set", set(points(point(0, 0.25, "linear"), point(0, 1, "hold"))));
        bad("automation.points.set", set(points(point(0, 1.5, "linear"))));
        bad("automation.points.set", set(points(point(0, 0.5, "bezier"))));
        JsonObject curve = point(0, 0.5, "hold");
        curve.addProperty("curve", -1);
        accepted("automation.points.set", set(points(curve)));
        assertEquals(-1.0, AutomationModule.points(set(points(curve))).get(0).curve);
        curve.addProperty("curve", 1.5);
        bad("automation.points.set", set(points(curve)));
        JsonObject display = point(0, 0, "hold");
        display.add("value", HostFixture.json("{\"display\": \"-6 dB\"}"));
        accepted("automation.points.set", set(points(display)));
        AutomationPlan.Request shown =
                AutomationModule.points(set(points(display))).get(0);
        assertTrue(
                shown.value == null && shown.display.equals("-6 dB") && shown.curve == null,
                "a display value stays text");
        display.add("value", HostFixture.json("{\"label\": \"Off\"}"));
        bad("automation.points.set", set(points(display)));
        JsonObject outside = set(points(point(8, 0.5, "hold")));
        outside.add("range", range(0, 4));
        bad("automation.points.set", outside);
        JsonObject hash = set(new JsonArray());
        hash.getAsJsonObject("expect").addProperty("pointsHash", EMPTY.toUpperCase());
        bad("automation.points.set", hash);
        JsonObject emptyExpect = set(new JsonArray());
        emptyExpect.add("expect", new JsonObject());
        bad("automation.points.set", emptyExpect);
        JsonObject count = set(new JsonArray());
        count.addProperty("expectedCount", 0);
        bad("automation.points.set", count);
        JsonArray many = new JsonArray();
        for (int i = 0; i <= HostLimits.LANE_POINTS; i++) many.add(point(i, 0.5, "hold"));
        bad("automation.points.set", set(many));
    }

    @Test
    void remoteControlAndModulatorRefsAreRefusedInJavaToo() {
        JsonObject device = Refs.device(TRACK, 0, "Poly Grid");
        RpcException remote = assertThrows(
                RpcException.class,
                () -> AutomationModule.kind(Refs.parameter(Refs.remotePage(device, 0, "Main"), "0", "Cutoff")));
        assertTrue(
                remote.reason.wire().equals("unsupported_scope")
                        && "parameters.list".equals(remote.next)
                        && !remote.unknown,
                remote.getMessage());
        RpcException modulator = assertThrows(
                RpcException.class,
                () -> AutomationModule.kind(Refs.parameter(Refs.modulator(device, MODULE, "LFO"), "RATE", null)));
        assertTrue(modulator.reason.wire().equals("unsupported_scope") && modulator.next == null);
        Fixture f = new Fixture(false);
        JsonObject p = new JsonObject();
        p.add("target", Refs.parameter(Refs.remotePage(device, 0, "Main"), "0", null));
        HostOperation op = new HostOperation(f.host.tasks.after(5000));
        assertThrows(RpcException.class, () -> f.module.dispatch(op, "automation.points.get", p));
        assertEquals(0, f.lane.reads, "refused before any resolution or native access");
    }

    @Test
    void curveIsRangeCheckedInJava() {
        JsonObject curve = point(0, 0.5, "hold");
        curve.addProperty("curve", 1.5);
        assertRpcError("invalid_params", () -> AutomationModule.points(set(points(curve))));
        curve.addProperty("curve", Double.NaN);
        assertRpcError("invalid_params", () -> AutomationModule.points(set(points(curve))));
    }

    @Test
    void laneReport() {
        List<AutomationLane.Point> big = new ArrayList<>();
        for (int i = 0; i < 1500; i++) big.add(new AutomationLane.Point(i, 0.5, true, 0.25));
        AutomationLane.Observed lane = AutomationFake.observed(true, AutomationFake.natives(big), List.of());
        JsonObject summary = AutomationLane.json(new JsonObject(), lane, new double[] {10, 20});
        assertTrue(
                summary.getAsJsonObject("lane").get("count").getAsInt() == 1500
                        && summary.get("pointsInRange").getAsInt() == 11
                        && summary.getAsJsonArray("points").size() == 11
                        && !summary.get("truncated").getAsBoolean(),
                "range filters listed points, count covers the lane");
        assertEquals(
                HostFixture.json(
                        "{\"beat\": 10.0, \"value\": 0.5, \"display\": \"-27.0 dB\", \"interpolation\": \"linear\", \"curve\": 0.25, \"spread\": 0.0}"),
                summary.getAsJsonArray("points").get(0),
                "a point carries its display, curve and spread");
        assertEquals(
                "all",
                AutomationLane.json(new JsonObject(), lane, AutomationLane.ALL)
                        .get("range")
                        .getAsString(),
                "range all echoes as all");
        JsonObject whole = AutomationLane.json(new JsonObject(), lane, null);
        assertTrue(
                whole.getAsJsonArray("points").size() == 1500
                        && !whole.get("truncated").getAsBoolean(),
                "a dense lane lists every point");
    }

    @Test
    void aWriteWhoseResultWouldBeOversizeStillReportsItsOutcomeWithTruncatedPoints() {
        Fixture f = new Fixture(false);
        f.lane.display = value -> "x".repeat(100000);
        List<JsonObject> many = new ArrayList<>();
        for (int i = 0; i < 200; i++) many.add(point(i, 0.5, "hold"));
        JsonArray array = new JsonArray();
        many.forEach(array::add);
        JsonObject write = set(array);
        write.remove("expect");
        JsonObject result = f.call("automation.points.set", write);
        assertEquals(
                "applied",
                result.get("outcome").getAsString(),
                result.toString().substring(0, Math.min(700, result.toString().length())));
        assertTrue(result.get("truncated").getAsBoolean(), "truncated");
        assertTrue(
                result.getAsJsonArray("points").size() < 200,
                "points " + result.getAsJsonArray("points").size());
        assertEquals(200, result.getAsJsonObject("lane").get("count").getAsInt());
        assertTrue(
                result.toString().length() < HostLimits.RESPONSE_CHARS,
                "size " + result.toString().length());
        assertTrue(f.lane.writes == 1, "the write happened once");
        JsonObject again = f.call("automation.points.set", write);
        assertTrue(again.get("outcome").getAsString().equals("already_matched"), "no quarantine blocks the next write");
    }

    @Test
    void ungatedHostIsRefused() {
        HostFixture host = new HostFixture();
        host.tracks[0].child("channelId").emit(ID);
        HostOperation op = host.start(host.services.automation(null), "automation.points.get", get("volume"));
        assertRpcError("host_mismatch", op);
    }

    @Test
    void aStaleTrackOwnerIsRefusedBeforeNativeAccess() {
        Fixture f = new Fixture(false);
        f.host.tracks[0].child("name").emit("Lead");
        f.call("automation.points.get", get("volume"));
        assertEquals(1, f.lane.reads, "as an ancestor the track name is not compared");
        f.host.tracks[0].child("channelId").emit("33333333-3333-3333-3333-333333333333");
        HostOperation gone = f.start("automation.points.get", get("volume"));
        f.drain();
        assertRpcError("target_not_found", gone);
        assertEquals(1, f.lane.reads, "no native access for a track that is not there");
    }

    @Test
    void minusInfDisplayResolvesToZeroOnVolumeLaneEvenWhenHostParserReadsNonDigitsAsZeroDb() {
        Fixture f = new Fixture(false);
        f.lane.display = n -> n <= 0 ? "-Inf dB" : AutomationFake.display(n);
        JsonObject p0 = new JsonObject();
        p0.addProperty("beat", 0);
        p0.add("value", HostFixture.json("{\"display\":\"-Inf dB\"}"));
        JsonObject p4 = new JsonObject();
        p4.addProperty("beat", 4);
        p4.add("value", HostFixture.json("{\"display\":\"-inf dB\"}"));
        JsonObject write = set(points(p0, p4));
        write.remove("expect");
        JsonObject result = f.call("automation.points.set", write);
        assertEquals("applied", result.get("outcome").getAsString());
        JsonArray written = result.getAsJsonArray("points");
        assertEquals(2, written.size());
        assertEquals(0.0, written.get(0).getAsJsonObject().get("value").getAsDouble());
        assertEquals("-Inf dB", written.get(0).getAsJsonObject().get("display").getAsString());
        assertEquals(0.0, written.get(1).getAsJsonObject().get("value").getAsDouble());
        JsonObject replay = f.call("automation.points.set", write);
        assertEquals("already_matched", replay.get("outcome").getAsString());
    }

    @Test
    void readNeedsNoStoppedTransport() {
        Fixture f = new Fixture(true);
        JsonObject result = f.call("automation.points.get", get("volume"));
        assertTrue(
                !result.has("outcome") && f.lane.reads == 1 && f.lane.writes == 0,
                "get reads through the adapter while playing");
        assertTrue(
                f.lane.lastTarget.kind == AutomationModule.Target.Kind.VOLUME
                        && f.lane.lastTarget.device == null
                        && result.getAsJsonObject("lane").get("count").getAsInt() == 0
                        && result.has("ref"),
                "the target reaches the adapter and the lane comes back with the ref");
        f.call("automation.points.get", get("pan"));
        assertEquals(AutomationModule.Target.Kind.PAN, f.lane.lastTarget.kind);
    }

    @Test
    void aMidiLaneIsATrackParameterNamedByChannelTypeAndNumber() {
        Fixture f = new Fixture(true);
        for (String id : List.of("midi/16/cc/119", "midi/1/pitchBend", "midi/3/pressure")) {
            accepted("automation.points.get", get(id));
            f.call("automation.points.get", get(id));
            assertEquals(AutomationModule.Target.Kind.MIDI, f.lane.lastTarget.kind);
        }
        MidiLane lane = f.lane.lastTarget.midi();
        assertTrue(
                lane.channel == 2 && lane.type == MidiLane.Type.CHANNEL_PRESSURE && lane.number == 0,
                "channels count from 1 in the ref and from 0 in Bitwig; only Control Change has a number");
        MidiLane cc = MidiLane.parse("midi/16/cc/119");
        assertTrue(cc.channel == 15 && cc.type == MidiLane.Type.CHANNEL_CONTROLLER && cc.number == 119);
        assertEquals("midi/16/cc/119", MidiLane.id(15, "CHANNEL_CONTROLLER", 119));
        assertEquals("midi/1/pitchBend", MidiLane.id(0, "PITCH_BEND", 0));
        assertNull(MidiLane.id(0, "NRPN", 7), "an NRPN lane has no ref");
        assertThrows(IllegalArgumentException.class, () -> MidiLane.parse("midi/1/nrpn/7"));
        for (String id : List.of("midi/0/cc/1", "midi/1/cc/120", "midi/1/nrpn/7", "midi/1/pitchBend/0"))
            bad("automation.points.get", get(id));
    }

    @Test
    void writeChecksSafetyAndRunsThePlanOnTheLane() {
        Fixture playing = new Fixture(true);
        assertRpcError("unsafe_state", playing.start("automation.points.set", set(points(point(0, 0.5, "hold")))));
        assertTrue(playing.lane.edits == 0, "playing transport blocks automation writes before native access");
        Fixture f = new Fixture(false);
        JsonObject p = set(points(point(2, 0.25, "linear"), point(3, 0.75, "hold")));
        p.add("range", range(2, 6));
        JsonObject created = f.call("automation.points.set", p);
        assertTrue(
                created.get("outcome").getAsString().equals("applied")
                        && created.get("verification").getAsString().equals("native_readback")
                        && created.get("laneCreated").getAsBoolean()
                        && created.get("nativeUndo").getAsBoolean()
                        && created.getAsJsonObject("previous")
                                .get("pointsHash")
                                .getAsString()
                                .equals(EMPTY)
                        && created.getAsJsonObject("summary").equals(AutomationPlanTest.summary(2, 0, 0, 0))
                        && created.getAsJsonObject("lane").get("count").getAsInt() == 2,
                created.toString());
        p.remove("expect");
        JsonObject again = f.call("automation.points.set", p);
        assertTrue(
                again.get("outcome").getAsString().equals("already_matched")
                        && !again.get("nativeUndo").getAsBoolean()
                        && !again.get("laneCreated").getAsBoolean()
                        && f.lane.writes == 1,
                "a replay writes nothing: " + again);
        JsonObject curved = point(3, 0.75, "hold");
        curved.addProperty("curve", 0.5);
        JsonObject bend = set(points(curved));
        bend.remove("expect");
        JsonObject bent = f.call("automation.points.set", bend);
        assertEquals(
                0.5,
                bent.getAsJsonArray("points")
                        .get(1)
                        .getAsJsonObject()
                        .get("curve")
                        .getAsDouble());
        assertEquals(AutomationPlanTest.summary(0, 1, 0, 0), bent.getAsJsonObject("summary"));
        JsonObject random = point(3, 0.75, "hold");
        random.addProperty("spread", 0.25);
        JsonObject spread = set(points(random));
        spread.remove("expect");
        assertEquals(
                0.25,
                f.call("automation.points.set", spread)
                        .getAsJsonArray("points")
                        .get(1)
                        .getAsJsonObject()
                        .get("spread")
                        .getAsDouble());
        JsonObject moved = set(points(point(3, 0.5, "hold")));
        moved.remove("expect");
        assertEquals(
                0.25,
                f.call("automation.points.set", moved)
                        .getAsJsonArray("points")
                        .get(1)
                        .getAsJsonObject()
                        .get("spread")
                        .getAsDouble(),
                "a value update keeps the point's spread");
        JsonObject restored = set(points(point(3, 0.75, "hold")));
        restored.remove("expect");
        f.call("automation.points.set", restored);
        JsonObject display = point(4, 0, "linear");
        display.add("value", HostFixture.json("{\"display\": \"-6 dB\"}"));
        JsonObject shown = set(points(display));
        shown.remove("expect");
        JsonObject written = f.call("automation.points.set", shown);
        assertEquals(List.of("-6 dB"), f.lane.lastDisplays, "the requested displays reach the adapter");
        assertEquals(
                "-6.0 dB",
                written.getAsJsonArray("points")
                        .get(2)
                        .getAsJsonObject()
                        .get("display")
                        .getAsString());
        display.add("value", HostFixture.json("{\"display\": \"800 Hz\"}"));
        HostOperation refused = f.start("automation.points.set", shown);
        f.drain();
        assertRpcError("unsupported_unit", refused);
        assertTrue(!refused.dispatched() && f.host.services.holds.list().isEmpty(), "a refused display writes nothing");
        JsonObject all = set(new JsonArray());
        all.remove("expect");
        all.addProperty("range", "all");
        JsonObject cleared = f.call("automation.points.set", all);
        assertTrue(
                cleared.getAsJsonObject("summary").get("removed").getAsInt() == 3 && f.lane.lane.isEmpty(),
                "range all with no points clears the lane");
    }

    static JsonObject shift(double start, double end, double offset) {
        JsonObject p = get("volume");
        JsonObject shift = new JsonObject();
        shift.add("range", range(start, end));
        shift.addProperty("offset", offset);
        p.add("shift", shift);
        return p;
    }

    @Test
    void aShiftMovesTheExistingPointsOfARangeAndNothingOutsideIt() {
        accepted("automation.points.set", shift(8, 16, -3));
        bad("automation.points.set", shift(8, 4, -3));
        JsonObject both = shift(8, 16, -3);
        both.add("range", range(0, 4));
        assertRpcError("invalid_params", () -> AutomationModule.validateParams("automation.points.set", both));
        JsonObject neither = get("volume");
        bad("automation.points.set", neither);
        JsonObject twice = set(points(point(0, 0.5, "linear")));
        twice.add("shift", shift(8, 16, -3).getAsJsonObject("shift"));
        bad("automation.points.set", twice);
        assertRpcError(
                "invalid_params", () -> AutomationModule.validateParams("automation.points.set", shift(8, 8, -3)));
        Fixture f = new Fixture(false);
        JsonObject seed = set(points(point(0, 0.5, "linear"), point(8, 0.5, "linear"), point(16, 0.5, "linear")));
        seed.remove("expect");
        f.call("automation.points.set", seed);
        JsonObject shifted = f.call("automation.points.set", shift(4, 12, -3));
        assertEquals("applied", shifted.get("outcome").getAsString());
        assertEquals("[4.0, 4.0, 8.0, 12.0, 12.0]", beats(shifted), "the read lists the shifted range");
        JsonArray rows = shifted.getAsJsonArray("points");
        assertEquals("-27.0 dB", rows.get(0).getAsJsonObject().get("display").getAsString());
        assertEquals("-30.0 dB", rows.get(1).getAsJsonObject().get("display").getAsString());
        assertEquals(0, shifted.getAsJsonObject("summary").get("clamped").getAsInt());
        assertEquals(0.5, rows.get(0).getAsJsonObject().get("value").getAsDouble());
        assertEquals(0.5, rows.get(4).getAsJsonObject().get("value").getAsDouble());
        assertEquals(0.5 - 3.0 / 66, rows.get(2).getAsJsonObject().get("value").getAsDouble(), 1e-9);
    }

    @Test
    void aStepAtTheOriginIsRefusedBeforeEvenTheFirstPointIsWritten() {
        Fixture f = new Fixture(false);
        JsonObject p = set(points(point(0, 0.3, "linear"), point(0.0000001, 0.5, "hold"), point(4, 0.8, "linear")));
        p.remove("expect");
        HostOperation refused = f.start("automation.points.set", p);
        f.drain();
        assertRpcError("unsupported_scope", refused);
        assertEquals(0, f.lane.writes);
        assertTrue(f.host.services.holds.list().isEmpty());
    }

    @Test
    void aShiftBehindAnAutomationClipIsRefusedLikeARangeWrite() {
        Fixture f = new Fixture(false);
        JsonObject seed = set(points(point(0, 0.5, "linear"), point(16, 0.5, "linear")));
        seed.remove("expect");
        f.call("automation.points.set", seed);
        f.call("automation.clips.insert", arranged("automation.clips.insert", 4, 4));
        HostOperation refused = f.start("automation.points.set", shift(2, 12, -3));
        f.drain();
        assertRpcError("overlap", refused);
    }

    static JsonObject transport(String id) {
        JsonObject p = new JsonObject();
        p.add("target", Refs.parameter(Refs.transport(), id, null));
        return p;
    }

    @Test
    void aTransportLaneIsTheProjectsWithoutATrackOrAScope() {
        Fixture f = new Fixture(false);
        accepted("automation.points.get", transport("timeSignature"));
        JsonObject read = f.call("automation.points.get", transport("tempo"));
        assertTrue(
                f.lane.lastTarget.kind == AutomationModule.Target.Kind.TRANSPORT
                        && f.lane.lastTarget.device == null
                        && f.lane.lastTarget.clip == null
                        && f.lane.lastProxy instanceof Project
                        && f.lane.lastId == null
                        && read.get("ref").equals(transport("tempo").get("target")),
                "a transport lane goes to the controller Project, with no track id: " + read);
        JsonObject write = transport("tempo");
        write.add("points", points(point(0, 0.25, "linear")));
        JsonObject applied = f.call("automation.points.set", write);
        assertTrue(
                applied.get("outcome").getAsString().equals("applied")
                        && f.host.services.holds.list().isEmpty(),
                applied.toString());
        JsonObject scoped = transport("tempo");
        JsonObject scope = new JsonObject();
        scope.add("clip", Refs.launcherClip(TRACK, Refs.scene(0, null), "Riff"));
        scoped.add("scope", scope);
        assertRpcError("unsupported_scope", f.start("automation.points.get", scoped));
        assertEquals(1, f.lane.reads, "refused before native access");
        Fixture playing = new Fixture(true);
        assertRpcError("unsafe_state", playing.start("automation.points.set", write));
        assertEquals(0, playing.lane.edits, "a transport lane write needs stopped transport too");
    }

    /** Measured on 6.1.4 and 6.1.7: the tempo lane reads hold, a curve and a spread back as linear, 0, 0. */
    @Test
    void theTempoLaneTakesOnlyLinearPointsWithoutACurveOrSpread() {
        JsonObject hold = point(0, 0.25, "hold");
        JsonObject curved = point(0, 0.25, "linear");
        curved.addProperty("curve", 0.5);
        JsonObject spread = point(0, 0.25, "linear");
        spread.addProperty("spread", 0.1);
        Fixture f = new Fixture(false);
        for (JsonObject shaped : new JsonObject[] {hold, curved, spread}) {
            JsonObject write = transport("tempo");
            write.add("points", points(shaped));
            write.addProperty("range", "all");
            accepted("automation.points.set", write);
            assertRpcError("unsupported_scope", f.start("automation.points.set", write));
        }
        assertTrue(f.lane.edits == 0 && f.host.services.holds.list().isEmpty(), "refused before any write or hold");
        JsonObject flat = point(4, 0.5, "linear");
        flat.addProperty("curve", 0);
        flat.addProperty("spread", 0);
        JsonObject omitted = point(8, 0.5, "linear");
        omitted.remove("interpolation");
        JsonObject linear = transport("tempo");
        linear.add("points", points(flat, omitted));
        assertEquals(
                "applied",
                f.call("automation.points.set", linear).get("outcome").getAsString());
        JsonObject key = transport("rootKey");
        key.add("points", points(point(0, 0.25, "hold")));
        assertEquals(
                "applied", f.call("automation.points.set", key).get("outcome").getAsString());
    }

    @Test
    void aClipScopeNamesTheLauncherClipOnTheParametersTrack() {
        Scoped c = new Scoped(2);
        LauncherFake f = c.f;
        AutomationFake lane = c.lane;
        JsonObject p = c.p, scope = c.scope;
        JsonObject read = f.call("automation.points.get", p);
        assertTrue(
                lane.lastTarget.clip.scene == 2
                        && lane.lastTarget.clip.name.equals("Riff")
                        && lane.lastTarget.clip.slot != null
                        && read.get("scope").equals(scope),
                "the adapter gets the launcher clip's slot, name and scene: " + read);
        JsonObject elsewhere = p.deepCopy();
        elsewhere
                .getAsJsonObject("scope")
                .getAsJsonObject("clip")
                .add("track", Refs.track("33333333-3333-3333-3333-333333333333", "Other"));
        assertRpcError("invalid_target", f.startAndDrain("automation.points.get", elsewhere));
        JsonObject renamed = p.deepCopy();
        renamed.getAsJsonObject("scope").getAsJsonObject("clip").addProperty("name", "Hook");
        assertRpcError("target_changed", f.startAndDrain("automation.points.get", renamed));
        assertEquals(1, lane.reads, "a refused scope reaches no native access");
        JsonObject write = p.deepCopy();
        write.add("points", points(point(0, 0.5, "hold")));
        HostOperation missing = f.startAndDrain("automation.points.set", write);
        assertEquals("automation.clips.insert", assertRpcError("target_not_found", missing).next);
        assertTrue(lane.writes == 0 && !missing.dispatched(), "no automation clip is created or written");
        lane.exists = true;
        JsonObject applied = f.call("automation.points.set", write);
        assertEquals("applied", applied.get("outcome").getAsString(), "an existing automation clip is written");
    }

    @Test
    void aHoldPlacedWhileWaitingOnLauncherSceneScrollRefusesBeforeDispatch() {
        Scoped quarantined = new Scoped(33);
        quarantined.f.scenes = 40;
        quarantined.f.scrollEchoMs = 50;
        quarantined.lane.exists = true;
        JsonObject write = quarantined.p.deepCopy();
        write.add("points", points(point(0, 0.5, "hold")));
        HostOperation waiting = quarantined.f.start("automation.points.set", write);
        quarantined.f.next();
        assertFalse(waiting.result.isDone());
        quarantined.f.services.holds.place("automation.quarantine", "Earlier automation write failed.");
        quarantined.f.drain(waiting);
        assertRpcError("unresolved", waiting);
        assertFalse(waiting.dispatched());
        assertEquals(0, quarantined.lane.writes);

        Scoped busy = new Scoped(33);
        busy.f.scenes = 40;
        busy.f.scrollEchoMs = 50;
        busy.lane.exists = true;
        JsonObject busyWrite = busy.p.deepCopy();
        busyWrite.add("points", points(point(0, 0.5, "hold")));
        HostOperation waitingBusy = busy.f.start("automation.points.set", busyWrite);
        busy.f.next();
        assertFalse(waitingBusy.result.isDone());
        busy.f.services.holds.inFlight("automation.pending", "Other automation op.");
        busy.f.drain(waitingBusy);
        assertRpcError("busy", waitingBusy);
        assertFalse(waitingBusy.dispatched());
        assertEquals(0, busy.lane.writes);
    }

    @Test
    void insertCreatesTheAutomationClipOnceAndThenItTakesPoints() {
        Scoped c = new Scoped(2);
        LauncherFake f = c.f;
        AutomationFake lane = c.lane;
        JsonObject p = c.p, scope = c.scope;
        accepted("automation.clips.insert", p);
        JsonObject created = f.call("automation.clips.insert", p);
        assertTrue(
                created.get("outcome").getAsString().equals("applied")
                        && created.get("verification").getAsString().equals("native_readback")
                        && created.getAsJsonObject("lane").get("exists").getAsBoolean()
                        && created.getAsJsonObject("lane").get("count").getAsInt() == 1
                        && created.getAsJsonArray("points")
                                        .get(0)
                                        .getAsJsonObject()
                                        .get("value")
                                        .getAsDouble()
                                == lane.current
                        && created.get("laneCreated").getAsBoolean()
                        && created.get("nativeUndo").getAsBoolean()
                        && created.get("selectionSideEffect").getAsString().equals("none")
                        && created.get("scope").equals(scope)
                        && lane.lastTarget.clip.scene == 2
                        && f.services.holds.list().isEmpty(),
                created.toString());
        JsonObject again = f.call("automation.clips.insert", p);
        assertTrue(
                again.get("outcome").getAsString().equals("already_matched")
                        && !again.get("nativeUndo").getAsBoolean()
                        && !again.get("laneCreated").getAsBoolean()
                        && lane.inserts == 1,
                "an existing automation clip is not created again: " + again);
        JsonObject write = p.deepCopy();
        write.add("points", points(point(0, 0.5, "hold")));
        assertEquals(
                "applied", f.call("automation.points.set", write).get("outcome").getAsString());
    }

    @Test
    void insertNeedsAClipScopeOnATrackLaneAndAStoppedTransport() {
        bad("automation.clips.insert", get("volume"));
        Fixture f = new Fixture(false);
        JsonObject tempo = transport("tempo");
        JsonObject scope = new JsonObject();
        scope.add("clip", Refs.launcherClip(TRACK, Refs.scene(0, null), "Riff"));
        tempo.add("scope", scope);
        assertRpcError("unsupported_scope", f.start("automation.clips.insert", tempo));
        JsonObject volume = get("volume");
        volume.add("scope", scope);
        Fixture playing = new Fixture(true);
        assertRpcError("unsafe_state", playing.start("automation.clips.insert", volume));
        assertEquals(0, playing.lane.inserts + f.lane.inserts, "refused before native access");
    }

    @Test
    void anInsertThatDoesNotReadBackIsUnknownAndHoldsWrites() {
        Scoped c = new Scoped(0);
        LauncherFake f = c.f;
        AutomationFake lane = c.lane;
        JsonObject p = c.p;
        lane.afterWrite = points -> lane.exists = false;
        HostOperation failed = f.startAndDrain("automation.clips.insert", p);
        assertTrue(failed.dispatched(), "failure happened after dispatch");
        assertUnknown("readback_mismatch", failed);
        assertRpcError("unresolved", f.startAndDrain("automation.clips.insert", p));
    }

    @Test
    void anInsertOnAnUnsupportedRangeIsRefusedBeforeDispatch() {
        Scoped c = new Scoped(0);
        c.lane.unsupportedRange = true;
        HostOperation refused = c.f.startAndDrain("automation.clips.insert", c.p);
        assertRpcError("unsupported_scope", refused);
        assertTrue(
                !refused.dispatched()
                        && c.lane.inserts == 0
                        && c.f.services.holds.list().isEmpty(),
                "nothing is created and no hold is left");
    }

    static JsonObject arranged(String method, double start, double length) {
        JsonObject p = get("volume"), scope = new JsonObject(), clip = new JsonObject();
        clip.addProperty("start", start);
        clip.addProperty("length", length);
        scope.add("automationClip", clip);
        p.add("scope", scope);
        if (method.equals("automation.points.set")) p.add("points", points(point(1, 0.7, "hold")));
        return p;
    }

    @Test
    void anArrangerAutomationClipIsInsertedOnceBesideTheOthersAndTakesScopedPoints() {
        Fixture f = new Fixture(false);
        JsonObject p = arranged("automation.clips.insert", 45, 4);
        accepted("automation.clips.insert", p);
        JsonObject created = f.call("automation.clips.insert", p);
        JsonObject clip = created.getAsJsonArray("automationClips").get(0).getAsJsonObject();
        assertTrue(
                created.get("outcome").getAsString().equals("applied")
                        && created.getAsJsonObject("lane").get("exists").getAsBoolean()
                        && created.get("laneCreated").getAsBoolean()
                        && created.get("selectionSideEffect").getAsString().equals("none")
                        && clip.get("start").getAsDouble() == 45
                        && clip.get("length").getAsDouble() == 4
                        && clip.get("playStart").getAsDouble() == 1
                        && f.lane.lastTarget.automationClip.equals(new AutomationLane.Span(45, 4))
                        && f.lane.lastTarget.clip == null,
                created.toString());
        JsonObject again = f.call("automation.clips.insert", p);
        assertTrue(
                again.get("outcome").getAsString().equals("already_matched") && f.lane.inserts == 1, again.toString());
        HostOperation overlapping = f.start("automation.clips.insert", arranged("automation.clips.insert", 47, 4));
        f.drain();
        assertRpcError("overlap", overlapping);
        assertTrue(!overlapping.dispatched() && f.lane.inserts == 1, "an overlapping clip is never inserted");
        JsonObject beside = f.call("automation.clips.insert", arranged("automation.clips.insert", 32, 13));
        assertEquals(2, beside.getAsJsonArray("automationClips").size(), "a clip that only touches another is fine");
        JsonObject written = f.call("automation.points.set", arranged("automation.points.set", 45, 4));
        assertEquals("applied", written.get("outcome").getAsString(), written.toString());
    }

    @Test
    void anInsertedArrangerClipTakesTheLaneInsideItAndTheLaneKeepsTheRest() {
        Fixture f = new Fixture(false);
        JsonObject seed = set(points(
                point(0, 0.2, "linear"),
                point(8, 0.4, "linear"),
                point(12, 0.6, "linear"),
                point(16, 0.8, "linear"),
                point(24, 0.3, "linear")));
        seed.remove("expect");
        f.call("automation.points.set", seed);
        JsonObject clip = f.call("automation.clips.insert", arranged("automation.clips.insert", 8, 8));
        JsonObject lane = f.call("automation.points.get", get("volume"));
        assertEquals("[0.0, 4.0, 8.0]", beats(clip), "the clip holds the lane's points over its range: " + clip);
        assertEquals("[0.0, 8.0, 16.0, 24.0]", beats(lane), "the lane keeps its points outside the clip: " + lane);
        assertEquals(
                "hold",
                lane.getAsJsonArray("points")
                        .get(1)
                        .getAsJsonObject()
                        .get("interpolation")
                        .getAsString(),
                "the lane point at the clip's start holds");
        JsonObject second = f.call("automation.clips.insert", arranged("automation.clips.insert", 18, 4));
        assertEquals("[2.0, 6.0]", beats(second), "a clip over a ramp takes the values at its edges: " + second);
        assertEquals(
                "[0.0, 4.0, 8.0]",
                beats(f.call("automation.points.get", arranged("automation.points.get", 8, 8))),
                "each clip keeps its own points");
    }

    static String beats(JsonObject read) {
        List<Double> out = new ArrayList<>();
        for (JsonElement point : read.getAsJsonArray("points"))
            out.add(point.getAsJsonObject().get("beat").getAsDouble());
        return out.toString();
    }

    @Test
    void aScopedWriteNeedsTheArrangerAutomationClip() {
        Fixture f = new Fixture(false);
        HostOperation missing = f.start("automation.points.set", arranged("automation.points.set", 8, 8));
        f.drain();
        assertEquals("automation.clips.insert", assertRpcError("target_not_found", missing).next);
        assertEquals(0, f.lane.writes, "a point write never creates the clip");
    }

    @Test
    void anArrangerInsertThatDoesNotReadBackIsUnknown() {
        Fixture f = new Fixture(false);
        f.lane.afterWrite = points -> f.lane.clips.clear();
        HostOperation failed = f.start("automation.clips.insert", arranged("automation.clips.insert", 8, 8));
        f.drain();
        assertUnknown("readback_mismatch", failed);
    }

    @Test
    void laneWritesStayClearOfArrangerAutomationClips() {
        Fixture f = new Fixture(false);
        f.lane.clips.add(new AutomationLane.ArrangerClip(new AutomationLane.Span(8, 8), 0, false, 0, 8));
        JsonObject inside = set(points(point(10, 0.5, "hold")));
        inside.remove("expect");
        JsonObject crossing = set(points());
        crossing.remove("expect");
        crossing.add("range", range(4, 20));
        JsonObject all = crossing.deepCopy();
        all.addProperty("range", "all");
        for (JsonObject p : List.of(inside, crossing, all)) {
            HostOperation refused = f.start("automation.points.set", p);
            f.drain();
            assertEquals("automation.points.set", assertRpcError("overlap", refused).next, p.toString());
            assertFalse(refused.dispatched(), "nothing is written behind a clip");
        }
        JsonObject edges = set(points(point(8, 0.5, "hold"), point(16, 0.5, "hold")));
        edges.remove("expect");
        assertEquals(
                "applied", f.call("automation.points.set", edges).get("outcome").getAsString());
        JsonObject after = set(points(point(20, 0.5, "hold")));
        after.remove("expect");
        after.add("range", range(16, 24));
        assertEquals(
                "applied", f.call("automation.points.set", after).get("outcome").getAsString());
        JsonObject read = f.call("automation.points.get", get("volume"));
        assertEquals(
                8,
                read.getAsJsonArray("automationClips")
                        .get(0)
                        .getAsJsonObject()
                        .get("length")
                        .getAsDouble());
    }

    @Test
    void anArrangerScopeIsOneOfTheScopesAndNotOnTransportLanes() {
        JsonObject both = arranged("automation.points.get", 0, 4);
        both.getAsJsonObject("scope").add("clip", Refs.launcherClip(TRACK, Refs.scene(0, null), "Riff"));
        bad("automation.points.get", both);
        bad("automation.points.get", arranged("automation.points.get", 0, 0));
        bad("automation.clips.insert", arranged("automation.clips.insert", 0, 1e-9));
        JsonObject tempo = transport("tempo");
        tempo.add("scope", arranged("automation.points.get", 0, 4).get("scope"));
        Fixture f = new Fixture(false);
        assertRpcError("unsupported_scope", f.start("automation.points.get", tempo));
    }

    static JsonObject ofArrangerClip(String method, double start) {
        JsonObject p = get("volume"), scope = new JsonObject();
        scope.add("clip", Refs.arrangerClip(TRACK, start, "Riff"));
        p.add("scope", scope);
        if (method.equals("automation.points.set")) p.add("points", points(point(1, 0.7, "hold")));
        return p;
    }

    @Test
    void anArrangerClipsOwnAutomationClipIsTheOneAtItsPlace() {
        Fixture f = new Fixture(false);
        f.lane.arrangerClips.put(16.0, new AutomationLane.Span(16, 4));
        JsonObject p = ofArrangerClip("automation.clips.insert", 16);
        accepted("automation.clips.insert", p);
        HostOperation missing = f.start("automation.points.set", ofArrangerClip("automation.points.set", 16));
        f.drain();
        assertEquals("automation.clips.insert", assertRpcError("target_not_found", missing).next);
        JsonObject created = f.call("automation.clips.insert", p);
        assertTrue(
                created.get("outcome").getAsString().equals("applied")
                        && f.lane.lastTarget.automationClip.equals(new AutomationLane.Span(16, 4))
                        && f.lane.lastTarget.arrangerClip.equals(Refs.arrangerClip(TRACK, 16, "Riff"))
                        && created.getAsJsonObject("scope").has("clip"),
                created.toString());
        JsonObject written = f.call("automation.points.set", ofArrangerClip("automation.points.set", 16));
        JsonObject read = f.call("automation.points.get", arranged("automation.points.get", 16, 4));
        assertTrue(
                written.get("outcome").getAsString().equals("applied")
                        && read.getAsJsonObject("lane")
                                .get("pointsHash")
                                .equals(written.getAsJsonObject("lane").get("pointsHash")),
                "the clip scope and the automationClip scope name the same automation clip: " + read);
        assertEquals(
                "already_matched",
                f.call("automation.clips.insert", p).get("outcome").getAsString());
        HostOperation gone = f.start("automation.points.get", ofArrangerClip("automation.points.get", 32));
        f.drain();
        assertRpcError("target_not_found", gone);
    }

    @Test
    void anEmptyWriteNeedsNoAutomationClip() {
        AutomationLane.Observed none = AutomationFake.observed(false, List.of(), List.of());
        AutomationPlan.Write nothing = new AutomationPlan(null, List.of(), null).apply(none);
        assertSame(nothing, AutomationModule.inClip(nothing, none), "nothing to write needs no clip");
    }

    @Test
    void aClipScopeOnAnotherTrackIsAnInvalidTarget() {
        Fixture f = new Fixture(false);
        String other = "33333333-3333-3333-3333-333333333333";
        f.host.tracks[1].child("channelId").emit(other);
        JsonObject p = get("volume");
        JsonObject scope = new JsonObject();
        scope.add("clip", Refs.launcherClip(Refs.track(other, "Track 1"), Refs.scene(0, null), "Riff"));
        p.add("scope", scope);
        assertRpcError("invalid_target", f.start("automation.points.get", p));
        scope.add("clip", Refs.arrangerClip(Refs.track(other, "Track 1"), 0, "Riff"));
        assertRpcError("invalid_target", f.start("automation.points.get", p));
        assertEquals(0, f.lane.reads, "refused before any launcher or native access");
    }

    @Test
    void aDeviceParameterInsideAChainIsATargetOnItsRootDevice() {
        Fixture f = new Fixture(false);
        f.observeDevice("Poly Grid");
        JsonObject result = f.call("automation.points.get", nestedGet());
        AutomationModule.Target target = f.lane.lastTarget;
        assertTrue(
                target.kind == AutomationModule.Target.Kind.DEVICE
                        && target.device.ref().get("name").getAsString().equals("Poly Grid")
                        && target.parameterId().equals("CONTENTS/PID1")
                        && result.has("lane"),
                "the parameter ref and its root device reach the adapter");
        JsonObject grid = f.call("automation.points.get", gridGet("CUTOFF"));
        assertTrue(
                f.lane.lastTarget.kind == AutomationModule.Target.Kind.GRID
                        && f.lane.lastTarget.moduleId().toString().equals(MODULE)
                        && grid.has("lane"),
                "a Grid module parameter names its module");
    }

    @Test
    void aTrackListsItsLanesWithTheRefsPointsGetTakes() {
        Fixture f = new Fixture(false);
        f.observeDevice("Poly Grid");
        f.host.tracks[0].child("createDeviceBank").item(0).child("isPlugin").emit(false);
        JsonObject sendRef = Refs.send(TRACK, 0, "FX 1");
        Object proxy = new Object();
        f.host.services.sendRefs = track -> List.of(sendRef);
        f.host.services.sends = ref -> new AutomationModule.Send() {
            @Override
            public int trackSlot() {
                return 0;
            }

            @Override
            public Object proxy() {
                return proxy;
            }

            @Override
            public dev.bitwigagent.host.RequestSnapshot snapshot() {
                return new dev.bitwigagent.host.RequestSnapshot();
            }
        };
        Object volume = new Object(),
                pan = new Object(),
                level = new Object(),
                cc = new Object(),
                frequency = new Object(),
                chained = new Object(),
                mute = new Object();
        List<AutomationFake.Native> points = AutomationFake.natives(
                List.of(new AutomationLane.Point(0, 0.25, true, 0), new AutomationLane.Point(4, 0.75, false, 0.5)));
        JsonObject cc74 = Refs.parameter(TRACK, "midi/1/cc/74", null);
        f.lane.midiLanes.add("midi/1/cc/74");
        f.lane.candidateParameters.put(Refs.parameter(TRACK, "volume", null), volume);
        f.lane.candidateParameters.put(Refs.parameter(TRACK, "pan", null), pan);
        f.lane.candidateParameters.put(Refs.parameter(sendRef, "level", null), level);
        f.lane.candidateParameters.put(cc74, cc);
        f.lane.deviceParameters.put(frequency, "CONTENTS/PID1");
        f.lane.trackLanes.add(new AutomationFake.TrackLane(pan, "Pan", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(volume, "Volume", points, 2, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(level, "FX 1", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(cc, null, points.subList(0, 1), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(frequency, "Frequency", List.of(), 1, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(chained, "Cutoff", points, 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(mute, "Mute", points, 0, false));
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        HostOperation op = f.host.start(f.host.services.automation(f.lane), "automation.lanes.list", p);
        f.drain();
        JsonObject result = op.result.join();
        JsonArray lanes = result.getAsJsonArray("lanes");
        assertEquals(TRACK, result.get("ref"));
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals("6.1.10", result.get("nativeVersion").getAsString());
        assertEquals(7, lanes.size(), "every lane is listed, in the order Bitwig holds them");
        assertEquals(
                Refs.parameter(TRACK, "pan", null),
                lanes.get(0).getAsJsonObject().get("target"));
        assertEquals(
                Refs.parameter(TRACK, "volume", null),
                lanes.get(1).getAsJsonObject().get("target"));
        assertEquals(
                Refs.parameter(sendRef, "level", null),
                lanes.get(2).getAsJsonObject().get("target"));
        assertEquals(cc74, lanes.get(3).getAsJsonObject().get("target"));
        assertEquals(
                Refs.parameter(Refs.device(TRACK, 0, "Poly Grid"), "CONTENTS/PID1", "Frequency"),
                lanes.get(4).getAsJsonObject().get("target"));
        for (int i = 0; i < 5; i++) assertFalse(lanes.get(i).getAsJsonObject().has("reason"));
        JsonObject volumeLane = lanes.get(1).getAsJsonObject();
        f.lane.lane = points;
        f.lane.exists = true;
        JsonObject read = f.call("automation.points.get", get("volume"));
        assertEquals(
                read.getAsJsonObject("lane").get("pointsHash"),
                volumeLane.get("pointsHash"),
                "the hash is the one automation.points.get returns");
        assertEquals(2, volumeLane.get("count").getAsInt());
        assertEquals(2, volumeLane.get("automationClips").getAsInt());
        assertEquals("Volume", volumeLane.get("name").getAsString());
        assertTrue(lanes.get(3).getAsJsonObject().get("name").isJsonNull(), "an unreadable name is null");
        assertEquals(EMPTY, lanes.get(0).getAsJsonObject().get("pointsHash").getAsString());
        JsonObject unmatched = lanes.get(5).getAsJsonObject();
        assertTrue(
                unmatched.get("target").isJsonNull()
                        && unmatched.get("reason").getAsString().contains("not mapped")
                        && unmatched.get("name").getAsString().equals("Cutoff")
                        && unmatched.get("count").getAsInt() == 2,
                "a lane of an unmapped parameter is listed with a null target and why");
        assertTrue(
                lanes.get(6).getAsJsonObject().get("pointsHash").isJsonNull()
                        && lanes.get(6)
                                .getAsJsonObject()
                                .get("pointsHashReason")
                                .getAsString()
                                .contains("boolean"),
                "a boolean lane's values are not read, so it has no hash, and says why");
        assertFalse(volumeLane.has("pointsHashReason"));
        assertEquals(
                List.of("volume", "pan", "level", "midi/1/cc/74"),
                f.lane.lastCandidates.stream().map(c -> c.parameterId()).collect(java.util.stream.Collectors.toList()),
                "the candidates are volume, pan, the send window's levels and the MIDI lanes");
        assertEquals(1, f.lane.lastDevices.size());
        assertEquals(proxy, f.lane.lastCandidates.get(2).send);
    }

    @Test
    void aDeviceInsideAChainAndNestedChainMapsInLanesList() {
        Fixture f = new Fixture(false);
        f.observeDevice("Instrument Layer");
        JsonObject root = Refs.device(TRACK, 0, "Instrument Layer");
        JsonObject outerChain = Refs.chain(root, MODULE, "Layer 1");
        JsonObject innerDevice = Refs.device(outerChain, 0, "FX Layer");
        JsonObject nestedChain = Refs.chain(innerDevice, "33333333-3333-3333-3333-333333333333", "Dry/Wet");
        JsonObject nestedDevice = Refs.device(nestedChain, HostLimits.DEVICES - 1, "Filter");
        Object innerParam = new Object(),
                nestedParam = new Object(),
                modulator = new Object(),
                gridModule = new Object(),
                remoteControl = new Object(),
                pastLimit = new Object();
        f.lane.deviceParameters.put(innerParam, "CONTENTS/PID2");
        f.lane.deviceOwners.put(innerParam, innerDevice);
        f.lane.deviceParameters.put(nestedParam, "CONTENTS/PID3");
        f.lane.deviceOwners.put(nestedParam, nestedDevice);
        f.lane.trackLanes.add(new AutomationFake.TrackLane(innerParam, "Mix", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(nestedParam, "Cutoff", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(modulator, "Rate", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(gridModule, "Pitch", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(remoteControl, "Macro 1", List.of(), 0, true));
        f.lane.trackLanes.add(new AutomationFake.TrackLane(pastLimit, "Gain", List.of(), 0, true));
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        JsonObject result = f.call("automation.lanes.list", p);
        JsonArray lanes = result.getAsJsonArray("lanes");
        assertEquals(6, lanes.size());
        JsonObject expectedInner = Refs.parameter(innerDevice, "CONTENTS/PID2", "Mix");
        JsonObject expectedNested = Refs.parameter(nestedDevice, "CONTENTS/PID3", "Cutoff");
        assertEquals(expectedInner, lanes.get(0).getAsJsonObject().get("target"));
        assertFalse(lanes.get(0).getAsJsonObject().has("reason"));
        assertEquals(expectedNested, lanes.get(1).getAsJsonObject().get("target"));
        assertFalse(lanes.get(1).getAsJsonObject().has("reason"));
        for (JsonObject target : List.of(expectedInner, expectedNested)) {
            HostFixture.REF_SCHEMA.apply(target);
            JsonObject readParams = new JsonObject();
            readParams.add("target", target);
            accepted("automation.points.get", readParams);
        }
        for (int i = 2; i < 6; i++) {
            JsonObject row = lanes.get(i).getAsJsonObject();
            assertTrue(row.get("target").isJsonNull());
            String reason = row.get("reason").getAsString();
            assertTrue(reason.contains("past index " + (HostLimits.DEVICES - 1)), reason);
            assertTrue(reason.contains("Remote Controls page"), reason);
            assertTrue(reason.contains("modulator"), reason);
            assertTrue(reason.contains("Grid module"), reason);
            assertFalse(reason.contains("parameter of a device inside a chain,"), reason);
        }
    }

    @Test
    void listingLanesWithoutNativeAccessIsAnErrorNotAnEmptyList() {
        Fixture f = new Fixture(false);
        f.lane.lanesFault = dev.bitwigagent.core.Errors.notApplied(
                dev.bitwigagent.core.Reason.NATIVE_UNAVAILABLE, "Automation lane listing bindings unavailable: x");
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        HostOperation op = f.start("automation.lanes.list", p);
        f.drain();
        assertRpcError("native_unavailable", op);
        JsonObject other = new JsonObject();
        other.add("target", Refs.track("99999999-9999-9999-9999-999999999999", "Gone"));
        assertRpcError("target_not_found", f.start("automation.lanes.list", other));
    }

    @Test
    void aSendOutsideTheObservedWindowIsNotACandidate() {
        Fixture f = new Fixture(false);
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        JsonObject result = f.call("automation.lanes.list", p);
        assertEquals(0, result.getAsJsonArray("lanes").size());
        assertEquals(
                List.of("volume", "pan"),
                f.lane.lastCandidates.stream().map(c -> c.parameterId()).collect(java.util.stream.Collectors.toList()));
    }

    @Test
    void listingLanesIsRefusedWhenTheTrackChangesUnderIt() {
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        Fixture queued = new Fixture(false);
        HostOperation op = queued.start("automation.lanes.list", p);
        queued.host.tracks[0].child("channelId").emit("22222222-2222-2222-2222-222222222222");
        queued.drain();
        assertRpcError("target_changed", op);
        assertTrue(queued.host.services.holds.list().isEmpty(), "a refused listing holds nothing");
        Fixture gone = new Fixture(false);
        gone.lane.duringLanes = () -> gone.host.tracks[0].child("exists").data = false;
        HostOperation after = gone.start("automation.lanes.list", p);
        gone.drain();
        assertRpcError("target_changed", after);
        Fixture closed = new Fixture(false);
        AutomationFake refusing = new AutomationFake(work -> {
            throw new IllegalStateException("document closed");
        });
        AutomationModule module = closed.host.services.automation(refusing);
        HostOperation unscheduled = closed.host.start(module, "automation.lanes.list", p);
        closed.drain();
        assertTrue(unscheduled.result.isCompletedExceptionally(), "a listing that cannot be scheduled fails");
        assertTrue(closed.host.services.holds.list().isEmpty(), "a listing that cannot be scheduled holds nothing");
    }

    @Test
    void gridTargetNeedsAnObservedDevice() {
        Fixture f = new Fixture(false);
        HostOperation op = f.start("automation.points.get", gridGet("CUTOFF"));
        f.drain();
        assertTrue(!rejection(op).unknown, "unobserved device is refused");
        assertTrue(f.lane.reads == 0, "grid target is refused before native access without an observed device");
    }

    @Test
    void pendingOperationIsBusy() {
        Fixture f = new Fixture(false);
        HostOperation first = f.start("automation.points.set", set(points(point(0, 0.5, "hold"))));
        assertTrue(
                f.host.services.holds.list().size() == 1
                        && !f.host.services.holds.list().get(0).ackable,
                "a running native operation is an in-flight hold");
        assertRpcError("busy", f.start("automation.points.get", get("pan")));
        f.drain();
        assertTrue(
                assertOutcome("applied", first) != null
                        && f.host.services.holds.list().isEmpty(),
                "the settled operation releases its hold");
    }

    @Test
    void unknownWriteHoldsWritesButNotReadsUntilAck() {
        Fixture f = new Fixture(false);
        f.lane.afterWrite = lane -> lane.clear();
        HostOperation failed = f.start("automation.points.set", set(points(point(0, 0.5, "hold"))));
        f.drain();
        assertTrue(failed.dispatched(), "failure happened after dispatch");
        assertUnknown("readback_mismatch", failed);
        String next = assertRpcError("unresolved", f.start("automation.points.set", set(new JsonArray()))).next;
        assertTrue(
                next.contains("automation.points.get") && next.contains("ack automation.quarantine"),
                "the refusal says what to inspect and what to ack");
        assertTrue(!f.call("automation.points.get", get("pan")).has("outcome"), "reads stay available");
        List<Holds.View> holds = f.host.services.holds.list();
        assertTrue(
                holds.size() == 1
                        && holds.get(0).ackable
                        && holds.get(0).description.contains(ID),
                "the unknown write is an unresolved hold");
        f.host.services.holds.ack("automation.quarantine");
        f.lane.afterWrite = lane -> {};
        HostOperation after = f.start("automation.points.set", set(points(point(0, 0.5, "hold"))));
        f.drain();
        assertOutcome("applied", after);
        Fixture before = new Fixture(false);
        before.lane.exists = true;
        before.lane.lane = AutomationFake.natives(List.of(new AutomationLane.Point(0, 0.5, true, 0)));
        HostOperation rejected = before.start("automation.points.set", set(new JsonArray()));
        before.drain();
        assertRpcError("target_changed", rejected);
        assertTrue(
                !rejected.dispatched() && before.host.services.holds.list().isEmpty(),
                "pre-dispatch refusal holds nothing");
    }

    @Test
    void aSendLevelIsATargetOnTheSendsTrack() {
        HostFixture host = new HostFixture();
        host.tracks[0].child("channelId").emit(ID);
        host.transport.child("isPlaying").emit(false);
        Object proxy = new Object();
        String[] name = {"FX 1"};
        JsonObject[] asked = {null};
        host.services.sends = ref -> {
            asked[0] = ref;
            return new AutomationModule.Send() {
                @Override
                public int trackSlot() {
                    return 0;
                }

                @Override
                public Object proxy() {
                    return proxy;
                }

                @Override
                public dev.bitwigagent.host.RequestSnapshot snapshot() {
                    return new dev.bitwigagent.host.RequestSnapshot().with(() -> name[0]);
                }
            };
        };
        AutomationFake lane = new AutomationFake(host.tasks::add);
        AutomationModule module = host.services.automation(lane);
        JsonObject send = Refs.send(TRACK, 0, "FX 1"), p = new JsonObject();
        p.add("target", Refs.parameter(send, "level", null));
        HostOperation op = host.start(module, "automation.points.get", p);
        host.drain();
        assertTrue(
                op.result.isDone() && !op.result.isCompletedExceptionally() && asked[0].equals(send),
                "the send ref is located through the mixer");
        assertTrue(
                lane.lastTarget.kind == AutomationModule.Target.Kind.SEND && lane.lastTarget.send == proxy,
                "the adapter gets the Send proxy");
        HostOperation moved = host.start(module, "automation.points.get", p);
        name[0] = "FX 2";
        host.drain();
        assertRpcError("target_changed", moved);
    }

    static JsonObject get(String kind) {
        JsonObject p = new JsonObject();
        p.add("target", Refs.parameter(TRACK, kind, null));
        return p;
    }

    static JsonObject gridGet(String parameterId) {
        JsonObject p = new JsonObject();
        JsonObject module = Refs.gridModule(Refs.device(TRACK, 0, "Poly Grid"), MODULE, "F: lp");
        p.add("target", Refs.parameter(module, parameterId, null));
        return p;
    }

    static JsonObject nestedGet() {
        JsonObject chain = Refs.chain(Refs.device(TRACK, 0, "Poly Grid"), MODULE, "Layer 1");
        JsonObject p = new JsonObject();
        p.add("target", Refs.parameter(Refs.device(chain, 0, "Filter"), "CONTENTS/PID1", "Frequency"));
        return p;
    }

    static JsonObject set(JsonArray points) {
        JsonObject p = get("volume");
        JsonObject expect = new JsonObject();
        expect.addProperty("pointsHash", EMPTY);
        p.add("expect", expect);
        p.add("points", points);
        return p;
    }

    static JsonObject range(double start, double end) {
        JsonObject r = new JsonObject();
        r.addProperty("start", start);
        r.addProperty("end", end);
        return r;
    }

    static JsonObject point(double beat, double value, String interpolation) {
        JsonObject n = new JsonObject();
        n.addProperty("beat", beat);
        n.addProperty("value", value);
        n.addProperty("interpolation", interpolation);
        return n;
    }

    static JsonArray points(JsonObject... points) {
        JsonArray a = new JsonArray();
        for (JsonObject n : points) a.add(n);
        return a;
    }

    static void bad(String m, JsonObject p) {
        assertRpcError("invalid_params", () -> accepted(m, p));
    }

    static void accepted(String m, JsonObject p) {
        AutomationModule.validateParams(m, HostBridge.checkSchema(HostFixture.SPECS, m, p));
    }

    /** A launcher clip "Riff" at {@code scene} and a volume target scoped to it, on a launcher fake. */
    static final class Scoped {
        final LauncherFake f = new LauncherFake();
        final AutomationFake lane = new AutomationFake(f.tasks::add);
        final JsonObject p = new JsonObject(), scope = new JsonObject();

        Scoped(int scene) {
            f.slots[scene].content = true;
            f.slots[scene].name = "Riff";
            AutomationModule module = f.services.automation(lane);
            for (String method : module.methods()) f.modules.put(method, module);
            p.add("target", Refs.parameter(f.track(), "volume", null));
            scope.add("clip", f.clip(scene));
            p.add("scope", scope);
        }
    }

    static final class Fixture {
        final HostFixture host = new HostFixture();
        final ScheduledTasks queue = host.tasks;
        final AutomationFake lane = new AutomationFake(queue::add);
        final AutomationModule module;

        Fixture(boolean playing) {
            host.tracks[0].child("channelId").emit(ID);
            host.transport.child("isPlaying").emit(playing);
            module = host.services.automation(lane);
        }

        void observeDevice(String name) {
            FakeHost bank = host.tracks[0].child("createDeviceBank");
            FakeHost device = bank.item(0);
            device.child("exists").emit(true);
            device.child("position").emit(0);
            device.child("deviceType").emit("Instrument");
            bank.child("itemCount").emit(1);
            device.child("name").emit(name);
        }

        HostOperation start(String m, JsonObject p) {
            return host.start(module, m, p);
        }

        void drain() {
            host.drain();
        }

        JsonObject call(String m, JsonObject p) {
            HostOperation op = start(m, p);
            drain();
            return op.result.join();
        }
    }

    @Test
    void aLaneOverTheReadBoundIsListedWithoutAHashAndTheFirstCandidateOfAParameterNamesItsLane() {
        Fixture f = new Fixture(false);
        JsonObject first = Refs.send(TRACK, 0, "FX 1"), second = Refs.send(TRACK, 1, "FX 2");
        f.host.services.sendRefs = track -> List.of(first, second);
        f.host.services.sends = ref -> new AutomationModule.Send() {
            @Override
            public int trackSlot() {
                return 0;
            }

            @Override
            public Object proxy() {
                return ref;
            }

            @Override
            public dev.bitwigagent.host.RequestSnapshot snapshot() {
                return new dev.bitwigagent.host.RequestSnapshot();
            }
        };
        Object shared = new Object(), big = new Object();
        f.lane.candidateParameters.put(Refs.parameter(first, "level", null), shared);
        f.lane.candidateParameters.put(Refs.parameter(second, "level", null), shared);
        f.lane.candidateParameters.put(Refs.parameter(TRACK, "volume", null), big);
        f.lane.trackLanes.add(new AutomationFake.TrackLane(shared, "FX", List.of(), 0, true));
        AutomationFake.TrackLane over = new AutomationFake.TrackLane(big, "Volume", List.of(), 0, true);
        over.events = AutomationLane.MAX_LANE + 1;
        f.lane.trackLanes.add(over);
        JsonObject p = new JsonObject();
        p.add("target", TRACK);
        HostOperation op = f.host.start(f.host.services.automation(f.lane), "automation.lanes.list", p);
        f.drain();
        JsonArray lanes = op.result.join().getAsJsonArray("lanes");
        assertEquals(
                Refs.parameter(first, "level", null),
                lanes.get(0).getAsJsonObject().get("target"));
        JsonObject row = lanes.get(1).getAsJsonObject();
        assertEquals(Refs.parameter(TRACK, "volume", null), row.get("target"), "a long lane is still mapped");
        assertEquals(AutomationLane.MAX_LANE + 1, row.get("count").getAsInt());
        assertTrue(row.get("pointsHash").isJsonNull());
        assertTrue(row.get("pointsHashReason").getAsString().contains("more than " + AutomationLane.MAX_LANE));
    }

    @Test
    void playbackStartingAfterNativeReadbackDoesNotFailOrQuarantineWrite() {
        Fixture f = new Fixture(false);
        HostOperation op = f.start("automation.points.set", set(points(point(0, 0.5, "hold"))));
        f.host.next();
        assertTrue(f.host.services.holds.held("automation.quarantine"));
        f.host.transport.child("isPlaying").emit(true);
        f.drain();
        assertEquals("applied", op.result.join().get("outcome").getAsString());
        assertTrue(f.host.services.holds.list().isEmpty());
    }

    @Test
    void aTargetLostBetweenNativeWriteAndControllerReadbackKeepsQuarantine() {
        Fixture f = new Fixture(false);
        HostOperation op = f.start("automation.points.set", set(points(point(0, 0.5, "hold"))));
        f.host.next();
        assertEquals(1, f.lane.writes);
        Holds holds = f.host.services.holds;
        assertRpcError("busy", () -> holds.ack("automation.quarantine"));
        holds.release("automation.pending", op);
        assertFalse(holds.held("automation.pending"));
        assertRpcError("busy", f.start("automation.points.set", set(new JsonArray())));
        f.host.tracks[0].child("exists").data = false;
        f.drain();
        assertUnknown("target_changed", op);
        assertFalse(holds.held("automation.pending"));
        assertRpcError("unresolved", f.start("automation.points.set", set(new JsonArray())));
        holds.ack("automation.quarantine");
        assertTrue(holds.list().isEmpty());
    }

    @Test
    void aSerializationFailureAfterAutomationReadbackRetainsTheHold() {
        Fixture f = new Fixture(false);
        f.lane.afterWrite = ignored -> f.lane.lastTarget.ref.addProperty("name", "a".repeat(HostLimits.RESPONSE_CHARS));
        HostOperation op = f.start("automation.points.set", set(points(point(1, 0.25, "hold"))));
        f.drain();
        assertUnknown("out_of_bounds", op);
        assertEquals(1, f.lane.writes);
        f.host.services.holds.ack("automation.quarantine");
    }
}
