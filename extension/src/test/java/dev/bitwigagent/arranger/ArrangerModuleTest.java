package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.TrackBankContentFilter;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.TestServices;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.launcher.ClipModule;
import dev.bitwigagent.launcher.LauncherFake;
import dev.bitwigagent.launcher.Note;
import java.util.*;
import org.junit.jupiter.api.Test;

/** Validation, safety and quarantine around a simulated native arranger adapter; not native binding evidence. */
public final class ArrangerModuleTest {

    private static JsonObject note(double beat, int pitch, int velocity, double duration) {
        return params("beat", beat, "pitch", pitch, "velocity", velocity, "duration", duration);
    }

    private static JsonArray notes(JsonObject... notes) {
        JsonArray array = new JsonArray();
        for (JsonObject n : notes) array.add(n);
        return array;
    }

    private static JsonObject arrangerClip(JsonObject track, double start, String name) {
        return Refs.arrangerClip(track, start, name);
    }

    /** The launcher world with a native arranger adapter that queues its work and records what reaches it. */
    private static final class Fixture {
        final LauncherFake f = new LauncherFake();
        final Native lane = new Native();
        final ArrangerModule list = f.services.arranger(lane);
        boolean playing;

        Fixture(String trackType) {
            f.scenes = 40;
            f.base.tracks[0].live("trackType", () -> trackType);
            f.base.transport.live("isPlaying", () -> playing);
            ClipModule clips = f.services.clips(f.settings, lane);
            for (HostModule module : List.of(list, clips))
                for (String method : module.methods()) f.modules.put(method, module);
        }

        HostOperation later() {
            return new HostOperation(f.tasks.after(2000));
        }

        void play(boolean value) {
            playing = value;
            f.base.transport.child("isPlaying").emit(value);
        }

        void occupy(int scene, String name) {
            f.slots[scene].content = true;
            f.slots[scene].name = name;
        }

        JsonObject insert(double start, double length) {
            return params("to", params("track", f.track(), "start", start), "length", length, "name", "Verse");
        }

        HostOperation start(String method, JsonObject p) {
            return f.start(method, p);
        }

        void drain(HostOperation op) {
            f.drain(op);
        }

        JsonObject call(String method, JsonObject p) {
            return f.call(method, p);
        }

        final class Native implements ArrangerModule.Access {
            Runnable beforeRun = () -> {};
            boolean failAfterWrite, failBeforeWrite;
            int calls, writes, lists;
            List<Note> lastNotes;
            double lastStart, lastLength;
            Object lastSlot;
            String lastName, lastOp;
            JsonObject lastArgs, lastRef;
            final List<String> ops = new ArrayList<>();
            final List<JsonObject> argsSeen = new ArrayList<>();
            final List<JsonObject> listed = new ArrayList<>(List.of(row(8, 4, "Verse")));

            @Override
            public void execute(Runnable work) {
                f.tasks.add(() -> {
                    Runnable hook = beforeRun;
                    beforeRun = () -> {};
                    hook.run();
                    work.run();
                });
            }

            private JsonObject row(double start, double length, String name) {
                JsonObject row = params("clipIndex", 0, "start", start, "length", length, "name", name);
                return row;
            }

            private JsonObject result(JsonObject clip) {
                JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                out.addProperty("trackId", f.trackId);
                out.addProperty("lane", "main");
                JsonArray rows = new JsonArray();
                for (JsonObject row : listed) rows.add(row.deepCopy());
                out.add("clips", rows);
                out.add("clip", clip == null ? JsonNull.INSTANCE : clip);
                return out;
            }

            private JsonObject write(JsonObject clip, Runnable check, Runnable before) {
                calls++;
                check.run();
                if (failBeforeWrite) throw Errors.notApplied(Reason.OVERLAP, "simulated overlap");
                before.run();
                writes++;
                if (failAfterWrite) throw Errors.unknown(Reason.READBACK_MISMATCH, "simulated readback mismatch");
                return result(clip);
            }

