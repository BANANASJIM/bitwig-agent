package dev.bitwigagent.mix;

import com.bitwig.extension.callback.IntegerValueChangedCallback;
import com.bitwig.extension.controller.api.Track;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import java.util.*;

/**
 * Track VU meters over a bounded window, from the public Channel.addVuMeterObserver (left/right, peak and RMS).
 * The API publishes the 0..RANGE-1 step count but no dB mapping, so values are reported as steps, never as dB.
 */
public final class MeterModule implements HostModule {
    static final Set<String> METHODS = Set.of("meters.get");
    static final int RANGE = 128;
    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackEpochs epochs;
    private final TrackRefs trackRefs;
    private final TransportSafety transportSafety;
    // [track][channel] last callback value: observers only fire on change, so these are the standing levels.
    private final int[][] peak = new int[HostLimits.TRACKS][2], rms = new int[HostLimits.TRACKS][2];
    private final long[] sampleEpoch = new long[HostLimits.TRACKS];
    private final List<Window> windows = new ArrayList<>();
    private String unavailable;

    public MeterModule(Scheduler scheduler, TrackWindow window, TrackRefs trackRefs, TransportSafety transportSafety) {
        this(scheduler, window, new TrackEpochs(window), trackRefs, transportSafety);
    }

    public MeterModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackEpochs epochs,
            TrackRefs trackRefs,
            TransportSafety transportSafety) {
        this.scheduler = scheduler;
        this.window = window;
        this.epochs = epochs;
        this.trackRefs = trackRefs;
        this.transportSafety = transportSafety;
        for (int t = 0; t < HostLimits.TRACKS; t++) {
            sampleEpoch[t] = epochs.get(t);
            Track track = window.at(t);
            for (int c = 0; c < 2; c++) {
                final int ti = t, ci = c;
                try {
                    track.addVuMeterObserver(
                            RANGE, c, true, (IntegerValueChangedCallback) v -> record(ti, ci, true, v));
                    track.addVuMeterObserver(
                            RANGE, c, false, (IntegerValueChangedCallback) v -> record(ti, ci, false, v));
                } catch (RuntimeException error) {
                    unavailable = "Channel.addVuMeterObserver failed: " + error;
                }
            }
        }
    }

    private void clearIfStale(int t, long epoch) {
        if (sampleEpoch[t] == epoch) return;
        peak[t][0] = 0;
        peak[t][1] = 0;
        rms[t][0] = 0;
        rms[t][1] = 0;
        sampleEpoch[t] = epoch;
    }

    private void record(int t, int c, boolean isPeak, int value) {
        clearIfStale(t, epochs.get(t));
        (isPeak ? peak : rms)[t][c] = value;
        for (Window w : windows) w.add(t, c, isPeak, value);
    }

    private void tick(Window w) {
        for (int t : w.slots) clearIfStale(t, epochs.get(t));
        w.tick(rms);
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        validateParams(method, p);
    }

    static void validateParams(String method, JsonObject p) {
        JsonElement targets = p.get("targets");
        if (!targets.isJsonArray()) return;
        Set<String> seen = new HashSet<>();
        for (JsonElement target : targets.getAsJsonArray())
            if (!seen.add(target.getAsJsonObject().get("id").getAsString().toLowerCase(Locale.ROOT)))
                throw Errors.invalid("targets must be unique.");
    }

    private static final class Window {
        final HostOperation op;
        final int[] slots;
        final JsonObject[] refs;
        final long[] slotEpochs;
        final int[][] peakMax = new int[HostLimits.TRACKS][2], rmsMax = new int[HostLimits.TRACKS][2];
        final long[][] rmsSum = new long[HostLimits.TRACKS][2];
        final int[] callbacks = new int[HostLimits.TRACKS];
        int ticks;

        Window(HostOperation op, int[] slots, JsonObject[] refs, long[] slotEpochs) {
            this.op = op;
            this.slots = slots;
            this.refs = refs;
            this.slotEpochs = slotEpochs;
        }

        void add(int t, int c, boolean isPeak, int value) {
            callbacks[t]++;
            int[][] max = isPeak ? peakMax : rmsMax;
            max[t][c] = Math.max(max[t][c], value);
        }

        void tick(int[][] rms) {
            ticks++;
            for (int t : slots) for (int c = 0; c < 2; c++) rmsSum[t][c] += rms[t][c];
        }
    }

    private int[] resolveTargets(JsonElement requested, List<JsonObject> refsOut) {
        if (requested.isJsonArray()) {
            JsonArray list = requested.getAsJsonArray();
            int[] slots = new int[list.size()];
            for (int i = 0; i < slots.length; i++) {
                JsonObject ref = list.get(i).getAsJsonObject();
                slots[i] = trackRefs.resolve(ref, false);
                refsOut.add(ref);
            }
            return slots;
        }
        if (!window.observed()) throw Errors.notApplied(Reason.NOT_READY, "Track bank has not reported its size yet.");
        int[] found = new int[HostLimits.TRACKS];
        int count = 0;
        for (int t = 0; t < HostLimits.TRACKS; t++) {
            Track track = window.at(t);
            if (!track.exists().get()) continue;
            String id = track.channelId().get();
            if (id == null || id.isEmpty())
                throw Errors.notApplied(Reason.NOT_READY, "Track identity has not been observed yet.");
            found[count++] = t;
            refsOut.add(trackRefs.ref(t));
        }
        return Arrays.copyOf(found, count);
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        if (unavailable != null) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, unavailable);
        List<JsonObject> refList = new ArrayList<>();
        int[] slots = resolveTargets(p.get("targets"), refList);
        JsonObject[] refs = refList.toArray(new JsonObject[0]);
        int windowMs = p.get("windowMs").getAsInt();
        long end = scheduler.now() + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(windowMs);
        if (op.deadline - end < Scheduler.DEADLINE_MARGIN_NANOS)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS, "timeoutMs is too short for windowMs; allow windowMs plus about 200 ms.");
        windows.removeIf(old -> old.op.result.isDone());
        long[] slotEpochs = new long[slots.length];
        for (int i = 0; i < slots.length; i++) {
            int t = slots[i];
            slotEpochs[i] = epochs.get(t);
            clearIfStale(t, slotEpochs[i]);
        }
        Window w = new Window(op, slots, refs, slotEpochs);
        for (int t : slots)
            for (int c = 0; c < 2; c++) {
                w.peakMax[t][c] = peak[t][c];
                w.rmsMax[t][c] = rms[t][c];
            }
        windows.add(w);
        op.result.whenComplete((r, e) -> scheduler.post(() -> windows.remove(w), 0));
        Boolean playingAtStart = transportSafety.playing();
        scheduler.sample(op, end, () -> tick(w), () -> finish(op, w, windowMs, playingAtStart));
    }

    private void finish(HostOperation op, Window w, int windowMs, Boolean playingAtStart) {
        windows.remove(w);
        JsonObject out = new JsonObject();
        out.addProperty("scope", "vu_meters_over_window");
        out.addProperty("windowMs", windowMs);
        out.addProperty("polls", w.ticks);
        out.addProperty("range", RANGE);
        out.addProperty("unit", "vu_steps_0_to_" + (RANGE - 1) + "_public_api_publishes_no_db_mapping");
        out.add("playingAtStart", playingAtStart == null ? JsonNull.INSTANCE : new JsonPrimitive(playingAtStart));
        out.add(
                "playingAtEnd",
                transportSafety.playing() == null ? JsonNull.INSTANCE : new JsonPrimitive(transportSafety.playing()));
        JsonArray tracks = new JsonArray();
        for (int i = 0; i < w.slots.length; i++) {
            int t = w.slots[i];
            JsonObject row = new JsonObject();
            boolean same = epochs.get(t) == w.slotEpochs[i]
                    && window.trackMatches(w.refs[i].get("id").getAsString(), window.at(t));
            row.add("ref", same ? trackRefs.ref(t) : w.refs[i]);
            row.addProperty("targetUnchanged", same);
            if (same) {
                row.add("peakMax", pair(w.peakMax[t]));
                row.add("rmsMax", pair(w.rmsMax[t]));
                JsonObject mean = new JsonObject();
                mean.addProperty("left", w.ticks == 0 ? 0 : (double) w.rmsSum[t][0] / w.ticks);
                mean.addProperty("right", w.ticks == 0 ? 0 : (double) w.rmsSum[t][1] / w.ticks);
                row.add("rmsMean", mean);
                row.addProperty("callbacks", w.callbacks[t]);
                row.addProperty("silent", w.peakMax[t][0] == 0 && w.peakMax[t][1] == 0);
            }
            tracks.add(row);
        }
        out.add("tracks", tracks);
        out.addProperty(
                "note",
                "Meters move only while audio renders; a stopped transport reads zero. Peak and RMS are the host's VU values, per channel, not LUFS or dBFS.");
        op.result.complete(out);
    }

    private static JsonObject pair(int[] v) {
        JsonObject out = new JsonObject();
        out.addProperty("left", v[0]);
        out.addProperty("right", v[1]);
        return out;
    }
}
