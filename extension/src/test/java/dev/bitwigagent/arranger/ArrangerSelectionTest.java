package dev.bitwigagent.arranger;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.TestJson.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.host.ProjectState;
import java.util.List;
import org.junit.jupiter.api.Test;

/** The arranger clip and time selections on two simulated tracks; consumer tests, never native evidence. */
public final class ArrangerSelectionTest {
    private static final String A = HostFixture.A, B = HostFixture.B;
    private final HostFixture f = new HostFixture();
    private final ArrangerLanes lanes = new ArrangerLanes();
    private final ArrangerSelection selection = f.services.arrangerSelection(lanes);
    private final ArrangerLanes.Clip verse = lanes.add(A, 8, 4, "Verse");

    ArrangerSelectionTest() {
        f.tracks[0].child("trackType").data = "Instrument";
        f.tracks[1].child("trackType").data = "Audio";
        lanes.add(B, 0, 4, "Loop");
        f.tasks.advance(ProjectState.SETTLE_NANOS);
    }

    private HostOperation start(String method, JsonObject p) {
        HostOperation op = f.submit(selection, method, p);
        f.drain();
        return op;
    }

    private JsonObject call(String method, JsonObject p) {
        return start(method, p).result.join();
    }

    private static JsonObject ref(String track, double start, String name) {
        return Refs.arrangerClip(HostFixture.track(track), start, name);
    }

    private static JsonArray array(Object... items) {
        JsonArray out = new JsonArray();
        for (Object item : items) out.add(toJson(item));
        return out;
    }

    /** An applied arranger.selection.set, for the result contract. */
    public static JsonObject example() {
        ArrangerSelectionTest test = new ArrangerSelectionTest();
        return test.call("arranger.selection.set", params("clips", array(ref(A, 8, "Verse"))));
    }

    @Test
    void getReadsTheUsersClipAndTimeSelections() {
        lanes.selected.add(verse);
        lanes.selected.add(new ArrangerLanes.Clip(0, 1, "automation"));
        JsonObject out = call("arranger.selection.get", new JsonObject());
        assertEquals(
                ref(A, 8, "Verse"),
                out.getAsJsonArray("clips").get(0).getAsJsonObject().get("ref"));
        assertTrue(out.get("time").isJsonNull());
        assertEquals(1, out.get("selectedElsewhere").getAsInt());
        lanes.timeTracks.add(B);
        lanes.timeStart = 2;
        lanes.timeEnd = 6;
        JsonObject time = call("arranger.selection.get", new JsonObject()).getAsJsonObject("time");
        assertEquals(array(HostFixture.track(B)), time.get("tracks"));
        assertEquals(2, time.get("start").getAsDouble());
        assertFalse(time.has("lanesElsewhere"));
        lanes.timeTracks.clear();
        lanes.timeElsewhere = 1;
        time = call("arranger.selection.get", new JsonObject()).getAsJsonObject("time");
        assertEquals(array(), time.get("tracks"), "a time selection on an automation lane only is not null");
        assertEquals(1, time.get("lanesElsewhere").getAsInt());
    }

