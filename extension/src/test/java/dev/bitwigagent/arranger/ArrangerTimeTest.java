package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.rpc.RpcServer;
import java.util.ArrayList;
import java.util.List;
import java.util.stream.Collectors;
import org.junit.jupiter.api.Test;

/** arranger.time on two simulated tracks; consumer tests of the orchestration, never native evidence. */
public final class ArrangerTimeTest {
    private static final String A = HostFixture.A, B = HostFixture.B;
    private final HostFixture f = new HostFixture();
    private final ArrangerLanes lanes = new ArrangerLanes();
    private final ArrangerTime time = f.services.arrangerTime(null, lanes);

    ArrangerTimeTest() {
        f.tasks.advance(ProjectState.SETTLE_NANOS);
        lanes.add(A, 0, 8, "Intro");
        lanes.add(A, 16, 8, "Verse");
        lanes.add(B, 32, 4, "Drop");
    }

    private static JsonObject range(double start, double end, String... tracks) {
        JsonArray refs = new JsonArray();
        for (String track : tracks) refs.add(HostFixture.track(track));
        return params("tracks", refs, "start", start, "end", end);
    }

    private HostOperation start(String op, JsonObject range) {
        HostOperation result = f.submit(time, "arranger.time", params("range", range, "op", op));
        while (!f.tasks.isEmpty()) f.next();
        return result;
    }

    private double position() {
        return ((Number) f.transport.child("playPosition").data).doubleValue();
    }

    private JsonObject call(String op, JsonObject range) {
        return start(op, range).result.join();
    }

    private List<Double> starts(String track) {
        return lanes.lane(track).stream().map(c -> c.start).sorted().collect(Collectors.toList());
    }

    /** An applied example, for the result contract test. */
    public static JsonObject example() {
        return new ArrangerTimeTest().call("insertSilence", range(8, 16, A));
    }