            @Override
            public JsonObject list(Object track, String id, Runnable check) {
                lists++;
                check.run();
                JsonObject out = result(null);
                out.remove("outcome");
                out.remove("clip");
                return out;
            }

            @Override
            public JsonObject create(
                    Object track,
                    String id,
                    double start,
                    double length,
                    String name,
                    List<Note> noteList,
                    Runnable check,
                    Runnable before) {
                lastNotes = noteList;
                lastStart = start;
                lastLength = length;
                lastName = name;
                return write(row(start, length, name), check, before);
            }

            @Override
            public JsonObject copyFromLauncher(
                    Object track,
                    Object slot,
                    String id,
                    String expectedName,
                    double start,
                    Runnable check,
                    Runnable before) {
                lastSlot = slot;
                lastName = expectedName;
                lastStart = start;
                return write(row(start, 4, expectedName), check, before);
            }

            @Override
            public JsonObject edit(
                    Object track, JsonObject ref, String op, JsonObject args, Runnable check, Runnable before) {
                lastOp = op;
                lastArgs = args;
                lastRef = ref;
                ops.add(op);
                argsSeen.add(args);
                JsonObject clip =
                        op.equals("delete") ? null : row(8, 4, ref.get("name").getAsString());
                if (op.equals("mute")) clip.add("muted", args.get("muted"));
                if (op.equals("seed")) clip.add("seed", args.get("seed"));
                JsonObject out = write(clip, check, before);
                if (!op.equals("delete"))
                    out.add("previous", row(ref.get("start").getAsDouble(), 4, "Verse"));
                return out;
            }
        }
    }

    @Test
    void listIsReadOnlyShapedAsRefsAndNeedsNoStoppedTransport() {
        Fixture x = new Fixture("Audio");
        x.play(true);
        JsonObject result = x.call("arranger.list", params("target", x.f.track()));
        assertTrue(!result.has("outcome") && x.lane.lists == 1 && x.lane.writes == 0, "list does not write");
        assertFalse(result.has("trackId") || result.has("lane"), "the lane identity is the parent ref, not a field");
        JsonObject row = result.getAsJsonArray("clips").get(0).getAsJsonObject();
        assertEquals(arrangerClip(x.f.track(), 8, "Verse"), row.get("ref"));
        assertFalse(row.has("clipIndex"), "an index is no identity");
        assertEquals(4.0, row.get("length").getAsDouble());
    }

    @Test
    void listWithoutATargetReadsEveryLaneSortedByStartWithMarkersTempoAndBars() {
        Fixture x = new Fixture("Instrument");
        x.lane.listed.add(0, x.lane.row(6, 2, "Fill"));
        x.lane.listed.add(x.lane.row(0, 4, "Intro"));
        x.f.base.transport.child("timeSignature").emit("3/4");
        FakeHost marker = x.f.base
                .host
                .child("createArranger")
                .child("createCueMarkerBank")
                .item(0);
        marker.child("exists").data = true;
        marker.child("name").data = "drop";
        marker.child("position").data = 12.0;
        JsonObject result = x.call("arranger.list", new JsonObject());
        assertEquals(1, x.lane.lists, "one lane per audio/instrument track");
        List<String> order = new ArrayList<>();
        for (JsonElement row : result.getAsJsonArray("clips"))
            order.add(row.getAsJsonObject().get("name").getAsString()
                    + "@"
                    + row.getAsJsonObject().get("bar").getAsDouble());
        assertEquals(List.of("Intro@1.0", "Fill@3.0", "Verse@3.6666666666666665"), order, "start order, 3/4 bars");
        assertEquals(
                arrangerClip(x.f.track(), 0, "Intro"),
                result.getAsJsonArray("clips").get(0).getAsJsonObject().get("ref"));
        assertEquals(3, result.get("count").getAsInt());
        assertEquals(
                "drop",
                result.getAsJsonArray("markers")
                        .get(0)
                        .getAsJsonObject()
                        .get("name")
                        .getAsString());
        assertEquals(120.0, result.get("tempo").getAsDouble());
        assertEquals("3/4", result.get("timeSignature").getAsString());
        assertTrue(result.has("window") && result.has("markersComplete"));
        assertEquals("currentTimeSignature", result.get("barSource").getAsString(), "no lane points: the current one");
    }

