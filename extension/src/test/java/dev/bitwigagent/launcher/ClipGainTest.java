package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Refs;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The gain of an arranger audio clip's events on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipGainTest {
    private static LauncherFake fixture() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.selected = -1;
        return f;
    }

    private static JsonObject clip(LauncherFake f) {
        return Refs.arrangerClip(f.track(), 8, "Loop");
    }

    private static JsonArray decibels(Double... values) {
        JsonArray out = new JsonArray();
        for (Double v : values) out.add(v);
        return out;
    }

    @Test
    void deltaDbMovesEveryGainPointWithoutASelection() {
        LauncherFake f = fixture();
        JsonObject out = f.call("clips.gain", params("target", clip(f), "deltaDb", 7));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(decibels(0.0), out.getAsJsonObject("gainDb").get("before"));
        assertEquals(decibels(7.0), out.getAsJsonObject("gainDb").get("after"));
        assertEquals(clip(f), out.get("ref"));
        assertEquals(1, f.gain.dispatched);
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aGainTheClampLeavesAsItIsIsAlreadyMatchedWithNothingSent() {
        LauncherFake f = fixture();
        f.gain.curves = new ArrayList<>(List.of(new double[] {AudioReadback.MAX_GAIN}));
        JsonObject out = f.call("clips.gain", params("target", clip(f), "deltaDb", 6));
        assertEquals("already_matched", out.get("outcome").getAsString(), out.toString());
        assertEquals(0, f.gain.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aClipWithoutAudioEventsOrNotAudioIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = fixture();
        f.gain.curves = new ArrayList<>();
        assertRpcError("unsupported_scope", f.startAndDrain("clips.gain", params("target", clip(f), "deltaDb", 1)));
        f.gain.audio = false;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.gain", params("target", clip(f), "deltaDb", 1)));
        assertEquals(0, f.gain.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aGainThatDoesNotReadBackIsUnknownAndHoldsArrangerWrites() {
        LauncherFake f = fixture();
        f.gain.apply = false;
        JsonObject out = f.call("clips.gain", params("target", clip(f), "deltaDb", -3));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertRpcError("unresolved", f.startAndDrain("clips.gain", params("target", clip(f), "deltaDb", -3)));
        assertEquals(1, f.gain.dispatched, "never sent again");
    }
}