    @Test
    void insertSilenceMovesTheListedTracksClipsAndPutsTheSelectionBack() {
        JsonObject out = call("insertSilence", range(8, 16, A, B));
        assertVerified(out);
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(List.of(0.0, 24.0), starts(A));
        assertEquals(List.of(40.0), starts(B));
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals("user selection", lanes.selection);
        JsonArray tracks = out.getAsJsonArray("tracks");
        assertEquals(2, tracks.size());
        assertEquals(HostFixture.track(B), tracks.get(1).getAsJsonObject().get("track"));
        JsonObject verse =
                tracks.get(0).getAsJsonObject().getAsJsonArray("clips").get(1).getAsJsonObject();
        assertEquals("Verse", verse.getAsJsonObject("ref").get("name").getAsString());
        assertEquals(24, verse.getAsJsonObject("ref").get("start").getAsDouble());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void thePlayPositionTheCommandMovesIsPutBack() {
        f.transport.child("playPosition").emit(3.0);
        lanes.onCommand = (start, end) -> f.transport.child("playPosition").emit(start);
        JsonObject out = call("insertSilence", range(8, 16, A));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("restored", out.get("positionSideEffect").getAsString());
        assertEquals(3.0, position());
    }

    @Test
    void aPlayPositionThatDoesNotComeBackIsReportedAndLeavesTheOutcomeAlone() {
        lanes.onCommand = (start, end) -> f.transport.child("playPosition").emit(end);
        f.transport.on("setPosition", a -> null);
        JsonObject out = call("duplicate", range(0, 8, A));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("moved", out.get("positionSideEffect").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
    }

    @Test
    void aTrackWithoutClipLanesIsRefused() {
        f.tracks[1].child("trackType").data = "Effect";
        assertRpcError("unsupported_scope", start("insertSilence", range(8, 16, A, B)));
        assertEquals(0, lanes.writes);
    }

    /** Observed natively (PR 182 E2E, 6.1.4): each op left the unlisted track, the markers and the tempo unchanged. */
    @Test
    void aSelectedClipTheCommandDeletesIsLeftOutOfTheRestoredSelection() {
        ArrangerLanes.Clip intro = lanes.lane(A).get(0), verse = lanes.lane(A).get(1);
        lanes.selected = new ArrayList<>(List.of(intro, verse));
        JsonObject out = call("remove", range(16, 24, A));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        assertEquals(List.of(intro), lanes.selected);
    }

    @Test
    void onlyTheListedTracksChange() {
        call("remove", range(8, 16, A));
        assertEquals(List.of(0.0, 8.0), starts(A));
        assertEquals(List.of(32.0), starts(B));
    }

    @Test
    void removeDeletesTheClipsInsideAndDuplicateCopiesThem() {
        assertEquals("applied", call("remove", range(16, 24, A)).get("outcome").getAsString());
        assertEquals(List.of(0.0), starts(A));
        assertEquals(
                "applied", call("duplicate", range(0, 8, A, B)).get("outcome").getAsString());
        assertEquals(List.of(0.0, 8.0), starts(A));
        assertEquals(List.of(40.0), starts(B));
        assertEquals("duplicate", lanes.lastCommand);
    }

    @Test
    void aClipCrossingAnEdgeIsRefusedBeforeAnythingChanges() {
        for (String op : List.of("insertSilence", "remove", "duplicate"))
            assertRpcError("invalid_params", start(op, range(4, 12, A)));
        for (String op : List.of("remove", "duplicate")) assertRpcError("invalid_params", start(op, range(10, 20, A)));
        assertEquals(0, lanes.writes);
        assertEquals(0, lanes.restores, "nothing was selected, so nothing is put back");
        assertTrue(f.services.holds.list().isEmpty());
        assertEquals(
                "applied",
                call("insertSilence", range(10, 16, A)).get("outcome").getAsString());
    }

    @Test
    void aTimeSelectionThatDoesNotTakeSendsNothingAndIsPutBack() {
        lanes.timeSelectable = false;
        JsonObject out = call("insertSilence", range(8, 16, A));
        assertEquals("not_applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("not_ready", out.get("reason").getAsString());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertEquals(0, lanes.writes);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void lanesThatDoNotReadBackAsExpectedAreUnknownAndHold() {
        lanes.applyWrites = false;
        JsonObject out = call("remove", range(16, 24, A));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("ack"));
        assertEquals(
                2,
                out.getAsJsonArray("tracks")
                        .get(0)
                        .getAsJsonObject()
                        .getAsJsonArray("clips")
                        .size());
        assertEquals("restored", out.get("selectionSideEffect").getAsString());
        assertFalse(f.services.holds.list().isEmpty());
        assertRpcError("unresolved", start("remove", range(16, 24, A)));
    }

    @Test
    void aFailureAfterTheDispatchIsUnknownWithTheHoldsNextStep() {
        lanes.failAfterWrite = true;
        JsonObject out = call("insertSilence", range(8, 16, A));
        assertEquals("unknown", out.get("outcome").getAsString(), out.toString());
        assertEquals("target_changed", out.get("reason").getAsString());
        assertTrue(out.get("next").getAsString().contains("arranger.list"));
        assertTrue(out.get("next").getAsString().contains("ack"));
    }

    @Test
    void aRestoreThatFailsLeavesTheOutcomeAlone() {
        lanes.restorable = false;
        JsonObject out = call("insertSilence", range(8, 16, A));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
        lanes.restorable = true;
        lanes.restoreThrows = true;
        out = call("insertSilence", range(60, 61, A));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals("replaced", out.get("selectionSideEffect").getAsString());
    }

    @Test
    void aTrackThatIsGoneRefusesBeforeAnythingIsRead() {
        JsonObject gone = range(8, 16, A);
        gone.getAsJsonArray("tracks").get(0).getAsJsonObject().addProperty("id", HostFixture.C);
        assertRpcError("target_not_found", start("insertSilence", gone));
        assertEquals(0, lanes.writes);
        assertEquals(new ArrayList<>(List.of(0.0, 16.0)), starts(A));
    }

    private static ArrangerTime.Access queued(ArrangerLanes delegate, List<Runnable> queue) {
        return new ArrangerTime.Access() {
            @Override
            public void execute(Runnable work) {
                queue.add(work);
            }

            @Override
            public List<List<JsonObject>> rows(List<Object> trackProxies, List<String> ids, Runnable check) {
                return delegate.rows(trackProxies, ids, check);
            }

            @Override
            public Object prior(List<Object> trackProxies, List<String> ids, Runnable check) {
                return delegate.prior(trackProxies, ids, check);
            }

            @Override
            public boolean restore(Object prior, Runnable check) {
                return delegate.restore(prior, check);
            }

            @Override
            public List<List<JsonObject>> run(
                    String op,
                    List<Object> trackProxies,
                    List<String> ids,
                    double start,
                    double end,
                    Runnable check,
                    Runnable beforeWrite) {
                return delegate.run(op, trackProxies, ids, start, end, check, beforeWrite);
            }
        };
    }

    @Test
    void abandonedTimeCommandDoesNotOverwriteNewerSelectionOrPlayPosition() {
        // Case 1: abandoned while the native command is in flight — child step is fenced so done/putBack never run.
        List<Runnable> nativeQueue = new ArrayList<>();
        ArrangerTime queuedTime = f.services.arrangerTime(null, queued(lanes, nativeQueue));
        f.transport.child("playPosition").emit(3.0);
        HostOperation[] inFlight = new HostOperation[1];
        lanes.onCommand = (start, end) -> {
            f.transport.child("playPosition").emit(start);
            ((RpcServer.Expiring) inFlight[0].result).abandon(Errors.of(Reason.DEADLINE, "timed out", true));
            lanes.selection = "newer selection";
            f.transport.child("playPosition").emit(42.0);
        };
        inFlight[0] = f.submit(queuedTime, "arranger.time", params("range", range(8, 16, A), "op", "insertSilence"));
        f.next();
        assertEquals(1, nativeQueue.size());
        nativeQueue.remove(0).run();
        while (!f.tasks.isEmpty() || !nativeQueue.isEmpty()) {
            if (!nativeQueue.isEmpty()) nativeQueue.remove(0).run();
            if (!f.tasks.isEmpty()) f.next();
        }
        assertEquals(0, lanes.restores, "abandoned write must not restore stale selection");
        assertEquals("newer selection", lanes.selection);
        assertEquals(42.0, position());
        assertFalse(f.services.holds.held("arranger.pending"), "pending hold released on abandonment");
        assertTrue(
                f.services.holds.held("arranger.quarantine"), "quarantine stays held when abandoned before readback");
        f.services.holds.ack("arranger.quarantine");

        // Case 2: abandoned after done queued putBack's native restore, before restore/position run.
        lanes.onCommand = (start, end) -> f.transport.child("playPosition").emit(start);
        f.transport.child("playPosition").emit(5.0);
        lanes.selection = "prior selection";
        HostOperation duringRestore =
                f.submit(queuedTime, "arranger.time", params("range", range(0, 8, B), "op", "insertSilence"));
        f.next();
        assertEquals(1, nativeQueue.size());
        nativeQueue.remove(0).run();
        f.next();
        assertEquals(1, nativeQueue.size(), "putBack queued native selection restore");
        ((RpcServer.Expiring) duringRestore.result).abandon(Errors.of(Reason.DEADLINE, "timed out", true));
        lanes.selection = "newest selection";
        f.transport.child("playPosition").emit(64.0);
        while (!f.tasks.isEmpty() || !nativeQueue.isEmpty()) {
            if (!nativeQueue.isEmpty()) nativeQueue.remove(0).run();
            if (!f.tasks.isEmpty()) f.next();
        }
        assertEquals(0, lanes.restores, "abandoned putBack must skip native selection restore");
        assertEquals("newest selection", lanes.selection);
        assertEquals(64.0, position(), "abandoned putBack must skip playhead restore");
    }
}
