package dev.bitwigagent.launcher;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static dev.bitwigagent.launcher.NoteModuleTest.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.LauncherStructureLock;
import dev.bitwigagent.rpc.RpcServer;
import java.nio.charset.StandardCharsets;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The native note path (exact read, one Undo step) against the in-memory fixture; never native-host evidence. */
public final class NativeNoteWriteTest {

    /** The riff of {@link NoteModuleTest#riff()} with the native binding, plus an off-grid onset only it can see. */
    private static LauncherFake riff() {
        LauncherFake f = LauncherFake.withNativeNotes();
        clipAt(f, 0);
        f.put(0, 0, 0, 60, 100, 1);
        f.put(0, 0, 1, 64, 90, 1);
        f.put(0, 0, .375, 67, 80, .25);
        f.put(0, 2, 2, 36, 110, .5);
        f.put(0, 0, 2.3, 48, 70, .1);
        return f;
    }

    @Test
    void aReadListsEveryNoteExactlyWithoutSelecting() {
        LauncherFake f = riff();
        f.selected = 5;
        JsonObject read = f.call("notes.get", target(f, 0));
        assertTrue(read.get("exact").getAsBoolean());
        assertFalse(read.has("onsetResolution"));
        assertEquals(5, read.get("count").getAsInt());
        assertEquals(obj("{\"start\":0,\"length\":4}"), read.get("loop"));
        JsonArray notes = read.getAsJsonArray("notes");
        assertEquals(2.3, notes.get(4).getAsJsonObject().get("beat").getAsDouble(), 1e-6, "an off-grid onset is exact");
        assertEquals(5, f.selected, "nothing was selected");
        assertFalse(f.services.selection.held(), "the cursor lease is not taken");
        assertEquals(1, f.nativeNotes.reads);
    }

    @Test
    void aReadOfAnyClipWrittenBackIsAlreadyMatchedWithEveryNoteUnchanged() {
        LauncherFake f = riff();
        JsonObject read = f.call("notes.get", target(f, 0));
        JsonObject p = set(f, 0, "all");
        p.add("notes", read.getAsJsonArray("notes"));
        JsonObject echo = f.call("notes.set", p);
        assertEquals("already_matched", echo.get("outcome").getAsString());
        assertEquals("native_readback", echo.get("verification").getAsString());
        assertEquals(
                read.get("count").getAsInt(),
                echo.getAsJsonObject("summary").get("unchanged").getAsInt());
        assertEquals(echo.get("count"), read.get("count"));
        assertEquals("none", echo.get("undo").getAsString());
        assertEquals(0, f.nativeNotes.transactions, "nothing to write opens no transaction");
    }

