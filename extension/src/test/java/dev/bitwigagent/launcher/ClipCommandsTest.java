package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Bitwig's clip commands on the launcher fixture; consumer tests, never native-host evidence. */
final class ClipCommandsTest {
    /** Clips named Riff in the given scenes, read natively, with the given kind; nothing selected yet. */
    private static LauncherFake clips(ClipCommands.Kind kind, int... scenes) {
        LauncherFake f = LauncherFake.withNativeNotes();
        for (int scene : scenes) {
            f.slots[scene].content = true;
            f.slots[scene].name = "Riff";
            f.put(scene, 0, 0, 60, 100, 1);
            f.put(scene, 0, 1, 64, 90, 1);
        }
        f.commands.kind = kind;
        f.selected = -1;
        return f;
    }

    private static JsonElement json(String text) {
        return JsonParser.parseString(text);
    }

    private static JsonArray targets(LauncherFake f, int... scenes) {
        JsonArray out = new JsonArray();
        for (int scene : scenes) out.add(f.clip(scene));
        return out;
    }

    private static JsonObject transform(LauncherFake f, String op, int... scenes) {
        return f.call("clips.transform", params("targets", targets(f, scenes), "op", op));
    }

    private static JsonObject entry(JsonObject out, int i) {
        return out.getAsJsonArray("entries").get(i).getAsJsonObject();
    }

    private static List<String> strings(JsonArray array) {
        List<String> out = new ArrayList<>();
        for (JsonElement e : array) out.add(e.getAsString());
        return out;
    }

    private static List<Integer> selections(LauncherFake f) {
        List<Integer> out = new ArrayList<>();
        f.onSelect = () -> out.add(f.selected);
        return out;
    }

