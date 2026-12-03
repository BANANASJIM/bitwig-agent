package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Refs;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The pitch of an audio clip's events on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipPitchTest {
    private static LauncherFake fixture() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.selected = -1;
        return f;
    }

    private static JsonObject clip(LauncherFake f) {
        return Refs.arrangerClip(f.track(), 8, "Loop");
    }

    private static com.google.gson.JsonArray values(double... values) {
        com.google.gson.JsonArray out = new com.google.gson.JsonArray();
        for (double v : values) out.add(v);
        return out;
    }

    private static JsonObject event(JsonObject out, int index) {
        return out.getAsJsonArray("events").get(index).getAsJsonObject();
    }

    @Test
    void semitonesAndCentsMoveEveryPitchPointWithoutASelection() {
        LauncherFake f = fixture();
        JsonObject out = f.call("clips.pitch", params("target", clip(f), "semitones", -12));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(-12, out.get("shift").getAsDouble());
        assertEquals("stretch", event(out, 0).get("stretchMode").getAsString());
        assertEquals(values(), event(out, 0).getAsJsonObject("pitch").get("before"));
        assertEquals(values(-12.0), event(out, 0).getAsJsonObject("pitch").get("after"));
        assertFalse(out.has("note"));
        assertEquals(clip(f), out.get("ref"));
        out = f.call("clips.pitch", params("target", clip(f), "semitones", 3, "cents", -20));
        assertEquals(2.8, out.get("shift").getAsDouble(), 1e-12);
        assertEquals(
                -9.2,
                event(out, 0)
                        .getAsJsonObject("pitch")
                        .get("after")
                        .getAsJsonArray()
                        .get(0)
                        .getAsDouble(),
                1e-12);
        assertEquals(2, f.pitch.dispatched);
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aStretchModeThatDoesNotPlayPitchIsNoted() {
        LauncherFake f = fixture();
        f.pitch.events = new java.util.ArrayList<>(List.of(
                new ClipPitch.Event("ELASTIQUE_PRO", new double[] {1, 2}), new ClipPitch.Event("RAW", new double[0])));
        JsonObject out = f.call("clips.pitch", params("target", clip(f), "cents", 50));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("elastiquePro", event(out, 0).get("stretchMode").getAsString());
        assertTrue(event(out, 0).get("audible").getAsBoolean());
        assertFalse(event(out, 1).get("audible").getAsBoolean());
        assertEquals(values(1.5, 2.5), event(out, 0).getAsJsonObject("pitch").get("after"));
        assertTrue(out.get("note").getAsString().contains("raw or repitch"));
    }

    @Test
    void aShiftOutsideBitwigsRangeOrOnAClipWithoutAudioEventsIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = fixture();
        f.pitch.events = new java.util.ArrayList<>(List.of(new ClipPitch.Event("STRETCH", new double[] {60})));
        assertRpcError("out_of_bounds", f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 48)));
        f.pitch.events = new java.util.ArrayList<>();
        assertRpcError("unsupported_scope", f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 1)));
        f.pitch.audio = false;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 1)));
        assertEquals(0, f.pitch.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aShiftThatDoesNotReadBackIsUnknownAndHoldsArrangerWrites() {
        LauncherFake f = fixture();
        f.pitch.apply = false;
        JsonObject out = f.call("clips.pitch", params("target", clip(f), "semitones", 1));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertRpcError("unresolved", f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 1)));
        assertEquals(1, f.pitch.dispatched, "never sent again");
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownWithTheHoldsNext() {
        LauncherFake f = fixture();
        f.pitch.afterWrite = () -> {
            throw dev.bitwigagent.core.Errors.notApplied(
                    dev.bitwigagent.core.Reason.TARGET_CHANGED, "fixture: the second event's write failed");
        };
        JsonObject out = f.call("clips.pitch", params("target", clip(f), "semitones", 1));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertRpcError("unresolved", f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 1)));
    }

    @Test
    void aLauncherClipTakesTheShiftAndAZeroShiftIsRefused() {
        LauncherFake f = fixture();
        f.slots[2].content = true;
        f.slots[2].name = "Loop";
        assertEquals(
                "applied",
                f.call("clips.pitch", params("target", f.clip(2), "semitones", 2))
                        .get("outcome")
                        .getAsString());
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.pitch", params("target", clip(f), "semitones", 0, "cents", 0)));
        assertEquals(1, f.pitch.dispatched);
    }
}
