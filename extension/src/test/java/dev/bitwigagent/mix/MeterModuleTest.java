package dev.bitwigagent.mix;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.callback.IntegerValueChangedCallback;
import com.bitwig.extension.controller.api.ControllerHost;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostBridge;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestServices;
import dev.bitwigagent.core.HostOperation;
import java.util.*;
import org.junit.jupiter.api.Test;

/** VU window aggregation against simulated meter callbacks; no claim about what Bitwig's meters mean in dB. */
public final class MeterModuleTest {
    private static final Map<String, IntegerValueChangedCallback> callbacks = new HashMap<>();

    private static HostFixture fixture(boolean failing) {
        callbacks.clear();
        HostFixture f = new HostFixture();
        for (int t = 0; t < f.tracks.length; t++) {
            final int slot = t;
            FakeHost track = f.tracks[t];
            track.on("addVuMeterObserver", args -> {
                if (failing) throw new IllegalStateException("not in init");
                if ((Integer) args[0] != MeterModule.RANGE) throw new AssertionError("range");
                callbacks.put(
                        slot + ":" + args[1] + ":" + (((Boolean) args[2]) ? "peak" : "rms"),
                        (IntegerValueChangedCallback) args[3]);
                return null;
            });
        }
        return f;
    }

    private static void fire(int slot, int channel, String kind, int value) {
        callbacks.get(slot + ":" + channel + ":" + kind).valueChanged(value);
    }

    private static JsonObject params(String json) {
        return HostFixture.json(json);
    }

    private static String targets(String... ids) {
        StringBuilder out = new StringBuilder("[");
        for (String id : ids) out.append(out.length() > 1 ? "," : "").append(HostFixture.track(id));
        return out.append("]").toString();
    }