    @Test
    void setSelectsClipsOrATimeRangeAndReadsThemBack() {
        lanes.timeTracks.add(A);
        JsonObject out = call("arranger.selection.set", params("clips", array(ref(A, 8, "Verse"), ref(B, 0, "Loop"))));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals("native_readback", out.get("verification").getAsString());
        assertEquals(2, out.getAsJsonArray("clips").size());
        assertTrue(out.get("time").isJsonNull(), "the time selection is emptied first");
        out = call(
                "arranger.selection.set",
                params("time", params("tracks", array(HostFixture.track(B)), "start", 4, "end", 8)));
        assertEquals("applied", out.get("outcome").getAsString());
        assertEquals(8, out.getAsJsonObject("time").get("end").getAsDouble());
        assertEquals(0, out.getAsJsonArray("clips").size(), "a time selection empties the clip selection");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aSelectionThatDoesNotTakeIsUnknownWithoutAHoldAndBadRequestsAreRefused() {
        lanes.selectable = false;
        JsonObject out = call("arranger.selection.set", params("clips", array(ref(A, 8, "Verse"))));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertEquals("readback_mismatch", out.get("reason").getAsString());
        out = call(
                "arranger.selection.set",
                params("time", params("tracks", array(HostFixture.track(B)), "start", 4, "end", 8)));
        assertEquals("unknown", out.get("outcome").getAsString());
        assertTrue(f.services.holds.list().isEmpty());
        assertRpcError("invalid_params", start("arranger.selection.set", new JsonObject()));
        f.tracks[1].child("trackType").data = "Effect";
        assertRpcError("unsupported_scope", start("arranger.selection.set", params("clips", array(ref(B, 0, "Loop")))));
    }

    @Test
    void emptyLaneTracksReturnsEmptySelectionAndRefusesSet() {
        f.tracks[0].child("trackType").data = "Group";
        f.tracks[1].child("trackType").data = "Effect";
        lanes.selected.clear();
        lanes.timeTracks.clear();
        lanes.timeElsewhere = 0;
        JsonObject out = call("arranger.selection.get", new JsonObject());
        assertEquals(array(), out.getAsJsonArray("clips"));
        assertTrue(out.get("time").isJsonNull());
        assertRpcError("unsupported_scope", start("arranger.selection.set", params("clips", array())));
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void setSucceedsWhenTracksWereRenamedAfterRefsWereRead() {
        JsonObject staleClip = ref(A, 8, "Verse");
        JsonObject staleTrack = HostFixture.track(B);
        f.tracks[0].child("name").emit("Lead");
        f.tracks[1].child("name").emit("Bass");

        JsonObject out = call("arranger.selection.set", params("clips", array(staleClip)));
        assertEquals("applied", out.get("outcome").getAsString(), out.toString());
        assertEquals(
                "Lead",
                out.getAsJsonArray("clips")
                        .get(0)
                        .getAsJsonObject()
                        .getAsJsonObject("ref")
                        .getAsJsonObject("track")
                        .get("name")
                        .getAsString());

        JsonObject dup = call("arranger.selection.set", params("clips", array(staleClip, staleClip)));
        assertEquals("applied", dup.get("outcome").getAsString(), dup.toString());

        JsonObject time = call(
                "arranger.selection.set", params("time", params("tracks", array(staleTrack), "start", 4, "end", 8)));
        assertEquals("applied", time.get("outcome").getAsString(), time.toString());
        assertEquals(
                "Bass",
                time.getAsJsonObject("time")
                        .getAsJsonArray("tracks")
                        .get(0)
                        .getAsJsonObject()
                        .get("name")
                        .getAsString());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void setMatchesFractionalStartsWithinArrangerEpsAndRejectsLargerDrift() {
        double exact = 4.0 / 3.0;
        double[] reportedStart = {exact};
        double[] reportedTime = {exact, exact + 4.0};
        ArrangerSelection epsSelection = f.services.arrangerSelection(new ArrangerSelection.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
            }

            @Override
            public ArrangerSelection.Selected selection(List<Object> proxies, List<String> ids, Runnable check) {
                return lanes.selection(proxies, ids, check);
            }

            @Override
            public ArrangerSelection.Selected select(
                    List<Object> proxies,
                    List<String> ids,
                    JsonArray clipRefs,
                    int[] timeTracks,
                    double start,
                    double end,
                    Runnable check) {
                check.run();
                if (clipRefs != null) {
                    JsonObject row = new JsonObject();
                    row.addProperty("clipIndex", 0);
                    row.addProperty("start", reportedStart[0]);
                    row.addProperty("length", 4.0);
                    row.addProperty("end", reportedStart[0] + 4.0);
                    row.addProperty("name", "Triplet");
                    row.addProperty("kind", "instrument");
                    return new ArrangerSelection.Selected(List.of(0), List.of(row), List.of(), 0, 0, 0, 0);
                }
                return new ArrangerSelection.Selected(
                        List.of(), List.of(), List.of(timeTracks[0]), reportedTime[0], reportedTime[1], 0, 0);
            }
        });

        JsonObject rounded = ref(A, 1.333333, "Triplet");
        HostOperation ok = f.submit(epsSelection, "arranger.selection.set", params("clips", array(rounded)));
        f.drain();
        assertEquals("applied", ok.result.join().get("outcome").getAsString());

        reportedStart[0] = exact + ArrangerNotes.EPS * 10;
        HostOperation drifted = f.submit(epsSelection, "arranger.selection.set", params("clips", array(rounded)));
        f.drain();
        assertUnknown("readback_mismatch", drifted);

        HostOperation timeOk = f.submit(
                epsSelection,
                "arranger.selection.set",
                params("time", params("tracks", array(HostFixture.track(B)), "start", 1.333333, "end", 5.333333)));
        f.drain();
        assertEquals("applied", timeOk.result.join().get("outcome").getAsString());

        reportedTime[1] = exact + 4.0 + ArrangerNotes.EPS * 10;
        HostOperation timeDrift = f.submit(
                epsSelection,
                "arranger.selection.set",
                params("time", params("tracks", array(HostFixture.track(B)), "start", 1.333333, "end", 5.333333)));
        f.drain();
        assertUnknown("readback_mismatch", timeDrift);
        assertTrue(f.services.holds.list().isEmpty());
    }
}