    @Test
    void barsFollowTheTimeSignatureLane() {
        Fixture x = new Fixture("Instrument");
        x.lane.listed.add(x.lane.row(20, 4, "Drop"));
        x.f.base.transport.child("timeSignature").emit("3/4");
        x.f.modules.put(
                "arranger.list",
                x.f.services.arranger(x.lane, TestServices.signatures(Map.of(4.0, "4/4", 12.0, "7/8"))));
        List<Double> bars = new ArrayList<>();
        JsonObject listed = x.call("arranger.list", new JsonObject());
        assertEquals("timeSignatureLane", listed.get("barSource").getAsString());
        for (JsonElement row : listed.getAsJsonArray("clips"))
            bars.add(row.getAsJsonObject().get("bar").getAsDouble());
        assertEquals(
                List.of(3.0, 6.285714285714286),
                bars,
                "4/4 from the lane's first point on (and before it), 7/8 from beat 12; the transport's 3/4 is not used");
        assertEquals(4.0, ArrangerModule.barBeats("3+3+2/8"));
        x.f.modules.put("arranger.list", x.f.services.arranger(x.lane, null));
        JsonObject unbound = x.call("arranger.list", new JsonObject());
        assertTrue(
                unbound.get("barSource").getAsString().equals("currentTimeSignatureLaneUnread")
                        && unbound.getAsJsonArray("clips")
                                        .get(0)
                                        .getAsJsonObject()
                                        .get("bar")
                                        .getAsDouble()
                                == 1 + 8 / 3.0,
                "without the lane binding bars fall back to the current 3/4: " + unbound);
        x.f.modules.put(
                "arranger.list",
                x.f.services.arranger(x.lane, TestServices.signatures(Map.of(0.0, "not a signature"))));
        assertEquals(
                "currentTimeSignatureLaneUnread",
                x.call("arranger.list", new JsonObject()).get("barSource").getAsString(),
                "a display it cannot measure falls back too");
        x.f.modules.put(
                "arranger.list",
                x.f.services.arranger(
                        x.lane, TestServices.failing(Errors.notApplied(Reason.TARGET_CHANGED, "transport replaced"))));
        assertEquals(
                "currentTimeSignatureLaneUnread",
                x.call("arranger.list", new JsonObject()).get("barSource").getAsString(),
                "a transport changed under the read falls back");
    }

    @Test
    void aDeadlineCancelOrBugInTheLaneReadStillFailsTheListing() {
        Fixture x = new Fixture("Instrument");
        Map<String, RuntimeException> failures = Map.of(
                "deadline", Errors.of(Reason.DEADLINE, "late", false),
                "cancelled", Errors.of(Reason.CANCELLED, "gone", false),
                "internal", new IllegalStateException("a bug"));
        for (Map.Entry<String, RuntimeException> failure : failures.entrySet()) {
            x.f.modules.put("arranger.list", x.f.services.arranger(x.lane, TestServices.failing(failure.getValue())));
            assertRpcError(failure.getKey(), x.f.startAndDrain("arranger.list", new JsonObject()));
        }
        assertEquals(3.0, ArrangerModule.barBeats("3/4,16"));
    }

