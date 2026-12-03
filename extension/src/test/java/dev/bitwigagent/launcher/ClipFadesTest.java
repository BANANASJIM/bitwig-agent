package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import org.junit.jupiter.api.Test;

/** Clip-level fades of an arranger audio clip on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipFadesTest {
    private static LauncherFake fixture() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.selected = -1;
        return f;
    }

    private static JsonObject clip(LauncherFake f) {
        return Refs.arrangerClip(f.track(), 8, "Loop");
    }

    private static JsonObject fades(LauncherFake f, Object... sides) {
        Object[] all = new Object[sides.length + 2];
        all[0] = "target";
        all[1] = clip(f);
        System.arraycopy(sides, 0, all, 2, sides.length);
        return params(all);
    }

    private static JsonObject side(JsonObject out, String when, String side) {
        return out.getAsJsonObject("fades").getAsJsonObject(when).getAsJsonObject(side);
    }

    @Test
    void theFadesAreWrittenAndReadBackWithoutASelection() {
        LauncherFake f = fixture();
        JsonObject out = f.call(
                "clips.fades.set",
                fades(f, "in", params("length", 0.5), "out", params("length", 2, "shape", "slope", "level", 0.5)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(0, side(out, "before", "in").get("length").getAsDouble());
        assertEquals("sCurve", side(out, "before", "out").get("shape").getAsString());
        assertEquals(1, side(out, "before", "out").get("level").getAsDouble());
        assertEquals(0.5, side(out, "after", "in").get("length").getAsDouble());
        assertEquals("sCurve", side(out, "after", "in").get("shape").getAsString(), "an omitted field is kept");
        assertEquals(2, side(out, "after", "out").get("length").getAsDouble());
        assertEquals("slope", side(out, "after", "out").get("shape").getAsString());
        assertEquals(0.5, side(out, "after", "out").get("level").getAsDouble());
        assertEquals(8, out.get("clipLength").getAsDouble());
        assertEquals(clip(f), out.get("ref"));
        assertEquals(1, f.fades.dispatched);
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
        assertTrue(f.services.holds.list().isEmpty(), "the quarantine is lifted");
    }

    @Test
    void aLengthMatchesOnTheGridBitwigStoresItOn() {
        LauncherFake f = fixture();
        JsonObject out = f.call("clips.fades.set", fades(f, "in", params("length", 0.1)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertNotEquals(0.1, side(out, "after", "in").get("length").getAsDouble(), "stored on the grid");
        assertEquals(
                "already_matched",
                f.call("clips.fades.set", fades(f, "in", params("length", 0.1)))
                        .get("outcome")
                        .getAsString());
        assertEquals(1, f.fades.dispatched);
    }

    @Test
    void fadesAlreadyAsRequestedWriteNothing() {
        LauncherFake f = fixture();
        JsonObject out = f.call("clips.fades.set", fades(f, "in", params("length", 0, "shape", "sCurve", "level", 1)));
        assertEquals("already_matched", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(
                out.getAsJsonObject("fades").get("before"),
                out.getAsJsonObject("fades").get("after"));
        assertEquals(0, f.fades.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void fadesLongerTogetherThanTheClipAreRefusedBeforeAnythingIsSent() {
        LauncherFake f = fixture();
        assertRpcError("out_of_bounds", f.startAndDrain("clips.fades.set", fades(f, "in", params("length", 9))));
        f.call("clips.fades.set", fades(f, "out", params("length", 3)));
        assertRpcError("out_of_bounds", f.startAndDrain("clips.fades.set", fades(f, "in", params("length", 6))));
        assertEquals(
                "applied",
                f.call("clips.fades.set", fades(f, "in", params("length", 6), "out", params("length", 2)))
                        .get("outcome")
                        .getAsString(),
                "both together fill the clip");
        assertEquals(2, f.fades.dispatched);
    }

    @Test
    void aNoteClipIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = fixture();
        f.fades.audio = false;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.fades.set", fades(f, "out", params("length", 1))));
        assertEquals(0, f.fades.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void fadesThatDoNotReadBackAreUnknownAndHoldArrangerWrites() {
        LauncherFake f = fixture();
        f.fades.apply = false;
        JsonObject out = f.call("clips.fades.set", fades(f, "out", params("length", 1)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertRpcError("unresolved", f.startAndDrain("clips.fades.set", fades(f, "out", params("length", 1))));
        assertEquals(1, f.fades.dispatched, "never sent again");
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownWithTheQuarantinesNext() {
        LauncherFake f = fixture();
        f.fades.afterWrite = () -> {
            throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture native target changed");
        };
        JsonObject out = f.call("clips.fades.set", fades(f, "in", params("length", 1)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
    }

    @Test
    void aLauncherClipOrARequestWithoutAFieldIsRefused() {
        LauncherFake f = fixture();
        f.slots[2].content = true;
        f.slots[2].name = "Loop";
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.fades.set", params("target", f.clip(2), "in", params("length", 1))));
        assertRpcError("invalid_params", f.startAndDrain("clips.fades.set", fades(f, "in", new JsonObject())));
        assertEquals(0, f.fades.dispatched);
    }
}
