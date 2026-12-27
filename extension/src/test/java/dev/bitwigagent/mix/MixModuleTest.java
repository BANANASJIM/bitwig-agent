package dev.bitwigagent.mix;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.TrackBankContentFilter;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.automation.AutomationPlan;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.DeviceSources;
import java.util.List;
import java.util.function.Function;
import java.util.function.Predicate;
import org.junit.jupiter.api.Test;

/** Behavioral fake-host tests; no claim about audio, routing, or native factory completion. */
public final class MixModuleTest {

    private static JsonObject set(String id, String json) {
        JsonObject p = HostFixture.json(json);
        p.add("target", HostFixture.track(id));
        return p;
    }

    private static String outcome(JsonObject result, String field) {
        return result.getAsJsonObject("fields")
                .getAsJsonObject(field)
                .get("outcome")
                .getAsString();
    }

    @Test
    void readsReturnRefsAndValueUnits() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject result = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A));
        assertEquals(HostFixture.track(HostFixture.A), result.getAsJsonObject("ref"));
        JsonObject volume = result.getAsJsonObject("volume");
        assertEquals(.5, volume.get("value").getAsDouble());
        assertEquals("-12 dB", volume.get("display").getAsString());
        assertEquals(Refs.parameter(HostFixture.track(HostFixture.A), "volume", null), volume.getAsJsonObject("ref"));
        assertEquals("0.00 %", result.getAsJsonObject("pan").get("display").getAsString());
        assertFalse(result.has("units") || result.has("volumeNormalized") || result.has("volumeDisplay"));
        JsonObject send = result.getAsJsonArray("sends").get(0).getAsJsonObject();
        assertEquals(Refs.send(HostFixture.track(HostFixture.A), 0, "Reverb"), send.getAsJsonObject("ref"));
        assertEquals("Reverb", send.get("name").getAsString());
        assertEquals(.25, send.getAsJsonObject("value").get("value").getAsDouble());
        assertEquals("-18 dB", send.getAsJsonObject("value").get("display").getAsString());
        assertTrue(send.get("enabled").getAsBoolean() && !send.get("preFader").getAsBoolean());
        assertEquals(32, result.getAsJsonObject("sendWindow").get("capacity").getAsInt());
        assertEquals(1, f.host.calls("createTrackBank"), "mix never creates a duplicate track bank");
        assertEquals(1, f.bank.calls("setContentFilter"));
        assertEquals(TrackBankContentFilter.ALL_CHANNELS, f.contentFilter);
    }

    @Test
    void aTrackListsItsMidiLanesReadNativelyOrSaysWhyNot() {
        HostFixture f = new HostFixture();
        JsonObject closed = f.call(f.services.mix(), "tracks.get", HostFixture.targeting(HostFixture.A));
        assertTrue(
                closed.get("midiLanes").isJsonNull()
                        && closed.get("midiLanesUnavailable").getAsString().length() > 0
                        && closed.has("volume"),
                "without native lanes the rest of the read stands");
        assertEquals(Refs.controls(HostFixture.track(HostFixture.A)), closed.get("controls"));
        List<String> ids = List.of("midi/1/cc/74", "midi/2/pitchBend");
        String[] asked = {null};
        Throwable[] fault = {null};
        AutomationModule.Access lanes = new AutomationModule.Access() {
            @Override
            public void execute(Runnable work) {
                f.tasks.add(work);
            }

            @Override
            public AutomationLane.Span place(Object proxy, String trackId, JsonObject clip, Runnable check) {
                throw new AssertionError();
            }

            @Override
            public AutomationLane.Observed read(
                    Object proxy, String id, AutomationModule.Target target, List<String> displays, Runnable check) {
                throw new AssertionError();
            }

            @Override
            public AutomationModule.Edited edit(
                    Object proxy,
                    String id,
                    AutomationModule.Target target,
                    List<String> displays,
                    Function<AutomationLane.Observed, AutomationPlan.Write> plan,
                    Runnable check,
                    Runnable beforeWrite) {
                throw new AssertionError();
            }

            @Override
            public AutomationModule.Inserted insert(
                    Object proxy,
                    String id,
                    AutomationModule.Target target,
                    Predicate<AutomationLane.Observed> create,
                    Runnable check,
                    Runnable beforeWrite) {
                throw new AssertionError();
            }

            @Override
            public AutomationModule.Lanes lanes(
                    Object proxy,
                    String trackId,
                    List<AutomationModule.Target> candidates,
                    List<DeviceSources.Source> devices,
                    Runnable check) {
                throw new AssertionError();
            }

            @Override
            public List<String> midiLanes(Object proxy, String trackId, Runnable check) {
                check.run();
                asked[0] = trackId;
                if (fault[0] instanceof RuntimeException) throw (RuntimeException) fault[0];
                if (fault[0] instanceof Error) throw (Error) fault[0];
                return ids;
            }
        };
        HostOperation op = f.submit(f.services.mix(lanes), "tracks.get", HostFixture.targeting(HostFixture.A));
        f.drain();
        JsonObject result = op.result.join();
        JsonArray refs = result.getAsJsonArray("midiLanes");
        assertEquals(HostFixture.A, asked[0]);
        assertEquals(Refs.parameter(HostFixture.track(HostFixture.A), "midi/1/cc/74", null), refs.get(0));
        assertEquals(2, refs.size());
        assertFalse(result.has("midiLanesUnavailable"));
        fault[0] = Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no MIDI parameter container.");
        HostOperation without = f.submit(f.services.mix(lanes), "tracks.get", HostFixture.targeting(HostFixture.A));
        f.drain();
        JsonObject degraded = without.result.join();
        assertTrue(
                degraded.get("midiLanes").isJsonNull()
                        && degraded.get("midiLanesUnavailable").getAsString().contains("container")
                        && degraded.has("volume"),
                "a native read that cannot run leaves the rest of tracks.get standing");
        fault[0] = Errors.notApplied(Reason.TARGET_CHANGED, "moved");
        HostOperation moved = f.submit(f.services.mix(lanes), "tracks.get", HostFixture.targeting(HostFixture.A));
        f.drain();
        assertRpcError("target_changed", moved);
        fault[0] = new AssertionError("native midiLanes error");
        HostOperation failedError = f.submit(f.services.mix(lanes), "tracks.get", HostFixture.targeting(HostFixture.A));
        f.drain();
        assertRpcError("internal", failedError);
    }

    @Test
    void briefReportsSelectionOnlyWhenObserved() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.tracks[0].child("selected").emit(true);
        f.tracks[0].child("exists").emit(false);
        f.tracks[0].child("exists").emit(true);
        module.flush();
        JsonObject before = module.brief(0);
        assertTrue(
                before.getAsJsonObject("ref").equals(HostFixture.track(HostFixture.A))
                        && before.get("name").getAsString().equals("Track 0")
                        && before.get("type").getAsString().equals("Audio")
                        && before.get("index").getAsInt() == 0,
                "brief carries identity from observed values");
        assertTrue(
                before.get("selected").isJsonNull(),
                "selection without an observed callback is null, not guessed false");
        f.tracks[0].child("selected").emit(true);
        f.tracks[1].child("selected").emit(false);
        assertTrue(
                module.brief(0).get("selected").getAsBoolean()
                        && !module.brief(1).get("selected").getAsBoolean(),
                "observed selection is reported");
        assertTrue(f.tracks[0].actions == 0 && f.tasks.isEmpty(), "brief never selects or schedules");
    }

    @Test
    void invalidRequestsNeverSchedule() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        for (String text : List.of(
                "{\"volume\":-0.1}",
                "{\"pan\":1.1}",
                "{\"pan\":{\"label\":\"C\"}}",
                "{\"volume\":{\"display\":\"\"}}",
                "{\"mute\":1}",
                "{\"arm\":null}",
                "{\"name\":\"\"}",
                "{\"extra\":true}",
                "{\"mute\":true,\"expect\":{\"mute\":1}}",
                "{}")) {
            assertRpcError("invalid_params", f.submit(module, "tracks.set", set(HostFixture.A, text)));
            assertTrue(f.tasks.isEmpty(), "invalid mix field rejected before scheduling: " + text);
        }
        JsonObject legacy = HostFixture.json("{\"trackId\":\"" + HostFixture.A + "\",\"mute\":true}");
        assertRpcError("invalid_params", f.submit(module, "tracks.set", legacy));
        JsonObject unnamed = HostFixture.json("{\"target\":{\"kind\":\"track\",\"id\":\"" + HostFixture.A + "\"}}");
        unnamed.addProperty("mute", true);
        assertRpcError("invalid_params", f.submit(module, "tracks.set", unnamed));
        assertTrue(f.tasks.isEmpty());
    }

    @Test
    void writesOnlyTheRefAndFieldsAndRoundTripsReadValues() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject p = set(HostFixture.B, "{\"volume\":0.75,\"mute\":true}");
        JsonObject result = f.call(module, "tracks.set", p);
        assertTrue(result.get("outcome").getAsString().matches("applied|already_matched"), "requested mix observed");
        assertEquals(HostFixture.track(HostFixture.B), result.getAsJsonObject("ref"), "R5: the written ref");
        assertTrue(
                f.tracks[1].child("volume").child("value").writes == 1 && f.tracks[1].child("mute").writes == 1,
                "only track B receives writes");
        assertTrue(
                f.tracks[0].child("volume").child("value").writes == 0 && f.tracks[0].child("mute").writes == 0,
                "track A untouched");
        for (String key : List.of("name", "pan", "solo", "arm"))
            assertTrue(f.tracks[1].child(key).writes == 0, "omitted field unchanged: " + key);
        assertEquals("already_matched", outcome(f.call(module, "tracks.set", p), "mute"), "idempotent");
        assertEquals(1, f.tracks[1].child("mute").writes, "no unnecessary second mute write");
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B));
        JsonObject back = HostFixture.targeting(HostFixture.B);
        back.add("volume", read.getAsJsonObject("volume").get("value"));
        back.add("pan", read.getAsJsonObject("pan").get("value"));
        back.add("name", read.get("name"));
        back.add("color", read.get("color"));
        back.add("monitorMode", read.getAsJsonObject("monitorMode").get("value"));
        back.add("crossFadeMode", read.getAsJsonObject("crossFadeMode").get("value"));
        back.add("activated", read.get("activated"));
        JsonObject roundTrip = f.call(module, "tracks.set", back);
        assertEquals("already_matched", roundTrip.get("outcome").getAsString(), "a read value writes back unchanged");
        HostOperation absent = f.submit(
                module,
                "tracks.set",
                HostFixture.json(
                        "{\"target\":{\"kind\":\"track\",\"id\":\"aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee\",\"name\":\"x\"},\"mute\":true}"));
        f.next();
        RpcException gone = assertRpcError("target_not_found", absent);
        assertEquals("tracks.list", gone.next);
        assertTrue(f.tracks[0].child("mute").writes == 0, "absent UUID never falls back to the selected track");
    }

    @Test
    void writingTheValueAFieldAlreadyHasIsAlreadyMatchedEvenWithoutAnyCallback() {
        HostFixture f = new HostFixture();
        for (String field : List.of("volume", "pan")) {
            FakeHost value = f.tracks[1].child(field).child("value");
            value.notifyInitial = false;
            value.notifyWrites = false;
        }
        MixModule module = f.services.mix();
        for (String field : List.of("volume", "pan")) {
            HostOperation op = f.submit(module, "tracks.set", set(HostFixture.B, "{\"" + field + "\":0.5}"));
            for (int i = 0; i < 50 && !op.result.isDone() && !f.tasks.isEmpty(); i++) f.next();
            assertTrue(op.result.isDone(), field + " settles");
            JsonObject result = op.result.join();
            assertEquals("already_matched", result.get("outcome").getAsString(), field + ": " + result);
        }
    }

    @Test
    void aTrackListsTheRefsOfItsObservedSends() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject track = HostFixture.track(HostFixture.A);
        assertEquals(List.of(Refs.send(track, 0, "Reverb")), module.sendRefs(track));
        assertTrue(module.sendRefs(HostFixture.track(HostFixture.B)).isEmpty(), "a track without sends lists none");
    }

    @Test
    void aSendRefLocatesItsSendForAutomationAndTheSnapshotSeesItChange() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject track = HostFixture.track(HostFixture.A);
        AutomationModule.Send send = module.send(Refs.send(track, 0, "Reverb"));
        assertEquals(0, send.trackSlot());
        assertTrue(send.proxy() instanceof com.bitwig.extension.controller.api.Send, "the controller Send proxy");
        dev.bitwigagent.host.RequestSnapshot snapshot = send.snapshot();
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        snapshot.require(op);
        f.tracks[0].child("sendBank").item(0).child("name").emit("Delay");
        assertThrows(RpcException.class, () -> snapshot.require(op), "a renamed send is target_changed");
        RpcException renamed = assertThrows(RpcException.class, () -> module.send(Refs.send(track, 0, "Reverb")));
        assertEquals(Reason.TARGET_CHANGED, renamed.reason);
        assertEquals(
                Reason.TARGET_NOT_FOUND,
                assertThrows(RpcException.class, () -> module.send(Refs.send(track, 1, ""))).reason);
        assertEquals(
                Reason.OUTSIDE_WINDOW,
                assertThrows(RpcException.class, () -> module.send(Refs.send(track, 99, "Reverb"))).reason);
    }

    @Test
    void aSendReadValueWritesBackUnchanged() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject row = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends")
                .get(0)
                .getAsJsonObject();
        JsonObject back = new JsonObject();
        back.add("target", row.get("ref"));
        back.add("value", row.getAsJsonObject("value").get("value"));
        back.add("enabled", row.get("enabled"));
        JsonObject result = f.call(module, "tracks.sends.set", back);
        assertEquals("already_matched", result.get("outcome").getAsString());
        assertEquals(0, f.tracks[0].child("sendBank").item(0).child("value").writes);
    }

    @Test
    void aSendModeIsReadWithTheHostOptionsAndWrittenWithReadback() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        FakeHost mode = f.tracks[0].child("sendBank").item(0).child("sendMode");
        JsonObject row = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends")
                .get(0)
                .getAsJsonObject();
        assertEquals("AUTO", row.getAsJsonObject("mode").get("value").getAsString());
        assertEquals(3, row.getAsJsonObject("mode").getAsJsonArray("options").size(), "options come from the host");
        JsonObject p = HostFixture.json("{\"mode\":\"PRE\",\"expect\":{\"mode\":\"AUTO\"}}");
        p.add("target", row.get("ref"));
        JsonObject result = f.call(module, "tracks.sends.set", p);
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("applied", outcome(result, "mode"));
        assertEquals("PRE", mode.data);
        assertEquals(1, mode.writes);
        assertEquals(
                "PRE",
                f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                        .getAsJsonArray("sends")
                        .get(0)
                        .getAsJsonObject()
                        .getAsJsonObject("mode")
                        .get("value")
                        .getAsString(),
                "the read shows the written mode");
        p.remove("expect");
        assertEquals(
                "already_matched",
                f.call(module, "tracks.sends.set", p).get("outcome").getAsString());
        assertEquals(1, mode.writes, "a mode already shown is not written");
        p.addProperty("mode", "SIDE");
        HostOperation refused = f.submit(module, "tracks.sends.set", p);
        f.next();
        assertFalse(assertRpcError("invalid_params", refused).unknown, "a mode the host does not list is refused");
        assertEquals(1, mode.writes);
        mode.notifyWrites = false;
        p.addProperty("mode", "POST");
        HostOperation silent = f.submit(module, "tracks.sends.set", p, f.tasks.after(300));
        while (!silent.result.isDone()) f.next();
        assertEquals(
                "unknown", silent.result.join().get("outcome").getAsString(), "a write never read back is not applied");
        assertEquals(2, mode.writes);
    }

    @Test
    void aSendModeIsComparedAndReportedCaseInsensitivelyAgainstTheHostOptions() {
        HostFixture f = new HostFixture();
        FakeHost mode = f.tracks[0].child("sendBank").item(0).child("sendMode");
        mode.data = "auto"; // Bitwig 6.1.7 reports some untouched sends in lower case
        MixModule module = f.services.mix();
        JsonObject row = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends")
                .get(0)
                .getAsJsonObject();
        assertEquals("AUTO", row.getAsJsonObject("mode").get("value").getAsString(), "reported as the listed id");
        JsonObject p = HostFixture.json("{\"mode\":\"AUTO\"}");
        p.add("target", row.get("ref"));
        JsonObject same = f.call(module, "tracks.sends.set", p);
        assertEquals("already_matched", same.get("outcome").getAsString(), "AUTO is the mode \"auto\" reports");
        p.addProperty("mode", "auto");
        assertEquals(
                "already_matched",
                f.call(module, "tracks.sends.set", p).get("outcome").getAsString());
        assertEquals(0, mode.writes);
        p.add("expect", HostFixture.json("{\"mode\":\"POST\"}"));
        HostOperation mismatch = f.submit(module, "tracks.sends.set", p);
        f.next();
        assertRpcError("target_changed", mismatch);
        p.add("expect", HostFixture.json("{\"mode\":\"auto\"}"));
        p.addProperty("mode", "pre");
        JsonObject pre = f.call(module, "tracks.sends.set", p);
        assertEquals("applied", pre.get("outcome").getAsString());
        assertEquals("PRE", mode.data, "the listed id is written; expect \"auto\" matched the AUTO it reads");
        assertEquals(1, mode.writes, "nothing was written on the expect mismatch");
    }

    @Test
    void aRenamedTrackIsStaleAsTheTargetButNotAsAnAncestor() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.tracks[1].child("name").emit("Bass");
        HostOperation stale = f.submit(module, "tracks.set", set(HostFixture.B, "{\"mute\":true}"));
        f.next();
        RpcException changed = assertRpcError("target_changed", stale);
        assertEquals(Refs.track(HostFixture.B, "Bass"), changed.current, "the ref found there now");
        assertEquals(0, f.tracks[1].child("mute").writes);
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B));
        assertEquals(
                Refs.track(HostFixture.B, "Bass"), read.getAsJsonObject("ref"), "a read does not compare the name");
        JsonObject current = HostFixture.json("{\"mute\":true}");
        current.add("target", changed.current);
        assertTrue(f.call(module, "tracks.set", current)
                .get("outcome")
                .getAsString()
                .matches("applied|already.*"));
        JsonObject sendRef = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends")
                .get(0)
                .getAsJsonObject()
                .getAsJsonObject("ref");
        f.tracks[0].child("name").emit("Lead");
        JsonObject send = HostFixture.json("{\"enabled\":false}");
        send.add("target", sendRef);
        assertTrue(
                f.call(module, "tracks.sends.set", send)
                        .get("outcome")
                        .getAsString()
                        .matches("applied|already.*"),
                "a send ref survives its track's rename");
    }

    @Test
    void expectComparesBareValuesBeforeAnyWrite() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        HostOperation mismatch =
                f.submit(module, "tracks.set", set(HostFixture.B, "{\"pan\":0.2,\"expect\":{\"pan\":0.9}}"));
        f.next();
        RpcException error = assertRpcError("target_changed", mismatch);
        assertEquals(.5, error.observed.get("pan").getAsDouble());
        assertEquals(0, f.tracks[1].child("pan").child("value").writes, "nothing written on a mismatch");
        JsonObject matched = f.call(
                module,
                "tracks.set",
                set(
                        HostFixture.B,
                        "{\"pan\":0.2,\"color\":\"#FF0000\",\"expect\":{\"pan\":0.5,\"color\":\"#000000\"}}"));
        assertTrue(matched.get("outcome").getAsString().matches("applied|already_matched"));
        assertEquals(1, f.tracks[1].child("pan").child("value").writes);
    }

    @Test
    void colorActivatedMonitorAndCrossFadeAreReadAndWritten() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B));
        assertTrue(
                read.get("color").getAsString().equals("#000000")
                        && read.get("activated").getAsBoolean()
                        && read.getAsJsonObject("monitorMode")
                                .get("value")
                                .getAsString()
                                .equals("AUTO")
                        && read.getAsJsonObject("crossFadeMode")
                                .get("value")
                                .getAsString()
                                .equals("AB"),
                "new track fields are read");
        assertTrue(
                read.getAsJsonObject("monitorMode").getAsJsonArray("options").size() == 3
                        && read.getAsJsonObject("crossFadeMode")
                                .getAsJsonArray("options")
                                .get(0)
                                .getAsString()
                                .equals("A"),
                "enum options come from the host");
        for (String text : List.of(
                "{\"color\":\"ff0000\"}",
                "{\"color\":\"#ff00\"}",
                "{\"color\":1}",
                "{\"activated\":\"yes\"}",
                "{\"monitorMode\":3}",
                "{\"crossFadeMode\":\"\"}")) {
            assertRpcError("invalid_params", f.submit(module, "tracks.set", set(HostFixture.B, text)));
            assertTrue(f.tasks.isEmpty(), "invalid field rejected before scheduling: " + text);
        }
        HostOperation refused =
                f.submit(module, "tracks.set", set(HostFixture.B, "{\"mute\":true,\"monitorMode\":\"LOUD\"}"));
        f.next();
        assertTrue(!assertRpcError("invalid_params", refused).unknown, "option the host does not list is refused");
        assertTrue(
                f.tracks[1].child("monitorMode").writes == 0 && f.tracks[1].child("mute").writes == 0,
                "nothing written when an option is refused");
        JsonObject p = set(
                HostFixture.B,
                "{\"color\":\"#FF8800\",\"activated\":false,\"monitorMode\":\"ON\",\"crossFadeMode\":\"B\"}");
        JsonObject result = f.call(module, "tracks.set", p);
        assertTrue(result.get("outcome").getAsString().matches("applied|already_matched"), "every field is applied");
        assertEquals("applied", outcome(result, "color"), "color verified by observer");
        assertEquals(
                "#ff8800",
                result.getAsJsonObject("fields")
                        .getAsJsonObject("color")
                        .get("requested")
                        .getAsString());
        assertTrue(
                f.tracks[1].child("color").writes == 1
                        && f.tracks[0].child("color").writes == 0
                        && f.tracks[0].child("monitorMode").writes == 0,
                "only track B is written");
        JsonObject again = f.call(module, "tracks.set", p);
        assertTrue(
                outcome(again, "monitorMode").equals("already_matched")
                        && f.tracks[1].child("monitorMode").writes == 1
                        && f.tracks[1].child("isActivated").writes == 1,
                "matching values are not rewritten");
        f.tracks[1].child("crossFadeMode").notifyWrites = false;
        HostOperation op =
                f.submit(module, "tracks.set", set(HostFixture.B, "{\"crossFadeMode\":\"A\"}"), f.tasks.after(300));
        while (!op.result.isDone()) f.next();
        assertTrue(
                !op.result.join().get("outcome").getAsString().matches("applied|already_matched"),
                "an unobserved enum write is not reported as done");
    }

    @Test
    void colorReadbackWithinOneStepAndOutOfListEnumsRoundTrip() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        FakeHost color = f.tracks[1].child("color");
        color.afterWrite = () -> color.emit(new float[] {1f, 0x57 / 255f, 4 / 255f});
        JsonObject result = f.call(module, "tracks.set", set(HostFixture.B, "{\"color\":\"#ff5705\"}"));
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.getAsJsonObject("fields")
                                .getAsJsonObject("color")
                                .get("observed")
                                .getAsString()
                                .equals("#ff5704"),
                "one 8-bit step of float rounding still matches and the observed hex is reported");
        color.afterWrite = () -> color.emit(new float[] {1f, 0x57 / 255f, 4 / 255f});
        HostOperation farOp =
                f.submit(module, "tracks.set", set(HostFixture.B, "{\"color\":\"#ff5a05\"}"), f.tasks.after(300));
        while (!farOp.result.isDone()) f.next();
        assertTrue(
                !farOp.result.join().get("outcome").getAsString().matches("applied|already_matched"),
                "a larger difference is a mismatch");
        f.tracks[1].child("monitorMode").emit("STORED");
        JsonObject again = f.call(module, "tracks.set", set(HostFixture.B, "{\"monitorMode\":\"STORED\"}"));
        assertTrue(
                outcome(again, "monitorMode").equals("already_matched") && f.tracks[1].child("monitorMode").writes == 0,
                "the currently observed out-of-list value can be written back");
        HostOperation refused = f.submit(module, "tracks.set", set(HostFixture.B, "{\"monitorMode\":\"LOUD\"}"));
        f.next();
        assertRpcError("invalid_params", refused);
    }

    @Test
    void selectionUsesTheRefNotCurrentUi() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.tracks[0].child("selected").emit(true);
        JsonObject selected = f.settle(module, "tracks.select", HostFixture.targeting(HostFixture.B));
        assertEquals("applied", selected.get("outcome").getAsString());
        assertEquals("native_readback", selected.get("verification").getAsString());
        assertEquals(HostFixture.track(HostFixture.B), selected.getAsJsonObject("ref"));
        assertTrue(f.tracks[1].actions == 1 && f.tracks[0].actions == 0, "select operates on the requested proxy");
        JsonObject again = f.settle(module, "tracks.select", HostFixture.targeting(HostFixture.B));
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals("native_readback", again.get("verification").getAsString());
        assertEquals(1, f.tracks[1].actions, "a track the selection already holds alone is not selected again");
    }

    @Test
    void aHostWithoutTheNativeSelectionSelectsThroughTheApiAndSaysSent() {
        HostFixture f = new HostFixture();
        f.services.trackSelection = null;
        MixModule module = f.services.mix();
        JsonObject result = f.settle(module, "tracks.select", HostFixture.targeting(HostFixture.B));
        assertEquals("sent", result.get("outcome").getAsString());
        assertFalse(result.has("verification"));
        assertEquals(HostFixture.track(HostFixture.B), result.getAsJsonObject("ref"));
        assertEquals(1, f.tracks[1].actions);
    }

    @Test
    void selectionThatDoesNotReadBackIsUnknown() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.editorSelection.takes = false;
        JsonObject result = f.settle(module, "tracks.select", HostFixture.targeting(HostFixture.A));
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("not_observed", result.get("reason").getAsString());
        assertEquals(HostFixture.track(HostFixture.A), result.getAsJsonObject("ref"));
        assertFalse(result.has("verification"));
        assertEquals(1, f.tracks[0].actions, "selection dispatches once, never retried");
    }

    @Test
    void selectionFailsFastWhileLauncherLeaseHeld() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        HostOperation holder = new HostOperation(Long.MAX_VALUE);
        f.services.selection.acquire(holder);
        HostOperation op = f.submit(module, "tracks.select", HostFixture.targeting(HostFixture.B));
        f.next();
        RpcException busy = assertRpcError("busy", op);
        assertTrue(!busy.unknown && f.tracks[1].actions == 0, "held lease rejects select before dispatch");
        assertTrue(f.tasks.isEmpty(), "rejected select is not queued");
        holder.result.complete(new JsonObject());
        assertTrue(
                f.settle(module, "tracks.select", HostFixture.targeting(HostFixture.B))
                                .get("outcome")
                                .getAsString()
                                .equals("applied")
                        && f.tracks[1].actions == 1,
                "released lease allows select");
    }

    @Test
    void selectionRespectsOperationAndIdentityGuards() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject p = HostFixture.targeting(HostFixture.A);
        HostOperation expired = f.submit(module, "tracks.select", p, f.tasks.now() - 1);
        f.next();
        assertTrue(!assertRpcError("deadline", expired).unknown, "expired selection is rejected before dispatch");
        HostOperation cancelled = f.submit(module, "tracks.select", p);
        cancelled.result.cancel(false);
        f.next();
        f.tracks[0].child("exists").emit(false);
        f.tracks[0].child("exists").emit(true);
        HostOperation unready = f.submit(module, "tracks.select", p);
        f.next();
        assertTrue(
                !assertRpcError("not_ready", unready).unknown && f.tracks[0].actions == 0,
                "cancelled or rebound-before-flush selection cannot reach the host");
        module.flush();
        f.tracks[0].child("selected").afterWrite =
                () -> f.tracks[0].child("channelId").emit(HostFixture.C);
        HostOperation shifted = f.submit(module, "tracks.select", p);
        while (!shifted.result.isDone()) f.next();
        assertTrue(
                assertUnknown("target_changed", shifted) != null && f.tracks[0].actions == 1,
                "identity loss after dispatch remains unknown, not an accepted dispatch-only receipt");
    }

    @Test
    void requiresMatchingFreshTargetObservation() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        FakeHost volume = f.tracks[1].child("volume").child("value");
        volume.notifyWrites = false;
        HostOperation op = f.submit(module, "tracks.set", set(HostFixture.B, "{\"volume\":0.75}"));
        f.next();
        assertTrue(!op.result.isDone(), "changed getter without callback cannot verify write");
        f.tracks[0].child("volume").child("value").emit(.75);
        f.next();
        assertTrue(!op.result.isDone(), "another track's callback cannot verify target");
        volume.emit(.6);
        f.next();
        assertTrue(!op.result.isDone(), "fresh mismatch cannot verify target");
        volume.emit(.75);
        f.next();
        assertTrue(
                op.result.join().get("outcome").getAsString().matches("applied|already_matched") && volume.writes == 1,
                "fresh matching callback verifies without replay");
    }

    @Test
    void targetChangePreventsRemainingWrites() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.tracks[0].child("name").afterWrite =
                () -> f.tracks[0].child("channelId").emit(HostFixture.C);
        JsonObject result = f.call(module, "tracks.set", set(HostFixture.A, "{\"name\":\"Renamed\",\"volume\":0.8}"));
        assertEquals("unknown", result.get("outcome").getAsString(), "partial mutation with shifted target is unknown");
        assertEquals("target_changed", result.get("reason").getAsString());
        assertFalse(result.has("ref"), "no ref of a target that is no longer there");
        assertEquals(0, f.tracks[0].child("volume").child("value").writes, "the replacement never receives the volume");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("name")
                        .get("observed")
                        .isJsonNull(),
                "replacement's state not misreported as target readback");
    }

    @Test
    void armOnATrackWhoseInputIsNoneIsRefusedBeforeAnyWrite() {
        // Natively (6.1.4, 6.1.7) Bitwig leaves arm off on an audio or instrument track whose input is none.
        for (String type : List.of("Audio", "Instrument", "Hybrid")) {
            HostFixture f = new HostFixture();
            MixModule module = f.services.mix();
            f.tracks[0].child("trackType").emit(type);
            f.tracks[0].child("sourceSelector").child("hasAudioInputSelected").emit(false);
            HostOperation op = f.submit(module, "tracks.set", set(HostFixture.A, "{\"name\":\"Rec\",\"arm\":true}"));
            f.next();
            RpcException error = assertRpcError("no_input", op);
            assertEquals("tracks.routing.get", error.next);
            assertEquals(0, f.tracks[0].child("arm").writes, type);
            assertEquals(0, f.tracks[0].child("name").writes, "no other field of the call is written");
        }

        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        f.tracks[0].child("sourceSelector").child("hasAudioInputSelected").emit(false);
        JsonObject off = f.call(module, "tracks.set", set(HostFixture.A, "{\"arm\":false}"));
        assertEquals("already_matched", off.get("outcome").getAsString(), "disarming is never refused");
        f.tracks[0].child("trackType").emit("Effect");
        f.call(module, "tracks.set", set(HostFixture.A, "{\"arm\":true}"));
        assertEquals(1, f.tracks[0].child("arm").writes, "a track type without an input chooser is not checked");

        f = new HostFixture();
        module = f.services.mix();
        f.tracks[0].child("sourceSelector").child("hasNoteInputSelected").emit(true);
        f.tracks[0].child("sourceSelector").child("hasAudioInputSelected").emit(false);
        assertEquals(
                "applied",
                f.call(module, "tracks.set", set(HostFixture.A, "{\"arm\":true}"))
                        .get("outcome")
                        .getAsString(),
                "a note input is an input");
    }

    @Test
    void armIsNotSentWhileTheInputIsUnobserved() {
        HostFixture f = new HostFixture();
        f.tracks[0].child("sourceSelector").child("hasAudioInputSelected").notifyInitial = false;
        MixModule module = f.services.mix();
        HostOperation op = f.submit(module, "tracks.set", set(HostFixture.A, "{\"arm\":true}"));
        f.next();
        assertRpcError("not_ready", op);
        assertEquals(0, f.tracks[0].child("arm").writes);
    }

    @Test
    void expiredAndCancelledWritesAreNotApplied() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject p = set(HostFixture.A, "{\"arm\":true}");
        HostOperation expired = f.submit(module, "tracks.set", p, f.tasks.now() - 1);
        f.next();
        assertTrue(!assertRpcError("deadline", expired).unknown, "expired target setter not applied");
        HostOperation cancelled = f.submit(module, "tracks.set", p);
        cancelled.result.cancel(false);
        f.next();
        assertTrue(f.tracks[0].child("arm").writes == 0, "queued callbacks after deadline/cancel cannot arm");
        HostOperation during = f.submit(module, "tracks.set", set(HostFixture.A, "{\"name\":\"First\",\"arm\":true}"));
        f.tracks[0].child("name").afterWrite = () -> during.result.cancel(false);
        f.next();
        assertTrue(
                during.result.isCancelled() && f.tracks[0].child("name").writes == 1,
                "cancellation can occur after the first mutation");
        assertTrue(f.tracks[0].child("arm").writes == 0, "per-field cancellation guard prevents late arming");
    }

    @Test
    void replacementDoesNotReuseReadiness() {
        for (boolean replaceUuid : new boolean[] {true, false}) {
            HostFixture f = new HostFixture();
            MixModule module = f.services.mix();
            f.tracks[0].child("mute").emit(true);
            f.tracks[0].child("selected").emit(true);
            String id = replaceUuid ? HostFixture.C : HostFixture.A;
            if (replaceUuid) f.tracks[0].child("channelId").emit(id);
            else {
                f.tracks[0].child("exists").emit(false);
                f.tracks[0].child("exists").emit(true);
            }
            JsonObject target = Refs.track(id, "Track 0");
            JsonObject read = f.call(module, "tracks.get", params(target));
            assertTrue(
                    read.get("mute").isJsonNull() && read.get("selected").isJsonNull(),
                    "replacement cannot inherit previous identity's mix/selection observations");
            assertFalse(read.get("observationsComplete").getAsBoolean(), "partial snapshot declares missing readiness");
            assertTrue(
                    read.getAsJsonObject("volume").get("display") == null
                            && read.get("sendWindow").isJsonNull(),
                    "replacement cannot inherit display/send metadata");
            JsonObject pendingWrite = params(target);
            pendingWrite.addProperty("mute", true);
            HostOperation blocked = f.submit(module, "tracks.set", pendingWrite);
            f.next();
            assertRpcError("not_ready", blocked);
            assertTrue(f.tracks[0].child("mute").writes == 0, "no mutation before the actual host flush boundary");
            module.flush();
            JsonObject baseline = f.call(module, "tracks.get", params(target));
            assertTrue(
                    baseline.get("mute").getAsBoolean() && baseline.get("index").getAsInt() == 0,
                    "continuous unchanged proxy values become readable after flush without callback replay");
            assertTrue(
                    baseline.get("selected").isJsonNull(),
                    "legacy selection callback is not fabricated from predecessor state");
            f.tracks[0].child("mute").notifyWrites = false;
            HostOperation op = f.submit(module, "tracks.set", pendingWrite);
            f.next();
            assertTrue(
                    f.tracks[0].child("mute").writes == 1,
                    "unready matching getter must dispatch rather than falsely skip as already_at_value");
            assertEquals(
                    "already_matched",
                    op.result.join().get("outcome").getAsString(),
                    "the equal write raises no callback; the readable getter verifies it without a replay");
            JsonObject selected = f.settle(module, "tracks.select", params(target));
            assertTrue(
                    f.tracks[0].actions == 1
                            && selected.get("outcome").getAsString().equals("applied"),
                    "a rebound track is selected and read back from the native selection, not a replayed callback");
        }
    }

    private static JsonObject params(JsonObject target) {
        JsonObject p = new JsonObject();
        p.add("target", target);
        return p;
    }

    @Test
    void firstIdentityObservationPreservesStartupValues() {
        HostFixture f = new HostFixture();
        f.tracks[0].child("channelId").notifyInitial = false;
        f.tracks[0].child("exists").notifyInitial = false;
        MixModule module = f.services.mix();
        f.tracks[0].child("channelId").emit(HostFixture.A);
        f.tracks[0].child("exists").emit(true);
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A));
        assertTrue(
                read.getAsJsonObject("volume").get("value").getAsDouble() == .5
                        && read.get("observationsComplete").getAsBoolean(),
                "first identity callback after fields is not treated as replacement");
    }

    @Test
    void absoluteWritesBypassControllerPickup() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        // SettableRangedValue.set(double) may leave the value untouched under pickup;
        // setImmediately(double) applies an absolute target regardless of takeover mode.
        for (String field : List.of("volume", "pan")) {
            FakeHost value = f.tracks[1].child(field).child("value");
            value.on("set", args -> {
                f.mutation();
                value.writes++;
                return null; // No getter change and no observer delivery while pickup waits.
            });
        }
        HostOperation op = f.submit(module, "tracks.set", set(HostFixture.B, "{\"volume\":0.75,\"pan\":0.62}"));
        f.next();
        assertTrue(op.result.isDone(), "absolute RPC mix targets apply without crossing a physical pickup point");
        JsonObject result = op.result.join();
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched"),
                "pickup does not leave requested pan/volume unobserved");
        for (String field : List.of("volume", "pan"))
            assertEquals("applied", outcome(result, field), "absolute target still requires fresh evidence: " + field);
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B));
        assertTrue(
                read.getAsJsonObject("volume").get("value").getAsDouble() == .75
                        && read.getAsJsonObject("pan").get("value").getAsDouble() == .62,
                "subsequent consumer read exposes the changed normalized values");
        assertTrue(
                f.tracks[0].child("volume").child("value").writes == 0
                        && f.tracks[0].child("pan").child("value").writes == 0,
                "pickup bypass does not change another track");
    }

    @Test
    void reopenedSourcesWaitForFlushAndIdentityAgreement() {
        for (boolean sameUuid : new boolean[] {true, false}) {
            HostFixture f = new HostFixture();
            MixModule module = f.services.mix();
            String id = sameUuid ? HostFixture.A : HostFixture.C;
            JsonObject ref = Refs.track(id, "Reopened");
            f.tracks[0].child("exists").emit(false);
            module.flush(); // Closing a project is not a valid readable binding.
            f.tracks[0].child("name").emit("Reopened");
            f.tracks[0].child("channelId").data = id;
            f.tracks[0].child("exists").data = true;
            module.flush(); // Getters alone cannot replace observed identity/existence.
            JsonObject incomplete = f.call(module, "tracks.get", params(Refs.track(id, "Reopened")));
            assertTrue(
                    incomplete.get("name").isJsonNull()
                            && incomplete.get("index").isJsonNull(),
                    "flush cannot expose a reopened getter before observer identity/existence agree");
            if (!sameUuid) {
                f.tracks[0].child("exists").emit(true);
                module.flush();
                JsonObject wrongIdentity = f.call(module, "tracks.get", params(ref));
                assertTrue(
                        wrongIdentity.get("name").isJsonNull(),
                        "existence agreement alone cannot validate the wrong observed UUID");
            }
            f.tracks[0].child("channelId").emit(id);
            f.tracks[0].child("exists").emit(true);
            JsonObject pending = f.call(module, "tracks.get", params(ref));
            assertTrue(
                    pending.get("name").isJsonNull(), "reappearance remains masked until an actual later host flush");
            module.flush();
            JsonObject read = f.call(module, "tracks.get", params(ref));
            assertTrue(
                    read.get("name").getAsString().equals("Reopened")
                            && read.get("index").getAsInt() == 0
                            && read.getAsJsonObject("pan").get("value").getAsDouble() == .5,
                    "same/new UUID reappearance recovers continuous values without unchanged callbacks");
        }
    }

    @Test
    void equalWriteAfterRebindIsAlreadyMatched() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        // A group or insert rebinds the slot; unchanged values never replay, and an equal write raises no callback.
        f.tracks[0].child("exists").emit(false);
        f.tracks[0].child("exists").emit(true);
        module.flush();
        JsonObject read = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A));
        for (String field : List.of("mute", "arm")) f.tracks[0].child(field).notifyWrites = false;
        f.tracks[0].child("volume").child("value").notifyWrites = false;
        JsonObject write = set(HostFixture.A, "{}");
        write.add("mute", read.get("mute"));
        write.add("arm", read.get("arm"));
        write.add("volume", read.getAsJsonObject("volume").get("value"));
        HostOperation op = f.submit(module, "tracks.set", write);
        for (int i = 0; i < 2000 && !op.result.isDone(); i++) f.next();
        assertEquals(
                "already_matched",
                op.result.join().get("outcome").getAsString(),
                op.result.join().toString());
    }

    @Test
    void reboundGenerationNeverAcknowledgesOldWrite() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        FakeHost volume = f.tracks[0].child("volume").child("value");
        volume.notifyWrites = false;
        HostOperation old = f.submit(module, "tracks.set", set(HostFixture.A, "{\"volume\":0.7}"));
        f.next();
        f.tracks[0].child("exists").emit(false);
        f.tracks[0].child("exists").emit(true);
        module.flush();
        volume.emit(.7);
        f.next();
        JsonObject result = old.result.join();
        assertTrue(
                result.get("outcome").getAsString().equals("unknown")
                        && result.get("reason").getAsString().equals("target_changed"),
                "same-UUID rebind plus matching callback cannot acknowledge an old-generation write");
        assertFalse(
                outcome(result, "volume").matches("applied|already_matched"),
                "reopened source never validates stale write evidence");
    }

    @Test
    void groupExpandedReadsWritesChecksCasAndRefusesNonGroups() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        JsonObject audioRead = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A));
        assertTrue(audioRead.get("groupExpanded").isJsonNull());
        assertRpcError(
                "unsupported_scope", f.start(module, "tracks.set", set(HostFixture.A, "{\"groupExpanded\":true}")));
        assertRpcError(
                "unsupported_scope",
                f.start(
                        module,
                        "tracks.set",
                        set(HostFixture.A, "{\"mute\":true,\"expect\":{\"groupExpanded\":false}}")));
        assertEquals(0, f.tracks[0].child("isGroupExpanded").writes);
        assertEquals(0, f.tracks[0].child("mute").writes);

        f.tracks[1].child("trackType").emit("Group");
        f.tracks[1].child("isGroup").emit(true);
        f.tracks[1].child("isGroupExpanded").emit(false);
        JsonObject groupRead = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B));
        assertFalse(groupRead.get("groupExpanded").getAsBoolean());

        JsonObject expanded = f.call(
                module,
                "tracks.set",
                set(HostFixture.B, "{\"groupExpanded\":true,\"expect\":{\"groupExpanded\":false}}"));
        assertEquals("applied", expanded.get("outcome").getAsString());
        assertEquals("api_readback", expanded.get("verification").getAsString());
        assertTrue(expanded.getAsJsonObject("fields")
                .getAsJsonObject("groupExpanded")
                .get("requested")
                .getAsBoolean());
        assertTrue(f.call(module, "tracks.get", HostFixture.targeting(HostFixture.B))
                .get("groupExpanded")
                .getAsBoolean());
        assertEquals(1, f.tracks[1].child("isGroupExpanded").writes);

        JsonObject same = f.call(module, "tracks.set", set(HostFixture.B, "{\"groupExpanded\":true}"));
        assertEquals("already_matched", same.get("outcome").getAsString());
        assertEquals(1, f.tracks[1].child("isGroupExpanded").writes);

        assertRpcError(
                "target_changed",
                f.start(
                        module,
                        "tracks.set",
                        set(HostFixture.B, "{\"groupExpanded\":false,\"expect\":{\"groupExpanded\":false}}")));
        assertEquals(1, f.tracks[1].child("isGroupExpanded").writes);

        f.tracks[1].child("isGroupExpanded").notifyWrites = false;
        HostOperation timedOut = f.submit(module, "tracks.set", set(HostFixture.B, "{\"groupExpanded\":false}"), 500L);
        f.next();
        while (!timedOut.result.isDone()) f.next();
        JsonObject unknown = timedOut.result.join();
        assertEquals("unknown", unknown.get("outcome").getAsString());
        assertEquals("not_observed", unknown.get("reason").getAsString());
    }

    @Test
    void groupExpandedRefusesWhenGroupStateIsUnobserved() {
        HostFixture f = new HostFixture();
        f.tracks[0].child("trackType").notifyInitial = false;
        f.tracks[0].child("isGroup").notifyInitial = false;
        MixModule module = f.services.mix();
        assertRpcError("not_ready", f.start(module, "tracks.set", set(HostFixture.A, "{\"groupExpanded\":true}")));
        assertEquals(0, f.tracks[0].child("isGroupExpanded").writes);
    }

    @Test
    void pendingRebindWhileAbsentRequestsFlushWhenSourceBecomesReady() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        String d = "00000000-0000-0000-0000-000000000004";
        f.tracks[2].child("channelId").emit(HostFixture.C);
        f.tracks[2].child("channelId").emit(d);
        module.flush();
        int flushesBeforeExists = f.flushRequests;
        f.tracks[2].child("exists").emit(true);
        assertEquals(flushesBeforeExists + 1, f.flushRequests);
        JsonObject pending = f.call(module, "tracks.get", params(Refs.track(d, "Track 2")));
        assertTrue(pending.get("name").isJsonNull() && pending.get("index").isJsonNull());
        module.flush();
        JsonObject ready = f.call(module, "tracks.get", params(Refs.track(d, "Track 2")));
        assertEquals("Track 2", ready.get("name").getAsString());
        assertEquals("Audio", ready.get("type").getAsString());
        assertEquals(2, ready.get("index").getAsInt());

        String e = "00000000-0000-0000-0000-000000000005";
        f.tracks[3].child("channelId").emit(HostFixture.C);
        f.tracks[3].child("channelId").emit("");
        module.flush();
        f.tracks[3].child("exists").emit(true);
        int flushesBeforeId = f.flushRequests;
        f.tracks[3].child("channelId").emit(e);
        assertEquals(flushesBeforeId + 1, f.flushRequests);
        JsonObject pendingId = f.call(module, "tracks.get", params(Refs.track(e, "Track 3")));
        assertTrue(pendingId.get("name").isJsonNull() && pendingId.get("index").isJsonNull());
        module.flush();
        JsonObject readyId = f.call(module, "tracks.get", params(Refs.track(e, "Track 3")));
        assertEquals("Track 3", readyId.get("name").getAsString());
        assertEquals("Audio", readyId.get("type").getAsString());
        assertEquals(3, readyId.get("index").getAsInt());
    }

    @Test
    void sendDisplaySolverFailureReturnsSendRefWithoutOtherFieldsApplied() {
        HostFixture f = new HostFixture();
        FakeHost send = f.tracks[0].child("sendBank").item(0);
        FakeHost value = send.child("value");
        FakeHost display = send.child("displayedValue");
        value.afterWrite = () -> {
            double v = ((Number) value.data).doubleValue();
            display.emit(v <= 0 ? "-Inf dB" : String.format(java.util.Locale.ROOT, "%.1f dB", 60 * Math.log10(v)));
        };
        MixModule module = f.services.mix();
        JsonObject sendRef = Refs.send(HostFixture.track(HostFixture.A), 0, "Reverb");
        JsonObject request = HostFixture.json("{\"value\":{\"display\":\"20 dB\"}}");
        request.add("target", sendRef);
        HostOperation op = f.submit(module, "tracks.sends.set", request, f.tasks.after(5000));
        while (!op.result.isDone()) f.next();
        JsonObject result = op.result.join();
        assertEquals("not_applied", result.get("outcome").getAsString());
        assertEquals("readback_mismatch", result.get("reason").getAsString());
        assertEquals(
                "display_not_reachable",
                result.getAsJsonObject("displayWrite")
                        .getAsJsonObject("value")
                        .get("failure")
                        .getAsString());
        assertEquals(sendRef, result.getAsJsonObject("ref"));
        assertFalse(result.has("otherFieldsApplied"));
    }

    @Test
    void repeatedMinusInfDisplayWritesAreAlreadyMatchedOnTracksAndSends() {
        HostFixture f = new HostFixture();
        FakeHost volumeParam = f.tracks[0].child("volume");
        FakeHost volume = volumeParam.child("value");
        FakeHost volumeDisplay = volumeParam.child("displayedValue");
        volume.afterWrite = () -> {
            double v = ((Number) volume.data).doubleValue();
            volumeDisplay.emit(
                    v <= 0 ? "-Inf dB" : String.format(java.util.Locale.ROOT, "%.1f dB", 60 * Math.log10(v) + 6));
        };
        FakeHost send = f.tracks[0].child("sendBank").item(0);
        FakeHost sendValue = send.child("value");
        FakeHost sendDisplay = send.child("displayedValue");
        sendValue.afterWrite = () -> {
            double v = ((Number) sendValue.data).doubleValue();
            sendDisplay.emit(v <= 0 ? "-Inf dB" : String.format(java.util.Locale.ROOT, "%.1f dB", 60 * Math.log10(v)));
        };
        MixModule module = f.services.mix();

        JsonObject trackReq = set(HostFixture.A, "{\"volume\":{\"display\":\"-inf dB\"}}");
        JsonObject firstTrack = f.settle(module, "tracks.set", trackReq);
        assertEquals("applied", firstTrack.get("outcome").getAsString(), firstTrack.toString());
        assertEquals("applied", outcome(firstTrack, "volume"));
        int trackWrites = volume.writes;
        assertTrue(trackWrites >= 1);

        JsonObject secondTrack = f.settle(module, "tracks.set", trackReq);
        assertEquals("already_matched", secondTrack.get("outcome").getAsString(), secondTrack.toString());
        assertEquals("already_matched", outcome(secondTrack, "volume"));
        assertEquals(
                0,
                secondTrack
                        .getAsJsonObject("displayWrite")
                        .getAsJsonObject("volume")
                        .get("probes")
                        .getAsInt());
        assertEquals(trackWrites, volume.writes, "no-op -inf dB track write dispatches nothing");

        JsonObject sendRef = Refs.send(HostFixture.track(HostFixture.A), 0, "Reverb");
        JsonObject sendReq = HostFixture.json("{\"value\":{\"display\":\"-inf dB\"}}");
        sendReq.add("target", sendRef);
        JsonObject firstSend = f.settle(module, "tracks.sends.set", sendReq);
        assertEquals("applied", firstSend.get("outcome").getAsString(), firstSend.toString());
        assertEquals("applied", outcome(firstSend, "value"));
        int sendWrites = sendValue.writes;
        assertTrue(sendWrites >= 1);

        JsonObject secondSend = f.settle(module, "tracks.sends.set", sendReq);
        assertEquals("already_matched", secondSend.get("outcome").getAsString(), secondSend.toString());
        assertEquals("already_matched", outcome(secondSend, "value"));
        assertEquals(
                0,
                secondSend
                        .getAsJsonObject("displayWrite")
                        .getAsJsonObject("value")
                        .get("probes")
                        .getAsInt());
        assertEquals(sendWrites, sendValue.writes, "no-op -inf dB send write dispatches nothing");
    }

    @Test
    void failedSecondDisplaySolveRestoresOneTickMinusInfVolumeChange() {
        double oneTick = 1.0 / (dev.bitwigagent.core.HostLimits.RESOLUTION - 1);
        HostFixture f = new HostFixture();
        FakeHost volumeParam = f.tracks[0].child("volume");
        FakeHost volume = volumeParam.child("value");
        FakeHost volumeDisplay = volumeParam.child("displayedValue");
        volume.emit(oneTick);
        volumeDisplay.emit("-Inf dB");
        volume.afterWrite = () -> {
            double v = ((Number) volume.data).doubleValue();
            volumeDisplay.emit(
                    v <= oneTick ? "-Inf dB" : String.format(java.util.Locale.ROOT, "%.1f dB", 60 * Math.log10(v) + 6));
        };
        FakeHost panParam = f.tracks[0].child("pan");
        FakeHost pan = panParam.child("value");
        FakeHost panDisplay = panParam.child("displayedValue");
        pan.afterWrite = () -> {
            double p = (((Number) pan.data).doubleValue() - 0.5) * 200.0;
            panDisplay.emit(Math.abs(p) < 0.5 ? "0.00 %" : String.format(java.util.Locale.ROOT, "%.0f %%", p));
        };
        MixModule module = f.services.mix();

        JsonObject req = set(HostFixture.A, "{\"volume\":{\"display\":\"-inf dB\"},\"pan\":{\"display\":\"500% R\"}}");
        JsonObject failed = f.settle(module, "tracks.set", req);
        assertEquals("not_applied", failed.get("outcome").getAsString(), failed.toString());
        assertFalse(failed.get("otherFieldsApplied").getAsBoolean(), failed.toString());
        assertEquals(oneTick, ((Number) volume.data).doubleValue(), 1e-12, "1-tick volume change must be restored");

        volume.afterWrite = () -> {
            double v = ((Number) volume.data).doubleValue();
            if (v > 0) volume.emit(0.0);
            volumeDisplay.emit("-Inf dB");
        };
        JsonObject stuck = f.settle(module, "tracks.set", req);
        assertEquals("unknown", stuck.get("outcome").getAsString(), stuck.toString());
        assertTrue(stuck.get("otherFieldsApplied").getAsBoolean(), stuck.toString());
    }

    @Test
    void tracksGetMapsSendsToReadableEffectTracksInPositionOrder() {
        HostFixture f = new HostFixture();
        MixModule module = f.services.mix();
        String d = "00000000-0000-0000-0000-000000000004";
        String e = "00000000-0000-0000-0000-000000000005";
        f.addTrack(2, HostFixture.C, "Effect");
        f.tracks[2].child("name").emit("Delay");
        f.tracks[2].child("position").emit(5);
        f.addTrack(3, d, "Effect");
        f.tracks[3].child("name").emit("Reverb");
        f.tracks[3].child("position").emit(2);
        f.tracks[4].child("channelId").emit(e);
        f.tracks[4].child("exists").emit(true);
        f.tracks[4].child("trackType").emit("Effect");
        f.tracks[4].child("name").emit("Chorus");
        f.tracks[4].child("position").emit(6);
        f.tracks[4].child("channelId").emit("00000000-0000-0000-0000-000000000006");
        f.tracks[0].child("sendBank").child("itemCount").emit(3);
        for (int s = 1; s <= 2; s++) {
            FakeHost send = f.tracks[0].child("sendBank").item(s);
            send.child("exists").emit(true);
            send.child("name").emit("Send " + s);
            send.child("value").emit(0.5);
            send.child("displayedValue").emit("-12 dB");
            send.child("isEnabled").emit(true);
            send.child("isPreFader").emit(false);
            send.child("sendMode").emit("AUTO");
        }
        JsonArray sends = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends");
        assertEquals(Refs.track(d, "Reverb"), sends.get(0).getAsJsonObject().get("effectTrack"));
        assertEquals(
                Refs.track(HostFixture.C, "Delay"),
                sends.get(1).getAsJsonObject().get("effectTrack"));
        assertTrue(sends.get(2).getAsJsonObject().get("effectTrack").isJsonNull());
        module.flush();
        JsonArray afterFlush = f.call(module, "tracks.get", HostFixture.targeting(HostFixture.A))
                .getAsJsonArray("sends");
        assertEquals(
                Refs.track("00000000-0000-0000-0000-000000000006", "Chorus"),
                afterFlush.get(2).getAsJsonObject().get("effectTrack"));
    }

    @Test
    void unknownMethodsAreNotRegistered() {
        assertFalse(MixModule.METHODS.contains("tracks.create"));
        assertFalse(MixModule.METHODS.contains("tracks.meters"));
    }
}