    @Test
    void aRangeWriteIsOneTransactionReadBackNatively() {
        LauncherFake f = riff();
        JsonObject out = f.call(
                "notes.set",
                set(
                        f,
                        0,
                        obj("{\"start\":0,\"end\":2,\"pitches\":[60,64]}"),
                        note(0, 60, 50, 1),
                        note(1.5, 62, 70, .5)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(obj("{\"inserted\":1,\"updated\":1,\"removed\":1,\"unchanged\":0}"), out.get("summary"));
        assertEquals("one_step", out.get("undo").getAsString());
        assertTrue(out.get("exact").getAsBoolean());
        assertEquals(5, out.get("count").getAsInt());
        assertEquals(1, f.nativeNotes.transactions);
        assertNull(f.at(0, 0, 1, 64), "the unlisted note in the range is removed");
        assertNotNull(f.at(0, 0, .375, 67), "pitch 67 lies outside range.pitches");
        assertEquals(0, f.writes, "no public setter");
        assertFalse(f.services.holds.held(LauncherStructureLock.MUTATION), "a write read back as planned is released");
    }

    @Test
    void anUpsertNeverRemovesAndOmittedFieldsKeepTheirValues() {
        LauncherFake f = riff();
        JsonObject longer = obj("{\"beat\":2.3,\"pitch\":48,\"duration\":0.5}");
        JsonObject out = f.call("notes.set", set(f, 0, null, longer));
        assertEquals(obj("{\"inserted\":0,\"updated\":1,\"removed\":0,\"unchanged\":0}"), out.get("summary"));
        assertEquals(70, f.at(0, 0, 2.3, 48).velocity);
        assertEquals(.5, f.at(0, 0, 2.3, 48).duration, 1e-6);
        assertEquals(5, f.clipNotes(0).size());
    }

    @Test
    void aRefusalInThePlanWritesNothingAndIsAnError() {
        LauncherFake f = riff();
        HostOperation op = f.startAndDrain("notes.set", set(f, 0, null, note(.5, 60, 90, .25)));
        String message = assertRpcError("invalid_params", op).getMessage();
        assertTrue(message.contains("sustains to beat 1: list that note with duration <= 0.5"), message);
        assertFalse(op.dispatched());
        assertEquals(0, f.nativeNotes.transactions);
        HostOperation into = f.startAndDrain("notes.set", set(f, 0, null, note(1.5, 64, 90, 1)));
        assertTrue(assertRpcError("invalid_params", into).getMessage().contains("sustains to beat 2"), "overlap check");
        assertRpcError("invalid_params", f.startAndDrain("notes.set", set(f, 0, null, note(.875, 64, 90, .25))));
    }

    @Test
    void aWriteThatFailsInsideTheTransactionIsUnknown() {
        LauncherFake f = riff();
        f.nativeNotes.failAfterDispatch = true;
        HostOperation op = f.startAndDrain("notes.set", set(f, 0, null, note(3, 50, 90, .5)));
        assertTrue(op.dispatched());
        assertEquals("unknown", op.result.join().get("outcome").getAsString());
        assertEquals(1, f.nativeNotes.transactions);
        assertTrue(f.services.holds.held(LauncherStructureLock.MUTATION), "a possibly partial write holds the slot");
        assertRpcError("unresolved", f.startAndDrain("notes.set", set(f, 0, null, note(3.5, 50, 90, .25))));
    }

    @Test
    void aWriteThatDoesNotReadBackIsUnknownAndNamesTheDifference() {
        LauncherFake f = riff();
        f.nativeNotes.drop = true;
        JsonObject out = f.call("notes.set", set(f, 0, null, note(3, 50, 90, .5)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertFalse(out.has("verification"));
        assertEquals(array(note(3, 50, 90, .5)), out.getAsJsonObject("mismatch").get("missing"));
        assertEquals(new JsonArray(), out.getAsJsonObject("mismatch").get("unexpected"));
        assertTrue(out.has("next"), "inspect, then ack the hold");
        assertTrue(f.services.holds.held(LauncherStructureLock.MUTATION));
    }

    @Test
    void aMovedTargetIsRefusedBeforeTheWrite() {
        LauncherFake f = riff();
        f.nativeNotes.rename = "Other";
        HostOperation op = f.startAndDrain("notes.set", set(f, 0, null, note(3, 50, 90, .5)));
        assertRpcError("target_changed", op);
        assertFalse(op.dispatched());
        assertRpcError("target_changed", f.startAndDrain("notes.get", target(f, 0)));
    }

    @Test
    void theLargestReadThatFitsOneResponseIsWrittenBackInOneRequest() {
        LauncherFake f = LauncherFake.withNativeNotes();
        clipAt(f, 0);
        f.slots[0].length = 4096;
        int count = NoteModule.NOTE_LIMIT;
        for (int i = 0; i < count; i++) f.put(0, (i / 128) % 16, (i / 2048) * 2 + .001, i % 128, 1 + i % 127, 1.75);
        JsonObject read = f.call("notes.get", target(f, 0));
        assertTrue(read.get("complete").getAsBoolean());
        assertEquals(count, read.getAsJsonArray("notes").size());
        assertTrue(read.toString().getBytes(StandardCharsets.UTF_8).length < RpcServer.MAX_MESSAGE_BYTES);
        JsonObject p = set(f, 0, "all");
        p.add("notes", read.getAsJsonArray("notes"));
        assertTrue(
                p.toString().getBytes(StandardCharsets.UTF_8).length < RpcServer.MAX_MESSAGE_BYTES,
                "the set request fits the same cap");
        assertEquals("already_matched", f.call("notes.set", p).get("outcome").getAsString());
        f.put(0, 0, 4095, 0, 1, 1);
        JsonObject more = f.call("notes.get", target(f, 0));
        assertFalse(more.get("complete").getAsBoolean(), "past the cap the read says it is incomplete");
        assertEquals(count + 1, more.get("count").getAsInt());
    }

    @Test
    void aClipInsertWithNotesIsOneNativeStepReadBackNatively() {
        LauncherFake f = LauncherFake.withNativeNotes();
        JsonObject out = f.call(
                "clips.insert",
                params(
                        "to",
                        f.slot(0),
                        "loop",
                        obj("{\"length\":8}"),
                        "name",
                        "Lead",
                        "notes",
                        array(note(0, 60, 100, .5), note(1.1, 64, 90, .5, 3))));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("one_step", out.get("undo").getAsString());
        JsonObject write = out.getAsJsonObject("noteWrite");
        assertEquals("applied", write.get("outcome").getAsString());
        assertEquals("native_readback", write.get("verification").getAsString());
        assertEquals(obj("{\"inserted\":2,\"updated\":0,\"removed\":0,\"unchanged\":0}"), write.get("summary"));
        assertEquals(1, f.nativeNotes.creates);
        assertEquals(0, f.creates + f.nameWrites + f.stopWrites + f.writes, "no public setter");
        assertNotNull(f.at(0, 3, 1.1, 64), "per-note channel and off-grid onsets are written");
        assertFalse(f.services.holds.held(LauncherStructureLock.MUTATION), "the create is resolved");
    }

    @Test
    void aClipInsertWhoseNotesDoNotReadBackReportsIt() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.nativeNotes.drop = true;
        JsonObject out = f.call(
                "clips.insert",
                params(
                        "to",
                        f.slot(0),
                        "loop",
                        obj("{\"length\":4}"),
                        "name",
                        "Lead",
                        "notes",
                        array(note(0, 60, 9, 1))));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals(
                "readback_mismatch",
                out.getAsJsonObject("noteWrite").get("reason").getAsString());
    }

    @Test
    void aClipInsertRefusedNativelyIsAnError() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.nativeNotes.occupied = true;
        HostOperation op =
                f.startAndDrain("clips.insert", params("to", f.slot(0), "loop", obj("{\"length\":4}"), "name", "Lead"));
        assertRpcError("target_exists", op);
        assertFalse(op.dispatched());
    }

    @Test
    void anUnobservedNativeCreateIsUnknownWithItsNotesUnread() {
        LauncherFake f = LauncherFake.withNativeNotes();
        f.emitCreateContent = false;
        JsonObject out = f.call(
                "clips.insert",
                params(
                        "to",
                        f.slot(0),
                        "loop",
                        obj("{\"length\":4}"),
                        "name",
                        "Lead",
                        "notes",
                        array(note(0, 60, 9, 1))));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("not_read_back", out.get("noteWrite").getAsString());
    }

    /** Every operator and an expression on an existing note and on a new one, as one write. */
    private static final String FEATURES = "\"chance\":0.85,\"velocitySpread\":0.2,\"releaseVelocity\":64,"
            + "\"repeat\":{\"count\":-2,\"curve\":0.3,\"velocityEnd\":-0.4,\"velocityCurve\":0.0},"
            + "\"recurrence\":{\"length\":4,\"mask\":[false,false,false,true]},\"occurrence\":\"fill\","
            + "\"muted\":true,\"transpose\":12.0,\"pan\":-0.5";

    @Test
    void operatorsAndExpressionsAreWrittenInTheSameStepAndReadBack() {
        LauncherFake f = riff();
        JsonObject existing = obj("{\"beat\":1,\"pitch\":64," + FEATURES + "}");
        JsonObject fresh = obj("{\"beat\":3,\"pitch\":50,\"velocity\":90,\"duration\":0.5," + FEATURES + "}");
        JsonObject out = f.call("notes.set", set(f, 0, null, existing, fresh));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals("one_step", out.get("undo").getAsString());
        assertEquals(obj("{\"inserted\":1,\"updated\":1,\"removed\":0,\"unchanged\":0}"), out.get("summary"));
        assertEquals(1, f.nativeNotes.transactions);
        JsonObject read = f.call("notes.get", target(f, 0));
        JsonObject updated = obj("{\"beat\":1.0,\"pitch\":64,\"velocity\":90,\"duration\":1.0," + FEATURES + "}");
        assertTrue(read.getAsJsonArray("notes").contains(updated), read.toString());
        assertEquals(90, f.at(0, 0, 1, 64).velocity, "omitted velocity is kept");
        assertFalse(read.has("unreadFields"), "the native path reads every field");
        JsonObject again = f.call("notes.set", set(f, 0, null, existing, fresh));
        assertEquals("already_matched", again.get("outcome").getAsString(), "a replay converges");
        JsonObject off = obj("{\"beat\":1,\"pitch\":64,\"chance\":null,\"repeat\":null,\"transpose\":null}");
        f.call("notes.set", set(f, 0, null, off));
        NoteFeatures after = f.at(0, 0, 1, 64).features;
        assertNull(after.chance);
        assertNull(after.repeat);
        assertEquals(0f, after.expression(NoteFeatures.Expression.TRANSPOSE));
        assertNotNull(after.recurrence, "an omitted operator stays on");
        assertEquals(-0.5f, after.expression(NoteFeatures.Expression.PAN));
    }

    @Test
    void turningRepeatsOnWithoutACountIsRefusedBeforeTheWrite() {
        LauncherFake f = riff();
        HostOperation op = f.startAndDrain(
                "notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"repeat\":{\"curve\":0.5}}")));
        String message = assertRpcError("invalid_params", op).getMessage();
        assertTrue(message.contains("notes[0] repeat is off on this note: give repeat.count to turn it on"), message);
        assertEquals(0, f.nativeNotes.transactions);
        HostOperation insert = f.startAndDrain(
                "clips.insert",
                params(
                        "to",
                        f.slot(1),
                        "loop",
                        obj("{\"length\":4}"),
                        "name",
                        "Lead",
                        "notes",
                        array(obj("{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1,\"repeat\":{}}"))));
        assertRpcError("invalid_params", insert);
        assertEquals(0, f.nativeNotes.creates);
    }

