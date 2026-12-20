package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import org.junit.jupiter.api.Test;

/** Set Event Tempo and Set Project Tempo on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipTempoTest {
    private static LauncherFake loop() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.slots[2].content = true;
        f.slots[2].name = "Loop";
        f.selected = -1;
        return f;
    }

    private static JsonObject arranger(LauncherFake f) {
        return Refs.arrangerClip(f.track(), 8, "Loop");
    }

    private static JsonObject projectTempo(JsonObject... targets) {
        JsonArray refs = new JsonArray();
        for (JsonObject target : targets) refs.add(target);
        return params("targets", refs, "op", "setProjectTempo");
    }

    private static void tempo(LauncherFake f, double bpm) {
        f.base.transport.child("tempo").child("value").data = bpm;
    }

    @Test
    void aLauncherClipsEventsTakeTheTempoAndReadItBack() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(140, out.get("tempo").getAsDouble());
        assertTrue(out.get("keepEnd").getAsBoolean(), "Bitwig's default keeps each event's audio end");
        JsonObject events = out.getAsJsonObject("eventTempo");
        assertEquals(120, events.getAsJsonArray("before").get(0).getAsDouble());
        double after = events.getAsJsonArray("after").get(0).getAsDouble();
        assertNotEquals(140, after, "read back from a float length, as natively");
        assertEquals(140, after, ClipTempo.EPS);
        JsonObject length = out.getAsJsonObject("eventLength");
        assertEquals(8, length.getAsJsonArray("before").get(0).getAsDouble());
        assertEquals(28 / 3.0, length.getAsJsonArray("after").get(0).getAsDouble(), 1e-6, "the audio end is kept");
        assertEquals(f.clip(2), out.get("ref"));
        assertTrue(f.tempo.keepEnd);
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
        assertTrue(f.services.holds.list().isEmpty(), "the slot hold is released");
    }

    @Test
    void keepEndFalseIsPassedOn() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140, "keepEnd", false));
        assertFalse(out.get("keepEnd").getAsBoolean());
        assertFalse(f.tempo.keepEnd);
        assertEquals(
                8,
                out.getAsJsonObject("eventLength")
                        .getAsJsonArray("after")
                        .get(0)
                        .getAsDouble());
        assertEquals(
                140,
                out.getAsJsonObject("eventTempo").getAsJsonArray("after").get(0).getAsDouble(),
                1e-4);
        JsonObject slower = f.call("clips.stretch", params("target", arranger(f), "tempo", 90, "keepEnd", false));
        assertEquals(
                6,
                slower.getAsJsonObject("eventLength")
                        .getAsJsonArray("after")
                        .get(0)
                        .getAsDouble(),
                1e-6,
                "an event never runs past the end of its audio");
    }

    @Test
    void anArrangerClipTakesTheTempoWithoutASelection() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.stretch", params("target", arranger(f), "tempo", 90));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(arranger(f), out.get("ref"));
        assertTrue(f.services.holds.list().isEmpty(), "arranger writes are not held");
    }

    @Test
    void aNoteClipIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = loop();
        f.tempo.audio = false;
        assertRpcError(
                "unsupported_scope", f.startAndDrain("clips.stretch", params("target", f.clip(2), "tempo", 140)));
        assertRpcError("unsupported_scope", f.startAndDrain("clips.transform", projectTempo(arranger(f))));
        assertEquals(0, f.tempo.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aClipWithoutEventsIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = loop();
        f.tempo.events = false;
        assertRpcError(
                "unsupported_scope", f.startAndDrain("clips.stretch", params("target", f.clip(2), "tempo", 140)));
        assertEquals(0, f.tempo.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aWarpedEventGetsAFixedTempoAndHasNoTempoBefore() {
        LauncherFake f = loop();
        f.tempo.linear = false;
        JsonObject out = f.call("clips.stretch", params("target", arranger(f), "tempo", 140));
        assertEquals("applied", out.get("outcome").getAsString());
        JsonObject tempo = out.getAsJsonObject("eventTempo");
        assertTrue(tempo.getAsJsonArray("before").get(0).isJsonNull());
        assertEquals(140, tempo.getAsJsonArray("after").get(0).getAsDouble(), ClipTempo.EPS);
    }

    @Test
    void anEventLeftWarpedIsAMismatch() {
        LauncherFake f = loop();
        f.tempo.linear = false;
        f.tempo.afterWrite = () -> f.tempo.linear = false;
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
    }

    @Test
    void anUnreadableArrangerTempoKeepsTheObservedLengthAndTheQuarantine() {
        for (double unavailable : new double[] {Double.POSITIVE_INFINITY, Double.NEGATIVE_INFINITY, Double.NaN}) {
            LauncherFake f = loop();
            f.tempo.afterWrite = () -> f.tempo.eventTempo = unavailable;
            JsonObject out = f.call("clips.stretch", params("target", arranger(f), "tempo", 140));
            assertEquals("unknown", out.get("outcome").getAsString());
            assertEquals("readback_mismatch", out.get("reason").getAsString());
            assertTrue(out.getAsJsonObject("eventTempo")
                    .getAsJsonArray("after")
                    .get(0)
                    .isJsonNull());
            assertEquals(
                    28 / 3.0,
                    out.getAsJsonObject("eventLength")
                            .getAsJsonArray("after")
                            .get(0)
                            .getAsDouble(),
                    1e-6);
            assertTrue(out.get("next").getAsString().contains("arranger.list"));
            assertTrue(out.get("next").getAsString().contains("then ack"));
            assertRpcError("unresolved", f.startAndDrain("clips.stretch", params("target", arranger(f), "tempo", 140)));
            assertEquals(1, f.tempo.dispatched);
        }
    }

    @Test
    void aMissingLengthKeepsTheLauncherSlotHeldEvenIfTheTempoMatches() {
        LauncherFake f = loop();
        f.tempo.afterWrite = () -> f.tempo.eventLength = Double.NaN;
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.getAsJsonObject("eventLength")
                .getAsJsonArray("after")
                .get(0)
                .isJsonNull());
        assertEquals(
                140,
                out.getAsJsonObject("eventTempo").getAsJsonArray("after").get(0).getAsDouble(),
                ClipTempo.EPS);
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertFalse(f.services.holds.list().isEmpty());
    }

    @Test
    void missingObservationsBeforeTheWriteDoNotHideACompleteReadback() {
        LauncherFake f = loop();
        f.tempo.eventTempo = Double.NaN;
        f.tempo.eventLength = Double.POSITIVE_INFINITY;
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("applied", out.get("outcome").getAsString());
        assertTrue(out.getAsJsonObject("eventTempo")
                .getAsJsonArray("before")
                .get(0)
                .isJsonNull());
        assertTrue(out.getAsJsonObject("eventLength")
                .getAsJsonArray("before")
                .get(0)
                .isJsonNull());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aMissingEventIsNotProofOfTheRequestedTempo() {
        LauncherFake f = loop();
        f.tempo.afterWrite = () -> f.tempo.events = false;
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.getAsJsonObject("eventTempo").getAsJsonArray("after").isEmpty());
        assertFalse(f.services.holds.list().isEmpty());
    }

    @Test
    void aClipWithoutATempoOfItsOwnDoesNotSetTheProjectTempo() {
        LauncherFake f = loop();
        tempo(f, 100);
        f.tempo.clipTempo = -1;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.transform", projectTempo(f.clip(2))));
        assertEquals(0, f.tempo.dispatched);
    }

    @Test
    void aTempoThatDoesNotReadBackIsUnknownAndHoldsTheSlot() {
        LauncherFake f = loop();
        f.tempo.apply = false;
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertRpcError("unresolved", f.startAndDrain("clips.stretch", params("target", f.clip(2), "tempo", 140)));
        assertEquals(1, f.tempo.dispatched, "never sent again");
    }

    @Test
    void anArrangerTempoThatDoesNotReadBackHoldsArrangerWrites() {
        LauncherFake f = loop();
        f.tempo.apply = false;
        JsonObject out = f.call("clips.stretch", params("target", arranger(f), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertRpcError("unresolved", f.startAndDrain("clips.stretch", params("target", arranger(f), "tempo", 140)));
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownWithTheSlotHoldsNext() {
        LauncherFake f = loop();
        f.tempo.afterWrite = () -> {
            throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture native target changed");
        };
        JsonObject out = f.call("clips.stretch", params("target", f.clip(2), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
    }

    @Test
    void anArrangerFailureAfterTheDispatchIsUnknownWithTheQuarantinesNext() {
        LauncherFake f = loop();
        f.tempo.afterWrite = () -> {
            throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture native target changed");
        };
        JsonObject out = f.call("clips.stretch", params("target", arranger(f), "tempo", 140));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertRpcError("unresolved", f.startAndDrain("clips.stretch", params("target", arranger(f), "tempo", 140)));
    }

    @Test
    void anEqualTempoIsWrittenWhilePlayingOrWithTempoAutomation() {
        LauncherFake f = loop();
        f.transportPlaying = true;
        assertEquals(
                "applied",
                f.call("clips.transform", projectTempo(f.clip(2)))
                        .get("outcome")
                        .getAsString());
        f.transportPlaying = false;
        f.base.transport.child("tempo").child("hasAutomation").data = true;
        assertEquals(
                "applied",
                f.call("clips.transform", projectTempo(f.clip(2)))
                        .get("outcome")
                        .getAsString());
        assertEquals(2, f.tempo.dispatched, "Bitwig's write overrides the automation, so it is sent");
    }

    @Test
    void aTempoOffByMoreThanItsPrecisionIsWritten() {
        LauncherFake f = loop();
        tempo(f, 120.001);
        assertEquals(
                "applied",
                f.call("clips.transform", projectTempo(f.clip(2)))
                        .get("outcome")
                        .getAsString());
        assertEquals(1, f.tempo.dispatched);
    }

    @Test
    void theProjectTempoIsSetToTheClipsTempoAndReadBack() {
        LauncherFake f = loop();
        tempo(f, 100);
        JsonObject out = f.call("clips.transform", projectTempo(f.clip(2)));
        assertEquals("applied", out.get("outcome").getAsString());
        JsonObject entry = out.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("api_readback", entry.get("verification").getAsString());
        assertEquals(100, entry.getAsJsonObject("tempo").get("from").getAsDouble());
        assertEquals(120, entry.getAsJsonObject("tempo").get("to").getAsDouble());
        assertEquals(ClipTempo.AUTOMATION_NOTE, entry.get("note").getAsString());
        assertEquals("setProjectTempo", entry.get("op").getAsString());
        assertEquals(f.clip(2), entry.get("ref"));
        assertEquals(-1, f.selected);
        assertTrue(f.actions.isEmpty());
    }

    @Test
    void anArrangerClipSetsTheProjectTempo() {
        LauncherFake f = loop();
        tempo(f, 100);
        JsonObject out = f.call("clips.transform", projectTempo(arranger(f)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertTrue(f.services.holds.list().isEmpty(), "reading the clip holds nothing");
    }

    @Test
    void theClipsTempoAlreadySetWritesNothing() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.transform", projectTempo(f.clip(2)));
        assertEquals("already_matched", out.get("outcome").getAsString());
        assertEquals(0, f.tempo.dispatched);
    }

    @Test
    void anUnobservedProjectTempoIsUnknownWithNothingHeld() {
        LauncherFake f = loop();
        tempo(f, 100);
        f.tempo.apply = false;
        JsonObject out = f.call("clips.transform", projectTempo(f.clip(2)));
        assertEquals("unknown", out.get("outcome").getAsString());
        JsonObject entry = out.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("not_observed", entry.get("reason").getAsString());
        assertTrue(entry.get("message").getAsString().contains("transport.get"));
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void theRequestRulesTheSchemaCannotSayAreChecked() {
        LauncherFake f = loop();
        assertRpcError("invalid_params", f.startAndDrain("clips.transform", projectTempo(f.clip(2), f.clip(2))));
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.stretch", params("target", f.clip(2), "tempo", "detected", "keepEnd", true)));
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.stretch", params("target", arranger(f), "tempo", "project")));
        assertEquals(0, f.tempo.dispatched);
    }
}
