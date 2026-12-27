package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.launcher.LauncherFake;
import dev.bitwigagent.launcher.Note;
import dev.bitwigagent.launcher.NoteFeatures;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Arranger clip edits through the arranger selection on a simulated timeline; consumer tests, never native evidence. */
final class ArrangerEditsTest {
    private final LauncherFake f = LauncherFake.withNativeNotes();
    private final ArrangerTimeline timeline = f.arranger;
    private final ArrangerTimeline.Clip verse = timeline.add(8, 4, "Verse");

    ArrangerEditsTest() {
        verse.notes.add(Note.canonical(0, 60, 0.25, 1, 100));
        verse.notes.add(Note.canonical(1, 64, 1.5, 0.5, 90));
    }

    private JsonObject ref(double start, String name) {
        return Refs.arrangerClip(f.track(), start, name);
    }

    private static JsonArray array(Object... items) {
        JsonArray out = new JsonArray();
        for (Object item : items) out.add(toJson(item));
        return out;
    }

    private JsonObject verse() {
        return ref(8, "Verse");
    }

    private double position() {
        return ((Number) f.base.transport.child("playPosition").data).doubleValue();
    }

    /**
     * Selecting an arranger clip moves the play position to its start (a split, to the cut) (X9a, PR 182 and PR 187
     * native runs, 6.1.4/6.1.7).
     */
    private void selectingMovesThePosition() {
        f.base.transport.child("playPosition").emit(3.0);
        timeline.onSelect = clip -> f.base.transport.child("playPosition").emit(clip.start);
        timeline.onCut = at -> f.base.transport.child("playPosition").emit(at);
    }

    private void heldThenRefused() {
        assertFalse(f.services.holds.list().isEmpty(), "the unknown write holds arranger writes");
        assertRpcError("unresolved", f.startAndDrain("clips.transpose", params("target", verse(), "semitones", 1)));
    }

    // ---- transpose and quantize through the cursor clip ----

