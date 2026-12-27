package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.ControllerHost;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestServices;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.host.ProjectState;
import java.util.List;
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
        late.tasks.schedule(
                () -> {
                    late.slots[0].playing = true;
                    late.slots[0].queued = false;
                },
                6000);
        assertUnknown("readback_mismatch", run(late, "clips.launch", at(params("target", late.clip(0)), 8)));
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

        LauncherFake queued = playing(0);
        assertUnknown("readback_mismatch", run(queued, "scenes.launch", at(params("target", queued.scene(0)), 8)));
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
    void aStopNotObservedBeforeTheNextStepIsUnknown() {
        LauncherFake f = playing(0);
        f.slots[0].playing = true;
        f.stopped = false;
        f.queueStop = true;
        assertUnknown("readback_mismatch", run(f, "launcher.stop", at(params("target", f.track()), 8)));
    }

    @Test
    void aSixteenthStepLeavesAnEighthOfABeatAndStillLandsOnItsBeat() {
        LauncherFake f = playing(0);
        f.base.transport.child("defaultLaunchQuantization").emit("1/16");
        f.tasks.schedule(
                () -> {
                    f.slots[0].playing = true;
                    f.slots[0].queued = false;
                },
                1000);
        JsonObject out = run(f, "clips.launch", at(params("target", f.clip(0)), 2))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString());
        double sentAt = (Double) f.launches.get(0)[0];
        assertTrue(
                sentAt >= 1.875 && sentAt <= 1.9375,
                "sent between half and a quarter of a 1/4-beat step, was " + sentAt);
        assertEquals("1/16", f.launches.get(0)[1]);
    }

    @Test
    void aStopOrAJumpBackAfterTheSendIsUnknownWithItsOwnReason() {
        LauncherFake stopped = playing(0);
        stopped.tasks.schedule(
                () -> {
                    stopped.transportPlaying = false;
                    stopped.base.transport.child("isPlaying").emit(false);
                },
                3500);
        assertUnknown("unsafe_state", run(stopped, "clips.launch", at(params("target", stopped.clip(0)), 8)));
        assertEquals(1, stopped.launches.size(), "sent before the stop");
        LauncherFake looped = playing(0);
        looped.tasks.schedule(() -> looped.playFrom = -6, 3500);
        assertUnknown("out_of_bounds", run(looped, "clips.launch", at(params("target", looped.clip(0)), 8)));
        LauncherFake early = playing(0);
        early.tasks.schedule(() -> early.playFrom = -2, 1000);
        assertRpcError("out_of_bounds", run(early, "clips.launch", at(params("target", early.clip(0)), 8)));
        assertEquals(0, early.launches.size(), "a jump back before the send sends nothing");
    }

    @Test
    void aBeatTheLoopNeverReachesIsRefused() {
        LauncherFake f = playing(0);
        f.base.transport.child("isArrangerLoopEnabled").emit(true);
        f.base.transport.child("arrangerLoopStart").emit(0.0);
        f.base.transport.child("arrangerLoopDuration").emit(8.0);
        assertRpcError("out_of_bounds", run(f, "clips.launch", at(params("target", f.clip(0)), 8)));
        assertEquals(0, f.launches.size());
    }

    @Test
    void playingFirstSeenOnceThePositionReachedByIsNotOnTime() {
        LauncherFake f = playing(0);
        // Scheduled after the audio block that reports beat 10 (by: 8 plus half a 4-beat step), so it flips right after
        // the position reached by, with no poll in between.
        f.tasks.schedule(
                () -> f.tasks.schedule(
                        () -> {
                            f.slots[0].playing = true;
                            f.slots[0].queued = false;
                        },
                        5),
                4995);
        assertUnknown("readback_mismatch", run(f, "clips.launch", at(params("target", f.clip(0)), 8)));
    }

    /** Natively (6.1.10) a playing clip launched again with at reads queued until its beat, then playing. */
    @Test
    void aPlayingClipLaunchedAgainIsConfirmedByItsQueueNotByStillPlaying() {
        LauncherFake f = playing(0);
        f.slots[0].playing = true;
        startsAtTheBeat(f);
        JsonObject out = run(f, "clips.launch", at(params("target", f.clip(0)), 8))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString());

        LauncherFake late = playing(0);
        late.slots[0].playing = true;
        assertUnknown("readback_mismatch", run(late, "clips.launch", at(params("target", late.clip(0)), 8)));
    }

    /** Natively (6.1.10) a scheduled stop of a stopped track is never queued and returns sent. */
    @Test
    void aStopOfAStoppedTrackIsNeverSeenQueuedSoItIsSent() {
        LauncherFake f = playing(0);
        JsonObject out = run(f, "launcher.stop", at(params("target", f.track()), 8))
                .result
                .join();
        assertEquals("sent", out.get("outcome").getAsString(), "nothing tells the stop from the state before it");
    }

    @Test
    void theTimeoutMustLeaveRoomToConfirmHalfAStepPastTheBeat() {
        LauncherFake f = playing(0);
        f.base.transport.child("defaultLaunchQuantization").emit("1/2");
        assertRpcError("deadline", run(f, "clips.launch", at(params("target", f.clip(0)), 18)));
        assertEquals(0, f.launches.size());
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
        assertEquals(3, LaunchClock.beatsPerBar("3/4,16"));
        assertEquals(4, LaunchClock.beatsPerBar("4/4,16"));
        assertEquals(4, LaunchClock.beatsPerBar("3+3+2/8,16"));
        assertEquals(.25, LaunchClock.fraction("1/4"));
        assertEquals(8, LaunchClock.fraction("8"));
        for (String bad :
                new String[] {null, "", "3", "3,4", "4/0", "0/4", "-3/4", "3/four", "3/4,", "3/4,0", "3/4,16,8"})
            assertRpcError("not_ready", () -> LaunchClock.beatsPerBar(bad));
    }

    @Test
    void aScheduledLaunchHandlesBitwigTicksTimeSignatureSuffix() {
        LauncherFake f = playing(0);
        f.base.transport.child("timeSignature").emit("3/4,16");
        f.tasks.schedule(
                () -> {
                    f.slots[0].playing = true;
                    f.slots[0].queued = false;
                },
                3000);
        JsonObject out = run(f, "clips.launch", at(params("target", f.clip(0)), 6))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(1, f.launches.size());
        double sentAt = (Double) f.launches.get(0)[0];
        assertTrue(sentAt >= 4.5 && sentAt < 4.6, "sent half a 3-beat bar before beat 6, was " + sentAt);
        assertEquals("1", f.launches.get(0)[1]);
    }

    @Test
    void loopEnabledBeforeLoopBoundsEmitIsNotReadyInsteadOfCrashing() {
        for (String missing : List.of("arrangerLoopStart", "arrangerLoopDuration")) {
            HostFixture h = HostFixture.withoutServices();
            h.transport.child(missing).notifyInitial = false;
            TestServices services = new TestServices(h.host.proxy(ControllerHost.class), h.tasks::now);
            LaunchClock clock = services.launchClock();
            h.tasks.advance(ProjectState.SETTLE_NANOS);
            h.transport.child("isPlaying").emit(true);
            h.transport.child("isArrangerLoopEnabled").emit(true);
            int[] sent = {0};
            HostOperation op = new HostOperation(h.tasks.after(10_000));
            assertRpcError(
                    "not_ready", () -> clock.hold(op, at(new JsonObject(), 8), () -> {}, q -> sent[0]++, w -> {}));
            assertEquals(0, sent[0], "nothing sent while " + missing + " is unobserved");

            // When the arranger loop is off, unobserved loop bounds do not block scheduling.
            h.transport.child("isArrangerLoopEnabled").emit(false);
            clock.hold(op, at(new JsonObject(), 8), () -> {}, q -> sent[0]++, w -> {});
            assertFalse(h.tasks.isEmpty(), "scheduled wait when loop is disabled despite missing " + missing);
        }
    }
}