    @Test
    void aClipInsertCarriesTheNotesOperators() {
        LauncherFake f = LauncherFake.withNativeNotes();
        JsonObject n = obj("{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1," + FEATURES + "}");
        JsonObject out = f.call(
                "clips.insert",
                params("to", f.slot(0), "loop", obj("{\"length\":4}"), "name", "Lead", "notes", array(n)));
        assertEquals("applied", out.getAsJsonObject("noteWrite").get("outcome").getAsString());
        assertEquals(Float.valueOf(0.85f), f.at(0, 0, 0, 60).features.chance);
    }

    @Test
    void aFeatureGroupThatDoesNotBindIsUnreadAndRefusedWhilePlainNotesStayNative() {
        LauncherFake f = riff();
        f.nativeNotes.unread = NoteFeatures.EXPRESSION_KEYS;
        JsonObject read = f.call("notes.get", target(f, 0));
        assertTrue(read.get("exact").getAsBoolean());
        assertEquals(new com.google.gson.Gson().toJsonTree(NoteFeatures.EXPRESSION_KEYS), read.get("unreadFields"));
        HostOperation op = f.startAndDrain("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"pan\":null}")));
        String message = assertRpcError("native_unavailable", op).getMessage();
        assertTrue(message.contains("cannot read or write these fields: pan"), message);
        assertEquals(0, f.nativeNotes.transactions);
        JsonObject chance = f.call("notes.set", set(f, 0, null, obj("{\"beat\":1,\"pitch\":64,\"chance\":0.5}")));
        assertEquals("one_step", chance.get("undo").getAsString(), "operators bind on their own");
        JsonObject plain = f.call("notes.set", set(f, 0, null, note(3, 50, 90, .5)));
        assertEquals("native_readback", plain.get("verification").getAsString());
        HostOperation insert = f.startAndDrain(
                "clips.insert",
                params(
                        "to",
                        f.slot(1),
                        "loop",
                        obj("{\"length\":4}"),
                        "name",
                        "Lead",
                        "notes",
                        array(obj("{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1,\"gain\":1}"))));
        assertRpcError("native_unavailable", insert);
        assertEquals(0, f.nativeNotes.creates);
    }

    /** A riff whose note at beat 1 has chance 0.7, pan 0.3 and a repeat with curve 0.5. */
    private static LauncherFake withFeatures() {
        LauncherFake f = riff();
        f.call(
                "notes.set",
                set(
                        f,
                        0,
                        null,
                        obj("{\"beat\":1,\"pitch\":64,\"chance\":0.7,\"pan\":0.3,"
                                + "\"repeat\":{\"count\":2,\"curve\":0.5}}")));
        return f;
    }

    @Test
    void underARangeAListedNoteIsTheWholeNoteAndWithoutOneAPatch() {
        LauncherFake f = withFeatures();
        JsonObject plain = obj("{\"beat\":1,\"pitch\":64,\"velocity\":90,\"duration\":1}");
        JsonObject patch = f.call("notes.set", set(f, 0, null, plain));
        assertEquals("already_matched", patch.get("outcome").getAsString(), "without range omitted features stay");
        JsonObject whole = f.call("notes.set", set(f, 0, range(1, 2), plain));
        assertEquals("applied", whole.get("outcome").getAsString(), whole.toString());
        assertEquals(obj("{\"inserted\":0,\"updated\":1,\"removed\":0,\"unchanged\":0}"), whole.get("summary"));
        assertEquals(NoteFeatures.NONE, f.at(0, 0, 1, 64).features, "with range unnamed features are default");
        assertEquals(
                "already_matched",
                f.call("notes.set", set(f, 0, range(1, 2), plain))
                        .get("outcome")
                        .getAsString());
    }

    @Test
    void underARangeNullIsTheSameAsOmittedAndRepeatMembersStartAtZero() {
        LauncherFake f = withFeatures();
        f.call("notes.set", set(f, 0, range(1, 2), obj("{\"beat\":1,\"pitch\":64,\"chance\":null,\"pan\":0.3}")));
        NoteFeatures nulled = f.at(0, 0, 1, 64).features;
        LauncherFake g = withFeatures();
        g.call("notes.set", set(g, 0, range(1, 2), obj("{\"beat\":1,\"pitch\":64,\"pan\":0.3}")));
        assertEquals(nulled, g.at(0, 0, 1, 64).features);
        assertNull(nulled.chance);
        assertNull(nulled.repeat);
        LauncherFake h = withFeatures();
        h.call("notes.set", set(h, 0, range(1, 2), obj("{\"beat\":1,\"pitch\":64,\"repeat\":{\"count\":3}}")));
        assertEquals(new NoteFeatures.Repeat(3, 0, 0, 0), h.at(0, 0, 1, 64).features.repeat, "not the old curve 0.5");
        HostOperation op = h.startAndDrain(
                "notes.set", set(h, 0, range(1, 2), obj("{\"beat\":1,\"pitch\":64,\"repeat\":{\"curve\":0.5}}")));
        String message = assertRpcError("invalid_params", op).getMessage();
        assertTrue(message.contains("notes[0] repeat is off on this note: give repeat.count to turn it on"), message);
        assertFalse(op.dispatched());
    }

    @Test
    void theMismatchListsAreCappedAndAgreeingContentHasNone() {
        List<Note> one = List.of(Note.canonical(0, 60, 0, 1, 100));
        assertNull(NoteModule.mismatch(one, List.of(Note.canonical(0, 60, 0, 1, 100))));
        List<Note> many = new java.util.ArrayList<>();
        for (int i = 0; i < 40; i++) many.add(Note.canonical(0, i, 0, 1, 100));
        JsonObject m = NoteModule.mismatch(many, List.of());
        assertEquals(16, m.getAsJsonArray("missing").size());
        assertNotNull(NoteModule.mismatch(List.of(one.get(0), one.get(0)), one), "a duplicate read back is a mismatch");
    }

    private static JsonObject update(LauncherFake f, Object range, String update) {
        JsonObject p = target(f, 0);
        p.add("range", toJson(range));
        p.add("update", obj(update));
        return p;
    }

    @Test
    void anUpdateScalesVelocitiesOfTheRangeOnlyInOneTransaction() {
        LauncherFake f = riff();
        JsonObject out = f.call("notes.set", update(f, range(0, 2), "{\"velocityScale\":0.5,\"velocityAdd\":3}"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(
                obj("{\"inserted\":0,\"updated\":3,\"removed\":0,\"unchanged\":0,\"matched\":3}"), out.get("summary"));
        assertEquals("one_step", out.get("undo").getAsString());
        assertEquals(1, f.nativeNotes.transactions);
        assertEquals(53, f.at(0, 0, 0, 60).velocity);
        assertEquals(48, f.at(0, 0, 1, 64).velocity);
        assertEquals(43, f.at(0, 0, .375, 67).velocity);
        assertEquals(110, f.at(0, 2, 2, 36).velocity, "outside the range");
        assertEquals(70, f.at(0, 0, 2.3, 48).velocity, "outside the range");
        assertEquals(1, f.at(0, 0, 0, 60).duration, 1e-6, "other fields stay");
    }

    @Test
    void anUpdateClampsVelocityAndSetsOperators() {
        LauncherFake f = riff();
        f.call("notes.set", update(f, "all", "{\"velocityScale\":16,\"chance\":0.5,\"muted\":true}"));
        assertEquals(127, f.at(0, 0, 0, 60).velocity);
        assertEquals(Float.valueOf(0.5f), f.at(0, 0, 0, 60).features.chance);
        f.call("notes.set", update(f, "all", "{\"velocity\":1,\"chance\":null}"));
        f.call("notes.set", update(f, range(0, .2), "{\"velocity\":40,\"velocityScale\":2,\"velocityAdd\":-10}"));
        assertEquals(70, f.at(0, 0, 0, 60).velocity, "set, then scale, then add");
        assertEquals(1, f.at(0, 0, 1, 64).velocity);
        assertNull(f.at(0, 0, 1, 64).features.chance);
        assertTrue(f.at(0, 0, 1, 64).features.muted, "operators the update does not name stay");
    }

    @Test
    void anUpdateTransposesAndMovesNotesThroughOccupiedPitches() {
        LauncherFake f = LauncherFake.withNativeNotes();
        clipAt(f, 0);
        f.put(0, 0, 0, 60, 100, 1);
        f.put(0, 0, 0, 72, 90, 1);
        f.put(0, 0, 2, 30, 80, 1);
        JsonObject out = f.call("notes.set", update(f, range(0, 1), "{\"pitchShift\":12}"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertNull(f.at(0, 0, 0, 60));
        assertEquals(100, f.at(0, 0, 0, 72).velocity);
        assertEquals(90, f.at(0, 0, 0, 84).velocity);
        assertEquals(3, f.clipNotes(0).size());
        assertNotNull(f.at(0, 0, 2, 30));
    }

    @Test
    void anUpdateThatMatchesNothingOrChangesNothingIsAlreadyMatched() {
        LauncherFake f = riff();
        JsonObject none = f.call("notes.set", update(f, range(3, 4), "{\"velocity\":5}"));
        assertEquals("already_matched", none.get("outcome").getAsString());
        assertEquals(0, none.getAsJsonObject("summary").get("matched").getAsInt());
        JsonObject same = f.call("notes.set", update(f, range(0, .2), "{\"velocity\":100,\"pitchShift\":0}"));
        assertEquals("already_matched", same.get("outcome").getAsString());
        assertEquals(0, f.nativeNotes.transactions);
    }

    @Test
    void anUpdateThatCannotBeAppliedIsRefusedTogetherAndWritesNothing() {
        LauncherFake f = riff();
        HostOperation out = f.startAndDrain("notes.set", update(f, "all", "{\"pitchShift\":70}"));
        String message = assertRpcError("invalid_params", out).getMessage();
        assertTrue(message.contains("would move to pitch 130"), message);
        LauncherFake pair = LauncherFake.withNativeNotes();
        clipAt(pair, 0);
        pair.put(0, 0, 0, 60, 100, 1);
        pair.put(0, 0, 0, 64, 100, 1);
        HostOperation clash = pair.startAndDrain(
                "notes.set", update(pair, obj("{\"start\":0,\"end\":4,\"pitches\":[60,60]}"), "{\"pitchShift\":4}"));
        assertTrue(assertRpcError("invalid_params", clash)
                .getMessage()
                .contains("land on the note outside the range at pitch 64"));
        HostOperation repeat = f.startAndDrain("notes.set", update(f, "all", "{\"repeat\":{\"curve\":1}}"));
        assertTrue(assertRpcError("invalid_params", repeat).getMessage().contains("repeat is off"));
        assertEquals(0, f.nativeNotes.transactions);
        LauncherFake g = LauncherFake.withNativeNotes();
        clipAt(g, 0);
        g.put(0, 0, 0, 60, 100, 2);
        g.put(0, 0, 1, 64, 100, 1);
        HostOperation sustain =
                g.startAndDrain("notes.set", update(g, obj("{\"start\":1,\"end\":2}"), "{\"pitchShift\":-4}"));
        assertTrue(assertRpcError("invalid_params", sustain).getMessage().contains("sustain into"));
        assertEquals(0, g.nativeNotes.transactions);
    }

    @Test
    void anUpdateIsShapedByItsRequestRulesAndNeedsTheNativeBinding() {
        LauncherFake f = riff();
        JsonObject both = update(f, "all", "{\"velocity\":5}");
        both.add("notes", array(note(0, 60, 100, 1)));
        NoteModuleTest.invalid(f, "notes.set", both);
        JsonObject noRange = target(f, 0);
        noRange.add("update", obj("{\"velocity\":5}"));
        NoteModuleTest.invalid(f, "notes.set", noRange);
        NoteModuleTest.invalid(f, "notes.set", update(f, "all", "{}"));
        LauncherFake plain = NoteModuleTest.riff();
        HostOperation op = plain.startAndDrain("notes.set", update(plain, "all", "{\"velocity\":5}"));
        assertRpcError("native_unavailable", op);
        assertEquals(0, plain.writes);
    }

    @Test
    void aVelocityUpdateIgnoresPreExistingOverlap() {
        LauncherFake f = LauncherFake.withNativeNotes();
        clipAt(f, 0);
        f.put(0, 0, 0, 60, 100, 2);
        f.put(0, 0, 1, 60, 80, 1);
        JsonObject out = f.call("notes.set", update(f, "all", "{\"velocityScale\":0.5}"));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(50, f.at(0, 0, 0, 60).velocity);
        assertEquals(40, f.at(0, 0, 1, 60).velocity);
        LauncherFake g = LauncherFake.withNativeNotes();
        clipAt(g, 0);
        g.put(0, 0, 0, 60, 100, 2);
        g.put(0, 0, 1, 60, 80, 1);
        g.put(0, 0, 3, 72, 80, 1);
        HostOperation shifted =
                g.startAndDrain("notes.set", update(g, obj("{\"start\":3,\"end\":4}"), "{\"pitchShift\":-12}"));
        assertEquals("applied", shifted.result.join().get("outcome").getAsString());
    }

    @Test
    void observedNotesSharingAKeyRefuseTheWholeUpdate() {
        List<Note> observed = List.of(Note.canonical(0, 60, 0, 1, 100), Note.canonical(0, 60, 0, 2, 90));
        NotePlan plan = new NotePlan(List.of(), NoteRange.ALL, true, new NotePlan.Update(obj("{\"velocity\":50}")));
        RpcException e = assertThrows(RpcException.class, () -> plan.plan(observed, Long.MAX_VALUE));
        assertTrue(e.getMessage().contains("two notes at beat 0, pitch 60"), e.getMessage());
        assertNull(plan.change);
    }

    @Test
    void concurrentNativeNotesSetOnSameSlotIsRefusedBeforeEnqueueAndRespectsHold() {
        LauncherFake f = riff();
        clipAt(f, 1);
        f.nativeNotes.failAfterDispatch = true;
        f.nativeNotes.defer = true;
        // First notes.set enters the slot, reserves it, and queues native work (not yet run).
        HostOperation first = f.start("notes.set", set(f, 0, null, note(3, 50, 90, .5)));
        assertFalse(first.result.isDone());
        assertEquals(0, f.nativeNotes.transactions, "native work has not executed yet");
        assertEquals(1, f.nativeNotes.queued.size());
        // Second notes.set on the SAME slot must be refused immediately with busy rather than queuing past holds.
        HostOperation second = f.start("notes.set", set(f, 0, null, note(3.5, 50, 90, .25)));
        assertRpcError("busy", second);
        assertFalse(second.dispatched());
        assertEquals(1, f.nativeNotes.queued.size(), "second notes.set was never enqueued");
        // A different slot on the same track is NOT blocked by slot 0's reservation.
        HostOperation otherSlot = f.start("notes.set", set(f, 1, null, note(0, 60, 90, .5)));
        assertEquals(2, f.nativeNotes.queued.size());
        // Run first queued native job (fails after dispatch -> promotes reservation to unresolved hold).
        f.nativeNotes.queued.poll().run();
        f.drain(first);
        assertEquals("unknown", first.result.join().get("outcome").getAsString());
        assertTrue(f.services.holds.held(LauncherStructureLock.MUTATION));
        // Run otherSlot's queued native job with failAfterDispatch off -> succeeds cleanly.
        f.nativeNotes.failAfterDispatch = false;
        f.nativeNotes.defer = false;
        f.nativeNotes.runQueued();
        f.drain(otherSlot);
        assertEquals("applied", otherSlot.result.join().get("outcome").getAsString());
        // Slot 0 remains held and rejects further notes.set with unresolved.
        assertRpcError("unresolved", f.startAndDrain("notes.set", set(f, 0, null, note(3.5, 50, 90, .25))));
        // Acking the hold releases slot 0; a pre-dispatch failure or already_matched releases its reservation cleanly.
        f.services.holds.list().forEach(h -> f.services.holds.ack(h.id));
        assertRpcError("invalid_params", f.startAndDrain("notes.set", set(f, 0, null, note(.5, 60, 90, .25))));
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 0, null, note(3.5, 50, 90, .25)))
                        .get("outcome")
                        .getAsString());
        assertEquals(
                "already_matched",
                f.call("notes.set", set(f, 0, null, note(3.5, 50, 90, .25)))
                        .get("outcome")
                        .getAsString());
        assertEquals(
                "applied",
                f.call("notes.set", set(f, 0, null, note(3.5, 50, 80, .25)))
                        .get("outcome")
                        .getAsString());
    }

    @Test
    void mismatchTracksDuplicateNoteMultiplicities() {
        Note a = Note.canonical(0, 60, 0, 1, 100);
        Note b = Note.canonical(0, 64, 1, 1, 90);
        assertNull(NoteModule.mismatch(List.of(a, a, b), List.of(b, a, a)));
        JsonObject diff = NoteModule.mismatch(List.of(a, a, b), List.of(a, b, b));
        assertNotNull(diff, "[A, A, B] vs [A, B, B] must not pass as matching");
        assertEquals(1, diff.getAsJsonArray("missing").size());
        assertEquals(
                60,
                diff.getAsJsonArray("missing")
                        .get(0)
                        .getAsJsonObject()
                        .get("pitch")
                        .getAsInt());
        assertEquals(1, diff.getAsJsonArray("unexpected").size());
        assertEquals(
                64,
                diff.getAsJsonArray("unexpected")
                        .get(0)
                        .getAsJsonObject()
                        .get("pitch")
                        .getAsInt());
    }

    @Test
    void overlapSweepCatchesSustainingNoteBehindShorterNoteForInsertAndPitchShift() {
        // Direct insert: 0..4 sustains behind short 1..1.25, overlapping new note at 2..3.
        LauncherFake direct = LauncherFake.withNativeNotes();
        clipAt(direct, 0);
        direct.put(0, 0, 0, 60, 100, 4);
        direct.put(0, 0, 1, 60, 80, .25);
        HostOperation inserted = direct.startAndDrain("notes.set", set(direct, 0, null, note(2, 60, 90, 1)));
        String message = assertRpcError("invalid_params", inserted).getMessage();
        assertTrue(message.contains("sustains to beat 4"), message);
        assertEquals(0, direct.nativeNotes.transactions);

        // pitchShift into existing pitch holding 0..4 + 1..1.25: moved note at 2..3 overlaps 0..4.
        LauncherFake into = LauncherFake.withNativeNotes();
        clipAt(into, 0);
        into.put(0, 0, 0, 64, 100, 4);
        into.put(0, 0, 1, 64, 80, .25);
        into.put(0, 0, 2, 60, 90, 1);
        HostOperation shiftedInto = into.startAndDrain(
                "notes.set", update(into, obj("{\"start\":2,\"end\":3,\"pitches\":[60,60]}"), "{\"pitchShift\":4}"));
        assertTrue(assertRpcError("invalid_params", shiftedInto).getMessage().contains("sustain into"));
        assertEquals(0, into.nativeNotes.transactions);

        // Symmetric pitchShift: moved 0..4 + moved 1..1.25 onto pitch holding unmoved 2..3.
        LauncherFake over = LauncherFake.withNativeNotes();
        clipAt(over, 0);
        over.put(0, 0, 0, 60, 100, 4);
        over.put(0, 0, 1, 60, 80, .25);
        over.put(0, 0, 2, 64, 90, 1);
        HostOperation shiftedOver = over.startAndDrain(
                "notes.set", update(over, obj("{\"start\":0,\"end\":2,\"pitches\":[60,60]}"), "{\"pitchShift\":4}"));
        assertTrue(assertRpcError("invalid_params", shiftedOver).getMessage().contains("sustain into"));
        assertEquals(0, over.nativeNotes.transactions);
    }

    @Test
    void updateEnforcesClipLoopEndBoundary() {
        LauncherFake pastStart = LauncherFake.withNativeNotes();
        clipAt(pastStart, 0); // loop length 4 -> loopEnd = 4
        pastStart.put(0, 0, 5, 60, 80, 1);
        HostOperation beyond = pastStart.startAndDrain("notes.set", update(pastStart, "all", "{\"velocity\":100}"));
        String msgBeyond = assertRpcError("invalid_params", beyond).getMessage();
        assertTrue(msgBeyond.contains("loop end 4"), msgBeyond);
        assertEquals(0, pastStart.nativeNotes.transactions);

        LauncherFake pastEnd = LauncherFake.withNativeNotes();
        clipAt(pastEnd, 0);
        pastEnd.put(0, 0, 3.5, 60, 80, 1);
        HostOperation overhang = pastEnd.startAndDrain("notes.set", update(pastEnd, "all", "{\"velocity\":100}"));
        String msgOverhang = assertRpcError("invalid_params", overhang).getMessage();
        assertTrue(msgOverhang.contains("loop end 4"), msgOverhang);
        assertEquals(0, pastEnd.nativeNotes.transactions);
    }
}