    @Test
    void invalidRequestsNeverSchedule() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        String a = HostFixture.A;
        for (String text : List.of(
                "{\"targets\":\"none\"}",
                "{\"targets\":[],\"windowMs\":100}",
                "{\"targets\":" + targets(a, a) + ",\"windowMs\":100}",
                "{\"targets\":" + targets(a) + ",\"windowMs\":49}",
                "{\"targets\":" + targets(a) + ",\"windowMs\":59701}",
                "{\"targets\":[\"" + a + "\"],\"windowMs\":100}",
                "{\"targets\":" + targets(a) + ",\"windowMs\":100,\"x\":1}",
                "{\"trackIds\":[\"" + a + "\"],\"windowMs\":100}")) {
            assertRpcError("invalid_params", f.submit(m, "meters.get", params(text)));
            assertTrue(f.tasks.isEmpty(), "invalid meter request not scheduled: " + text);
        }
    }

    @Test
    void defaultsMeterAllObservedTracks() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        fire(1, 0, "peak", 75);
        fire(1, 1, "rms", 25);
        HostOperation op = f.submit(m, "meters.get", params("{}"));
        while (!op.result.isDone()) f.next();
        JsonObject r = op.result.join();
        assertEquals(500, r.get("windowMs").getAsInt());
        JsonArray tracks = r.getAsJsonArray("tracks");
        assertEquals(2, tracks.size());
        assertEquals(
                HostFixture.track(HostFixture.A),
                tracks.get(0).getAsJsonObject().getAsJsonObject("ref"));
        assertEquals(
                HostFixture.track(HostFixture.B),
                tracks.get(1).getAsJsonObject().getAsJsonObject("ref"));
        assertTrue(tracks.get(0).getAsJsonObject().get("silent").getAsBoolean());
        assertFalse(tracks.get(1).getAsJsonObject().get("silent").getAsBoolean());
        assertEquals(
                75,
                tracks.get(1)
                        .getAsJsonObject()
                        .getAsJsonObject("peakMax")
                        .get("left")
                        .getAsInt());
    }

    @Test
    void allTargetsFailsClosedWhenWindowOrIdentityUnobserved() {
        HostFixture unobserved = HostFixture.withoutServices();
        unobserved.bank.child("itemCount").notifyInitial = false;
        TestServices services = new TestServices(unobserved.host.proxy(ControllerHost.class), unobserved.tasks::now);
        MeterModule unobservedMeter = services.meter();
        JsonObject filled = HostBridge.checkSchema(HostFixture.SPECS, "meters.get", params("{}"));
        unobservedMeter.validate("meters.get", filled);
        HostOperation notObserved = new HostOperation(Long.MAX_VALUE);
        services.enqueue(notObserved, unobservedMeter, "meters.get", filled);
        unobserved.next();
        assertRpcError("not_ready", notObserved);

        HostFixture blankId = fixture(false);
        blankId.tracks[0].child("channelId").data = "";
        HostOperation missingId =
                blankId.submit(blankId.services.meter(), "meters.get", params("{\"targets\":\"all\",\"windowMs\":60}"));
        blankId.next();
        assertRpcError("not_ready", missingId);
    }

    @Test
    void windowAggregatesPeakAndRms() throws InterruptedException {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        f.transport.child("isPlaying").emit(true);
        fire(0, 0, "peak", 40); // standing level before the window counts as the baseline
        HostOperation op = f.submit(
                m, "meters.get", params("{\"targets\":" + targets(HostFixture.A, HostFixture.B) + ",\"windowMs\":60}"));
        f.next();
        fire(0, 0, "peak", 90);
        fire(0, 0, "peak", 20);
        fire(0, 1, "peak", 55);
        fire(0, 0, "rms", 30);
        fire(0, 1, "rms", 10);
        while (!op.result.isDone()) f.next();
        JsonObject r = op.result.join();
        JsonObject a = r.getAsJsonArray("tracks").get(0).getAsJsonObject(),
                b = r.getAsJsonArray("tracks").get(1).getAsJsonObject();
        assertTrue(
                a.getAsJsonObject("peakMax").get("left").getAsInt() == 90
                        && a.getAsJsonObject("peakMax").get("right").getAsInt() == 55,
                "peak max per channel: " + a);
        assertTrue(
                a.getAsJsonObject("rmsMax").get("left").getAsInt() == 30
                        && a.getAsJsonObject("rmsMax").get("right").getAsInt() == 10,
                "rms max per channel");
        assertTrue(
                a.getAsJsonObject("rmsMean").get("left").getAsDouble() > 0
                        && a.get("callbacks").getAsInt() == 5,
                "rms mean sampled by polls; callbacks counted");
        assertTrue(
                a.get("silent").getAsBoolean() == false
                        && b.get("silent").getAsBoolean()
                        && b.getAsJsonObject("peakMax").get("left").getAsInt() == 0,
                "quiet track reads silent, other track not contaminated");
        assertTrue(
                r.get("unit").getAsString().contains("no_db_mapping")
                        && r.get("range").getAsInt() == 128,
                "steps, never dB");
        assertTrue(
                r.get("playingAtStart").getAsBoolean() && r.get("windowMs").getAsInt() == 60,
                "playing state and window reported");
        assertTrue(a.get("targetUnchanged").getAsBoolean(), "identity confirmed at the end");
        assertEquals(HostFixture.track(HostFixture.A), a.getAsJsonObject("ref"), "rows carry the track ref");
    }

    @Test
    void shortTimeoutIsRefused() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        HostOperation op = f.submit(
                m,
                "meters.get",
                params("{\"targets\":" + targets(HostFixture.A) + ",\"windowMs\":2000}"),
                f.tasks.after(500));
        f.next();
        assertRpcError("invalid_params", op);
    }

    @Test
    void unknownTrackAndMissingObserverFailClosed() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        HostOperation op = f.submit(
                m,
                "meters.get",
                params(
                        "{\"targets\":[{\"kind\":\"track\",\"id\":\"00000000-0000-0000-0000-0000000000aa\",\"name\":\"x\"}],\"windowMs\":100}"));
        f.next();
        assertRpcError("target_not_found", op);
        HostFixture g = fixture(true);
        MeterModule broken = g.services.meter();
        HostOperation unavailable =
                g.submit(broken, "meters.get", params("{\"targets\":" + targets(HostFixture.A) + ",\"windowMs\":100}"));
        g.next();
        assertRpcError("unsupported_scope", unavailable);
    }

    @Test
    void cancelledMeterWindowIsPrunedViaSchedulerPost() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        HostOperation op =
                f.submit(m, "meters.get", params("{\"targets\":" + targets(HostFixture.A) + ",\"windowMs\":200}"));
        f.next();
        op.result.cancel(false);
        f.drain();
        assertTrue(op.result.isCancelled());
    }

    @Test
    void abaSlotRebindInvalidatesWindowAndClearsStandingLevels() {
        HostFixture f = fixture(false);
        MeterModule m = f.services.meter();
        HostOperation op =
                f.submit(m, "meters.get", params("{\"targets\":" + targets(HostFixture.A) + ",\"windowMs\":60}"));
        f.next();
        f.tracks[0].child("channelId").emit(HostFixture.C);
        fire(0, 0, "peak", 115);
        fire(0, 1, "peak", 105);
        fire(0, 0, "rms", 85);
        fire(0, 1, "rms", 70);
        f.tracks[0].child("channelId").emit(HostFixture.A);
        while (!op.result.isDone()) f.next();
        JsonObject row = op.result.join().getAsJsonArray("tracks").get(0).getAsJsonObject();
        assertFalse(row.get("targetUnchanged").getAsBoolean());
        assertFalse(row.has("peakMax"));
        assertFalse(row.has("rmsMax"));
        assertFalse(row.has("rmsMean"));

        HostOperation clean =
                f.submit(m, "meters.get", params("{\"targets\":" + targets(HostFixture.A) + ",\"windowMs\":60}"));
        while (!clean.result.isDone()) f.next();
        JsonObject after = clean.result.join().getAsJsonArray("tracks").get(0).getAsJsonObject();
        assertTrue(after.get("targetUnchanged").getAsBoolean());
        assertTrue(after.get("silent").getAsBoolean());
        assertEquals(0, after.getAsJsonObject("peakMax").get("left").getAsInt());
        assertEquals(0, after.getAsJsonObject("peakMax").get("right").getAsInt());
        assertEquals(0, after.getAsJsonObject("rmsMax").get("left").getAsInt());
        assertEquals(0, after.getAsJsonObject("rmsMax").get("right").getAsInt());
        assertEquals(0.0, after.getAsJsonObject("rmsMean").get("left").getAsDouble());
        assertEquals(0.0, after.getAsJsonObject("rmsMean").get("right").getAsDouble());
    }
}
