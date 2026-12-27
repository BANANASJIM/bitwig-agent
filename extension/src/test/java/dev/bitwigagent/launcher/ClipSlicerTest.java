package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecsTest;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.device.SlicingSettings;
import java.util.HashSet;
import java.util.Set;
import org.junit.jupiter.api.Test;

/** Slice to Drum Machine / Multisample on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipSlicerTest {
    private static LauncherFake loop() {
        LauncherFake f = LauncherFake.withNativeNotes();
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
    void anOmittedSliceLimitIsTheProtocolDefaultAndAnExplicitOneIsKept() {
        assertEquals(128, HostLimits.MAX_SLICES);
        JsonObject p = params("to", "drumMachine");
        assertEquals(HostLimits.MAX_SLICES, ClipSlicer.slice(p).max);
        p.addProperty("maxSlices", HostLimits.MAX_SLICES);
        assertEquals(HostLimits.MAX_SLICES, ClipSlicer.slice(p).max);
        p.addProperty("maxSlices", HostLimits.MAX_SLICES + 1);
        assertEquals(HostLimits.MAX_SLICES + 1, ClipSlicer.slice(p).max);
    }

    @Test
    void aLauncherClipBecomesANewTrackAndItsNoteClipInTheSameScene() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(8, out.get("slices").getAsInt(), "the note clip's notes, read back");
        JsonObject track = out.getAsJsonObject("track");
        assertEquals("track-1", track.get("id").getAsString());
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
        assertTrue(f.services.holds.list().isEmpty(), "the slot and factory holds are released");
    }

    @Test
    void theNewTrackIsTheOneTheSliceAddedWhereverItLands() {
        LauncherFake f = loop();
        f.trackCount = 3;
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("track-3", out.getAsJsonObject("track").get("id").getAsString(), "source 0 of 3; new at 3");
    }

    @Test
    void anotherTrackMadeDuringTheSliceLeavesItUnattributed() {
        LauncherFake f = loop();
        f.slices.anotherTrackAppears = true;
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertTrue(out.get("next").getAsString().contains("also ack clips.slice"), "the factory hold is named too");
    }

    @Test
    void aSecondSliceWaitsForTheFirstTrackToBeAttributed() {
        LauncherFake f = loop();
        f.slots[3].content = true;
        f.slots[3].name = "Other";
        HostOperation first = f.start("clips.slice", slice(f, f.clip(2)));
        assertRpcError("busy", f.startAndDrain("clips.slice", slice(f, f.clip(3))));
        f.drain(first);
        assertEquals("applied", first.result.join().get("outcome").getAsString());
        assertEquals(1, f.slices.dispatched);
        JsonObject second = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("track-2", second.getAsJsonObject("track").get("id").getAsString(), "each names its own track");
    }

    @Test
    void anUnattributedTrackCreationRefusesTheSlice() {
        LauncherFake f = loop();
        f.services.holds.place("tracks.insert", "A prior tracks.insert factory remains unattributed.");
        assertRpcError("unresolved", f.startAndDrain("clips.slice", slice(f, f.clip(2))));
        assertEquals(0, f.slices.dispatched);
    }

    @Test
    void aFullTrackWindowIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = loop();
        f.trackItems = HostLimits.TRACKS;
        assertRpcError("outside_window", f.startAndDrain("clips.slice", slice(f, f.clip(2))));
        assertEquals(0, f.slices.dispatched);
        assertTrue(f.services.holds.list().isEmpty(), "a refusal leaves no factory hold");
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
    void everyProtocolModeHasItsBitwigConstant() {
        Set<String> wire = new HashSet<>();
        for (JsonElement by : MethodSpecsTest.bundle()
                .getAsJsonObject("methods")
                .getAsJsonObject("clips.slice")
                .getAsJsonObject("inputSchema")
                .getAsJsonObject("properties")
                .getAsJsonObject("by")
                .getAsJsonArray("enum")) wire.add(by.getAsString());
        assertEquals(wire, ClipSlicer.MODES.keySet());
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
        assertTrue(f.services.holds.list().isEmpty());
        f.slices.audio = true;
        assertEquals(
                "applied",
                f.call("clips.slice", slice(f, f.clip(2))).get("outcome").getAsString());
    }

    @Test
    void anUnobservedSliceIsUnknownAndHoldsTheSlotAndTheTrackFactories() {
        LauncherFake f = loop();
        f.slices.apply = false;
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertRpcError("unresolved", f.startAndDrain("clips.slice", slice(f, f.clip(2))));
        f.slots[3].content = true;
        f.slots[3].name = "Other";
        // The factory hold refuses the other track factories too, on any clip.
        assertRpcError(
                "unresolved", f.startAndDrain("clips.slice", params("target", f.clip(3), "to", "slicedSampler")));
        assertEquals(1, f.slices.dispatched, "never sent again");
    }

    @Test
    void aFailedReadbackAfterTheDispatchIsUnknownWithTheSlotHoldsNext() {
        LauncherFake f = loop();
        f.slices.readable = false;
        JsonObject out = f.call("clips.slice", slice(f, f.clip(2)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
    }

    @Test
    void anArrangerClipBecomesANewTrackAndANoteClipAtItsStart() {
        LauncherFake f = LauncherFake.withNativeNotes();
        JsonObject out = f.call("clips.slice", slice(f, arranger(f), "by", "1/4"));
        assertEquals("applied", out.get("outcome").getAsString());
        JsonObject track = out.getAsJsonObject("track");
        assertEquals("track-1", track.get("id").getAsString());
        assertEquals(Refs.arrangerClip(track, 8, ""), out.get("clip"));
        assertEquals(8, out.get("slices").getAsInt());
        assertEquals("QUARTER_NOTE", f.slices.slice.mode);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void anArrangerSliceWithoutItsNoteClipIsUnknownAndHoldsArrangerWrites() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.slices.noteClip = false;
        JsonObject out = f.call("clips.slice", slice(f, arranger(f)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertTrue(out.get("next").getAsString().contains("also ack clips.slice"), "the factory hold is named too");
        assertRpcError("unresolved", f.startAndDrain("clips.slice", slice(f, arranger(f))));
    }

    @Test
    void anArrangerSliceWithoutItsTrackIsUnknown() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.slices.apply = false;
        JsonObject out = f.call("clips.slice", slice(f, arranger(f)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
    }

    @Test
    void aSlicedSamplerTakesNoSliceLimitAndOnlyItTakesDivisions() {
        LauncherFake f = loop();
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "maxSlices", 4)));
        assertRpcError("invalid_params", f.startAndDrain("clips.slice", slice(f, f.clip(2), "divisions", 4)));
        assertRpcError(
                "invalid_params",
                f.startAndDrain(
                        "clips.slice",
                        params("target", f.clip(2), "to", "slicedSampler", "divisions", 4, "by", "1/4")));
        assertRpcError("invalid_params", f.startAndDrain("clips.slice", slice(f, f.clip(2), "sensitivity", 0.5)));
        assertEquals(0, f.slices.dispatched);
    }

    @Test
    void aSlicedSamplerSlicesInTheSamplerModeTheRequestMapsTo() {
        LauncherFake f = loop();
        JsonObject out = f.call(
                "clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "onset", "sensitivity", 0.4));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(SlicingSettings.Mode.ONSETS, f.slices.sliced.mode);
        assertEquals(0.4, f.slices.sliced.onsetSensitivity);
        assertEquals("onsets", out.getAsJsonObject("slicing").get("mode").getAsString());
        assertEquals(5, out.get("slices").getAsInt());
        JsonObject divided = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "divisions", 16));
        assertEquals(16, divided.get("slices").getAsInt());
        assertEquals(16, divided.getAsJsonObject("slicing").get("divisions").getAsInt());
    }

    @Test
    void byMapsToTheSamplerSlicing() {
        assertNull(ClipSlicer.samplerSlicing(params("to", "slicedSampler")), "Bitwig's default slicing");
        assertEquals(params("mode", "onsets"), ClipSlicer.samplerSlicing(params("by", "onset")));
        assertEquals(params("mode", "beats", "beat", "1/1"), ClipSlicer.samplerSlicing(params("by", "bar")));
        assertEquals(params("mode", "beats", "beat", "1/16"), ClipSlicer.samplerSlicing(params("by", "1/16")));
        assertEquals(params("mode", "divisions", "divisions", 12), ClipSlicer.samplerSlicing(params("divisions", 12)));
    }

    @Test
    void theNoteClipWaitsForSlicesBitwigIsStillAnalysing() {
        LauncherFake f = loop();
        f.slices.analysing = 5;
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "onset"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(5, out.get("slices").getAsInt(), "planned from the slices once they appeared");
        assertEquals(5, f.slices.planned.size());
        assertTrue(f.slices.reads > 6, "read until the count stood still");
    }

    @Test
    void slicesThatNeverSettleLeaveTheTrackWithoutANoteClipAndUnknown() {
        LauncherFake f = loop();
        f.slices.analysing = Integer.MAX_VALUE;
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "onset"));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertNull(f.slices.planned, "no note clip was added");
        assertTrue(out.get("next").getAsString().contains("then ack"));
    }

    @Test
    void slicesAboveTheHighestKeyGetNoNote() {
        LauncherFake f = loop();
        f.slices.onsets = 100;
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "onset"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(92, out.get("slices").getAsInt(), "keys 36..127");
    }

    @Test
    void bitwigsDefaultSlicingReadsNoSlicingSettings() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertFalse(out.has("slicing"), "the default path binds no slicing settings");
    }

    @Test
    void aSlicedSamplerWhoseSlicingDoesNotReadBackIsUnknown() {
        LauncherFake f = loop();
        f.slices.misslice = true;
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler", "by", "1/8"));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
    }

    @Test
    void aLauncherClipBecomesASlicedSamplerTrackWithANoteClipPlayingItsSlices() {
        LauncherFake f = loop();
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(8, out.get("slices").getAsInt(), "one note per slice, read back");
        JsonObject track = out.getAsJsonObject("track");
        assertEquals("track-1", track.get("id").getAsString());
        assertEquals(
                f.clip(2).getAsJsonObject("slot"), out.getAsJsonObject("clip").getAsJsonObject("slot"));
        assertEquals(Refs.device(track, 0, "Sampler"), out.get("device"));
        assertEquals(8, f.slices.planned.size());
        assertEquals(Note.canonical(0, 37, .5, .5, 127), f.slices.planned.get(1), "slice 1 of grid8 on its key");
        assertEquals(-1, f.selected, "nothing is selected");
        assertTrue(f.actions.isEmpty(), "no command, no focus");
        assertTrue(f.services.holds.list().isEmpty(), "the slot and factory holds are released");
    }

    @Test
    void anArrangerClipBecomesASlicedSamplerTrackWithANoteClipAtItsStart() {
        LauncherFake f = LauncherFake.withNativeNotes();
        JsonObject out = f.call("clips.slice", params("target", arranger(f), "to", "slicedSampler"));
        assertEquals("applied", out.get("outcome").getAsString());
        JsonObject track = out.getAsJsonObject("track");
        assertEquals(Refs.arrangerClip(track, 8, ""), out.get("clip"));
        assertEquals(Refs.device(track, 0, "Sampler"), out.get("device"));
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aSlicedSamplerTakesOneAudioEvent() {
        LauncherFake f = loop();
        f.slices.events = 2;
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.slice", params("target", f.clip(2), "to", "slicedSampler")));
        f.slices.events = 1;
        f.slices.audio = false;
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.slice", params("target", f.clip(2), "to", "slicedSampler")));
        assertEquals(0, f.slices.dispatched);
        assertTrue(f.services.holds.list().isEmpty(), "a refusal leaves no hold");
    }

    @Test
    void aSlicedSamplerWhoseNotesDoNotMatchItsSlicesIsUnknownAndHoldsTheSlot() {
        LauncherFake f = loop();
        f.slices.dropNote = true;
        JsonObject out = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler"));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("then ack"));
        assertRpcError(
                "unresolved", f.startAndDrain("clips.slice", params("target", f.clip(2), "to", "slicedSampler")));
    }

    @Test
    void aSlowDrumMachineSliceIsObservedBeyondTheDefaultObserveWindowBeforeDeadline() {
        LauncherFake arrangerFake = LauncherFake.withNativeNotes();
        arrangerFake.slices.appearAfterMs = 1200;
        JsonObject arrOut = arrangerFake.call("clips.slice", slice(arrangerFake, arranger(arrangerFake)));
        assertEquals("applied", arrOut.get("outcome").getAsString());
        assertEquals("track-1", arrOut.getAsJsonObject("track").get("id").getAsString());
        assertTrue(arrangerFake.services.holds.list().isEmpty());

        LauncherFake launcherFake = loop();
        launcherFake.slices.appearAfterMs = 1200;
        JsonObject launchOut = launcherFake.call("clips.slice", slice(launcherFake, launcherFake.clip(2)));
        assertEquals("applied", launchOut.get("outcome").getAsString());
        assertEquals("track-1", launchOut.getAsJsonObject("track").get("id").getAsString());
        assertTrue(launcherFake.services.holds.list().isEmpty());
    }

    @Test
    void clipsSliceRechecksNotRecordingAfterSceneScrollAndBeforeNativeDispatch() {
        // Off-window launcher clip: recording enabled during scene scroll must refuse before dispatch.
        LauncherFake scrollFake = LauncherFake.withNativeNotes();
        scrollFake.scenes = 40;
        scrollFake.scrollEchoMs = 200;
        scrollFake.slots[30].content = true;
        scrollFake.slots[30].name = "Loop";
        dev.bitwigagent.core.HostOperation scrollOp = scrollFake.start(
                new dev.bitwigagent.core.HostOperation(scrollFake.tasks.after(5000)),
                "clips.slice",
                slice(scrollFake, scrollFake.clip(30)));
        scrollFake.recordNode.emit(true);
        scrollFake.drain(scrollOp);
        assertRpcError("unsafe_state", scrollOp);
        assertFalse(scrollOp.dispatched());
        assertEquals(0, scrollFake.slices.dispatched);

        // In-window launcher clip: recording enabled after enterClip queued native work, before native dispatch.
        LauncherFake nativeFake = loop();
        nativeFake.slices.defer = true;
        dev.bitwigagent.core.HostOperation nativeOp = nativeFake.start(
                new dev.bitwigagent.core.HostOperation(nativeFake.tasks.after(5000)),
                "clips.slice",
                params("target", nativeFake.clip(2), "to", "slicedSampler"));
        nativeFake.recordNode.emit(true);
        nativeFake.slices.runQueued();
        nativeFake.drain(nativeOp);
        assertRpcError("unsafe_state", nativeOp);
        assertFalse(nativeOp.dispatched());
        assertEquals(0, nativeFake.slices.dispatched);
        assertTrue(nativeFake.services.holds.list().isEmpty());

        // Arranger clip: recording enabled after admission before native dispatch.
        LauncherFake arrangerFake = LauncherFake.withNativeNotes();
        arrangerFake.slices.defer = true;
        dev.bitwigagent.core.HostOperation arrOp = arrangerFake.start(
                new dev.bitwigagent.core.HostOperation(arrangerFake.tasks.after(5000)),
                "clips.slice",
                slice(arrangerFake, arranger(arrangerFake)));
        arrangerFake.recordNode.emit(true);
        arrangerFake.slices.runQueued();
        arrangerFake.drain(arrOp);
        assertRpcError("unsafe_state", arrOp);
        assertFalse(arrOp.dispatched());
        assertEquals(0, arrangerFake.slices.dispatched);
    }

    @Test
    void expiredDeferredClipSliceReleasesSlotReservationAndAllowsFollowUpWrite() {
        LauncherFake f = loop();
        f.slices.defer = true;
        dev.bitwigagent.core.HostOperation op = f.start(
                new dev.bitwigagent.core.HostOperation(f.tasks.after(5000)),
                "clips.slice",
                params("target", f.clip(2), "to", "slicedSampler"));
        assertEquals(1, f.slices.queued.size());
        assertFalse(op.dispatched());
        assertFalse(op.result.isDone());
        assertTrue(((dev.bitwigagent.rpc.RpcServer.Expiring) op.result).expire());
        f.slices.runQueued();
        while (!f.tasks.isEmpty()) f.next();
        assertEquals(0, f.slices.dispatched);
        assertTrue(f.services.holds.list().isEmpty());
        f.slices.defer = false;
        JsonObject followUp = f.call("clips.slice", params("target", f.clip(2), "to", "slicedSampler"));
        assertEquals("applied", followUp.get("outcome").getAsString(), followUp.toString());
    }
}
