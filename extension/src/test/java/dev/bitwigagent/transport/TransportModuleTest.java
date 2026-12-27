package dev.bitwigagent.transport;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueMatch;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** Deterministic consumer tests; these do not establish native host tempo or seek behavior. */
public final class TransportModuleTest {

    @Test
    void readsExposeActualValuesAndUnits() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        assertTrue(read.get("tempo").getAsDouble() == 120, "tempo is raw BPM, not normalized");
        assertTrue(read.get("position").getAsDouble() == 0, "current playback position read");
        assertTrue(read.getAsJsonObject("units").get("tempo").getAsString().equals("bpm_raw"), "BPM unit explicit");
        assertTrue(
                read.has("arrangerRecordEnabled")
                        && read.has("arrangerAutomationWriteEnabled")
                        && read.has("clipLauncherAutomationWriteEnabled"),
                "safety states exposed");
        assertTrue(read.getAsJsonObject("tempoRange").get("maximum").getAsInt() == 666, "supported range metadata");
        assertTrue(f.host.calls("createTrackBank") == 1, "transport does not create an extra track bank");
    }

    @Test
    void rejectsInvalidAndEmptyRequestsBeforeScheduling() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        for (String text : List.of(
                "{}",
                "{\"tempo\":19.99}",
                "{\"tempo\":666.01}",
                "{\"tempo\":\"120\"}",
                "{\"playing\":1}",
                "{\"position\":-1}",
                "{\"loop\":{\"length\":0}}",
                "{\"loop\":{}}",
                "{\"loopEnabled\":null}",
                "{\"recording\":true}",
                "{\"loop\":{\"start\":1e308,\"length\":1e308}}")) {
            assertRpcError("invalid_params", f.submit(module, "transport.set", HostFixture.json(text)));
            assertTrue(f.tasks.isEmpty(), "invalid request must not schedule host work: " + text);
        }
        for (double invalid : new double[] {Double.NaN, Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY}) {
            JsonObject p = new JsonObject();
            p.addProperty("tempo", invalid);
            assertRpcError("invalid_params", f.submit(module, "transport.set", p));
            assertTrue(f.tasks.isEmpty(), "nonfinite BPM must not schedule");
        }
        assertRpcError("invalid_params", f.submit(module, "transport.get", HostFixture.json("{\"playing\":false}")));
        assertTrue(f.tasks.isEmpty(), "reads reject extra fields");
        TransportModule.validateParams("transport.set", HostFixture.json("{\"tempo\":20}"));
        TransportModule.validateParams("transport.set", HostFixture.json("{\"tempo\":666}"));
    }

    @Test
    void theGrooveReadsNestedWithParametersAtZeroSeededFromTheirDisplay() {
        HostFixture f = new HostFixture();
        JsonObject groove = f.call(f.services.transportModule(), "transport.get", new JsonObject())
                .getAsJsonObject("groove");
        assertFalse(groove.get("enabled").getAsBoolean(), "Enabled at 0 reads off without a value callback");
        assertEquals(HostFixture.json("{\"value\":0.0,\"display\":\"1/4\"}"), groove.get("accentRate"));
        assertEquals(HostFixture.json("{\"value\":0.5,\"display\":\"50.0 %\"}"), groove.get("shuffleAmount"));
    }

    @Test
    void grooveWritesAreReadBackPerFieldUnderGroove() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject result = f.call(
                module, "transport.set", HostFixture.json("{\"groove\":{\"enabled\":true,\"shuffleAmount\":0.75}}"));
        assertEquals("applied", result.get("outcome").getAsString());
        JsonObject fields = result.getAsJsonObject("fields").getAsJsonObject("groove");
        assertEquals("applied", fields.getAsJsonObject("enabled").get("outcome").getAsString());
        assertEquals(
                "applied",
                fields.getAsJsonObject("shuffleAmount").get("outcome").getAsString());
        assertEquals(1.0, f.groove.child("getEnabled").child("value").data);
        assertEquals(0.75, f.groove.child("getShuffleAmount").child("value").data);
        assertTrue(result.getAsJsonObject("groove").get("enabled").getAsBoolean(), "the snapshot nests the groove");
        result = f.call(module, "transport.set", HostFixture.json("{\"groove\":{\"accentPhase\":0.5}}"));
        assertEquals("already_matched", result.get("outcome").getAsString());
        assertEquals(0, f.groove.child("getAccentPhase").child("value").writes, "a matching value is not written");
        assertRpcError("invalid_params", f.submit(module, "transport.set", HostFixture.json("{\"groove\":{}}")));
    }

    @Test
    void optionalFieldsRemainUnchanged() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"metronome\":true}"));
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched"),
                "explicit metronome setter observes callback");
        assertTrue(f.transport.child("isMetronomeEnabled").writes == 1, "only supplied field written");
        assertTrue(
                f.transport.child("tempo").child("value").writes == 0 && f.transport.actions == 0,
                "tempo and playback left alone");
        assertTrue(f.transport.child("arrangerLoopDuration").writes == 0, "omitted loop duration left alone");
        result = f.call(module, "transport.set", HostFixture.json("{\"metronome\":true}"));
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("metronome")
                        .get("outcome")
                        .getAsString()
                        .equals("already_matched"),
                "idempotent no-op explicit");
        assertTrue(f.transport.child("isMetronomeEnabled").writes == 1, "no redundant write for matching value");
    }

    @Test
    void recordingAndAutomationBlockSettingsAndPlaybackButNotTheModesOrStop() {
        Map<String, String> modes = Map.of(
                "isArrangerRecordEnabled", "arrangerRecordEnabled",
                "isArrangerAutomationWriteEnabled", "arrangerAutomationWriteEnabled");
        for (Map.Entry<String, String> mode : modes.entrySet()) {
            HostFixture f = new HostFixture();
            TransportModule module = f.services.transportModule();
            f.transport.child(mode.getKey()).emit(true);
            HostOperation seek = f.submit(module, "transport.set", HostFixture.json("{\"position\":8}"));
            f.next();
            assertTrue(!assertRpcError("unsafe_state", seek).unknown, "a setting is refused while the mode is on");
            HostOperation mixed = f.submit(
                    module, "transport.set", HostFixture.json("{\"" + mode.getValue() + "\":false,\"tempo\":100}"));
            f.next();
            assertRpcError("unsafe_state", mixed);
            assertTrue(f.transport.actions == 0 && f.transport.child(mode.getKey()).writes == 0, "nothing dispatched");
            JsonObject off = f.call(module, "transport.set", HostFixture.json("{\"" + mode.getValue() + "\":false}"));
            assertEquals("applied", off.get("outcome").getAsString(), mode.getValue() + " can be turned off");
            assertEquals(
                    "api_readback",
                    off.getAsJsonObject("fields")
                            .getAsJsonObject(mode.getValue())
                            .get("verification")
                            .getAsString());
            f.transport.child(mode.getKey()).emit(true);
            HostOperation play = f.submit(module, "transport.set", HostFixture.json("{\"playing\":true}"));
            f.next();
            assertRpcError("unsafe_state", play);
            assertTrue(f.transport.actions == 0, "playback does not start while the mode is on, as for launches");
            f.transport.child("isPlaying").emit(true);
            JsonObject stop = f.call(module, "transport.set", HostFixture.json("{\"playing\":false}"));
            assertTrue(f.transport.actions == 1, "stopping is always allowed: " + stop);
        }
    }

    @Test
    void recordingStateBitwigSwitchesAlongIsReportedAsASideEffect() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("isArrangerRecordEnabled").afterWrite =
                () -> f.transport.child("isArrangerAutomationWriteEnabled").emit(true);
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"arrangerRecordEnabled\":true}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals(
                HostFixture.json("{\"arrangerAutomationWriteEnabled\":{\"before\":false,\"after\":true}}"),
                result.get("observedSideEffects"));
        assertFalse(
                f.call(module, "transport.set", HostFixture.json("{\"arrangerOverdubEnabled\":true}"))
                        .has("observedSideEffects"),
                "nothing else changed: no side effects reported");
    }

    @Test
    void playbackIsWrittenBeforeGlobalRecordSoOneCallStartsRecordingExplicitly() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject result =
                f.call(module, "transport.set", HostFixture.json("{\"arrangerRecordEnabled\":true,\"playing\":true}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals(1, f.transport.actions, "playback started before Global Record turned on");
    }

    @Test
    void startingRecordingNamesTheArmedTracksItRecordsInto() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.tracks[0].child("arm").data = true;
        JsonObject result =
                f.call(module, "transport.set", HostFixture.json("{\"playing\":true,\"arrangerRecordEnabled\":true}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        JsonArray armed = result.getAsJsonArray("armedTracks");
        assertEquals(1, armed.size(), result.toString());
        assertEquals(HostFixture.A, armed.get(0).getAsJsonObject().get("id").getAsString());
        assertEquals(
                TransportModule.ARMED, result.getAsJsonArray("warnings").get(0).getAsString());
        assertTrue(f.tracks[0].child("arm").writes == 0, "the warning changes nothing");
        JsonObject overdub = f.call(module, "transport.set", HostFixture.json("{\"arrangerOverdubEnabled\":true}"));
        assertFalse(overdub.has("armedTracks"), "a call that does not start recording does not warn: " + overdub);
    }

    @Test
    void transportGetListsTheArmedTracks() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        assertEquals(
                0,
                f.call(module, "transport.get", new JsonObject())
                        .getAsJsonArray("armedTracks")
                        .size());
        f.tracks[0].child("arm").data = true;
        JsonArray armed = f.call(module, "transport.get", new JsonObject()).getAsJsonArray("armedTracks");
        assertEquals(1, armed.size(), armed.toString());
        assertEquals(HostFixture.A, armed.get(0).getAsJsonObject().get("id").getAsString());
    }

    @Test
    void recordingWithoutArmedTracksOrWithoutPlaybackDoesNotWarn() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject result =
                f.call(module, "transport.set", HostFixture.json("{\"playing\":true,\"arrangerRecordEnabled\":true}"));
        assertFalse(result.has("armedTracks"), result.toString());
        assertFalse(result.toString().contains(TransportModule.ARMED), result.toString());
        HostFixture stopped = new HostFixture();
        stopped.tracks[0].child("arm").data = true;
        JsonObject armedOnly = stopped.call(
                stopped.services.transportModule(),
                "transport.set",
                HostFixture.json("{\"arrangerRecordEnabled\":true}"));
        assertFalse(
                armedOnly.has("armedTracks"), "Global Record armed while stopped records nothing yet: " + armedOnly);
    }

    @Test
    void theRecordingFieldsAreWrittenAndReadBack() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        assertEquals(
                HostFixture.json("{\"value\":\"latch\",\"options\":[\"latch\",\"touch\",\"write\"]}"),
                read.get("automationWriteMode"));
        for (String key : List.of(
                "arrangerRecordEnabled",
                "arrangerOverdubEnabled",
                "clipLauncherOverdubEnabled",
                "arrangerAutomationWriteEnabled",
                "clipLauncherAutomationWriteEnabled")) assertFalse(read.get(key).getAsBoolean(), key);
        JsonObject result = f.call(
                module,
                "transport.set",
                HostFixture.json("{\"arrangerOverdubEnabled\":true,\"clipLauncherOverdubEnabled\":true,"
                        + "\"automationWriteMode\":\"touch\",\"arrangerRecordEnabled\":true}"));
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertTrue(result.get("arrangerRecordEnabled").getAsBoolean(), "the snapshot reads Global Record back");
        assertEquals(
                "touch",
                result.getAsJsonObject("automationWriteMode").get("value").getAsString());
        assertEquals(0, f.transport.actions, "arming Global Record does not start playback");
        HostOperation bad = f.submit(module, "transport.set", HostFixture.json("{\"automationWriteMode\":\"trim\"}"));
        f.next();
        assertTrue(rejection(bad).reason.wire().matches("invalid_params|not_applied"), "an unlisted mode is refused");
    }

    @Test
    void requiresFreshObservation() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        FakeHost tempo = f.transport.child("tempo").child("value");
        tempo.notifyWrites = false;
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"tempo\":130}"));
        f.next();
        assertTrue(tempo.writes == 1 && !op.result.isDone(), "setter dispatch alone cannot verify tempo");
        f.transport.child("isMetronomeEnabled").emit(true);
        f.next();
        assertTrue(!op.result.isDone(), "unrelated callback cannot verify tempo");
        tempo.emit(129.0);
        f.next();
        assertTrue(!op.result.isDone(), "mismatched callback does not verify");
        tempo.emit(130.0);
        f.next();
        assertEquals("api_readback", op.result.join().get("verification").getAsString());
        assertTrue(
                op.result
                        .join()
                        .getAsJsonObject("fields")
                        .getAsJsonObject("tempo")
                        .get("outcome")
                        .getAsString()
                        .equals("applied"),
                "fresh matching raw callback verifies");
        assertTrue(tempo.writes == 1, "observation retries never repeat mutations");
    }

    @Test
    void expiredAndCancelledWorkNeverWrites() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        HostOperation expired =
                f.submit(module, "transport.set", HostFixture.json("{\"playing\":true}"), f.tasks.now() - 1);
        f.next();
        assertTrue(!assertRpcError("deadline", expired).unknown, "expired queue work rejects before dispatch");
        HostOperation cancelled = f.submit(module, "transport.set", HostFixture.json("{\"playing\":true}"));
        cancelled.result.cancel(false);
        f.next();
        assertTrue(f.transport.actions == 0, "late or cancelled queue callback never plays");
    }

    private static void deferStop(HostFixture f) {
        f.transport.child("isPlaying").emit(true);
        f.transport.child("playPosition").emit(12.0);
        f.transport.on("stop", args -> {
            f.mutation();
            f.transport.actions++;
            f.tasks.add(() -> {
                f.transport.child("isPlaying").emit(false);
                f.transport.child("playPosition").emit(12.5);
            });
            return null;
        });
    }

    @Test
    void stopIsObservedBeforeSeeking() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        deferStop(f);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"playing\":false,\"position\":0}"));
        f.next();
        assertTrue(
                f.transport.child("playPosition").data.equals(12.0),
                "seek must wait for the asynchronous stop instead of being overwritten by its final position");
        assertTrue(!op.result.isDone(), "stop dispatch alone does not complete the combined request");
        f.next();
        f.next();
        JsonObject result = op.result.join();
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched"),
                "stop and subsequent seek both observed");
        assertTrue(
                !result.get("playing").getAsBoolean() && result.get("position").getAsDouble() == 0,
                "combined request leaves the transport stopped at the requested position");
        assertTrue(f.transport.actions == 2, "one stop and one seek, without mutation retries");
    }

    @Test
    void lateStopDoesNotSeekAfterObservationBudget() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        deferStop(f);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"playing\":false,\"position\":0}"));
        f.next();
        f.tasks.advance(Scheduler.OBSERVE_WINDOW_NANOS); // the fixture's hard deadline remains open
        f.next();
        f.next();
        JsonObject result = op.result.join();
        assertTrue(
                result.get("outcome").getAsString().equals("not_applied"),
                "a late observed stop cannot turn the incomplete request into success");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("position")
                        .get("reason")
                        .getAsString()
                        .equals("not_reached"),
                "an expired observation budget prevents the dependent seek");
        assertTrue(
                f.transport.child("playPosition").data.equals(12.5) && f.transport.actions == 1,
                "late stop leaves its final position without another mutation");
    }

    @Test
    void shortTimeoutYieldsBoundedNotObservedNotDeadlineExceeded() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("tempo").child("value").notifyWrites = false;
        long deadline = f.tasks.after(300);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"tempo\":130}"), deadline);
        f.next();
        assertTrue(!op.result.isDone(), "unobserved write keeps polling");
        long lateInsideMargin =
                deadline - Scheduler.DEADLINE_MARGIN_NANOS + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(5);
        f.tasks.advance(lateInsideMargin - f.tasks.now());
        f.next();
        JsonObject result = op.result.join();
        assertTrue(
                result.get("outcome").getAsString().equals("unknown"),
                "a poll that runs late, inside the deadline margin, yields the bounded unknown/not-observed result");
        assertTrue(f.transport.child("tempo").child("value").writes == 1, "no retry write");
    }

    @Test
    void cancelledStopDoesNotSeekLater() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        deferStop(f);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"playing\":false,\"position\":0}"));
        f.next();
        op.result.cancel(false);
        f.next();
        f.next();
        assertTrue(
                f.transport.child("playPosition").data.equals(12.5),
                "late stop observation cannot trigger a cancelled seek");
        assertTrue(f.transport.actions == 1, "cancellation prevents the remaining mutation");
    }

    @Test
    void safetyChangeWhileStoppingPreventsSeek() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        deferStop(f);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"playing\":false,\"position\":0}"));
        f.next();
        f.next();
        f.transport.child("isArrangerAutomationWriteEnabled").emit(true);
        f.next();
        JsonObject result = op.result.join();
        assertTrue(
                result.get("outcome").getAsString().equals("not_applied")
                        && result.get("reason").getAsString().equals("unsafe_state"),
                "a changed safety condition preserves the partial outcome");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("position")
                        .get("reason")
                        .getAsString()
                        .equals("not_reached"),
                "seek is not sent after automation becomes active");
        assertTrue(
                f.transport.child("playPosition").data.equals(12.5) && f.transport.actions == 1,
                "stopped position is not changed by unsafe follow-up work");
    }

    @Test
    void midOperationGuardStopsRemainingFields() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("tempo").child("value").afterWrite =
                () -> f.transport.child("isArrangerRecordEnabled").emit(true);
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"tempo\":130,\"metronome\":true}"));
        assertTrue(result.get("outcome").getAsString().equals("not_applied"), "partial write is not full success");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("metronome")
                        .get("reason")
                        .getAsString()
                        .equals("not_reached"),
                "second field explicitly not sent");
        assertTrue(f.transport.child("isMetronomeEnabled").writes == 0, "rechecked recording guard stops the rest");
        HostFixture closed = new HostFixture();
        TransportModule second = closed.services.transportModule();
        closed.transport.child("tempo").child("value").afterWrite = closed.services.scheduler::close;
        JsonObject partial =
                closed.call(second, "transport.set", HostFixture.json("{\"tempo\":130,\"metronome\":true}"));
        assertTrue(partial.get("reason").getAsString().equals("not_ready"), "close during write reported honestly");
        assertTrue(
                closed.transport.child("isMetronomeEnabled").writes == 0, "no late second-field write after closure");
    }

    @Test
    void sharedSafetyRequiresObservationsButAllowsStop() {
        HostFixture f = new HostFixture(false);
        TransportModule module = f.services.transportModule();
        f.transport.child("isPlaying").emit(false);
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        assertTrue(
                read.get("arrangerRecordEnabled").isJsonNull(),
                "unobserved safety state is null, never default-safe false");
        HostOperation blocked = f.submit(module, "transport.set", HostFixture.json("{\"playing\":true}"));
        f.next();
        assertRpcError("not_ready", blocked);
        assertTrue(f.transport.actions == 0, "unknown shared safety states cannot start playback");
        f.transport.child("isPlaying").emit(true);
        JsonObject stop = f.call(module, "transport.set", HostFixture.json("{\"playing\":false}"));
        assertTrue(
                stop.get("outcome").getAsString().matches("applied|already_matched"),
                "explicit stop allowed even before safety initialization");
        for (String key : List.of(
                "isArrangerRecordEnabled", "isArrangerAutomationWriteEnabled", "isClipLauncherAutomationWriteEnabled"))
            f.transport.child(key).emit(false);
        JsonObject start = f.call(module, "transport.set", HostFixture.json("{\"playing\":true}"));
        assertTrue(
                start.get("outcome").getAsString().matches("applied|already_matched"),
                "shared observed safe flags allow explicit start");
    }

    @Test
    void warnsWhenPlaybackStartsOnAnInactiveEngine() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject silent = f.call(module, "transport.set", HostFixture.json("{\"playing\":true}"));
        assertTrue(silent.getAsJsonArray("warnings").size() == 1, "an inactive engine is named in the result");
        JsonObject stop = f.call(module, "transport.set", HostFixture.json("{\"playing\":false}"));
        assertTrue(!stop.has("warnings"), "stopping needs no warning");
        f.application.child("hasActiveEngine").data = true;
        JsonObject audible = f.call(module, "transport.set", HostFixture.json("{\"playing\":true}"));
        assertTrue(!audible.has("warnings"), "an active engine needs no warning");
    }

    @Test
    void timeSignatureIsValidatedWrittenAndReadBack() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        assertTrue(
                f.call(module, "transport.get", new JsonObject())
                        .get("timeSignature")
                        .getAsString()
                        .equals("4/4"),
                "time signature read as the host reports it");
        for (String bad : List.of("7", "0/4", "33/4", "4/3", "4/64", "4/0", "a/b", "4/4/4", " 4/4", "04/4", "4 / 4")) {
            JsonObject p = new JsonObject();
            p.addProperty("timeSignature", bad);
            assertRpcError("invalid_params", f.submit(module, "transport.set", p));
            assertTrue(f.tasks.isEmpty(), "invalid time signature not scheduled: " + bad);
        }
        assertRpcError("invalid_params", f.submit(module, "transport.set", HostFixture.json("{\"timeSignature\":4}")));
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"timeSignature\":\"7/8\"}"));
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.get("timeSignature").getAsString().equals("7/8"),
                "write observed");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("timeSignature")
                        .get("outcome")
                        .getAsString()
                        .equals("applied"),
                "verified by observer after the write");
        assertTrue(f.transport.child("timeSignature").writes == 1, "one write");
        result = f.call(module, "transport.set", HostFixture.json("{\"timeSignature\":\"7/8\"}"));
        assertTrue(
                result.getAsJsonObject("fields")
                                .getAsJsonObject("timeSignature")
                                .get("outcome")
                                .getAsString()
                                .equals("already_matched")
                        && f.transport.child("timeSignature").writes == 1,
                "same signature not rewritten");
        f.transport.child("timeSignature").notifyWrites = false;
        HostOperation silent =
                f.submit(module, "transport.set", HostFixture.json("{\"timeSignature\":\"3/4\"}"), f.tasks.after(300));
        while (!silent.result.isDone()) f.next();
        result = silent.result.join();
        assertTrue(
                !result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.get("outcome").getAsString().equals("unknown"),
                "unobserved change stays unknown");
        f.transport.child("isArrangerRecordEnabled").emit(true);
        HostOperation blocked = f.submit(module, "transport.set", HostFixture.json("{\"timeSignature\":\"5/4\"}"));
        f.next();
        assertRpcError("unsafe_state", blocked);
    }

    @Test
    void aMetronomeDisplayIsRefusedUntilTheHostDisplayIsMeasured() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        HostOperation op =
                f.submit(module, "transport.set", HostFixture.json("{\"metronomeVolume\":{\"display\":\"-6 dB\"}}"));
        f.next();
        assertRpcError("unsupported_unit", op);
        assertTrue(f.transport.child("metronomeVolume").writes == 0, "nothing dispatched");
    }

    private static String value(JsonObject read, String field) {
        return read.getAsJsonObject(field).get("value").getAsString();
    }

    @Test
    void guideSettingsAreReadWrittenAndVerified() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        assertTrue(
                read.getAsJsonObject("metronomeVolume").get("value").getAsDouble() == .5
                        && value(read, "preRoll").equals("none")
                        && !read.get("punchInEnabled").getAsBoolean()
                        && value(read, "defaultLaunchQuantization").equals("1")
                        && value(read, "recordQuantizationGrid").equals("1/16"),
                "new settings are read");
        assertTrue(
                read.getAsJsonObject("metronomeVolume").has("display")
                        && !read.has("options")
                        && read.getAsJsonObject("preRoll")
                                        .getAsJsonArray("options")
                                        .size()
                                == 4
                        && read.getAsJsonObject("recordQuantizationGrid")
                                .getAsJsonArray("options")
                                .get(0)
                                .getAsString()
                                .equals("1/4"),
                "options come from the host's enum definitions, inside the unit that carries the value");
        for (String bad : List.of(
                "{\"metronomeVolume\":1.01}",
                "{\"metronomeVolume\":\"1\"}",
                "{\"metronomeVolume\":{\"label\":\"Loud\"}}",
                "{\"punchInEnabled\":1}",
                "{\"preRoll\":1}",
                "{\"preRoll\":\"\"}",
                "{\"defaultLaunchQuantization\":null}")) {
            assertRpcError("invalid_params", f.submit(module, "transport.set", HostFixture.json(bad)));
            assertTrue(f.tasks.isEmpty(), "invalid request not scheduled: " + bad);
        }
        HostOperation unlisted =
                f.submit(module, "transport.set", HostFixture.json("{\"metronome\":true,\"preRoll\":\"eight_bars\"}"));
        f.next();
        assertTrue(!assertRpcError("invalid_params", unlisted).unknown, "option the host does not list is refused");
        assertTrue(
                f.transport.child("preRoll").writes == 0 && f.transport.child("isMetronomeEnabled").writes == 0,
                "nothing written when one field is refused");
        JsonObject result = f.call(
                module,
                "transport.set",
                HostFixture.json(
                        "{\"metronomeVolume\":0.75,\"preRoll\":\"two_bars\",\"punchInEnabled\":true,\"punchOutEnabled\":true,"
                                + "\"defaultLaunchQuantization\":\"1/2\",\"recordQuantizationGrid\":\"1/8\"}"));
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.get("outcome").getAsString().matches("applied|already_matched"),
                "every field verified by observer");
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("preRoll")
                        .get("outcome")
                        .getAsString()
                        .equals("applied"),
                "per-field verification");
        assertTrue(
                f.transport.child("metronomeVolume").writes == 1
                        && f.transport.child("isPunchInEnabled").writes == 1
                        && f.application.child("recordQuantizationGrid").writes == 1,
                "each setter written once");
        assertTrue(
                f.transport.child("preRoll").data.equals("two_bars")
                        && f.application.child("recordQuantizationGrid").data.equals("1/8"),
                "values landed");
        result =
                f.call(module, "transport.set", HostFixture.json("{\"preRoll\":\"two_bars\",\"punchInEnabled\":true}"));
        assertTrue(
                result.getAsJsonObject("fields")
                                .getAsJsonObject("preRoll")
                                .get("outcome")
                                .getAsString()
                                .equals("already_matched")
                        && f.transport.child("preRoll").writes == 1
                        && f.transport.child("isPunchInEnabled").writes == 1,
                "matching values are not rewritten");
        f.transport.child("preRoll").notifyWrites = false;
        HostOperation silent =
                f.submit(module, "transport.set", HostFixture.json("{\"preRoll\":\"four_bars\"}"), f.tasks.after(300));
        while (!silent.result.isDone()) f.next();
        result = silent.result.join();
        assertTrue(
                !result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.get("outcome").getAsString().equals("unknown"),
                "unobserved enum change stays unknown");
        f.transport.child("isArrangerRecordEnabled").emit(true);
        HostOperation blocked = f.submit(module, "transport.set", HostFixture.json("{\"punchOutEnabled\":false}"));
        f.next();
        assertTrue(
                !assertRpcError("unsafe_state", blocked).unknown,
                "recording blocks punch edits like the other settings");
    }

    @Test
    void aReportedIdOutsideTheOptionsReadsAsTheListedId() {
        // Bitwig 6.1.4: the observer reported a stored project id ('bar') while EnumValue.get() returned the listed
        // one.
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        FakeHost node = f.transport.child("defaultLaunchQuantization");
        node.on("get", args -> "1");
        node.emit("bar");
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        JsonObject unit = read.getAsJsonObject("defaultLaunchQuantization");
        assertTrue(
                unit.get("value").getAsString().equals("1")
                        && unit.getAsJsonArray("options").contains(unit.get("value"))
                        && read.getAsJsonArray("observedOutsideOptions").size() == 0,
                "the read value is one of its own options");
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"defaultLaunchQuantization\":\"1\"}"));
        assertTrue(
                result.getAsJsonObject("fields")
                                .getAsJsonObject("defaultLaunchQuantization")
                                .get("outcome")
                                .getAsString()
                                .equals("already_matched")
                        && node.writes == 0,
                "the read value writes back as already_matched");
    }

    @Test
    void storedValueOutsideOptionsCanBeWrittenBack() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("defaultLaunchQuantization").emit("bar");
        JsonObject read = f.call(module, "transport.get", new JsonObject());
        assertTrue(
                value(read, "defaultLaunchQuantization").equals("bar")
                        && read.getAsJsonArray("observedOutsideOptions").size() == 1
                        && read.getAsJsonArray("observedOutsideOptions")
                                .get(0)
                                .getAsString()
                                .equals("defaultLaunchQuantization"),
                "a stored value outside the host's option list is read and flagged");
        JsonObject result =
                f.call(module, "transport.set", HostFixture.json("{\"defaultLaunchQuantization\":\"bar\"}"));
        assertTrue(
                result.getAsJsonObject("fields")
                                .getAsJsonObject("defaultLaunchQuantization")
                                .get("outcome")
                                .getAsString()
                                .equals("already_matched")
                        && f.transport.child("defaultLaunchQuantization").writes == 0,
                "writing the observed value back is already_at_value");
        HostOperation refused =
                f.submit(module, "transport.set", HostFixture.json("{\"defaultLaunchQuantization\":\"beat\"}"));
        f.next();
        assertRpcError("invalid_params", refused);
        result = f.call(module, "transport.set", HostFixture.json("{\"defaultLaunchQuantization\":\"1\"}"));
        assertTrue(
                result.get("outcome").getAsString().matches("applied|already_matched")
                        && result.getAsJsonArray("observedOutsideOptions").size() == 0,
                "a listed value still writes and clears the flag");
    }

    @Test
    void beatAndTempoFieldsReadBackWithinOneMillionth() {
        for (String key : List.of("tempo", "position", "loopStart", "loopLength")) {
            ValueMatch rule = TransportModule.rule(key);
            assertTrue(rule.matches(new JsonPrimitive(120.0), new JsonPrimitive(120.0 + 5e-7)), key + " within 1e-6");
            assertFalse(rule.matches(new JsonPrimitive(120.0), new JsonPrimitive(120.0 + 1e-5)), key + " beyond 1e-6");
        }
        assertSame(ValueMatch.NORMALIZED, TransportModule.rule("metronomeVolume"));
        assertSame(ValueMatch.EXACT, TransportModule.rule("timeSignature"));
    }

    @Test
    void unknownMethodAndUnobservedFieldsAreRefused() {
        assertRpcError("unknown_method", () -> TransportModule.validateParams("transport.bogus", new JsonObject()));
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("tempo").child("value").emit(Double.NaN);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"metronome\":true}"));
        f.next();
        assertRpcError("not_ready", op);
    }

    @Test
    void loopEndMustStayFiniteAgainstTheObservedLoop() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("arrangerLoopDuration").emit(Double.MAX_VALUE);
        HostOperation op =
                f.submit(module, "transport.set", HostFixture.json("{\"loop\":{\"start\":" + Double.MAX_VALUE + "}}"));
        f.next();
        assertRpcError("invalid_params", op);
    }

    @Test
    void failureWhileStoppingAfterDispatchIsUnknown() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("isPlaying").emit(true);
        f.transport.on("stop", args -> {
            throw Errors.notApplied(Reason.UNSAFE_STATE, "simulated");
        });
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"playing\":false}"));
        f.next();
        assertUnknown("unsafe_state", op);
    }

    @Test
    void observedValueThatDiffersIsAReadbackMismatch() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        FakeHost tempo = f.transport.child("tempo").child("value");
        tempo.afterWrite = () -> tempo.emit(100.0);
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"tempo\":130}"), f.tasks.after(300));
        while (!op.result.isDone() && !f.tasks.isEmpty()) f.next();
        JsonObject result = assertUnknown("readback_mismatch", op);
        assertTrue(
                result.getAsJsonObject("fields")
                        .getAsJsonObject("tempo")
                        .get("reason")
                        .getAsString()
                        .equals("readback_mismatch"),
                "the field names the mismatch");
    }

    @Test
    void theLoopIsNestedAndWritesOnlyTheSuppliedPart() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject result = f.call(module, "transport.set", HostFixture.json("{\"loop\":{\"start\":8}}"));
        assertTrue(f.transport.child("arrangerLoopStart").writes == 1, "loop.start written");
        assertTrue(f.transport.child("arrangerLoopDuration").writes == 0, "omitted loop.length left alone");
        assertTrue(result.getAsJsonObject("fields").getAsJsonObject("loop").has("start"), "per-field result nested");
        assertTrue(!result.getAsJsonObject("fields").getAsJsonObject("loop").has("length"), "only the supplied part");
        JsonObject loop = f.call(module, "transport.get", new JsonObject()).getAsJsonObject("loop");
        assertTrue(loop.has("start") && loop.has("length") && !loop.has("loopStart"), "read nests the loop");
    }

    @Test
    void automationOverrideActiveReadsAndResetsWithReadback() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        JsonObject initial = f.call(module, "transport.get", new JsonObject());
        assertFalse(initial.get("automationOverrideActive").getAsBoolean());

        JsonObject already = f.call(module, "transport.set", HostFixture.json("{\"resetAutomationOverrides\":true}"));
        assertEquals("already_matched", already.get("outcome").getAsString());
        JsonObject alreadyField = already.getAsJsonObject("fields").getAsJsonObject("resetAutomationOverrides");
        assertEquals("already_matched", alreadyField.get("outcome").getAsString());
        assertEquals("api_readback", alreadyField.get("verification").getAsString());
        assertFalse(alreadyField.has("observed"));
        assertEquals(0, f.transport.actions);

        f.transport.child("isAutomationOverrideActive").emit(true);
        assertTrue(f.call(module, "transport.get", new JsonObject())
                .get("automationOverrideActive")
                .getAsBoolean());

        JsonObject applied = f.call(module, "transport.set", HostFixture.json("{\"resetAutomationOverrides\":true}"));
        assertEquals("applied", applied.get("outcome").getAsString());
        assertEquals("api_readback", applied.get("verification").getAsString());
        assertFalse(applied.get("automationOverrideActive").getAsBoolean());
        JsonObject appliedField = applied.getAsJsonObject("fields").getAsJsonObject("resetAutomationOverrides");
        assertEquals("applied", appliedField.get("outcome").getAsString());
        assertEquals("api_readback", appliedField.get("verification").getAsString());
        assertFalse(appliedField.has("observed"));
        assertFalse(applied.has("observedSideEffects"));
        assertEquals(1, f.transport.actions);

        for (String bad : List.of("{\"resetAutomationOverrides\":false}", "{\"resetAutomationOverrides\":1}")) {
            assertRpcError("invalid_params", f.submit(module, "transport.set", HostFixture.json(bad)));
            assertTrue(f.tasks.isEmpty());
        }

        f.transport.child("isAutomationOverrideActive").emit(true);
        f.transport.child("isArrangerRecordEnabled").emit(true);
        HostOperation blocked =
                f.submit(module, "transport.set", HostFixture.json("{\"resetAutomationOverrides\":true}"));
        f.next();
        assertRpcError("unsafe_state", blocked);
        assertEquals(1, f.transport.actions);
    }

    @Test
    void automationOverrideResetUnobservedOrMismatchedStaysUnknownAndNeverSent() {
        HostFixture silent = new HostFixture();
        TransportModule silentModule = silent.services.transportModule();
        silent.transport.child("isAutomationOverrideActive").emit(true);
        silent.transport.on("resetAutomationOverrides", args -> {
            silent.mutation();
            silent.transport.actions++;
            return null;
        });
        HostOperation pending = silent.submit(
                silentModule,
                "transport.set",
                HostFixture.json("{\"resetAutomationOverrides\":true}"),
                silent.tasks.after(300));
        while (!pending.result.isDone()) silent.next();
        JsonObject unknown = assertUnknown("not_observed", pending);
        assertTrue(unknown.get("automationOverrideActive").getAsBoolean());
        JsonObject field = unknown.getAsJsonObject("fields").getAsJsonObject("resetAutomationOverrides");
        assertEquals("not_observed", field.get("reason").getAsString());
        assertFalse(field.get("observed").getAsBoolean());
        assertEquals(1, silent.transport.actions);

        HostFixture mismatch = new HostFixture();
        TransportModule mismatchModule = mismatch.services.transportModule();
        mismatch.transport.child("isAutomationOverrideActive").emit(true);
        mismatch.transport.on("resetAutomationOverrides", args -> {
            mismatch.mutation();
            mismatch.transport.actions++;
            mismatch.transport.child("isAutomationOverrideActive").emit(true);
            return null;
        });
        HostOperation bad = mismatch.submit(
                mismatchModule,
                "transport.set",
                HostFixture.json("{\"resetAutomationOverrides\":true}"),
                mismatch.tasks.after(300));
        while (!bad.result.isDone()) mismatch.next();
        assertUnknown("readback_mismatch", bad);

        HostFixture unobserved = new HostFixture();
        unobserved.transport.child("isAutomationOverrideActive").notifyInitial = false;
        TransportModule unobservedModule = unobserved.services.transportModule();
        assertTrue(unobserved
                .call(unobservedModule, "transport.get", new JsonObject())
                .get("automationOverrideActive")
                .isJsonNull());
        HostOperation notReady = unobserved.submit(
                unobservedModule, "transport.set", HostFixture.json("{\"resetAutomationOverrides\":true}"));
        unobserved.next();
        assertRpcError("not_ready", notReady);
    }

    @Test
    void seekIsObservedBeforeStartingPlaybackAndToleratesForwardAdvance() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.on("setPosition", args -> {
            f.mutation();
            f.transport.actions++;
            f.tasks.add(() -> f.transport.child("playPosition").emit(args[0]));
            return null;
        });
        f.transport.on("play", args -> {
            f.mutation();
            f.transport.actions++;
            f.transport.child("isPlaying").emit(true);
            f.transport.child("playPosition").emit(160.125);
            return null;
        });
        HostOperation op = f.submit(module, "transport.set", HostFixture.json("{\"position\":160.0,\"playing\":true}"));
        f.next();
        assertFalse((Boolean) f.transport.child("isPlaying").data);
        assertEquals(1, f.transport.actions);
        assertFalse(op.result.isDone());
        while (!op.result.isDone()) f.next();
        JsonObject result = op.result.join();
        assertEquals("applied", result.get("outcome").getAsString(), result.toString());
        assertEquals("api_readback", result.get("verification").getAsString());
        assertTrue(result.get("playing").getAsBoolean());
        assertEquals(160.125, result.get("position").getAsDouble());
        JsonObject fields = result.getAsJsonObject("fields");
        assertEquals(
                "applied", fields.getAsJsonObject("position").get("outcome").getAsString());
        assertEquals("applied", fields.getAsJsonObject("playing").get("outcome").getAsString());
        assertEquals(2, f.transport.actions);
    }

    @Test
    void seekFailureBeforePlaybackDoesNotStartPlayback() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.on("setPosition", args -> {
            f.mutation();
            f.transport.actions++;
            f.transport.child("playPosition").emit(50.0);
            return null;
        });
        HostOperation op = f.submit(
                module, "transport.set", HostFixture.json("{\"position\":160.0,\"playing\":true}"), f.tasks.after(300));
        while (!op.result.isDone() && !f.tasks.isEmpty()) f.next();
        JsonObject result = assertUnknown("readback_mismatch", op);
        JsonObject fields = result.getAsJsonObject("fields");
        assertEquals(
                "readback_mismatch",
                fields.getAsJsonObject("position").get("reason").getAsString());
        assertEquals(
                "not_reached", fields.getAsJsonObject("playing").get("reason").getAsString());
        assertFalse((Boolean) f.transport.child("isPlaying").data);
        assertEquals(1, f.transport.actions);
    }

    @Test
    void seekingWhileAlreadyPlayingAcceptsForwardAdvanceAndRejectsWrongPosition() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        f.transport.child("isPlaying").emit(true);
        f.transport.child("playPosition").emit(12.0);
        f.transport.on("setPosition", args -> {
            f.mutation();
            f.transport.actions++;
            f.transport.child("playPosition").emit(((Number) args[0]).doubleValue() + 0.25);
            return null;
        });
        JsonObject applied = f.call(
                module, "transport.set", HostFixture.json("{\"position\":160.0,\"tempo\":180.0,\"playing\":true}"));
        assertEquals("applied", applied.get("outcome").getAsString(), applied.toString());
        assertEquals(160.25, applied.get("position").getAsDouble());
        JsonObject fields = applied.getAsJsonObject("fields");
        assertEquals(
                "applied", fields.getAsJsonObject("position").get("outcome").getAsString());
        assertEquals(
                "already_matched",
                fields.getAsJsonObject("playing").get("outcome").getAsString());

        f.transport.on("setPosition", args -> {
            f.mutation();
            f.transport.actions++;
            f.transport.child("playPosition").emit(159.0);
            return null;
        });
        HostOperation behind = f.submit(
                module, "transport.set", HostFixture.json("{\"position\":160.0,\"playing\":true}"), f.tasks.after(300));
        while (!behind.result.isDone() && !f.tasks.isEmpty()) f.next();
        assertUnknown("readback_mismatch", behind);

        f.transport.on("setPosition", args -> {
            f.mutation();
            f.transport.actions++;
            f.transport.child("playPosition").emit(200.0);
            return null;
        });
        HostOperation farAhead = f.submit(
                module, "transport.set", HostFixture.json("{\"position\":160.0,\"playing\":true}"), f.tasks.after(300));
        while (!farAhead.result.isDone() && !f.tasks.isEmpty()) f.next();
        assertUnknown("readback_mismatch", farAhead);
    }

    @Test
    void aLaterModeChangeOverridesAnInitiallyMatchedAutomationSwitch() {
        HostFixture f = new HostFixture();
        TransportModule module = f.services.transportModule();
        FakeHost enabled = f.transport.child("isArrangerAutomationWriteEnabled");
        f.transport.child("automationWriteMode").afterWrite = () -> enabled.emit(true);
        HostOperation op = f.submit(
                module,
                "transport.set",
                HostFixture.json("{\"arrangerAutomationWriteEnabled\":false,\"automationWriteMode\":\"touch\"}"));
        while (!op.result.isDone()) f.next();
        JsonObject result = assertUnknown("readback_mismatch", op);
        JsonObject fields = result.getAsJsonObject("fields");
        JsonObject field = fields.getAsJsonObject("arrangerAutomationWriteEnabled");
        assertEquals("unknown", field.get("outcome").getAsString());
        assertEquals("readback_mismatch", field.get("reason").getAsString());
        assertTrue(field.get("observed").getAsBoolean());
        assertTrue(result.get("arrangerAutomationWriteEnabled").getAsBoolean());
        assertEquals(
                "applied",
                fields.getAsJsonObject("automationWriteMode").get("outcome").getAsString());
        assertEquals(0, enabled.writes, "no retry of a field that initially matched");
    }
}
