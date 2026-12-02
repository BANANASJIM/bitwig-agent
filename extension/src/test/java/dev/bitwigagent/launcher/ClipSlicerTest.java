package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Refs;
import org.junit.jupiter.api.Test;

/** Slice to Drum Machine / Multisample on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipSlicerTest {
    private static LauncherFake loop() {
        LauncherFake f = new LauncherFake();
        f.slots[2].content = true;
        f.slots[2].name = "Loop";
        f.selected = -1;
        return f;
    }

    private static JsonObject slice(LauncherFake f, JsonObject target, Object... pairs) {
        JsonObject p = params("target", target, "to", "drumMachine");
        for (int i = 0; i < pairs.length; i += 2) p.add((String) pairs[i], toJson(pairs[i + 1]));
        return p;
    }

    private static JsonObject arranger(LauncherFake f) {
        return Refs.arrangerClip(f.track(), 8, "Loop");
    }

    @Test
    void aLauncherClipBecomesANewTrackAndItsNoteClipInTheSameScene() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("api_readback", out.get("verification").getAsString());
        assertEquals(8, out.get("slices").getAsInt());
        JsonObject track = out.getAsJsonObject("track");
        assertNotEquals(f.track(), track);
        assertEquals(track, out.getAsJsonObject("clip").getAsJsonObject("track"));
        assertEquals(
                f.clip(2).getAsJsonObject("slot"), out.getAsJsonObject("clip").getAsJsonObject("slot"));
        ClipSlicer.Slice used = f.slices.slice;
        assertTrue(used.drumMachine);
        assertEquals("EIGHTH_NOTE", used.mode, "Bitwig's dialog default");
        assertEquals(1.0, used.sensitivity);
        assertEquals(128, used.max);
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
    }

    @Test
    void theSettingsArePassedAndTheLimitCapsTheSlices() {
        LauncherFake f = loop();
        JsonObject out = f.call(
                "clips.slice",
                params("target", f.clip(2), "to", "multisample", "by", "onset", "sensitivity", 0.25, "maxSlices", 3));
        assertEquals(3, out.get("slices").getAsInt());
        ClipSlicer.Slice used = f.slices.slice;
        assertFalse(used.drumMachine);
        assertEquals("ONSET", used.mode);
        assertEquals(0.25, used.sensitivity);
        assertEquals(3, used.max);
    }

    @Test
    void everyGridModeHasItsBitwigConstant() {
        for (String by : ClipSlicer.MODES.keySet()) {
            LauncherFake f = loop();
            f.call("clips.slice", slice(f, f.clip(2), "by", by));
            assertEquals(ClipSlicer.MODES.get(by), f.slices.slice.mode);
        }
    }

    @Test
    void aNoteClipIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = loop();
        f.slices.audio = false;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.slice", slice(f, f.clip(2))));
        assertEquals(1, f.trackCount);
        f.slices.audio = true;
        assertEquals(
                "applied",
                f.call("clips.slice", slice(f, f.clip(2))).get("outcome").getAsString());
    }

    @Test
    void anUnobservedSliceIsUnknownAndHoldsTheSlot() {
        LauncherFake f = loop();
        f.slices.apply = false;
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertTrue(out.has("next"));
        assertRpcError("unresolved", f.startAndDrain("clips.slice", slice(f, f.clip(2))));
        assertEquals(1, f.slices.dispatched, "never sent again");
    }

    @Test
    void anArrangerClipBecomesANewTrackAndANoteClipAtItsStart() {
        LauncherFake f = new LauncherFake();
        JsonObject out = f.call("clips.slice", slice(f, arranger(f), "by", "1/4"));
        assertEquals("applied", out.get("outcome").getAsString());
        JsonObject track = out.getAsJsonObject("track");
        assertNotEquals(f.track(), track);
        assertEquals(Refs.arrangerClip(track, 8, ""), out.get("clip"));
        assertEquals("QUARTER_NOTE", f.slices.slice.mode);
    }

    @Test
    void anArrangerSliceWithoutItsNoteClipIsUnknownAndHoldsArrangerWrites() {
        LauncherFake f = new LauncherFake();
        f.slices.noteClip = false;
        JsonObject out = f.call("clips.slice", slice(f, arranger(f)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertRpcError("unresolved", f.startAndDrain("clips.slice", slice(f, arranger(f))));
    }

    @Test
    void anArrangerSliceWithoutItsTrackIsUnknown() {
        LauncherFake f = new LauncherFake();
        f.slices.apply = false;
        assertEquals(
                "unknown",
                f.call("clips.slice", slice(f, arranger(f))).get("outcome").getAsString());
    }

    @Test
    void aSlicedSamplerTakesALauncherClipAndNoSettings() {
        LauncherFake f = loop();
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.slice", params("target", arranger(f), "to", "slicedSampler")));
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "1/4")));
        assertRpcError("invalid_params", f.startAndDrain("clips.slice", slice(f, f.clip(2), "sensitivity", 0.5)));
        assertEquals(0, f.slices.dispatched);
    }
}