    @Test
    void transposeMovesEveryNoteThroughTheCursorClipAndPutsTheSelectionBack() {
        ArrangerTimeline.Clip other = timeline.add(0, 4, "Intro");
        timeline.select(List.of(other));
        selectingMovesThePosition();
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 12));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(
                List.of(72, 76), verse.notes.stream().map(n -> n.pitch).collect(java.util.stream.Collectors.toList()));
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(List.of(other), timeline.selection());
        assertEquals("restored", out.get("positionSideEffect").getAsString());
        assertEquals(3.0, position());
        assertEquals(verse(), out.get("ref"));
        assertEquals(2, out.getAsJsonObject("compared").get("notesAfter").getAsInt());
        assertFalse(out.has("focusSideEffect"), "the cursor clip needs no focus");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aPlayPositionThatDoesNotComeBackIsReportedAndLeavesTheOutcomeAlone() {
        selectingMovesThePosition();
        f.base.transport.on("setPosition", a -> null);
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("moved", out.get("positionSideEffect").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
    }

    @Test
    void aLaggingCursorClipOnALookAlikeClipIsNeverWritten() {
        ArrangerTimeline.Clip intro = timeline.add(0, 4, "Intro");
        intro.notes.add(Note.canonical(0, 50, 0, 1, 100));
        timeline.lagMs = 100;
        timeline.select(List.of(intro));
        f.tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(200));
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 12));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(50, intro.notes.get(0).pitch, "the clip that held the previous selection is untouched");
        assertEquals(
                List.of(72, 76), verse.notes.stream().map(n -> n.pitch).collect(java.util.stream.Collectors.toList()));
        assertEquals(1, timeline.clears);
    }

    @Test
    void aCursorClipThatNeverLeavesThePreviousSelectionSendsNothing() {
        ArrangerTimeline.Clip intro = timeline.add(0, 4, "Intro");
        timeline.select(List.of(intro));
        timeline.lagMs = 5000;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 12));
        assertEquals("not_applied", out.get("outcome").getAsString());
        assertEquals("not_ready", out.get("reason").getAsString());
        assertEquals(0, timeline.cursorWrites);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void everyFollowValueMustMatchBeforeAnythingIsSent() {
        for (String field : List.of("loopEnabled", "loopStart", "loopLength", "playStart", "playStop")) {
            timeline.skew.clear();
            timeline.skew.put(field, 0.5);
            JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
            assertEquals("not_ready", out.get("reason").getAsString(), field);
            assertEquals(0, timeline.cursorWrites, field);
        }
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownWithTheQuarantinesNextStep() {
        timeline.failReadAfterWrite = true;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertTrue(out.get("next").getAsString().contains("ack"));
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        heldThenRefused();
    }

    @Test
    void aRestoreThatFailsLeavesTheOutcomeAlone() {
        timeline.restoreThrows = true;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        timeline.restoreThrows = false;
        timeline.restorable = false;
        f.onAction = id -> verse.notes.add(Note.canonical(0, 67, 3, 1, 80));
        JsonObject entry = f.call("clips.transform", params("targets", array(verse()), "op", "legato"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString());
        assertEquals("replaced", entry.get("selectionSideEffect").getAsString());
    }

    @Test
    void theSelectionIsPutBackEvenPastTheRequestDeadline() {
        ArrangerTimeline.Clip intro = timeline.add(0, 4, "Intro");
        timeline.select(List.of(intro));
        timeline.readMs = 1500;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(List.of(intro), timeline.selection());
    }

    @Test
    void aCursorClipThatDoesNotFollowSendsNothing() {
        timeline.follow = false;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("not_applied", out.get("outcome").getAsString());
        assertEquals("not_ready", out.get("reason").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(0, timeline.cursorWrites);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void whatTransposeCannotVerifyIsRefusedBeforeAnythingIsSelected() {
        verse.notes.add(Note.canonical(0, 120, 2, 1, 100));
        assertRpcError(
                "invalid_params", f.startAndDrain("clips.transpose", params("target", verse(), "semitones", 12)));
        verse.notes.clear();
        assertRpcError("no_notes", f.startAndDrain("clips.transpose", params("target", verse(), "semitones", 1)));
        verse.kind = "audio";
        assertRpcError(
                "unsupported_scope", f.startAndDrain("clips.transpose", params("target", verse(), "semitones", 1)));
        assertRpcError(
                "target_not_found",
                f.startAndDrain("clips.transpose", params("target", ref(4, "Verse"), "semitones", 1)));
        assertEquals(0, timeline.selects);
    }

    @Test
    void anUnobservedTransposeIsUnknownAndHoldsArrangerWrites() {
        timeline.applyCursor = false;
        JsonObject out = f.call("clips.transpose", params("target", verse(), "semitones", 1));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        heldThenRefused();
    }

    @Test
    void quantizeIsVerifiedByMovedStartsWithTheNotesOtherwiseKept() {
        JsonObject out = f.call("clips.quantize", params("target", verse(), "amount", 0.5));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(
                List.of(0L, 2L),
                verse.notes.stream().map(n -> n.beat / Note.TICKS).collect(java.util.stream.Collectors.toList()));
        assertEquals("quantize", out.get("op").getAsString());
    }

    @Test
    void aQuantizeAtFullAmountThatMovesNothingIsNotObservedWithoutAHold() {
        verse.notes.clear();
        verse.notes.add(Note.canonical(0, 60, 1, 1, 100));
        JsonObject out = f.call("clips.quantize", params("target", verse(), "amount", 1));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
        assertFalse(out.has("next"), "nothing is held, so there is nothing to ack: " + out);
        out = f.call("clips.quantize", params("target", verse(), "amount", 0.5));
        assertEquals("unknown", out.get("outcome").getAsString());
        heldThenRefused();
    }

    // ---- loop and play fields ----

    @Test
    void loopFieldsAreWrittenThroughTheCursorClipAndReadBackNatively() {
        selectingMovesThePosition();
        JsonObject out = f.call(
                "clips.set",
                params("target", verse(), "loopEnabled", false, "loop", obj("{\"start\":1,\"length\":2}")));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        JsonObject fields = out.getAsJsonObject("fields");
        for (String key : List.of("loopEnabled", "loop"))
            assertEquals("applied", fields.getAsJsonObject(key).get("outcome").getAsString(), key);
        assertFalse(verse.loopEnabled);
        assertEquals(1, verse.loopStart);
        assertEquals(2, verse.loopLength);
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals("restored", out.get("positionSideEffect").getAsString());
        assertEquals(3.0, position());
        assertEquals(verse(), out.get("ref"));
        out = f.call("clips.set", params("target", verse(), "loop", obj("{\"length\":2}")));
        assertEquals("already_matched", out.get("outcome").getAsString());
    }

    @Test
    void grooveFieldsAreWrittenThroughTheCursorClipAndReadBackFromIt() {
        selectingMovesThePosition();
        JsonObject out = f.call("clips.set", params("target", verse(), "shuffle", true, "accent", 0.75));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertTrue(verse.shuffle);
        assertEquals(0.75, verse.accent);
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(verse(), out.get("ref"));
        out = f.call("clips.set", params("target", verse(), "shuffle", true, "accent", 0.75));
        assertEquals("already_matched", out.get("outcome").getAsString(), out.toString());
        assertEquals(2, timeline.cursorWrites);
    }

    @Test
    void grooveOfTwoLookAlikeClipsGoesToTheNamedClipWhileTheCursorLags() {
        ArrangerTimeline.Clip first = timeline.add(20, 4, "Twin A");
        ArrangerTimeline.Clip second = timeline.add(28, 4, "Twin B");
        for (ArrangerTimeline.Clip twin : List.of(first, second)) {
            twin.loopStart = verse.loopStart;
            twin.loopLength = verse.loopLength;
            twin.playStart = verse.playStart;
            twin.playStop = verse.playStop;
        }
        first.accent = 0.9;
        timeline.lagMs = 100;
        JsonObject a = f.call("clips.set", params("target", ref(first.start, first.name), "accent", 0.9));
        assertEquals("already_matched", a.get("outcome").getAsString(), a.toString());
        JsonObject b = f.call("clips.set", params("target", ref(second.start, second.name), "accent", 0.2));
        assertEquals("applied", b.get("outcome").getAsString(), b.toString());
        assertEquals(0.9, first.accent);
        assertEquals(0.2, second.accent);
    }

    @Test
    void aMixedSetReportsAFieldThatAlreadyMatchedAsSuch() {
        JsonObject out = f.call("clips.set", params("target", verse(), "accent", 0.5, "shuffle", true));
        JsonObject fields = out.getAsJsonObject("fields");
        assertEquals(
                "already_matched",
                fields.getAsJsonObject("accent").get("outcome").getAsString());
        assertEquals("applied", fields.getAsJsonObject("shuffle").get("outcome").getAsString());
        assertEquals("applied", out.get("outcome").getAsString());
    }

    @Test
    void grooveThatDoesNotReadBackIsUnknownPerField() {
        timeline.applyCursor = false;
        JsonObject out = f.call("clips.set", params("target", verse(), "accent", 0.9));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals(
                "readback_mismatch",
                out.getAsJsonObject("fields")
                        .getAsJsonObject("accent")
                        .get("reason")
                        .getAsString());
    }

    @Test
    void cursorShiftAwayDoesNotFalselyConfirmGrooveFields() {
        ArrangerTimeline.Clip other = timeline.add(20, 8, "Other");
        other.shuffle = true;
        other.accent = 0.75;
        timeline.applyCursor = false;
        timeline.onLocate = () -> {
            if (timeline.cursorWrites > 0) timeline.select(List.of(other));
        };
        JsonObject out = f.call("clips.set", params("target", verse(), "shuffle", true, "accent", 0.75));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        JsonObject fields = out.getAsJsonObject("fields");
        for (String key : List.of("shuffle", "accent")) {
            JsonObject field = fields.getAsJsonObject(key);
            assertEquals("unknown", field.get("outcome").getAsString());
            assertFalse(field.has("observed"));
        }
        assertFalse(verse.shuffle);
        assertEquals(0.5, verse.accent);
        assertFalse(f.services.holds.list().isEmpty());
    }

    @Test
    void anExpectOnTheTimingAloneIsComparedBeforeAnythingIsSelected() {
        assertRpcError(
                "target_changed",
                f.startAndDrain(
                        "clips.set", params("target", verse(), "loopEnabled", false, "expect", obj("{\"length\":5}"))));
        assertEquals(0, timeline.selects);
    }

    @Test
    void timingThatDoesNotReadBackIsUnknownPerField() {
        timeline.applyCursor = false;
        JsonObject out = f.call("clips.set", params("target", verse(), "loop", obj("{\"start\":1}")));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals(
                "readback_mismatch",
                out.getAsJsonObject("fields")
                        .getAsJsonObject("loop")
                        .get("reason")
                        .getAsString());
        assertFalse(f.services.holds.list().isEmpty());
    }

    // ---- Bitwig clip commands under arranger focus ----

    @Test
    void aNoteCommandRunsUnderArrangerFocusAndIsVerifiedByTheChangedNotes() {
        selectingMovesThePosition();
        f.onAction = id -> verse.notes.add(Note.canonical(0, 67, 3, 1, 80));
        JsonObject out = f.call("clips.transform", params("targets", array(verse()), "op", "legato"));
        JsonObject entry = out.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString(), out.toString());
        assertEquals(List.of("legato"), f.actions);
        assertEquals("restored", entry.get("focusSideEffect").getAsString());
        assertEquals("restored", entry.get("selectionSideEffect").getAsString());
        assertEquals("device panel", f.commands.focus);
        assertEquals("restored", entry.get("positionSideEffect").getAsString());
        assertEquals(3.0, position());
        assertEquals(3, entry.getAsJsonObject("compared").get("notesAfter").getAsInt());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void anArrangerAudioClipTakesNoCommandAndUnchangedNotesAreUnknown() {
        verse.kind = "audio";
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.transform", params("targets", array(verse()), "op", "legato")));
        assertEquals(0, timeline.selects, "refused before anything is selected");
        assertEquals(List.of(), f.actions);
        verse.kind = "instrument";
        f.commands.refocusable = false;
        timeline.restorable = false;
        JsonObject out = f.call("clips.transform", params("targets", array(verse()), "op", "legato"));
        JsonObject entry = out.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("unknown", entry.get("outcome").getAsString());
        assertEquals("arranger", entry.get("focusSideEffect").getAsString());
        assertEquals("replaced", entry.get("selectionSideEffect").getAsString());
        heldThenRefused();
    }

    @Test
    void aFocusThatCannotReachTheArrangerIsRefusedBeforeTheSelection() {
        f.commands.focusable = false;
        JsonObject out = f.call("clips.transform", params("targets", array(verse()), "op", "legato"));
        assertEquals(
                "not_ready",
                out.getAsJsonArray("entries")
                        .get(0)
                        .getAsJsonObject()
                        .get("reason")
                        .getAsString());
        assertEquals(0, timeline.selects);
        assertEquals(List.of(), f.actions);
        f.commands.focusable = true;
        timeline.onSelect = clip -> f.commands.focusable = false;
        out = f.call("clips.transform", params("targets", array(verse()), "op", "legato"));
        JsonObject entry = out.getAsJsonArray("entries").get(0).getAsJsonObject();
        assertEquals("not_applied", entry.get("outcome").getAsString());
        assertEquals("not_ready", entry.get("reason").getAsString());
        assertEquals(List.of(), f.actions);
    }

    @Test
    void everyTargetIsCheckedBeforeAnyIsWritten() {
        timeline.add(16, 4, "Chorus").kind = "audio";
        JsonObject error = assertRpcError(
                        "unsupported_scope",
                        f.startAndDrain(
                                "clips.transform",
                                params("targets", array(verse(), ref(16, "Chorus")), "op", "legato")))
                .entries
                .get(0)
                .getAsJsonObject();
        assertEquals(1, error.get("index").getAsInt());
        assertEquals(0, timeline.selects);
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.transform", params("targets", array(verse(), f.clip(0)), "op", "reverse")));
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.transform", params("targets", array(verse()), "op", "autoFade")));
    }

    @Test
    void aBatchRestoresTheUsersSelectionAfterEachEntryAndStopsAtTheFirstFailure() {
        ArrangerTimeline.Clip chorus = timeline.add(16, 4, "Chorus");
        chorus.notes.add(Note.canonical(0, 50, 0, 1, 100));
        f.onAction = id -> timeline.selection().get(0).notes.add(Note.canonical(0, 40, 3, 1, 80));
        JsonObject out =
                f.call("clips.transform", params("targets", array(verse(), ref(16, "Chorus")), "op", "quantizeToKey"));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(4, timeline.selects, "each entry selects its clip, and again right before the dispatch");
        assertEquals(List.of(), timeline.selection());
        f.onAction = id -> {};
        out = f.call("clips.transform", params("targets", array(verse(), ref(16, "Chorus")), "op", "legato"));
        JsonArray entries = out.getAsJsonArray("entries");
        assertEquals("unknown", entries.get(0).getAsJsonObject().get("outcome").getAsString());
        assertEquals(
                "not_reached", entries.get(1).getAsJsonObject().get("reason").getAsString());
    }

    @Test
    void whatTheNativeRunDisprovedIsRefusedBeforeDispatch() {
        verse.kind = "audio";
        for (String field : List.of("playStart", "playStop"))
            assertRpcError("invalid_params", f.startAndDrain("clips.set", params("target", verse(), field, 2)));
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.transform", params("targets", array(verse()), "op", "normalize")));
        assertEquals(0, timeline.reads, "nothing reached the native access");
        assertEquals(List.of(), f.actions);
    }

    // ---- reverse, a native call on the clip ----

    @Test
    void reverseMirrorsANoteClipWithoutASelectionOrFocus() {
        ArrangerTimeline.Clip intro = timeline.add(0, 4, "Intro");
        timeline.select(List.of(intro));
        JsonObject entry = f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString(), entry.toString());
        assertEquals("native_readback", entry.get("verification").getAsString());
        assertEquals(List.of(Note.canonical(1, 64, 2, 0.5, 90), Note.canonical(0, 60, 2.75, 1, 100)), verse.notes);
        assertEquals(2, entry.getAsJsonObject("compared").get("notesAfter").getAsInt());
        assertEquals("none", entry.get("selectionSideEffect").getAsString());
        assertEquals(List.of(intro), timeline.selection());
        assertEquals(0, timeline.selects);
        assertEquals(List.of(), f.actions);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aClipThatReadsTheSameReversedIsApplied() {
        verse.notes.clear();
        verse.notes.add(Note.canonical(0, 60, 0, 4, 100));
        JsonObject entry = f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString(), "one note filling the clip mirrors onto itself");
        verse.loopEnabled = false;
        verse.playStart = 1;
        verse.playStop = 3;
        verse.notes.clear();
        verse.notes.add(Note.canonical(0, 60, 1, 1, 100));
        timeline.applyReverse = false;
        assertEquals(
                "unknown",
                f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                        .getAsJsonArray("entries")
                        .get(0)
                        .getAsJsonObject()
                        .get("outcome")
                        .getAsString(),
                "without a loop the play range 1..3 mirrors 1..2 to 2..3, so unchanged notes do not match");
    }

    @Test
    void reverseSwapsEveryAudioEventsSampleRange() {
        verse.kind = "audio";
        verse.ranges.add(new double[] {0, 2});
        verse.ranges.add(new double[] {2, 3});
        JsonObject entry = f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("applied", entry.get("outcome").getAsString(), entry.toString());
        assertEquals(2, entry.getAsJsonObject("compared").get("events").getAsInt());
        assertArrayEquals(new double[] {2, 0}, verse.ranges.get(0));
        assertEquals(1, timeline.reverses);
    }

    @Test
    void reverseRefusesAnEmptyNoteClipAndHoldsWhenNothingReadsBackReversed() {
        verse.notes.clear();
        assertEquals(
                "no_notes",
                f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                        .getAsJsonArray("entries")
                        .get(0)
                        .getAsJsonObject()
                        .get("reason")
                        .getAsString());
        assertEquals(0, timeline.reverses);
        verse.notes.add(Note.canonical(0, 60, 0, 1, 100));
        timeline.applyReverse = false;
        JsonObject entry = f.call("clips.transform", params("targets", array(verse()), "op", "reverse"))
                .getAsJsonArray("entries")
                .get(0)
                .getAsJsonObject();
        assertEquals("unknown", entry.get("outcome").getAsString());
        assertEquals("readback_mismatch", entry.get("reason").getAsString());
        heldThenRefused();
    }

    @Test
    void reverseTransformMarksParentDispatchedBeforeEntryCompletes() {
        HostOperation parent = f.start("clips.transform", params("targets", array(verse()), "op", "reverse"));
        while (timeline.reverses == 0) {
            assertFalse(f.tasks.isEmpty(), "expected native reverse to run");
            f.next();
        }
        assertFalse(parent.result.isDone(), "entry completion callback has not delivered parent result yet");
        assertTrue(parent.dispatched(), "child dispatch must synchronously mark parent dispatched");
        assertFalse(
                ((dev.bitwigagent.rpc.RpcServer.Expiring) parent.result).expire(),
                "parent must not expire claiming nothing changed after notes were reversed");
        f.drain(parent);
        assertEquals("applied", parent.result.join().get("outcome").getAsString());
    }

    @Test
    void abandoningArrangerTransformAfterDispatchReleasesPendingAndKeepsAckableQuarantine() {
        HostOperation parent = f.start("clips.transform", params("targets", array(verse()), "op", "reverse"));
        while (timeline.reverses == 0) {
            assertFalse(f.tasks.isEmpty());
            f.next();
        }
        assertFalse(parent.result.isDone());
        assertTrue(parent.dispatched());
        assertTrue(f.services.holds.held("arranger.pending"));
        assertTrue(f.services.holds.held("arranger.quarantine"));
        JsonObject abandoned = ((dev.bitwigagent.rpc.RpcServer.Expiring) parent.result)
                .abandon(dev.bitwigagent.core.Errors.of(dev.bitwigagent.core.Reason.DEADLINE, "timed out", true));
        assertNotNull(abandoned);
        assertEquals("unknown", abandoned.get("outcome").getAsString());
        assertFalse(f.services.holds.held("arranger.pending"));
        assertTrue(f.services.holds.held("arranger.quarantine"));
        while (!f.tasks.isEmpty()) f.next();
        assertTrue(f.services.holds.held("arranger.quarantine"));
        JsonObject read = f.call("notes.get", params("target", verse()));
        assertEquals(2, read.get("count").getAsInt());
        assertNotNull(f.services.holds.ack("arranger.quarantine"));
        assertTrue(f.services.holds.list().isEmpty());
    }

    // ---- consolidate ----

    @Test
    void consolidateMakesOneClipOverTheTargetsAndPutsTheSelectionBack() {
        ArrangerTimeline.Clip chorus = timeline.add(14, 4, "Chorus");
        chorus.notes.add(Note.canonical(0, 50, 1, 1, 100));
        ArrangerTimeline.Clip intro = timeline.add(0, 4, "Intro");
        timeline.select(List.of(intro));
        selectingMovesThePosition();
        JsonObject out = f.call("clips.consolidate", params("targets", array(verse(), ref(14, "Chorus"))));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(ref(8, ""), out.get("ref"));
        assertEquals(10, out.getAsJsonObject("clip").get("length").getAsDouble());
        assertEquals(2, out.getAsJsonArray("replaced").size());
        assertEquals(
                ref(14, "Chorus"),
                out.getAsJsonArray("replaced").get(1).getAsJsonObject().get("ref"));
        assertEquals(List.of(intro), timeline.selection(), "the user's selection is put back");
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(3, timeline.find(ref(8, "")).notes.size());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void consolidateReportsTheNoteOperatorsBitwigPrintedIntoFixedNotes() {
        ArrangerTimeline.Clip chorus = timeline.add(14, 4, "Chorus");
        NoteFeatures.Builder skipsFirst = new NoteFeatures.Builder();
        skipsFirst.recurrence = new NoteFeatures.Recurrence(2, 0b10);
        NoteFeatures.Builder chance = new NoteFeatures.Builder();
        chance.chance = 0.5;
        chorus.notes.add(Note.canonical(0, 50, 1, 1, 100).with(skipsFirst.build()));
        chorus.notes.add(Note.canonical(0, 52, 2, 1, 100).with(chance.build()));
        JsonObject out = f.call("clips.consolidate", params("targets", array(verse(), ref(14, "Chorus"))));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(array("recurrence"), out.get("baked"), "Chance stayed, so only Recurrence is listed");
        assertTrue(out.getAsJsonArray("warnings").get(0).getAsString().startsWith(ArrangerEdits.BAKED), out.toString());
        timeline.add(20, 2, "Bridge");
        timeline.add(24, 2, "Outro");
        out = f.call("clips.consolidate", params("targets", array(ref(20, "Bridge"), ref(24, "Outro"))));
        assertEquals(array(), out.get("baked"));
        assertFalse(out.has("warnings"), "nothing printed: no warning");
    }

    @Test
    void aSelectionHoldingATargetIsReplacedAndAFailedRestoreLeavesTheOutcomeApplied() {
        timeline.add(14, 4, "Chorus");
        timeline.select(List.of(verse));
        JsonObject out = f.call("clips.consolidate", params("targets", array(verse(), ref(14, "Chorus"))));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString(), "the selected target is gone");
        assertEquals(List.of(), timeline.selection());
        timeline.add(20, 2, "Bridge");
        timeline.add(24, 2, "Outro");
        timeline.restoreThrows = true;
        out = f.call("clips.consolidate", params("targets", array(ref(20, "Bridge"), ref(24, "Outro"))));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void consolidateRefusesClipsOfTwoTracksAndHoldsWhenTheLaneDoesNotReadBack() {
        timeline.add(14, 4, "Chorus");
        JsonObject other = Refs.arrangerClip(dev.bitwigagent.HostFixture.track(dev.bitwigagent.HostFixture.B), 0, "X");
        assertRpcError(
                "unsupported_scope", f.startAndDrain("clips.consolidate", params("targets", array(verse(), other))));
        assertEquals(0, timeline.consolidates);
        timeline.applyConsolidate = false;
        JsonObject out = f.call("clips.consolidate", params("targets", array(verse(), ref(14, "Chorus"))));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        heldThenRefused();
    }

    // ---- split ----

    @Test
    void splitCutsAtEachPointAndReturnsTheNewRefs() {
        selectingMovesThePosition();
        timeline.timeFrom = 1;
        timeline.timeTo = 2;
        JsonObject out = f.call("clips.split", params("target", verse(), "at", array(9, 10.5)));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(verse(), out.get("ref"));
        assertEquals(array(ref(9, "Verse"), ref(10.5, "Verse")), out.get("created"));
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals("restored", out.get("positionSideEffect").getAsString());
        assertEquals(3.0, position());
        assertEquals(1, timeline.timeFrom);
        assertEquals(3, timeline.clips.size());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aPointOutsideTheClipIsRefusedAndAnUnreadSplitHolds() {
        assertRpcError("invalid_params", f.startAndDrain("clips.split", params("target", verse(), "at", array(12))));
        assertRpcError("invalid_params", f.startAndDrain("clips.split", params("target", verse(), "at", array(10, 9))));
        assertEquals(0, timeline.splits);
        timeline.applySplit = false;
        JsonObject out = f.call("clips.split", params("target", verse(), "at", array(10)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("ack"), out.toString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        heldThenRefused();
    }

    // ---- slice in place ----

    private ArrangerTimeline.Clip loop() {
        ArrangerTimeline.Clip loop = timeline.add(16, 4, "Loop");
        loop.kind = "audio";
        return loop;
    }

    private JsonObject inPlace(Object... extra) {
        JsonObject p = params("target", ref(16, "Loop"), "to", "inPlace");
        for (int i = 0; i < extra.length; i += 2) p.add((String) extra[i], toJson(extra[i + 1]));
        return p;
    }

    @Test
    void sliceInPlaceCutsTheAudioClipIntoClipsAndPutsTheSelectionBack() {
        loop();
        timeline.select(List.of(verse));
        selectingMovesThePosition();
        timeline.sliceAt = new double[] {17, 18, 19};
        JsonObject out = f.call("clips.slice", inPlace("by", "1/4"));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        JsonArray clips = out.getAsJsonArray("clips");
        assertEquals(4, clips.size());
        for (int i = 0; i < 4; i++) {
            JsonObject clip = clips.get(i).getAsJsonObject();
            assertEquals(ref(16 + i, "Loop"), clip.get("ref"));
            assertEquals(16 + i, clip.get("start").getAsDouble());
            assertEquals(1, clip.get("length").getAsDouble());
        }
        assertEquals(4, out.get("slices").getAsInt());
        assertEquals("slice", out.get("op").getAsString());
        assertTrue(out.get("nativeUndo").getAsBoolean());
        assertEquals("QUARTERS", timeline.sliceMode);
        assertEquals(1.0, timeline.sliceSensitivity);
        assertEquals(0, timeline.selects, "no clip is selected");
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(List.of(verse), timeline.selection());
        assertEquals("restored", out.get("positionSideEffect").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void sliceInPlaceSendsTheOnsetSensitivityAndANoteClipIsRefused() {
        loop();
        timeline.sliceAt = new double[] {17.5};
        JsonObject out = f.call("clips.slice", inPlace("by", "onset", "sensitivity", 0.25));
        assertEquals(2, out.get("slices").getAsInt(), out.toString());
        assertEquals("ONSET", timeline.sliceMode);
        assertEquals(0.25, timeline.sliceSensitivity);
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.slice", params("target", verse(), "to", "inPlace", "by", "bar")));
        assertEquals(2, timeline.clips.size() - 1, "the note clip is not sliced");
    }

    @Test
    void sliceInPlaceTakesAnArrangerClipAndNoSliceLimit() {
        loop();
        assertRpcError("invalid_params", f.startAndDrain("clips.slice", inPlace("maxSlices", 4)));
        assertRpcError(
                "unsupported_scope", f.startAndDrain("clips.slice", params("target", f.clip(0), "to", "inPlace")));
        assertNull(timeline.sliceMode, "nothing reached the native access");
    }

    @Test
    void aNoteGridWithNoLineInsideTheClipIsRefusedBeforeAnythingIsSent() {
        ArrangerTimeline.Clip hit = timeline.add(24, 0.5, "Hit");
        hit.kind = "audio";
        assertRpcError(
                "invalid_params",
                f.startAndDrain("clips.slice", params("target", ref(24, "Hit"), "to", "inPlace", "by", "1/2")));
        assertNull(timeline.sliceMode, "nothing reached the native access");
        timeline.sliceAt = new double[] {24.25};
        assertEquals(
                2,
                f.call("clips.slice", params("target", ref(24, "Hit"), "to", "inPlace", "by", "1/16"))
                        .get("slices")
                        .getAsInt());
    }

    @Test
    void sliceInPlaceTakesTheSameByValuesAsTheOtherSlices() {
        assertEquals(dev.bitwigagent.launcher.ClipSlicer.MODES.keySet(), ArrangerEdits.IN_PLACE_MODES.keySet());
    }

    @Test
    void nothingCutIsNotObservedWithoutAHoldAndAnUnreadSliceHolds() {
        loop();
        JsonObject out = f.call("clips.slice", inPlace("by", "onset"));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("not_observed", out.get("reason").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
        timeline.applySlice = false;
        out = f.call("clips.slice", inPlace());
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("EIGHTH", timeline.sliceMode);
        assertTrue(out.get("next").getAsString().contains("ack"), out.toString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        heldThenRefused();
    }

    // ---- quantize audio ----

    private ArrangerTimeline.Clip drums() {
        ArrangerTimeline.Clip drums = timeline.add(24, 4, "Drums");
        drums.kind = "audio";
        drums.markers.add(new double[] {0, 60});
        drums.markers.add(new double[] {4, 60});
        return drums;
    }

    private JsonObject quantizeDrums(Object... extra) {
        JsonObject p = params("target", ref(24, "Drums"));
        for (int i = 0; i < extra.length; i += 2) p.add((String) extra[i], toJson(extra[i + 1]));
        return p;
    }

    @Test
    void quantizeAudioMovesTheBeatMarkersWithFreshSettingsAndSelectsNothing() {
        drums();
        timeline.select(List.of(verse));
        timeline.quantizedAt = new double[] {0, 0.54, 4};
        JsonObject out = f.call("clips.quantize", quantizeDrums("amount", 1, "grid", "1/8", "sensitivity", 0.5));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(2, out.getAsJsonObject("compared").get("markersBefore").getAsInt());
        assertEquals(3, out.getAsJsonObject("compared").get("markersAfter").getAsInt());
        assertEquals("restored", out.get("settingsSideEffect").getAsString());
        assertEquals("quantize", out.get("op").getAsString());
        assertEquals(ref(24, "Drums"), out.get("ref"));
        assertEquals(1.0, timeline.quantizeAmount);
        assertEquals("EIGHTH", timeline.quantizeGrid);
        assertEquals(0.5, timeline.quantizeSensitivity);
        assertEquals(0, timeline.selects + timeline.clears, "nothing is selected");
        assertEquals(List.of(verse), timeline.selection());
        assertFalse(out.has("selectionSideEffect"), out.toString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void quantizeAudioLeavesUnsetValuesToBitwigAndReportsSettingsThatDidNotComeBack() {
        drums();
        timeline.quantizedAt = new double[] {0, 1, 4};
        timeline.settingsResult = "changed";
        JsonObject out = f.call("clips.quantize", quantizeDrums("amount", 0.5));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("changed", out.get("settingsSideEffect").getAsString());
        assertEquals("swing", out.getAsJsonArray("settingsChanged").get(0).getAsString());
        assertNull(timeline.quantizeGrid);
        assertNull(timeline.quantizeSensitivity);
    }

    @Test
    void aQuantizeThatFailsAfterTheWriteStillReportsTheSettings() {
        drums();
        timeline.failQuantize = true;
        timeline.settingsResult = "unknown";
        JsonObject out = f.call("clips.quantize", quantizeDrums("amount", 1));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("unknown", out.get("settingsSideEffect").getAsString());
        heldThenRefused();
    }

    @Test
    void nothingChangedIsNotObservedAtAnyAmountAndUnfinishedMarkersHold() {
        drums();
        for (double amount : new double[] {1, 0.5}) {
            JsonObject out = f.call("clips.quantize", quantizeDrums("amount", amount));
            assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
            assertEquals("not_observed", out.get("reason").getAsString());
            assertTrue(out.get("note").getAsString().contains("probably already quantized"), out.toString());
            assertTrue(f.services.holds.list().isEmpty());
        }
        timeline.quantizedAt = new double[] {0, 1, 4};
        timeline.computeTempos = false;
        JsonObject out = f.call("clips.quantize", quantizeDrums("amount", 1));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(out.get("next").getAsString().contains("ack"), out.toString());
        heldThenRefused();
    }

    @Test
    void gridAndSensitivityTakeAnArrangerAudioClip() {
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.quantize", params("target", verse(), "amount", 1, "grid", "1/8")));
        assertRpcError(
                "unsupported_scope",
                f.startAndDrain("clips.quantize", params("target", f.clip(0), "amount", 1, "sensitivity", 0.5)));
        assertEquals(0, timeline.quantizes);
        assertEquals(0, timeline.cursorWrites, "the note clip is not quantized");
    }

    // ---- notes ----

    @Test
    void notesOfAnArrangerClipAreReadAndWrittenInTheSameRecordNatively() {
        JsonObject read = f.call("notes.get", params("target", verse(), "range", obj("{\"start\":0,\"end\":1}")));
        assertEquals(1, read.get("count").getAsInt());
        assertTrue(read.get("exact").getAsBoolean());
        assertEquals(verse(), read.get("ref"));
        JsonObject note = params("beat", 2, "pitch", 62, "velocity", 70, "duration", 1, "chance", 0.5);
        JsonObject out = f.call("notes.set", params("target", verse(), "range", "all", "notes", array(note)));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("one_step", out.get("undo").getAsString());
        assertEquals(2, out.getAsJsonObject("summary").get("removed").getAsInt());
        assertEquals(1, verse.notes.size());
        assertEquals(0.5, verse.notes.get(0).features.chance.doubleValue(), 1e-6);
        out = f.call("notes.set", params("target", verse(), "range", "all", "notes", array(note)));
        assertEquals("already_matched", out.get("outcome").getAsString());
        assertEquals(0, timeline.selects, "notes select nothing");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void arrangerNotesHaveNoPublicPath() {
        LauncherFake plain = new LauncherFake();
        plain.arranger.add(8, 4, "Verse");
        assertRpcError(
                "host_mismatch",
                plain.startAndDrain("notes.get", params("target", Refs.arrangerClip(plain.track(), 8, "Verse"))));
    }
}