    @Test
    void anUnobservedTimeSignatureAndTempoAreNullNotGuessed() {
        Fixture x = new Fixture("Instrument");
        x.f.base.transport.child("timeSignature").notifyInitial = false;
        x.f.base.transport.child("tempo").child("value").notifyInitial = false;
        x.f.modules.put("arranger.list", x.f.services.arranger(x.lane));
        JsonObject result = x.call("arranger.list", new JsonObject());
        JsonObject row = result.getAsJsonArray("clips").get(0).getAsJsonObject();
        assertTrue(row.get("bar").isJsonNull() && row.get("start").getAsDouble() == 8, "no bar without a signature");
        assertTrue(
                result.get("timeSignature").isJsonNull() && result.get("tempo").isJsonNull());
    }

    @Test
    void listWithoutATargetSkipsTracksWithoutAClipLane() {
        Fixture x = new Fixture("Group");
        JsonObject result = x.call("arranger.list", new JsonObject());
        assertEquals(0, x.lane.lists, "group, effect and master tracks have no main clip lane");
        assertEquals(0, result.getAsJsonArray("clips").size());
    }

    @Test
    void listWithoutATargetIncludesChildTracksInsideAFoldedGroup() {
        Fixture x = new Fixture("Group");
        assertEquals(TrackBankContentFilter.ALL_CHANNELS, x.f.base.contentFilter);
        x.f.base.tracks[0].child("isGroup").data = true;
        x.f.base.tracks[0].child("isGroupExpanded").data = false;
        x.f.trackCount = 2;
        x.f.trackItems = 2;
        x.f.base.tracks[1].child("trackType").data = "Instrument";
        x.f.base.tracks[1].child("createParentTrack").child("exists").data = true;
        x.f.base.tracks[1].child("createParentTrack").child("channelId").data = x.f.trackId;
        JsonObject result = x.call("arranger.list", new JsonObject());
        assertEquals(1, x.lane.lists);
        assertEquals(1, result.get("count").getAsInt());
        JsonObject clipRef =
                result.getAsJsonArray("clips").get(0).getAsJsonObject().getAsJsonObject("ref");
        assertEquals(
                x.f.secondTrackId, clipRef.getAsJsonObject("track").get("id").getAsString());
    }

    @Test
    void aTargetedListIsSortedByStart() {
        Fixture x = new Fixture("Audio");
        x.lane.listed.add(x.lane.row(0, 4, "Intro"));
        JsonObject result = x.call("arranger.list", params("target", x.f.track()));
        assertEquals(
                "Intro",
                result.getAsJsonArray("clips")
                        .get(0)
                        .getAsJsonObject()
                        .get("name")
                        .getAsString());
    }

    @Test
    void listWithoutANativeBindingIsAHostMismatch() {
        Fixture x = new Fixture("Instrument");
        x.f.modules.put("arranger.list", x.f.services.arranger(null));
        assertRpcError("host_mismatch", x.start("arranger.list", params("target", x.f.track())));
    }

    @Test
    void listRefusesAnUnknownTrack() {
        Fixture x = new Fixture("Instrument");
        JsonObject gone = Refs.track("22222222-2222-2222-2222-222222222222", "Track");
        assertRpcError("target_not_found", x.start("arranger.list", params("target", gone)));
        assertEquals(0, x.lane.lists);
    }

    @Test
    void anInsertNeedsAnInstrumentTrack() {
        Fixture audio = new Fixture("Audio");
        assertRpcError("unsupported_scope", audio.start("clips.insert", audio.insert(0, 4)));
        assertEquals(0, audio.lane.calls, "a note clip on an audio track is refused before native access");
    }

    @Test
    void aPlayingTransportBlocksArrangerWrites() {
        Fixture x = new Fixture("Instrument");
        x.play(true);
        assertRpcError("unsafe_state", x.start("clips.insert", x.insert(0, 4)));
        assertEquals(0, x.lane.calls);
    }

