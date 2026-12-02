package dev.bitwigagent.arranger;

import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * arranger.time: Bitwig's arranger Time menu (Insert Silence, Remove Time, Duplicate Time) on a beat range of some
 * tracks' main clip lanes. The expected clips of every lane are worked out from a native read first ({@link
 * TimeEdit}), which refuses a clip crossing an edge before anything changes; then the arranger time selection is set to
 * the range and lanes, read back, and Bitwig's own command on it runs (one Undo step, no focus); the lanes are read back
 * against what was expected. The user's time selection and clip selection are put back on their own short operation,
 * which never changes the outcome.
 */
public final class ArrangerTime implements HostModule {
    static final Set<String> METHODS = Set.of("arranger.time");
    private static final String POSITION = "positionSideEffect";

    /** The native time commands; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The rows (as arranger.list reads them) of each track's main clip lane, in track order. */
        List<List<JsonObject>> rows(List<Object> trackProxies, List<String> ids, Runnable check);

        /**
         * The user's arranger time selection and clip selection, in the project of the tracks, and their lanes' clips
         * (a selected clip the command deletes is left out of the restored selection).
         */
        Object prior(List<Object> trackProxies, List<String> ids, Runnable check);

        /** Puts {@code prior} back and reads it back: true when both selections are again what they were. */
        boolean restore(Object prior, Runnable check);

        /**
         * Sets the arranger time selection to [start, end) on the tracks' main lanes (read back, else not_ready with
         * nothing sent), runs the command {@code op} on it and reads the lanes back as {@link #rows} does.
         */
        List<List<JsonObject>> run(
                String op,
                List<Object> trackProxies,
                List<String> ids,
                double start,
                double end,
                Runnable check,
                Runnable beforeWrite);
    }

    private final Scheduler scheduler;
    private final ArrangerModule arranger;
    private final PortHandle<Access> port;
    private final Transport transport;

    public ArrangerTime(Scheduler scheduler, ArrangerModule arranger, PortHandle<Access> port, Transport transport) {
        this.scheduler = scheduler;
        this.arranger = arranger;
        this.port = port;
        this.transport = transport;
        transport.playPosition().markInterested();
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        JsonObject range = p.getAsJsonObject("range");
        if (range.get("end").getAsDouble() <= range.get("start").getAsDouble())
            throw Errors.invalid("range.end must be after range.start");
        Set<String> ids = new HashSet<>();
        for (JsonElement track : range.getAsJsonArray("tracks"))
            if (!ids.add(track.getAsJsonObject().get("id").getAsString()))
                throw Errors.invalid("range.tracks lists each track once");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        JsonObject range = p.getAsJsonObject("range");
        String command = p.get("op").getAsString();
        double start = range.get("start").getAsDouble(), end = range.get("end").getAsDouble();
        List<JsonObject> refs = new ArrayList<>();
        for (JsonElement track : range.getAsJsonArray("tracks")) refs.add(track.getAsJsonObject());
        ArrangerModule.Session s = arranger.open(op, refs, true);
        for (int i = 0; i < s.tracks.size(); i++)
            if (!ArrangerModule.LANE_TYPES.contains(s.tracks.get(i).trackType().get()))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "range.tracks[" + i + "] is a "
                                + s.tracks.get(i).trackType().get()
                                + " track; the Time menu takes audio, instrument and hybrid tracks.");
        List<Object> tracks = new ArrayList<>(s.tracks);
        Access access = port.get(op);
        // Bitwig's Time menu moves the play position to the range (PR 182 native E2E, 6.1.4); it is put back.
        double position = transport.playPosition().get();
        HostOperation step = op.child();
        AtomicBoolean changing = new AtomicBoolean();
        Object[] prior = new Object[1];
        step.result.whenComplete((result, error) -> {
            if (!changing.get()) op.fail(error);
            else putBack(op, access, prior[0], position, s.finish(result, error));
        });
        scheduler.afterNative(
                step,
                access::execute,
                () -> {
                    List<List<TimeEdit.Span>> expected = new ArrayList<>();
                    for (List<JsonObject> lane : access.rows(tracks, s.ids, s.check))
                        expected.add(TimeEdit.expected(command, spans(lane), start, end));
                    prior[0] = access.prior(tracks, s.ids, s.check);
                    changing.set(true);
                    List<List<JsonObject>> after =
                            access.run(command, tracks, s.ids, start, end, s.check, s.beforeWrite);
                    return new Object[] {expected, after};
                },
                done -> {
                    @SuppressWarnings("unchecked")
                    List<List<TimeEdit.Span>> expected = (List<List<TimeEdit.Span>>) done[0];
                    @SuppressWarnings("unchecked")
                    List<List<JsonObject>> after = (List<List<JsonObject>>) done[1];
                    boolean matched = true;
                    JsonArray lanes = new JsonArray();
                    for (int i = 0; i < after.size(); i++) {
                        matched &= TimeEdit.matches(expected.get(i), spans(after.get(i)));
                        JsonObject lane = new JsonObject();
                        lane.add("track", s.trackRefs.get(i));
                        JsonArray clips = new JsonArray();
                        for (JsonObject row : after.get(i)) clips.add(s.row(i, row));
                        lane.add("clips", clips);
                        lanes.add(lane);
                    }
                    JsonObject out;
                    if (matched) {
                        s.settled();
                        out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                        out.addProperty("nativeUndo", true);
                        out.addProperty("undoGroupingVerified", false);
                    } else
                        out = s.unresolved(
                                Reason.READBACK_MISMATCH,
                                "Bitwig's " + command + " ran but the clips on the tracks do not read back as expected;"
                                        + " arranger writes are held.");
                    out.addProperty("op", command);
                    out.add("tracks", lanes);
                    step.result.complete(out);
                });
    }

    private static List<TimeEdit.Span> spans(List<JsonObject> rows) {
        List<TimeEdit.Span> out = new ArrayList<>();
        for (JsonObject row : rows) out.add(TimeEdit.Span.of(row));
        return out;
    }

    /**
     * Puts the user's selections back ({@link ArrangerRestore}) and then the play position on their own short
     * operations, recording each in {@code out} ({@code selectionSideEffect}, {@code positionSideEffect}), then answers.
     */
    private void putBack(HostOperation op, Access access, Object prior, double position, JsonObject out) {
        ArrangerRestore.run(
                scheduler,
                access::execute,
                List.of(new ArrangerRestore.Item(
                        "selectionSideEffect", "restored", "replaced", check -> access.restore(prior, check))),
                out,
                put -> putPosition(op, position, put));
    }

    private void putPosition(HostOperation op, double position, JsonObject out) {
        HostOperation back = new HostOperation(scheduler.now() + 2 * ArrangerRestore.NANOS);
        back.result.whenComplete((r, e) -> {
            if (!out.has(POSITION)) out.addProperty(POSITION, "moved");
            op.result.complete(out);
        });
        // The observed position can trail the document by a push, so the poll may read a stale value; natively,
        // transport get read the position back after each of the three commands on 6.1.4 and 6.1.7 (PR 182 E2E,
        // round 2), so no further wait is added.
        long until = scheduler.now() + ArrangerRestore.NANOS;
        scheduler.schedule(
                back,
                () -> {
                    transport.setPosition(position);
                    scheduler.poll(
                            back,
                            until,
                            () -> Math.abs(transport.playPosition().get() - position) <= TimeEdit.EPS,
                            restored -> {
                                out.addProperty(POSITION, restored ? "restored" : "moved");
                                back.result.complete(out);
                            });
                },
                0);
    }
}