    @Test
    void aNoteOpIsDispatchedUnderLauncherFocusAndVerifiedByTheChangedNotes() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 3);
        List<Integer> selected = selections(f);
        f.onAction = id -> f.put(3, 0, 3, 67, 80, 1);
        JsonObject entry = entry(transform(f, "reverse", 3), 0);
        assertEquals("applied", entry.get("outcome").getAsString());
        assertEquals("native_readback", entry.get("verification").getAsString());
        assertEquals(List.of("reverse"), f.actions);
        assertEquals(List.of(3), selected, "the target is selected; with no previous cursor clip nothing is put back");
        assertEquals(2, entry.getAsJsonObject("compared").get("notesBefore").getAsInt());
        assertEquals(3, entry.getAsJsonObject("compared").get("notesAfter").getAsInt());
        assertEquals("reverse", entry.get("op").getAsString());
        assertEquals("replaced", entry.get("selectionSideEffect").getAsString());
        assertEquals("restored", entry.get("focusSideEffect").getAsString());
        assertEquals("device panel", f.commands.focus);
        assertEquals(2, f.commands.focusRequests, "a pre-flight before selecting, the re-check before invoking");
        assertEquals(f.clip(3), entry.get("ref"));
    }

    @Test
    void thePreviousCursorClipAndFocusArePutBack() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2, 3);
        f.slots[2].name = "Other";
        f.selected = 2;
        List<Integer> selected = selections(f);
        JsonObject out = f.call("clips.gain", params("target", f.clip(3), "deltaDb", 1));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(List.of(3, 2), selected);
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals("restored", out.get("focusSideEffect").getAsString());
        f.commands.refocusable = false;
        out = f.call("clips.gain", params("target", f.clip(3), "deltaDb", 1));
        assertEquals("launcher", out.get("focusSideEffect").getAsString());
    }

    @Test
    void unchangedNotesAreUnknownAndHoldTheSlot() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 0);
        JsonObject entry = entry(transform(f, "legato", 0), 0);
        assertEquals("unknown", entry.get("outcome").getAsString());
        assertEquals("not_observed", entry.get("reason").getAsString());
        assertTrue(entry.has("next"));
        assertEquals("replaced", entry.get("selectionSideEffect").getAsString());
        assertEquals(List.of("legato"), f.actions);
        assertRpcError(
                "unresolved", f.startAndDrain("clips.transform", params("targets", targets(f, 0), "op", "legato")));
    }

    @Test
    void aLauncherFocusCannotReachIsRefusedBeforeAnythingIsSelected() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2, 3);
        f.commands.focusable = false;
        assertRpcError("not_ready", f.startAndDrain("clips.gain", params("target", f.clip(2), "deltaDb", 6)));
        JsonObject out = transform(f, "normalize", 2, 3);
        assertEquals("not_applied", out.get("outcome").getAsString());
        assertEquals("not_ready", entry(out, 0).get("reason").getAsString());
        assertEquals("not_reached", entry(out, 1).get("reason").getAsString());
        assertEquals(List.of(), f.actions);
        assertEquals(-1, f.selected);
    }

    @Test
    void aFailureAfterTheSelectionStillReportsWhatWasPutBack() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2);
        f.onSelect = () -> f.commands.focusable = false;
        JsonObject out = f.call("clips.gain", params("target", f.clip(2), "deltaDb", 6));
        assertEquals("not_applied", out.get("outcome").getAsString());
        assertEquals("not_ready", out.get("reason").getAsString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        assertEquals("restored", out.get("focusSideEffect").getAsString());
        assertEquals(List.of(), f.actions);
    }

    @Test
    void anUnverifiableOpOnSeveralClipsIsSentOncePerClip() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 2, 3);
        List<Integer> selected = selections(f);
        JsonObject out = transform(f, "autoFade", 1, 2, 3);
        assertEquals("sent", out.get("outcome").getAsString());
        for (JsonElement entry : out.getAsJsonArray("entries")) {
            assertEquals("sent", entry.getAsJsonObject().get("outcome").getAsString());
            assertFalse(entry.getAsJsonObject().has("verification"));
        }
        assertEquals(List.of("auto_fade", "auto_fade", "auto_fade"), f.actions);
        assertEquals(List.of(1, 2, 3), selected);
    }

    @Test
    void eachEntryOfABatchPutsBackTheUsersOwnCursorClip() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0, 1, 2);
        f.slots[0].name = "Other";
        f.selected = 0;
        List<Integer> selected = selections(f);
        JsonObject out = transform(f, "normalize", 1, 2);
        assertEquals(List.of(1, 0, 2, 0), selected);
        assertEquals("restored", entry(out, 1).get("selectionSideEffect").getAsString());
        assertEquals("restored", entry(out, 1).get("focusSideEffect").getAsString());
    }

    @Test
    void everyClipKindIsCheckedBeforeAnyIsWritten() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 2);
        f.commands.kinds.put(2, ClipCommands.Kind.NOTES);
        RpcException refused = assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.transform", params("targets", targets(f, 1, 2), "op", "normalize")));
        assertEquals(1, refused.entries.size());
        assertEquals(1, refused.entries.get(0).getAsJsonObject().get("index").getAsInt());
        assertEquals(List.of(), f.actions);
        assertEquals(-1, f.selected);
        assertEquals(0, f.commands.focusRequests);
    }

    @Test
    void aClipOfAKindTheCommandDoesNotTakeIsRefusedBeforeAnythingIsSelected() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 1);
        assertRpcError("unsupported_scope", f.startAndDrain("clips.gain", params("target", f.clip(1), "deltaDb", 3)));
        f.commands.kind = null;
        assertRpcError("unsupported_scope", f.startAndDrain("clips.gain", params("target", f.clip(1), "deltaDb", 3)));
        assertEquals(List.of(), f.actions);
        assertEquals(-1, f.selected);
        assertEquals(0, f.commands.focusRequests);
    }

    @Test
    void duplicateIsVerifiedByTheNewClipOfTheSameNameAndItsPattern() {
        for (boolean alias : new boolean[] {false, true}) {
            LauncherFake f = clips(ClipCommands.Kind.NOTES, 4);
            f.onAction = id -> duplicated(f, 4, 5, alias);
            JsonObject p = params("target", f.clip(4));
            if (alias) p.addProperty("alias", true);
            JsonObject out = f.call("clips.duplicate", p);
            assertEquals("applied", out.get("outcome").getAsString());
            assertEquals("native_readback", out.get("verification").getAsString());
            JsonArray created = new JsonArray();
            created.add(f.clip(5));
            assertEquals(created, out.get("created"));
            assertEquals(List.of(alias ? "Duplicate Reference" : "Duplicate"), f.actions);
            assertEquals(
                    alias ? 2 : 1, out.getAsJsonObject("pattern").get("clips").getAsInt());
            assertEquals(alias ? f.clip(4) : null, out.get("aliasOf"));
        }
    }

    /** Bitwig's duplicate: a clip of the source's name in the slot below, sharing the source's pattern when an alias. */
    private static void duplicated(LauncherFake f, int source, int copy, boolean alias) {
        f.slots[copy].name = f.slots[source].name;
        if (alias) f.slots[copy].pattern = f.slots[source].pattern;
        f.observeContent(copy, true);
    }

    @Test
    void aDuplicateWhosePatternIsNotAsAskedIsUnknown() {
        for (boolean alias : new boolean[] {false, true}) {
            LauncherFake f = clips(ClipCommands.Kind.AUDIO, 4);
            f.onAction = id -> duplicated(f, 4, 5, !alias);
            JsonObject p = params("target", f.clip(4));
            if (alias) p.addProperty("alias", true);
            JsonObject out = f.call("clips.duplicate", p);
            assertEquals("unknown", out.get("outcome").getAsString());
            assertEquals("readback_mismatch", out.get("reason").getAsString());
            assertRpcError("unresolved", f.startAndDrain("clips.duplicate", params("target", f.clip(4))));
        }
    }

    @Test
    void anAudioReverseIsVerifiedByEveryEventsSampleRangeSwapped() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2);
        JsonObject entry = entry(transform(f, "reverse", 2), 0);
        assertEquals("applied", entry.get("outcome").getAsString());
        assertEquals("native_readback", entry.get("verification").getAsString());
        assertEquals(1, entry.getAsJsonObject("compared").get("events").getAsInt());
        assertArrayEquals(new double[] {2, 0}, f.slots[2].ranges.get(0));
        f.commands.inert = true;
        JsonObject lost = entry(transform(f, "reverse", 2), 0);
        assertEquals("unknown", lost.get("outcome").getAsString());
        assertEquals("not_observed", lost.get("reason").getAsString());
    }

    @Test
    void normalizeIsAppliedWhenTheGainChangesAndSentWhenItDoesNot() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2);
        JsonObject first = entry(transform(f, "normalize", 2), 0);
        assertEquals("applied", first.get("outcome").getAsString());
        assertEquals(json("{\"before\":[0.0],\"after\":[0.16]}"), first.get("gainDb"));
        JsonObject again = entry(transform(f, "normalize", 2), 0);
        assertEquals("sent", again.get("outcome").getAsString(), "an unchanged gain cannot tell normalized from unrun");
        assertFalse(again.has("verification"));
        assertEquals(List.of(), f.services.holds.list(), "an unchanged normalize holds nothing");
    }

    @Test
    void aGainIsClampedAsBitwigClampsItAndAnUnexpectedGainIsAMismatch() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2);
        f.slots[2].gains.set(0, new double[] {1.5});
        JsonObject out = f.call("clips.gain", params("target", f.clip(2), "deltaDb", 24));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(json("{\"before\":[10.57],\"after\":[18.06]}"), out.get("gainDb"));
        f.onAction = id -> f.slots[2].gains.set(0, new double[] {1});
        out = f.call("clips.gain", params("target", f.clip(2), "deltaDb", -6));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertEquals(json("{\"before\":[18.06],\"after\":[0.0]}"), out.get("gainDb"));
        f.services.holds.list().forEach(h -> f.services.holds.ack(h.id));
        f.onAction = id -> {};
        f.commands.inert = true;
        out = f.call("clips.gain", params("target", f.clip(2), "deltaDb", -6));
        assertEquals("not_observed", out.get("reason").getAsString());
        assertEquals(json("[null]"), AudioReadback.decibels(List.of(new double[] {0})), "silence has no dB value");
    }

    @Test
    void aGainThatCannotChangeTheClipIsAlreadyMatchedWithNothingSent() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2, 3);
        f.slots[2].gains.set(0, new double[] {AudioReadback.MAX_GAIN});
        f.slots[3].gains.set(0, new double[] {0});
        JsonObject clamped = f.call("clips.gain", params("target", f.clip(2), "deltaDb", 6));
        assertEquals("already_matched", clamped.get("outcome").getAsString());
        assertEquals("native_readback", clamped.get("verification").getAsString());
        assertEquals(json("{\"before\":[18.06],\"after\":[18.06]}"), clamped.get("gainDb"));
        JsonObject silent = f.call("clips.gain", params("target", f.clip(3), "deltaDb", -6));
        assertEquals("already_matched", silent.get("outcome").getAsString());
        assertEquals(List.of(), f.actions, "nothing is sent");
        assertEquals(-1, f.selected, "nothing is selected");
        JsonObject lowered = f.call("clips.gain", params("target", f.clip(2), "deltaDb", -1));
        assertEquals("applied", lowered.get("outcome").getAsString());
    }

    @Test
    void anAudioCommandOnAClipWithoutEventsIsRefusedBeforeAnythingIsSent() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 2);
        f.slots[2].ranges.clear();
        f.slots[2].gains.clear();
        for (String op : List.of("reverse", "normalize")) {
            JsonObject entry = entry(transform(f, op, 2), 0);
            assertEquals("not_applied", entry.get("outcome").getAsString());
            assertEquals("unsupported_scope", entry.get("reason").getAsString());
        }
        assertRpcError("unsupported_scope", f.startAndDrain("clips.gain", params("target", f.clip(2), "deltaDb", 6)));
        assertEquals(List.of(), f.actions);
    }

    @Test
    void aDuplicateWhosePatternCannotBeReadIsRefusedBeforeItIsSent() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 4);
        f.onAction = id -> duplicated(f, 4, 5, true);
        f.commands.unreadable = true;
        JsonObject p = params("target", f.clip(4));
        p.addProperty("alias", true);
        assertRpcError("native_unavailable", f.startAndDrain("clips.duplicate", p));
        assertEquals(List.of(), f.actions, "no clip is made that could not be read back");
        assertFalse(f.slots[5].content);
    }

    @Test
    void makeUniqueIsVerifiedByThePatternAndLeavesAnUnsharedClipAlone() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 2, 3);
        JsonObject alone = entry(transform(f, "makeUnique", 2), 0);
        assertEquals("already_matched", alone.get("outcome").getAsString());
        assertEquals("native_readback", alone.get("verification").getAsString());
        assertEquals(1, alone.getAsJsonObject("pattern").get("clips").getAsInt());
        assertEquals(List.of(), f.actions, "nothing is sent");
        assertEquals(-1, f.selected, "nothing is selected");
        f.slots[3].pattern = f.slots[2].pattern;
        JsonObject made = entry(transform(f, "makeUnique", 2), 0);
        assertEquals("applied", made.get("outcome").getAsString());
        assertEquals(1, made.getAsJsonObject("pattern").get("clips").getAsInt());
        assertEquals(List.of("make_unique"), f.actions);
        f.slots[3].pattern = f.slots[2].pattern;
        f.commands.inert = true;
        assertEquals(
                "not_observed",
                entry(transform(f, "makeUnique", 2), 0).get("reason").getAsString());
    }

    @Test
    void aNewClipOfAnotherNameIsNotTheDuplicate() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        f.onAction = id -> {
            f.slots[1].name = "Other";
            f.observeContent(1, true);
        };
        JsonObject out = f.call("clips.duplicate", params("target", f.clip(0)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
    }

    @Test
    void aDuplicateInTheLastRowOfTheWindowIsRefused() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 15);
        assertRpcError("outside_window", f.startAndDrain("clips.duplicate", params("target", f.clip(15))));
        assertEquals(List.of(), f.actions);
        assertEquals(-1, f.selected);
    }

    @Test
    void sliceIsVerifiedByTheNewTrackAfterTheSource() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        f.onAction = id -> f.trackCount = 2;
        JsonObject out = f.call("clips.slice", params("target", f.clip(0), "to", "slicedSampler"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("api_readback", out.get("verification").getAsString());
        assertEquals(Refs.track("track-1", "Track"), out.get("track"));
        assertEquals(List.of("slice_to_sliced_sampler_track"), f.actions);
    }

    @Test
    void aSliceIsFoundByItsNewTrackIdWhereverBitwigAppendsIt() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        f.trackCount = 3;
        f.onAction = id -> f.trackCount = 4;
        JsonObject out = f.call("clips.slice", params("target", f.clip(0), "to", "slicedSampler"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(Refs.track("track-3", "Track"), out.get("track"), "the source is track 0 of 3; the slice is 3");
        assertTrue(f.services.holds.list().isEmpty(), "the factory hold is released once the track is attributed");
    }

    @Test
    void aSlicedSamplerThatFailsAfterItsDispatchLeavesAnAckableFactoryHold() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        f.onAction = id -> {
            throw new IllegalStateException("fixture action failure");
        };
        JsonObject out = f.call("clips.slice", params("target", f.clip(0), "to", "slicedSampler"));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(
                f.services.holds.list().stream().anyMatch(h -> h.id.equals("clips.slice") && h.ackable),
                "the slice's hold can be acked, not stuck in flight");
        f.services.holds.ack("clips.slice");
        assertTrue(f.services.holds.list().stream().noneMatch(h -> h.id.equals("clips.slice")));
    }

    @Test
    void anUnobservedSlicedSamplerHoldsTheSlotAndTheTrackFactories() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        JsonObject out = f.call("clips.slice", params("target", f.clip(0), "to", "slicedSampler"));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("also ack clips.slice"));
        assertRpcError("unresolved", f.startAndDrain("clips.slice", params("target", f.clip(0), "to", "drumMachine")));
    }

    @Test
    void stretchIsSentAndGainReadBackAsBitwigsCommands() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0);
        JsonObject out = f.call("clips.stretch", params("target", f.clip(0), "tempo", "project"));
        assertEquals("sent", out.get("outcome").getAsString());
        assertEquals(List.of("stretch_to_project_tempo"), strings(out.getAsJsonArray("actions")));
        out = f.call("clips.gain", params("target", f.clip(0), "deltaDb", 13));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(
                List.of("increase_gain_6db", "increase_gain_6db", "increase_gain_1db"),
                strings(out.getAsJsonArray("actions")));
        assertEquals(json("{\"before\":[0.0],\"after\":[13.0]}"), out.get("gainDb"), "an empty curve is 0 dB");
        out = f.call("clips.gain", params("target", f.clip(0), "deltaDb", -7));
        assertEquals(List.of("reduce_gain_6db", "reduce_gain_1db"), strings(out.getAsJsonArray("actions")));
        assertEquals(json("{\"before\":[13.0],\"after\":[6.0]}"), out.get("gainDb"));
        out = f.call("clips.stretch", params("target", f.clip(0), "tempo", "detected"));
        assertEquals(List.of("stretch_to_analyzed_tempo"), strings(out.getAsJsonArray("actions")));
        assertRpcError("invalid_params", f.start("clips.gain", params("target", f.clip(0), "deltaDb", 0)));
        assertRpcError("invalid_params", f.start("clips.gain", params("target", f.clip(0), "deltaDb", 25)));
    }

    @Test
    void aFailingRefocusKeepsTheResultAndStillPutsTheCursorClipBack() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 0, 1, 2);
        f.slots[0].name = "Other";
        f.selected = 0;
        f.commands.refocusThrows = true;
        List<Integer> selected = selections(f);
        JsonObject out = f.call("clips.gain", params("target", f.clip(1), "deltaDb", 1));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("launcher", out.get("focusSideEffect").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals("gain", out.get("op").getAsString());
        assertEquals(List.of("increase_gain_1db"), strings(out.getAsJsonArray("actions")));
        selected.clear();
        out = transform(f, "autoFade", 1, 2);
        assertEquals("sent", out.get("outcome").getAsString());
        assertEquals(List.of(1, 0, 2, 0), selected);
        for (int i = 0; i < 2; i++) {
            assertEquals("sent", entry(out, i).get("outcome").getAsString());
            assertEquals("launcher", entry(out, i).get("focusSideEffect").getAsString());
            assertEquals("restored", entry(out, i).get("selectionSideEffect").getAsString());
        }
    }

    @Test
    void aCursorClipThatChangedIsNotReportedRestored() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 2);
        f.slots[2].name = "Other";
        f.selected = 2;
        f.onAction = id -> f.slots[2].name = "Shifted";
        JsonObject out = f.call("clips.gain", params("target", f.clip(1), "deltaDb", 1));
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
    }

    @Test
    void aDuplicateWithTheSlotBelowOccupiedIsRefused() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 4, 5);
        assertRpcError("target_exists", f.startAndDrain("clips.duplicate", params("target", f.clip(4))));
        assertEquals(List.of(), f.actions);
        assertEquals(-1, f.selected);
    }

    @Test
    void aRefusedFocusRequestPutsFocusBack() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1);
        f.commands.focusable = false;
        f.commands.strandFocus = true;
        assertRpcError("not_ready", f.startAndDrain("clips.gain", params("target", f.clip(1), "deltaDb", 1)));
        assertEquals("device panel", f.commands.focus);
    }

    private static final long MS = 1_000_000;

    @Test
    void anEffectNearTheDeadlineLeavesTheBatchTimeToPutBackAndReport() {
        LauncherFake f = clips(ClipCommands.Kind.NOTES, 1, 2);
        f.commands.refocusMs = 150;
        HostOperation op = new HostOperation(f.tasks.after(2000));
        f.onAction =
                id -> f.tasks.schedule(() -> f.put(1, 0, 3, 67, 80, 1), (op.deadline - 100 * MS - f.tasks.now()) / MS);
        JsonObject out = f.startAndDrain(op, "clips.transform", params("targets", targets(f, 1, 2), "op", "reverse"))
                .result
                .join();
        assertTrue(out.has("entries"), out.toString());
        assertEquals("unknown", entry(out, 0).get("outcome").getAsString());
        assertEquals("not_reached", entry(out, 1).get("reason").getAsString());
        assertEquals("restored", entry(out, 0).get("focusSideEffect").getAsString());
    }

    @Test
    void puttingBackKeepsItsOwnDeadlinePastTheRequests() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 3);
        f.slots[3].name = "Other";
        f.selected = 3;
        f.commands.kindMs = 1800;
        f.commands.refocusMs = 150;
        HostOperation op = new HostOperation(f.tasks.after(2000));
        JsonObject out = f.startAndDrain(op, "clips.duplicate", params("target", f.clip(1)))
                .result
                .join();
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(f.tasks.now() > op.deadline, "the put-back ran past the request deadline");
        assertEquals("restored", out.get("focusSideEffect").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(3, f.selected);
    }

    @Test
    void aPutBackThatRunsOutOfTimeReportsWhatItCouldNotConfirm() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 2);
        f.slots[2].name = "Other";
        f.selected = 2;
        f.commands.refocusMs = 300;
        JsonObject out = f.call("clips.gain", params("target", f.clip(1), "deltaDb", 1));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("launcher", out.get("focusSideEffect").getAsString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        assertEquals("gain", out.get("op").getAsString());
        assertEquals(1, f.selected);
    }

    @Test
    void aSliceIntoAFullTrackWindowIsRefused() {
        LauncherState.Target last =
                new LauncherState.Target(new LauncherTargets.Loc(HostLimits.TRACKS - 1, 0, 0, null, null), null, null);
        RpcException refused = assertThrows(
                RpcException.class,
                () -> ClipCommands.admit(ClipCommands.slice(), ClipCommands.Kind.AUDIO, last, true));
        assertEquals("outside_window", refused.reason.wire());
        assertEquals(
                ClipCommands.Verify.TRACKS,
                ClipCommands.admit(ClipCommands.slice(), ClipCommands.Kind.AUDIO, last, false),
                "a source on the window's last track is fine: the new track is found by its id");
    }

    @Test
    void aCursorClipInAnotherSceneWindowIsReportedReplacedWithoutScrolling() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 5, 30);
        f.scenes = 40;
        f.slots[5].name = "Other";
        f.selected = 5;
        JsonObject out = transform(f, "autoFade", 1, 30);
        assertEquals("sent", out.get("outcome").getAsString());
        assertEquals("restored", entry(out, 0).get("selectionSideEffect").getAsString());
        assertEquals("replaced", entry(out, 1).get("selectionSideEffect").getAsString());
        assertEquals(30, f.selected, "the cursor clip is not put back in another window");
        assertEquals(16, f.bankOffset, "putting back never scrolls");
    }

    @Test
    void theRefNamesTheTargetEvenWhenAnotherClipNowSitsThere() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1);
        JsonObject expected = f.clip(1);
        f.onAction = id -> f.slots[1].name = "Other";
        JsonObject out = f.call("clips.gain", params("target", f.clip(1), "deltaDb", 1));
        assertEquals(expected, out.get("ref"));
    }

    @Test
    void aLateSuccessBeforeAnEntryInAnotherWindowKeepsTheEntries() {
        LauncherFake f = clips(ClipCommands.Kind.AUDIO, 1, 30);
        f.scenes = 40;
        f.commands.kindMs = 620;
        f.commands.refocusMs = 100;
        HostOperation op = new HostOperation(f.tasks.after(2000));
        JsonObject out = f.startAndDrain(op, "clips.transform", params("targets", targets(f, 1, 30), "op", "autoFade"))
                .result
                .join();
        assertTrue(out.has("entries"), out.toString());
        assertEquals("sent", entry(out, 0).get("outcome").getAsString());
        assertEquals("not_reached", entry(out, 1).get("reason").getAsString());
        assertEquals(List.of("auto_fade"), f.actions);
    }
}
