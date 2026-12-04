package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/**
 * The note methods without the native binding: the public note grid, read and written window by window. Consumer
 * tests against API-shaped in-memory host proxies; never native-host evidence.
 */
public final class NoteModuleTest {

    static JsonObject note(double beat, int pitch, int velocity, double duration) {
        JsonObject n = new JsonObject();
        n.addProperty("beat", beat);
        n.addProperty("pitch", pitch);
        n.addProperty("velocity", velocity);
        n.addProperty("duration", duration);
        return n;
    }

    static JsonObject note(double beat, int pitch, int velocity, double duration, int channel) {
        JsonObject n = note(beat, pitch, velocity, duration);
        n.addProperty("channel", channel);
        return n;
    }

    static JsonArray array(JsonObject... all) {
        JsonArray list = new JsonArray();
        for (JsonObject one : all) list.add(one);
        return list;
    }

    /** A launcher clip named Riff at the scene. */
    static void clipAt(LauncherFake f, int scene) {
        f.slots[scene].content = true;
        f.slots[scene].name = "Riff";
    }

    static JsonObject target(LauncherFake f, int scene) {
        JsonObject p = new JsonObject();
        p.add("target", f.clip(scene));
        return p;
    }

    /** notes.set params; {@code range} null for an upsert. */
    static JsonObject set(LauncherFake f, int scene, Object range, JsonObject... notes) {
        JsonObject p = target(f, scene);
        if (range != null) p.add("range", toJson(range));
        p.add("notes", array(notes));
        return p;
    }

    static JsonObject range(double start, double end) {
        JsonObject r = new JsonObject();
        r.addProperty("start", start);
        r.addProperty("end", end);
        return r;
    }

