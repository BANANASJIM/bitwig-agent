package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostOperation;
import org.junit.jupiter.api.Test;

/**
 * Launches and stops with {@code at} on the fixture transport (120 BPM, 4/4, default launch quantization 1 bar, so a
 * step is 4 beats, sent at 2 beats before at). API-shaped consumer fixture, never native-host evidence.
 */
public final class LaunchClockTest {
    private static LauncherFake playing(double beat) {
        LauncherFake f = new LauncherFake();
        f.scenes = 2;
        f.slots[0].content = true;
        f.slots[0].name = "Riff";
        f.play(beat);
        return f;
    }

    private static HostOperation run(LauncherFake f, String method, JsonObject p) {
        return f.startAndDrain(new HostOperation(f.tasks.after(10000)), method, p);
    }

    private static JsonObject at(JsonObject p, double beat) {
        p.addProperty("at", beat);
        return p;
    }

    private static void assertSentHalfAStepAhead(LauncherFake f, Object quantization) {
        assertEquals(1, f.launches.size());
        double sentAt = (Double) f.launches.get(0)[0];
        assertTrue(sentAt >= 6 && sentAt < 6.1, "sent at the first poll past beat 6, was " + sentAt);
        assertEquals(quantization, f.launches.get(0)[1]);
    }

    /** Bitwig starts the queued clip at beat 8, 4 s into the fixture's playback. */
    private static void startsAtTheBeat(LauncherFake f) {
        f.tasks.schedule(
                () -> {
                    f.slots[0].playing = true;
                    f.slots[0].queued = false;
                },
                4000);
    }

    @Test
    void aScheduledClipLaunchIsSentHalfAStepAheadAndReadBackAtItsBeat() {
        LauncherFake f = playing(0);
        startsAtTheBeat(f);
        JsonObject out = run(f, "clips.launch", at(params("target", f.clip(0)), 8))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString(), "observed playing once the beat passed");
        assertSentHalfAStepAhead(f, "1");
        assertTrue(f.tasks.now() >= 4_000_000_000L, "observed at or after beat 8");

        LauncherFake late = playing(0);
        out = run(late, "clips.launch", at(params("target", late.clip(0)), 8))
                .result
                .join();
        assertEquals("sent", out.get("outcome").getAsString(), "still queued after the beat is not claimed playing");
    }

    @Test
    void aScheduledSceneLaunchUsesTheSameClock() {
        LauncherFake f = playing(0);
        startsAtTheBeat(f);
        JsonObject out = run(f, "scenes.launch", at(params("target", f.scene(0)), 8))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString());
        assertSentHalfAStepAhead(f, "1");

        LauncherFake late = playing(0);
        out = run(late, "scenes.launch", at(params("target", late.scene(0)), 8))
                .result
                .join();
        assertEquals("sent", out.get("outcome").getAsString());
    }

    @Test
    void aScheduledStopIsSentHalfAStepAheadAndReadBackAtItsBeat() {
        LauncherFake f = playing(0);
        f.slots[0].playing = true;
        f.stopped = false;
        f.queueStop = true;
        f.tasks.schedule(
                () -> {
                    f.slots[0].playing = false;
                    f.stopped = true;
                    f.stopQueued = false;
                },
                4000);
        JsonObject out = run(f, "launcher.stop", at(params("target", f.track()), 8))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString(), "observed stopped at the beat");
        assertEquals(1, f.playbackDispatches);
        assertTrue(f.tasks.now() >= 4_000_000_000L);
    }

    @Test
    void aPlainLaunchIsSentAtOnceAsTheGuiDoes() {
        LauncherFake f = playing(0);
        run(f, "clips.launch", params("target", f.clip(0)));
        assertEquals(1, f.launches.size());
        assertNull(f.launches.get(0)[1], "no quantization override without at");
    }

    @Test
    void aScheduleThatCannotLandOnItsBeatSendsNothing() {
        LauncherFake offGrid = playing(0);
        assertRpcError("invalid_params", run(offGrid, "clips.launch", at(params("target", offGrid.clip(0)), 5)));
        LauncherFake late = playing(7.5);
        assertRpcError("out_of_bounds", run(late, "clips.launch", at(params("target", late.clip(0)), 8)));
        LauncherFake far = playing(0);
        assertRpcError("deadline", run(far, "scenes.launch", at(params("target", far.scene(0)), 400)));
        LauncherFake none = playing(0);
        none.base.transport.child("defaultLaunchQuantization").emit("none");
        assertRpcError("unsafe_state", run(none, "clips.launch", at(params("target", none.clip(0)), 8)));
        LauncherFake stopped = new LauncherFake();
        stopped.slots[0].content = true;
        stopped.base.transport.child("isPlaying").emit(false);
        assertRpcError("unsafe_state", run(stopped, "clips.launch", at(params("target", stopped.clip(0)), 8)));
        for (LauncherFake f : new LauncherFake[] {offGrid, late, far, none, stopped})
            assertEquals(0, f.launches.size());
    }

    @Test
    void aTransportStoppedDuringTheWaitSendsNothing() {
        LauncherFake f = playing(0);
        f.tasks.schedule(
                () -> {
                    f.transportPlaying = false;
                    f.base.transport.child("isPlaying").emit(false);
                },
                1000);
        assertRpcError("unsafe_state", run(f, "clips.launch", at(params("target", f.clip(0)), 8)));
        assertEquals(0, f.launches.size());
    }

    @Test
    void barsFollowTheTimeSignature() {
        assertEquals(4, LaunchClock.beatsPerBar("4/4"));
        assertEquals(3.5, LaunchClock.beatsPerBar("7/8"));
        assertEquals(4, LaunchClock.beatsPerBar("3+3+2/8"));
        assertEquals(.25, LaunchClock.fraction("1/4"));
        assertEquals(8, LaunchClock.fraction("8"));
    }
}
