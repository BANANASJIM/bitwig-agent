package dev.bitwigagent.arranger;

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
import java.util.concurrent.TimeUnit;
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
    private static final long RESTORE_NANOS = TimeUnit.MILLISECONDS.toNanos(250);

    /** The native time commands; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The rows (as arranger.list reads them) of each track's main clip lane, in track order. */
        List<List<JsonObject>> rows(List<Object> trackProxies, List<String> ids, Runnable check);

        /** The user's arranger time selection and clip selection, in the project of the track. */
        Object prior(Object trackProxy, String trackId, Runnable check);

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

    public ArrangerTime(Scheduler scheduler, ArrangerModule arranger, PortHandle<Access> port) {
        this.scheduler = scheduler;
        this.arranger = arranger;
        this.port = port;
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
        List<Object> tracks = new ArrayList<>(s.tracks);
        Access access = port.get(op);
        HostOperation step = op.child();
        AtomicBoolean changing = new AtomicBoolean();
        Object[] prior = new Object[1];
        step.result.whenComplete((result, error) -> {
            if (!changing.get()) {
                if (error == null) op.result.complete(result);
                else op.fail(error);
                return;
            }
            JsonObject out = error == null ? result : s.dispatched() ? s.unresolved(error) : Errors.entryResult(error);
            if (s.held() && Results.outcomeOf(out) == Outcome.UNKNOWN) out.addProperty("next", s.next());
            putBack(op, access, prior[0], out);
        });
        scheduler.afterNative(
                step,
                access::execute,
                () -> {
                    List<List<TimeEdit.Span>> expected = new ArrayList<>();
                    for (List<JsonObject> lane : access.rows(tracks, s.ids, s.check))
                        expected.add(TimeEdit.expected(command, spans(lane), start, end));
                    prior[0] = access.prior(s.track, s.id, s.check);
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

    /** Puts the user's selections back on their own short operation, recording it in {@code out}, then answers. */
    private void putBack(HostOperation op, Access access, Object prior, JsonObject out) {
        HostOperation back = new HostOperation(scheduler.now() + RESTORE_NANOS);
        back.result.whenComplete((r, e) -> {
            if (!out.has("selectionSideEffect")) out.addProperty("selectionSideEffect", "replaced");
            op.result.complete(out);
        });
        Runnable check = () -> scheduler.check(back);
        scheduler.afterNative(
                back,
                access::execute,
                () -> {
                    try {
                        return access.restore(prior, check);
                    } catch (RuntimeException failure) {
                        return false;
                    }
                },
                restored -> {
                    out.addProperty("selectionSideEffect", restored ? "restored" : "replaced");
                    back.result.complete(out);
                });
    }
}