    /** Three notes on channel 0 and one on channel 2 of the clip at scene 0. */
    static LauncherFake riff() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.put(0, 0, 0, 60, 100, 1);
        f.put(0, 0, 1, 64, 90, 1);
        f.put(0, 0, .375, 67, 80, .25);
        f.put(0, 2, 2, 36, 110, .5);
        return f;
    }

    static void invalid(LauncherFake f, String method, JsonObject p) {
        HostOperation op = f.start(method, p);
        assertTrue(op.result.isDone(), () -> "accepted: " + p);
        assertRpcError("invalid_params", op);
        assertFalse(op.dispatched(), "a rejected request touches nothing");
    }

    // ---- validation ----

    @Test
    void malformedRequestsAreRefusedBeforeAnythingIsSelected() {
        LauncherFake f = riff();
        JsonObject bad = set(f, 0, null, note(0, 60, 100, 1));
        bad.addProperty("detail", "full");
        invalid(f, "notes.set", bad);
        invalid(f, "notes.set", set(f, 0, null));
        invalid(f, "notes.set", set(f, 0, range(2, 2), note(2, 60, 100, 1)));
        invalid(f, "notes.set", set(f, 0, obj("{\"start\":0,\"end\":4,\"pitches\":[50,40]}")));
        invalid(f, "notes.set", set(f, 0, "some", note(0, 60, 100, 1)));
        invalid(f, "notes.set", set(f, 0, null, note(0, 60, 100, 1, 16)));
        JsonObject old = target(f, 0);
        old.add("edits", array(note(0, 60, 100, 1)));
        invalid(f, "notes.set", old);
        JsonObject window = target(f, 0);
        window.addProperty("stepSize", .25);
        invalid(f, "notes.get", window);
        invalid(f, "notes.get", set(f, 0, range(3, 1)));
        assertEquals(0, f.selected);
        assertEquals(0, f.writes);
    }

    @Test
    void everyRuleTheListedNotesBreakIsRefusedAtOnce() {
        LauncherFake f = riff();
        JsonObject p = set(
                f,
                0,
                obj("{\"start\":0,\"end\":4,\"pitches\":[60,64]}"),
                note(0, 60, 100, 1),
                note(0, 60, 90, .5),
                note(.5, 60, 100, .25),
                note(5, 62, 100, 1),
                note(1, 70, 100, 1));
        HostOperation op = f.start("notes.set", p);
        String message = assertRpcError("invalid_params", op).getMessage();
        assertTrue(message.startsWith("notes: 4 problems, nothing was written: notes[1] repeats"), message);
        assertTrue(message.contains("notes[2] starts at beat 0.5 before notes[0] on pitch 60 ends at beat 1"), message);
        assertTrue(message.contains("notes[3] beat 5 is outside range [0, 4)"), message);
        assertTrue(message.contains("notes[4] pitch 70 is outside range.pitches [60, 64]"), message);
        invalid(f, "notes.set", set(f, 0, range(1, 2), note(.5, 60, 100, .25)));
        assertEquals(0, f.writes);
    }

    // ---- reads ----

    @Test
    void aReadListsEveryChannelOfTheLoopAsRecordsOnTheWriteGrid() {
        LauncherFake f = riff();
        JsonObject read = f.call("notes.get", target(f, 0));
        assertEquals(f.clip(0), read.getAsJsonObject("ref"));
        assertFalse(read.get("exact").getAsBoolean());
        assertEquals(.0078125, read.get("onsetResolution").getAsDouble(), "reads use the 1/128-beat write grid");
        assertFalse(read.get("complete").getAsBoolean(), "the public grid cannot see past the loop end");
        assertTrue(read.get("incompleteReason").getAsString().contains("the loop only (up to beat 4)"));
        JsonObject inLoop = target(f, 0);
        inLoop.add("range", range(0, 4));
        assertTrue(f.call("notes.get", inLoop).get("complete").getAsBoolean(), "a range inside the loop is complete");
        assertEquals(4, read.get("count").getAsInt());
        JsonArray notes = read.getAsJsonArray("notes");
        assertEquals(note(0, 60, 100, 1), notes.get(0));
        assertEquals(note(.375, 67, 80, .25), notes.get(1));
        assertEquals(note(1, 64, 90, 1), notes.get(2));
        assertEquals(note(2, 36, 110, .5, 2), notes.get(3), "channel is listed when it is not 0");
        assertEquals(0, f.selected, "the read selected the clip");
        assertFalse(read.has("window") || read.has("gridReadiness"));
    }

    @Test
    void aRangeLimitsTheReadAndALongLoopReadsInSeveralWindows() {
        LauncherFake f = riff();
        f.slots[0].length = 40;
        f.put(0, 0, 36.5, 72, 70, 1);
        JsonObject read =
                f.startAndDrain(long_(f), "notes.get", target(f, 0)).result.join();
        assertEquals(.0078125, read.get("onsetResolution").getAsDouble(), "every length reads on the write grid");
        assertEquals(5, read.get("count").getAsInt(), "beat 36.5 lies in the window of beat 36");
        JsonObject p = target(f, 0);
        p.add("range", obj("{\"start\":0,\"end\":2,\"pitches\":[60,64]}"));
        JsonObject ranged = f.call("notes.get", p);
        assertEquals(obj("{\"start\":0,\"end\":2,\"pitches\":[60,64]}"), ranged.get("range"));
        assertEquals(2, ranged.get("count").getAsInt());
        JsonObject far = target(f, 0);
        far.add("range", range(0, 100000));
        JsonObject loop = f.startAndDrain(long_(f), "notes.get", far).result.join();
        assertFalse(loop.get("complete").getAsBoolean(), "a range past the loop end is read up to it, incomplete");
        assertEquals(5, loop.get("count").getAsInt());
    }

    @Test
    void aReadThatRunsOutOfTimeSaysItIsIncomplete() {
        LauncherFake f = riff();
        f.slots[0].length = 400;
        HostOperation op = f.start(new HostOperation(f.tasks.after(1200)), "notes.get", target(f, 0));
        f.drain(op);
        JsonObject read = op.result.join();
        assertFalse(read.get("complete").getAsBoolean());
        String reason = read.get("incompleteReason").getAsString();
        java.util.regex.Matcher reached = java.util.regex.Pattern.compile(
                        "^Too little time to read every window: read up to beat (\\d+): continue with range \\{start:"
                                + " (\\d+), end: 400\\}\\.$")
                .matcher(reason);
        assertTrue(reached.matches(), reason);
        assertEquals(reached.group(1), reached.group(2));
        int beat = Integer.parseInt(reached.group(1));
        assertTrue(beat >= 1 && beat < 400, reason);
        for (JsonElement n : read.getAsJsonArray("notes"))
            assertTrue(n.getAsJsonObject().get("beat").getAsDouble() < beat, "only beats read are listed: " + n);
    }

    /** An operation with the 30 s default deadline of the note methods. */
    static HostOperation long_(LauncherFake f) {
        return new HostOperation(f.tasks.after(30000));
    }

    @Test
    void aReadWrittenBackConvergesOnTheWriteGrid() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.put(0, 0, .3, 48, 90, .25);
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 0, null, note(3.0625, 58, 70, .0625)))
                        .get("outcome")
                        .getAsString());
        for (JsonObject r : new JsonObject[] {range(3, 4), range(0, 1)}) {
            JsonObject get = target(f, 0);
            get.add("range", r);
            JsonArray notes = f.call("notes.get", get).getAsJsonArray("notes");
            assertEquals(1, notes.size());
            JsonObject p = target(f, 0);
            p.add("range", r);
            p.add("notes", notes);
            JsonObject out = f.call("notes.set", p);
            assertEquals("already_matched", out.get("outcome").getAsString(), out.toString());
        }
        assertNotNull(f.at(0, 0, 3.0625, 58), "a 1/128-beat onset reads back where it is");
        assertNotNull(f.at(0, 0, .3, 48), "an onset between grid lines reads at its cell start and is kept");
    }

    // ---- writes ----

    @Test
    void withoutRangeTheListedNotesAreWrittenInPlaceAndNothingIsRemoved() {
        LauncherFake f = riff();
        JsonObject quieter = new JsonObject();
        quieter.addProperty("beat", 0);
        quieter.addProperty("pitch", 60);
        quieter.addProperty("velocity", 40);
        JsonObject out = f.call("notes.set", set(f, 0, null, quieter, note(3, 48, 90, .5)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("api_readback", out.get("verification").getAsString());
        assertEquals(obj("{\"inserted\":1,\"updated\":1,\"removed\":0,\"unchanged\":0}"), out.get("summary"));
        assertEquals("per_note", out.get("undo").getAsString());
        assertFalse(out.get("exact").getAsBoolean());
        assertEquals(40, f.at(0, 0, 0, 60).velocity);
        assertEquals(1.0, f.at(0, 0, 0, 60).duration, "an omitted duration is kept");
        assertEquals(5, f.clipNotes(0).size(), "nothing was removed");
    }

    @Test
    void operatorsAreWrittenThroughTheNoteStepAndReadBack() {
        LauncherFake f = riff();
        LauncherFake.Stored.operatorWrites = 0;
        JsonObject chance = obj("{\"beat\":1,\"pitch\":64,\"chance\":0.5,\"occurrence\":\"first\","
                + "\"recurrence\":{\"length\":2,\"mask\":[false,true]}}");
        JsonObject fresh = obj("{\"beat\":3,\"pitch\":48,\"velocity\":90,\"duration\":0.5,"
                + "\"repeat\":{\"count\":3,\"velocityEnd\":-0.25},\"muted\":true,\"velocitySpread\":0.25,"
                + "\"releaseVelocity\":10}");
        JsonObject out = f.call("notes.set", set(f, 0, null, chance, fresh));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("api_readback", out.get("verification").getAsString());
        assertEquals("per_step", out.get("undo").getAsString(), "each operator setter is its own step");
        assertEquals(obj("{\"inserted\":1,\"updated\":1,\"removed\":0,\"unchanged\":0}"), out.get("summary"));
        assertEquals(Float.valueOf(0.5f), f.at(0, 0, 1, 64).features.chance);
        assertEquals(90, f.at(0, 0, 1, 64).velocity);
        assertEquals(new NoteFeatures.Repeat(3, 0, -0.25, 0), f.at(0, 0, 3, 48).features.repeat);
        assertTrue(LauncherFake.Stored.operatorWrites > 0);
        JsonObject read = f.call("notes.get", target(f, 0));
        assertEquals(new com.google.gson.Gson().toJsonTree(NoteFeatures.EXPRESSION_KEYS), read.get("unreadFields"));
        JsonObject p = set(f, 0, range(0, 4));
        p.add("notes", read.getAsJsonArray("notes"));
        JsonObject echo = f.call("notes.set", p);
        assertEquals("already_matched", echo.get("outcome").getAsString(), "operators read back as written");
        JsonObject off = obj("{\"beat\":1,\"pitch\":64,\"chance\":null,\"occurrence\":null,\"recurrence\":null}");
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 0, null, off)).get("outcome").getAsString());
        assertEquals(NoteFeatures.NONE, f.at(0, 0, 1, 64).features);
    }

    @Test
    void aChangedVelocityRewritesTheCellAndSetsTheNotesOperatorsAgain() {
        LauncherFake f = riff();
        f.call("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"chance\":0.5}")));
        int writes = f.writes;
        JsonObject out = f.call("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"velocity\":30}")));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(writes + 1, f.writes, "setStep replaces the note");
        assertEquals(30, f.at(0, 0, 1, 64).velocity);
        assertEquals(Float.valueOf(0.5f), f.at(0, 0, 1, 64).features.chance, "set again on the new note");
    }

    @Test
    void expressionsAreRefusedWithoutTheNativeBindingBeforeAnythingIsSelected() {
        LauncherFake f = riff();
        f.selected = 5;
        HostOperation op =
                f.startAndDrain("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"timbre\":0.5}")));
        String message = assertRpcError("native_unavailable", op).getMessage();
        assertTrue(message.contains("Without the native note binding these fields are not written: timbre"), message);
        assertFalse(op.dispatched());
        assertEquals(5, f.selected, "nothing was selected");
        HostOperation neutral =
                f.startAndDrain("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"gain\":null}")));
        assertRpcError("native_unavailable", neutral);
        JsonObject insert = params(
                "to",
                f.slot(1),
                "loop",
                obj("{\"length\":4}"),
                "name",
                "Lead",
                "notes",
                array(obj("{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1,\"pan\":-1}")));
        HostOperation created = f.startAndDrain("clips.insert", insert);
        assertRpcError("native_unavailable", created);
        assertEquals(0, f.creates, "no clip was created");
        assertFalse(created.dispatched());
    }

    @Test
    void withARangeTheRangeBecomesTheListedNotesAndAReplayConverges() {
        LauncherFake f = riff();
        JsonObject p = set(f, 0, range(0, 2), note(0, 60, 100, 1), note(.5, 62, 70, .5));
        JsonObject out = f.call("notes.set", p);
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(obj("{\"inserted\":1,\"updated\":0,\"removed\":2,\"unchanged\":1}"), out.get("summary"));
        assertEquals(range(0, 2), out.get("range"));
        assertNull(f.at(0, 0, 1, 64), "an unlisted note in the range is removed");
        assertNotNull(f.at(0, 2, 2, 36), "a note at the range end stays");
        int writes = f.writes;
        JsonObject again = f.call("notes.set", p);
        assertEquals("already_matched", again.get("outcome").getAsString());
        assertEquals("api_readback", again.get("verification").getAsString());
        assertEquals("none", again.get("undo").getAsString());
        assertEquals(writes, f.writes, "a replay writes nothing");
    }

    @Test
    void aReadWrittenBackIsAlreadyMatchedAndTheLoopWithNoNotesClears() {
        LauncherFake f = riff();
        JsonObject read = f.call("notes.get", target(f, 0));
        JsonObject p = target(f, 0);
        p.add("range", range(0, 4));
        p.add("notes", read.getAsJsonArray("notes"));
        JsonObject echo = f.call("notes.set", p);
        assertEquals("already_matched", echo.get("outcome").getAsString());
        assertEquals(4, echo.getAsJsonObject("summary").get("unchanged").getAsInt());
        p.add("notes", new JsonArray());
        JsonObject cleared = f.call("notes.set", p);
        assertEquals(4, cleared.getAsJsonObject("summary").get("removed").getAsInt());
        assertTrue(f.clipNotes(0).isEmpty());
    }

    @Test
    void theWholeClipAndRangesPastTheLoopAreNotWrittenWithoutTheNativeBinding() {
        LauncherFake f = riff();
        JsonObject all = set(f, 0, "all");
        HostOperation op = f.startAndDrain("notes.set", all);
        assertTrue(assertRpcError("native_unavailable", op)
                .getMessage()
                .contains("give range {start: 0, end: <loop end>}"));
        assertFalse(op.dispatched());
        JsonObject past = f.call("notes.set", set(f, 0, range(0, 8), note(0, 60, 100, 1)));
        assertEquals("unknown", past.get("outcome").getAsString(), "refused after selecting the clip");
        assertTrue(past.get("message").getAsString().contains("lengthen the loop (clips.set)"), past.toString());
        assertEquals(0, f.writes);
    }

    @Test
    void aRangeEndInsideACoarseCellLeavesTheNoteJustPastIt() {
        LauncherFake f = riff();
        f.put(0, 0, 1.1, 72, 70, .25);
        JsonObject out = f.call("notes.set", set(f, 0, range(1, 1.0078125), note(1, 64, 90, 1)));
        assertEquals("already_matched", out.get("outcome").getAsString(), out.toString());
        assertNotNull(f.at(0, 0, 1.1, 72), "beat 1.1 lies past range.end 1.0078125 and stays");
        HostOperation offGrid = f.startAndDrain("notes.set", set(f, 0, range(1, 1.003), note(1, 64, 90, 1)));
        assertTrue(assertRpcError("native_unavailable", offGrid).getMessage().contains("range.end 1.003"));
        assertFalse(offGrid.dispatched());
    }

    @Test
    void anExistingOffGridNoteIsNotTakenForAListedOne() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.put(0, 0, .3, 60, 90, .25);
        JsonObject out = f.call("notes.set", set(f, 0, range(0, 1), note(.25, 60, 90, .25)));
        assertEquals(obj("{\"inserted\":1,\"updated\":0,\"removed\":1,\"unchanged\":0}"), out.get("summary"));
        assertNotNull(f.at(0, 0, .25, 60));
        assertNull(f.at(0, 0, .3, 60), "the note at 0.3 sat in the range and was not listed");
    }

    @Test
    void aNoteSustainingIntoTheRangeFromBeforeItBlocksAnOverlappingWrite() {
        LauncherFake f = riff();
        f.put(0, 0, 2, 50, 90, 1.5);
        JsonObject out = f.call("notes.set", set(f, 0, range(3, 4), note(3, 50, 90, .5)));
        assertEquals("unknown", out.get("outcome").getAsString(), "a refusal after selecting is unknown");
        assertEquals("invalid_params", out.get("reason").getAsString());
        assertTrue(
                out.get("message")
                        .getAsString()
                        .contains(
                                "notes[0] starts at beat 3 while the note at about beat 2 on pitch 50 sustains to about beat 3.5:"
                                        + " include beat 2 in range"),
                out.toString());
        assertEquals(0, f.writes);
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 0, range(3, 4), note(3.5, 50, 90, .5)))
                        .get("outcome")
                        .getAsString(),
                "a note after the sustain ends is written");
    }

    @Test
    void theClipRulesAreJudgedAgainstTheNotesLeftInPlace() {
        LauncherFake f = riff();
        JsonObject overlap = f.call("notes.set", set(f, 0, null, note(.5, 60, 90, .25)));
        assertEquals("unknown", overlap.get("outcome").getAsString(), "a refusal after selecting is unknown");
        assertTrue(
                overlap.get("message")
                        .getAsString()
                        .contains(
                                "notes[0] starts at beat 0.5 while the note at about beat 0 on pitch 60 sustains to about beat 1:"
                                        + " list that note with duration <= about 0.5"),
                overlap.toString());
        JsonObject partial = new JsonObject();
        partial.addProperty("beat", 3);
        partial.addProperty("pitch", 50);
        partial.addProperty("velocity", 90);
        JsonObject missing = f.call("notes.set", set(f, 0, null, partial));
        assertTrue(missing.get("message").getAsString().contains("is a new note"), missing.toString());
        JsonObject past = f.call("notes.set", set(f, 0, null, note(3.5, 50, 90, 1)));
        assertTrue(past.get("message").getAsString().contains("past the clip loop end 4"), past.toString());
        assertEquals(0, f.writes);
    }

    @Test
    void storedTimesInMessagesAreRoundedToSevenDecimals() {
        LauncherFake f = riff();
        f.slots[0].length = 4.3;
        JsonObject past = f.call("notes.set", set(f, 0, null, note(4.296875, 50, 90, .1)));
        assertTrue(
                past.get("message")
                        .getAsString()
                        .contains("notes[0] ends at beat 4.3968754, past the clip loop end 4.3000002: shorten it to"
                                + " duration <= 0.0031252"),
                past.toString());
    }

    @Test
    void onsetsOffThePublicGridAreRefusedBeforeAnythingIsSelected() {
        LauncherFake f = riff();
        HostOperation op = f.startAndDrain("notes.set", set(f, 0, null, note(.3, 60, 90, .25)));
        RpcException error = assertRpcError("native_unavailable", op);
        assertTrue(
                error.getMessage().contains("1/128-beat grid, and these are not on it: notes[0] beat 0.3."),
                error.getMessage());
        assertFalse(op.dispatched());
    }

    @Test
    void aWriteThatDoesNotReadBackIsUnknown() {
        LauncherFake f = riff();
        f.dropPublicWrites = true;
        JsonObject out = f.call("notes.set", set(f, 0, null, note(3, 48, 90, .5)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertEquals(array(note(3, 48, 90, .5)), out.getAsJsonObject("mismatch").get("missing"));
        assertEquals(1, out.getAsJsonObject("summary").get("inserted").getAsInt());
    }

    @Test
    void anUnlistedNoteThatAppearsInAWrittenWindowIsAReadbackMismatch() {
        LauncherFake f = riff();
        f.strayOnWrite = true;
        JsonObject out = f.call("notes.set", set(f, 0, range(3, 4), note(3, 48, 90, .0078125)));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertEquals(array(), out.getAsJsonObject("mismatch").get("missing"));
        assertEquals(
                array(note(3.0078125, 48, 50, .0078125)),
                out.getAsJsonObject("mismatch").get("unexpected"));
    }

    // ---- notes sustaining into a write from before the beats it reads ----

    /** The outcome and message of a write on a clip of {@code length} beats holding {@code existing}. */
    static JsonObject sustain(double length, JsonObject[] existing, Object range, JsonObject... notes) {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.slots[0].length = length;
        for (JsonObject n : existing)
            f.put(
                    0,
                    n.has("channel") ? n.get("channel").getAsInt() : 0,
                    n.get("beat").getAsDouble(),
                    n.get("pitch").getAsInt(),
                    n.get("velocity").getAsInt(),
                    n.get("duration").getAsDouble());
        JsonObject out = f.call("notes.set", set(f, 0, range, notes));
        if (!out.get("outcome").getAsString().equals("applied")) assertEquals(0, f.writes, out.toString());
        return out;
    }

    static void refused(JsonObject out, String message) {
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("invalid_params", out.get("reason").getAsString(), out.toString());
        assertTrue(out.get("message").getAsString().contains(message), out.toString());
    }

    @Test
    void aNoteFromBeforeTheBeatsReadIsFoundByItsOnsetAndBlocksAnOverlappingWrite() {
        JsonObject[] whole = {note(1.5, 52, 83, 1)};
        refused(
                sustain(4, whole, range(2, 3), note(2, 52, 90, .25)),
                "notes[0] starts at beat 2 while the note at about beat 1.5 on pitch 52 sustains to about beat 2.5: include beat 1.5"
                        + " in range");
        JsonObject[] midCell = {note(.5, 54, 83, .504)};
        refused(
                sustain(4, midCell, range(1, 2), note(1, 54, 90, .25)),
                "notes[0] starts at beat 1 while the note at about beat 0.5 on pitch 54 sustains to about beat 1.0039997:"
                        + " include beat 0.5 in range");
        JsonObject[] upsert = {note(0, 56, 70, 2)};
        refused(
                sustain(4, upsert, null, note(1, 56, 90, .25)),
                "notes[0] starts at beat 1 while the note at about beat 0 on pitch 56 sustains to about beat 2: list that note with"
                        + " duration <= about 1");
        JsonObject[] p1 = {note(1.9, 52, 83, 1)};
        refused(sustain(4, p1, range(2, 3), note(2.5, 52, 90, .25)), "the note at about beat 1.8984375 on pitch 52");
        JsonObject[] far = {note(0, 60, 90, 6)};
        refused(
                sustain(8, far, range(5, 6), note(5, 60, 90, .25)),
                "the note at about beat 0 on pitch 60 sustains to about beat 6");
    }

    @Test
    void aNoteWhoseOnsetSitsUnderAnEarlierSustainIsStillFound() {
        JsonObject[] p2 = {note(.5, 52, 83, 1), note(1.75, 52, 83, 1)};
        refused(sustain(4, p2, range(2, 3), note(2, 52, 90, .25)), "the note at about beat 1.75 on pitch 52");
    }

    @Test
    void aNoteWhoseOnsetSitsUnderAnEarlierSustainIsStillFoundOnAnotherChannel() {
        JsonObject[] p3 = {note(.5, 52, 83, 1, 1), note(1.75, 52, 83, 1, 1)};
        refused(sustain(4, p3, range(2, 3), note(2, 52, 90, .25, 1)), "the note at about beat 1.75 on pitch 52");
    }

    @Test
    void aNoteThatEndsByTheWrittenOnsetOrSitsOnAnotherRowDoesNotBlockIt() {
        JsonObject[] endsAtStart = {note(1, 52, 83, 1)};
        assertEquals(
                "applied",
                sustain(4, endsAtStart, range(2, 3), note(2, 52, 90, .25))
                        .get("outcome")
                        .getAsString(),
                "a note ending exactly at range.start");
        JsonObject[] shortBefore = {note(1, 56, 83, .25)};
        assertEquals(
                "applied",
                sustain(4, shortBefore, null, note(1.25, 56, 90, .25))
                        .get("outcome")
                        .getAsString(),
                "a note ending at the written onset in the same beat");
        JsonObject[] otherChannel = {note(1, 50, 83, 2, 1)};
        assertEquals(
                "applied",
                sustain(4, otherChannel, range(2, 3), note(2, 50, 90, .25))
                        .get("outcome")
                        .getAsString(),
                "the same pitch on another channel");
        refused(
                sustain(4, otherChannel, range(2, 3), note(2.5, 50, 90, .25, 1)),
                "the note at about beat 1 on pitch 50 sustains to about beat 3");
    }

    @Test
    void aLookbackTheDeadlineCannotCoverWritesNothing() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.slots[0].length = 64;
        f.put(0, 0, 0, 60, 90, 1);
        HostOperation op = f.start(
                new HostOperation(f.tasks.after(5000)), "notes.set", set(f, 0, range(60, 61), note(60, 60, 90, 1)));
        f.drain(op);
        String message = assertUnknown("deadline", op).get("message").getAsString();
        assertTrue(message.contains("60 beat windows this write reads first (up to beat 60"), message);
        assertTrue(message.endsWith("Nothing was written: raise timeoutMs (at most 60000)."), message);
        assertEquals(0, f.writes);
        assertEquals(
                "applied",
                f.startAndDrain(long_(f), "notes.set", set(f, 0, range(60, 61), note(60, 60, 90, 1)))
                        .result
                        .join()
                        .get("outcome")
                        .getAsString(),
                "with time for every beat from 0 the write goes ahead");
    }

    @Test
    void aWriteWhoseReadRunsOutOfTimeWritesNothing() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.slots[0].length = 64;
        HostOperation op = f.start(
                new HostOperation(f.tasks.after(1200)), "notes.set", set(f, 0, range(0, 64), note(0, 60, 90, 1)));
        f.drain(op);
        assertTrue(assertUnknown("deadline", op).get("message").getAsString().contains("Nothing was written"));
        assertEquals(0, f.writes);
    }

    @Test
    void aSpanBeyondOneWindowIsWrittenWindowByWindow() {
        LauncherFake f = new LauncherFake();
        clipAt(f, 0);
        f.slots[0].length = 64;
        JsonObject out = f.startAndDrain(
                        long_(f), "notes.set", set(f, 0, null, note(0, 60, 90, 1), note(48, 60, 90, 1)))
                .result
                .join();
        assertEquals("applied", out.get("outcome").getAsString());
        assertNotNull(f.at(0, 0, 48, 60));
        assertEquals(2, f.clipNotes(0).size());
    }

    // ---- guards ----

    @Test
    void theCursorLeaseIsHeldWhileThePublicPathRuns() {
        LauncherFake f = riff();
        HostOperation first = f.start("notes.get", target(f, 0));
        assertTrue(f.services.selection.held());
        assertRpcError("busy", f.start("notes.get", target(f, 0)));
        f.drain(first);
        assertFalse(f.services.selection.held(), "the lease is released with the operation");
    }

    @Test
    void aTrackChangeAfterSelectingIsUnknownAndWritesNothing() {
        LauncherFake f = riff();
        HostOperation op = f.start("notes.set", set(f, 0, null, note(3, 48, 90, .5)));
        f.trackId = "22222222-2222-2222-2222-222222222222";
        f.drain(op);
        assertEquals("unknown", op.result.join().get("outcome").getAsString());
        assertEquals(0, f.writes);
    }

    @Test
    void unreadableGridsFailClosed() {
        LauncherFake f = riff();
        f.unreadableFromStep = 0;
        assertUnknown("not_ready", f.startAndDrain("notes.get", target(f, 0)));
        assertUnknown("not_ready", f.startAndDrain("notes.set", set(f, 0, null, note(3, 48, 90, .5))));
        assertEquals(0, f.writes);
    }

    @Test
    void anEmptyOrMissingSlotIsNotFoundBeforeAnythingIsSelected() {
        LauncherFake f = new LauncherFake();
        f.scenes = 40;
        HostOperation empty = f.startAndDrain("notes.get", target(f, 5));
        assertRpcError("target_not_found", empty);
        assertFalse(empty.dispatched());
        JsonObject beyond = new JsonObject();
        beyond.add("target", Refs.launcherClip(f.track(), Refs.scene(50, null), "Riff"));
        beyond.add("notes", array(note(0, 60, 1, .25)));
        assertRpcError("target_not_found", f.startAndDrain("notes.set", beyond));
        assertEquals(0, f.scrolls, "nothing scrolled for a scene that does not exist");
    }

    private static LauncherFake farScene() {
        LauncherFake f = new LauncherFake();
        f.scenes = 40;
        f.sceneNames[33] = "Drop";
        clipAt(f, 33);
        f.put(33, 0, 1, 61, 100, 1);
        return f;
    }

    @Test
    void aClipBeyondTheFirstSceneWindowIsReadAndWrittenThere() {
        LauncherFake f = farScene();
        JsonObject read = f.call("notes.get", target(f, 33));
        assertEquals(f.clip(33), read.getAsJsonObject("ref"));
        assertEquals(1, read.get("count").getAsInt());
        assertEquals(24, f.bankOffset, "the window showed scene 33 while the clip was read");
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 33, null, note(2, 65, 90, .5)))
                        .get("outcome")
                        .getAsString());
        assertNotNull(f.at(33, 0, 2, 65));
    }

    @Test
    void aStaleSceneNameIsRefusedWithTheCurrentRefBeforeAnythingIsSelected() {
        for (String method : new String[] {"notes.get", "notes.set"}) {
            LauncherFake f = farScene();
            JsonObject p = method.equals("notes.set") ? set(f, 33, null, note(2, 65, 90, .5)) : target(f, 33);
            f.sceneNames[33] = "Break";
            HostOperation op = f.startAndDrain(method, p);
            RpcException error = assertRpcError("target_changed", op);
            assertEquals(
                    "Break",
                    error.current
                            .getAsJsonObject("slot")
                            .getAsJsonObject("scene")
                            .get("name")
                            .getAsString());
            assertFalse(op.dispatched());
            assertEquals(0, f.writes);
        }
    }

    @Test
    void aWriteIsRefusedWhileAMutationIsUnresolvedForThatAbsoluteScene() {
        LauncherFake f = farScene();
        f.slots[33].content = false;
        f.failCreate = true;
        JsonObject create = obj("{\"loop\":{\"length\":4},\"name\":\"Hook\"}");
        create.add("to", f.slot(33));
        assertUnknown("host_refused", f.startAndDrain("clips.insert", create));
        clipAt(f, 33);
        clipAt(f, 3);
        HostOperation refused = f.startAndDrain("notes.set", set(f, 33, null, note(2, 65, 90, .5)));
        RpcException error = assertRpcError("unresolved", refused);
        assertTrue(error.getMessage().contains("scene 33"), error.getMessage());
        assertFalse(refused.dispatched());
        assertEquals(1, f.call("notes.get", target(f, 33)).get("count").getAsInt(), "reads still work");
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 3, null, note(2, 65, 90, .5)))
                        .get("outcome")
                        .getAsString(),
                "another scene of the same track is not held");
    }

    // ---- arranger clips of a list in one native job ----

    private static List<JsonObject> readArranger(LauncherFake f, HostOperation op, JsonObject... clips) {
        List<List<JsonObject>> done = new ArrayList<>();
        f.noteModule.readArranger(op, List.of(clips), done::add);
        for (int i = 0; i < 100 && done.isEmpty(); i++) f.next();
        assertEquals(1, done.size(), "the job answers once");
        return done.get(0);
    }

    @Test
    void everyArrangerClipOfAListIsReadInOneJobWithItsOwnResultOrError() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.arranger.add(8, 4, "Verse").notes.add(Note.canonical(0, 60, 0, 1, 100));
        f.arranger.add(16, 4, "Chorus");
        JsonObject verse = Refs.arrangerClip(f.track(), 8, "Verse");
        JsonObject gone = Refs.arrangerClip(f.track(), 99, "Gone");
        List<JsonObject> read = readArranger(
                f, new HostOperation(f.tasks.after(2000)), verse, Refs.arrangerClip(f.track(), 16, "Chorus"), gone);
        JsonObject first = read.get(0).getAsJsonObject("result");
        assertEquals(verse, first.get("ref"));
        assertEquals(1, first.get("count").getAsInt());
        assertEquals(0, read.get(1).getAsJsonObject("result").get("count").getAsInt());
        assertEquals(
                "target_not_found",
                read.get(2).getAsJsonObject("error").get("reason").getAsString());
        assertEquals(
                1,
                readArranger(f, new HostOperation(f.tasks.after(2000)), verse)
                        .get(0)
                        .getAsJsonObject("result")
                        .get("count")
                        .getAsInt(),
                "the native arranger operation is released with the job");
    }

    @Test
    void aSecondArrangerReadIsRefusedWhileOneIsPending() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.arranger.add(8, 4, "Verse");
        JsonObject verse = Refs.arrangerClip(f.track(), 8, "Verse");
        f.noteModule.readArranger(new HostOperation(f.tasks.after(2000)), List.of(verse), read -> {});
        assertRpcError(
                "busy",
                () -> f.noteModule.readArranger(new HostOperation(f.tasks.after(2000)), List.of(verse), read -> {}));
    }

    @Test
    void aJobThatOutlastsTheDeadlineStillAnswersEveryClipWithTheDeadline() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.arranger.add(8, 4, "Verse");
        f.arranger.readMs = 5000;
        HostOperation parent = new HostOperation(f.tasks.after(2000));
        List<JsonObject> read = readArranger(f, parent, Refs.arrangerClip(f.track(), 8, "Verse"));
        assertEquals(
                "deadline", read.get(0).getAsJsonObject("error").get("reason").getAsString());
        assertFalse(parent.result.isDone(), "the request itself is not failed");
    }
}