    @Test
    void playbackStartingWhileQueuedBlocksTheWrite() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("clips.insert", x.insert(0, 4));
        x.lane.beforeRun = () -> x.play(true);
        x.drain(op);
        assertRpcError("unsafe_state", op);
        assertEquals(0, x.lane.writes);
        assertTrue(x.f.services.holds.list().isEmpty(), "the refused operation holds nothing");
    }

    @Test
    void anInsertPassesNotesChannelAndPositionAndShapesTheRef() {
        Fixture x = new Fixture("Instrument");
        JsonObject p = x.insert(8, 4);
        JsonObject second = note(2, 64, 90, 0.5);
        second.addProperty("channel", 2);
        p.add("notes", notes(note(0, 60, 100, 1), second));
        JsonObject result = x.call("clips.insert", p);
        assertEquals("applied", result.get("outcome").getAsString());
        assertTrue(x.lane.writes == 1 && x.lane.lastNotes.size() == 2);
        assertEquals(
                Note.canonical(2, 64, 2, 0.5, 90), x.lane.lastNotes.get(1), "beat, pitch, velocity, duration, channel");
        assertEquals(0, x.lane.lastNotes.get(0).channel, "channel defaults to 0 per note");
        assertTrue(x.lane.lastStart == 8 && x.lane.lastLength == 4 && x.lane.lastName.equals("Verse"));
        assertEquals(arrangerClip(x.f.track(), 8, "Verse"), result.get("ref"));
        assertFalse(result.has("trackId") || result.has("lane"));
        assertFalse(result.getAsJsonObject("clip").has("ref"), "the ref moved to the top level of the result");
        assertFalse(result.getAsJsonObject("clip").has("clipIndex"));
        assertEquals(
                arrangerClip(x.f.track(), 8, "Verse"),
                result.getAsJsonArray("clips").get(0).getAsJsonObject().get("ref"));
        assertTrue(x.f.services.holds.list().isEmpty(), "the settled operation releases its holds");
    }

    @Test
    void anInsertWithoutNotesPassesNone() {
        Fixture x = new Fixture("Instrument");
        x.call("clips.insert", x.insert(0, 4));
        assertTrue(x.lane.lastNotes.isEmpty());
    }

    @Test
    void invalidNotesAreRefusedBeforeScheduling() {
        Fixture x = new Fixture("Instrument");
        JsonObject p = x.insert(0, 4);
        p.add("notes", notes(note(0, 60, 100, 2), note(1, 60, 100, 1)));
        assertRpcError("invalid_params", x.start("clips.insert", p));
        assertEquals(0, x.lane.calls);
    }

    @Test
    void nativeWorkIsQueuedAndAPendingOperationMakesOthersBusy() {
        Fixture x = new Fixture("Instrument");
        HostOperation first = x.start("clips.insert", x.insert(0, 4));
        assertFalse(first.result.isDone());
        assertEquals(0, x.lane.calls, "the native adapter queues its work");
        List<Holds.View> holds = x.f.services.holds.list();
        assertTrue(holds.size() == 1 && !holds.get(0).ackable, "a running native operation is an in-flight hold");
        JsonObject read = params("target", x.f.track());
        assertRpcError("busy", () -> x.list.dispatch(x.later(), "arranger.list", read));
        JsonObject second = x.insert(8, 4);
        assertRpcError("busy", () -> x.f.clipModule.dispatch(x.later(), "clips.insert", second));
        x.drain(first);
        assertOutcome("applied", first);
        assertTrue(x.f.services.holds.list().isEmpty());
    }

    @Test
    void anUnknownWriteHoldsWritesButNotReadsUntilAck() {
        Fixture x = new Fixture("Instrument");
        x.lane.failAfterWrite = true;
        HostOperation failed = x.start("clips.insert", x.insert(0, 4));
        x.drain(failed);
        assertTrue(failed.dispatched(), "failure happened after dispatch");
        assertUnknown("readback_mismatch", failed);
        String next = assertRpcError("unresolved", x.start("clips.insert", x.insert(8, 4))).next;
        assertTrue(
                next.contains("arranger.list") && next.contains("ack arranger.quarantine"),
                "the refusal says what to inspect and what to ack");
        HostOperation edit = x.start("clips.delete", params("target", arrangerClip(x.f.track(), 8, "Verse")));
        assertRpcError("unresolved", edit);
        JsonObject read = x.call("arranger.list", params("target", x.f.track()));
        assertNotNull(read, "reads stay available");
        List<Holds.View> holds = x.f.services.holds.list();
        assertTrue(
                holds.size() == 1
                        && holds.get(0).ackable
                        && holds.get(0).description.contains(x.f.trackId),
                "the unknown write is an unresolved hold");
        x.f.services.holds.ack("arranger.quarantine");
        x.lane.failAfterWrite = false;
        assertEquals(
                "applied", x.call("clips.insert", x.insert(8, 4)).get("outcome").getAsString());
        assertTrue(x.f.services.holds.list().isEmpty());
    }

    @Test
    void aRefusalBeforeDispatchHoldsNothing() {
        Fixture x = new Fixture("Instrument");
        x.lane.failBeforeWrite = true;
        HostOperation rejected = x.start("clips.insert", x.insert(0, 4));
        x.drain(rejected);
        assertRpcError("overlap", rejected);
        assertTrue(!rejected.dispatched() && x.f.services.holds.list().isEmpty());
    }

    @Test
    void aTrackChangeWhileQueuedIsTargetChanged() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("clips.insert", x.insert(0, 4));
        x.lane.beforeRun = () -> x.f.observeTrackId("22222222-2222-2222-2222-222222222222");
        x.drain(op);
        assertRpcError("target_changed", op);
        assertEquals(0, x.lane.calls);
        assertTrue(x.f.services.holds.list().isEmpty(), "the pending hold is released on failure");
    }

    @Test
    void aTrackChangeWhileAListIsQueuedIsTargetChanged() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("arranger.list", params("target", x.f.track()));
        x.lane.beforeRun = () -> x.f.observeTrackId("22222222-2222-2222-2222-222222222222");
        x.drain(op);
        assertRpcError("target_changed", op);
        assertEquals(0, x.lane.lists);
    }

    @Test
    void anEditPassesOnlyItsPayloadAndShapesPreviousAndRef() {
        Fixture x = new Fixture("Instrument");
        JsonObject ref = arrangerClip(x.f.track(), 8, "Verse");
        JsonObject moved = x.call("clips.move", params("target", ref, "to", params("start", 16)));
        assertEquals("move", x.lane.lastOp);
        assertEquals(Set.of("start"), x.lane.lastArgs.keySet());
        assertEquals(ref, x.lane.lastRef, "the native side locates the clip by the ref");
        assertEquals(arrangerClip(x.f.track(), 8, "Verse"), moved.get("ref"));
        assertEquals(
                arrangerClip(x.f.track(), 8, "Verse"),
                moved.getAsJsonObject("previous").get("ref"));
        assertFalse(moved.getAsJsonObject("previous").has("clipIndex"));
    }

    @Test
    void aResizeAndRenameForwardOneEditEach() {
        Fixture x = new Fixture("Instrument");
        JsonObject ref = arrangerClip(x.f.track(), 8, "Verse");
        JsonObject set = x.call("clips.set", params("target", ref, "length", 12, "name", "Chorus"));
        assertEquals(List.of("resize", "rename"), x.lane.ops);
        assertEquals(Set.of("length"), x.lane.argsSeen.get(0).keySet());
        assertEquals(Set.of("name"), x.lane.argsSeen.get(1).keySet());
        assertEquals("applied", set.get("outcome").getAsString());
    }

    @Test
    void aMuteForwardsOneEditAfterTheNameAndHasItsOwnFieldOutcome() {
        Fixture x = new Fixture("Instrument");
        JsonObject ref = arrangerClip(x.f.track(), 8, "Verse");
        JsonObject set = x.call("clips.set", params("target", ref, "muted", true, "name", "Chorus"));
        assertEquals(List.of("rename", "mute"), x.lane.ops);
        assertEquals(Set.of("muted"), x.lane.argsSeen.get(1).keySet());
        assertEquals("applied", set.get("outcome").getAsString());
        JsonObject muted = set.getAsJsonObject("fields").getAsJsonObject("muted");
        assertEquals("applied", muted.get("outcome").getAsString());
        assertTrue(muted.get("requested").getAsBoolean());
    }

    @Test
    void aSeedForwardsOneEditAfterTheNameAndHasItsOwnFieldOutcome() {
        Fixture x = new Fixture("Instrument");
        JsonObject ref = arrangerClip(x.f.track(), 8, "Verse");
        JsonObject set = x.call("clips.set", params("target", ref, "seed", 42, "name", "Chorus"));
        assertEquals(List.of("rename", "seed"), x.lane.ops);
        assertEquals(Set.of("seed"), x.lane.argsSeen.get(1).keySet());
        assertEquals("applied", set.get("outcome").getAsString());
        JsonObject seed = set.getAsJsonObject("fields").getAsJsonObject("seed");
        assertEquals("applied", seed.get("outcome").getAsString());
        assertEquals(42, seed.get("requested").getAsInt());

        JsonObject clear = params("target", ref);
        clear.add("seed", JsonNull.INSTANCE);
        JsonObject cleared = x.call("clips.set", clear);
        assertEquals("seed", x.lane.lastOp);
        assertTrue(x.lane.lastArgs.get("seed").isJsonNull());
        assertTrue(cleared.getAsJsonObject("fields")
                .getAsJsonObject("seed")
                .get("requested")
                .isJsonNull());
    }

    @Test
    void mutedIsRefusedOnALauncherClip() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("clips.set", params("target", x.f.clip(0), "muted", true));
        x.drain(op);
        assertRpcError("unsupported_scope", op);
    }

    @Test
    void aDeleteResultCarriesNoRefButRowsWithRefs() {
        Fixture x = new Fixture("Instrument");
        JsonObject deleted = x.call("clips.delete", params("target", arrangerClip(x.f.track(), 8, "Verse")));
        assertEquals("delete", x.lane.lastOp);
        assertTrue(x.lane.lastArgs.keySet().isEmpty());
        assertFalse(deleted.has("ref"));
        assertTrue(deleted.get("clip").isJsonNull());
        assertTrue(deleted.getAsJsonArray("clips").get(0).getAsJsonObject().has("ref"));
    }

    @Test
    void aRefToAnUnknownTrackIsRefusedBeforeNativeAccess() {
        Fixture x = new Fixture("Instrument");
        JsonObject gone = Refs.track("22222222-2222-2222-2222-222222222222", "Track");
        assertRpcError("target_not_found", x.start("clips.delete", params("target", arrangerClip(gone, 8, "Verse"))));
        assertEquals(0, x.lane.calls);
    }

    @Test
    void aCopyPassesTheObservedLauncherSlotAndName() {
        Fixture x = new Fixture("Audio");
        x.f.sceneNames[33] = "Drop";
        x.occupy(33, "Hook");
        JsonObject result =
                x.call("clips.copy", params("from", x.f.clip(33), "to", params("track", x.f.track(), "start", 8)));
        assertEquals("applied", result.get("outcome").getAsString());
        assertNotNull(x.lane.lastSlot, "the slot proxy reaches the adapter");
        assertEquals("Hook", x.lane.lastName);
        assertEquals(8.0, x.lane.lastStart);
        assertEquals(arrangerClip(x.f.track(), 8, "Hook"), result.get("ref"));
    }

    @Test
    void aCopyAbortsWhenTheSceneWindowMovesWhileQueued() {
        Fixture x = new Fixture("Audio");
        x.f.sceneNames[33] = "Drop";
        x.occupy(33, "Hook");
        HostOperation op =
                x.start("clips.copy", params("from", x.f.clip(33), "to", params("track", x.f.track(), "start", 8)));
        x.lane.beforeRun = () -> x.f.scroll(0);
        x.drain(op);
        assertRpcError("target_changed", op);
        assertEquals(0, x.lane.writes);
        assertTrue(x.f.services.holds.list().isEmpty());
    }

    @Test
    void aCopyIsRefusedWhileTheTransportPlays() {
        Fixture x = new Fixture("Audio");
        x.occupy(3, "Hook");
        x.play(true);
        assertRpcError(
                "unsafe_state",
                x.start("clips.copy", params("from", x.f.clip(3), "to", params("track", x.f.track(), "start", 8))));
        assertEquals(0, x.lane.calls);
    }

    @Test
    void playbackStartingAfterNativeReadbackDoesNotFailOrQuarantineWrite() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("clips.insert", x.insert(0, 4));
        x.f.next();
        assertTrue(x.f.services.holds.held("arranger.quarantine"));
        x.play(true);
        x.drain(op);
        assertEquals("applied", op.result.join().get("outcome").getAsString());
        assertTrue(x.f.services.holds.list().isEmpty());
    }

    @Test
    void losingTheTrackAfterNativeReadbackKeepsQuarantineUntilAck() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.start("clips.insert", x.insert(0, 4));
        x.f.next();
        assertEquals(1, x.lane.writes);
        Holds holds = x.f.services.holds;
        assertRpcError("busy", () -> holds.ack("arranger.quarantine"));
        holds.release("arranger.pending", op);
        assertFalse(holds.held("arranger.pending"));
        assertRpcError(
                "busy",
                () -> x.f.modules
                        .get("clips.insert")
                        .dispatch(
                                x.later(),
                                "clips.insert",
                                dev.bitwigagent.HostBridge.checkSchema(
                                        dev.bitwigagent.HostFixture.SPECS, "clips.insert", x.insert(8, 4))));
        x.f.observeTrackId("22222222-2222-2222-2222-222222222222");
        x.drain(op);
        assertUnknown("target_changed", op);
        assertFalse(holds.held("arranger.pending"));
        assertRpcError("unresolved", x.start("clips.insert", x.insert(8, 4)));
        holds.ack("arranger.quarantine");
        assertTrue(holds.list().isEmpty());
    }

    @Test
    void aMalformedOrOversizedClipRowCannotReleaseQuarantine() {
        for (boolean malformed : List.of(true, false)) {
            Fixture x = new Fixture("Instrument");
            JsonObject row = x.lane.listed.get(0);
            if (malformed) row.remove("start");
            else row.addProperty("name", "x".repeat(HostLimits.RESPONSE_CHARS));
            HostOperation op = x.start("clips.insert", x.insert(0, 4));
            x.drain(op);
            assertUnknown(malformed ? "internal" : "out_of_bounds", op);
            assertEquals(1, x.lane.writes);
            x.f.services.holds.ack("arranger.quarantine");
        }
    }

    @Test
    void sessionReadbackAloneDoesNotReleaseQuarantineOnALateFailure() {
        Fixture x = new Fixture("Instrument");
        HostOperation op = x.later();
        ArrangerModule.Session session = x.list.open(op, arrangerClip(x.f.track(), 8, "Verse"), true);
        session.beforeWrite.run();
        session.settled();
        assertTrue(session.held());
        Holds holds = x.f.services.holds;
        assertRpcError("busy", () -> holds.ack("arranger.quarantine"));
        JsonObject failed = session.finish(null, new IllegalStateException("malformed clip"));
        op.result.complete(failed);
        assertUnknown("internal", op);
        assertTrue(failed.get("next").getAsString().contains("ack arranger.quarantine"));
        holds.ack("arranger.quarantine");
        assertTrue(holds.list().isEmpty());
    }
}
