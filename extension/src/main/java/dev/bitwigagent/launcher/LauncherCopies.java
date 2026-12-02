package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.TrackRefs;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * Copies between the arranger and the Clip Launcher that Bitwig's own model calls make without the clipboard: an
 * arranger clip into a slot, a part of the arranger into a scene, a scene onto the arranger. Each is the call behind
 * Bitwig's own paste or copy, given the clips directly, so the clipboard and the selection are never touched (C1 native
 * probe, 6.1.4 and 6.1.7: both read unchanged, the copy is there when the call returns, one Undo step). Written slots
 * are held until they read back; a scene copy onto the arranger is an arranger write ({@link ArrangerCopies}).
 */
public final class LauncherCopies {
    /** The native copies; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /**
         * Copies the arranger clip {@code ref} names into the empty slot behind {@code slotProxy} (scene {@code
         * scene} of the same track's main lane) in one Undo step and reads the slot back: {clip: the new launcher
         * clip's row}. A taken slot is target_exists before anything changes.
         */
        JsonObject fromArranger(
                Object trackProxy, JsonObject ref, Object slotProxy, int scene, Runnable check, Runnable beforeWrite);

        /**
         * Copies {@code start}..{@code end} of the main lanes of the tracks behind {@code trackProxies} into their
         * empty slots behind {@code slotProxies} (scene {@code scene}) in one Undo step, one clip per track that has
         * a clip in the range, and reads the slots back: {clips: the new launcher clip's row or null (nothing in
         * range), in track order}. A taken slot, or no clip in range on any track, is refused before anything changes.
         */
        JsonObject fromRange(
                List<? extends Object> trackProxies,
                List<String> trackIds,
                List<? extends Object> slotProxies,
                int scene,
                double start,
                double end,
                Runnable check,
                Runnable beforeWrite);
    }

    private static final String METHOD = "clips.copy";

    private final LauncherState state;
    private final TrackRefs trackRefs;
    private final ArrangerCopies copies;
    private final PortHandle<Access> port;

    public LauncherCopies(LauncherState state, TrackRefs trackRefs, ArrangerCopies copies, PortHandle<Access> port) {
        this.state = state;
        this.trackRefs = trackRefs;
        this.copies = copies;
        this.port = port;
    }

    /** clips.copy of an arranger clip into an empty slot of its own track. */
    void fromArranger(HostOperation op, JsonObject from, JsonObject to) {
        state.targets.enterSlot(op, to, false, at -> {
            LauncherState.Target target = state.target(at);
            state.requireResolved(target.id(), target.scene());
            Access access = port.get(op);
            Runnable check = check(op, target);
            List<Object> holds = new ArrayList<>();
            write(
                    op,
                    access,
                    () -> access.fromArranger(
                            target.track,
                            from,
                            target.slot.api,
                            target.scene(),
                            check,
                            beforeWrite(op, check, List.of(target), holds)),
                    result -> {
                        holds.forEach(state::release);
                        JsonObject out = written();
                        out.add("ref", clipRef(at, result.getAsJsonObject("clip")));
                        out.add("clip", result.get("clip"));
                        out.add("source", from);
                        return out;
                    });
        });
    }

    /** clips.copy of a range of tracks' arranger timelines into one scene: one clip per track with a clip in range. */
    void fromRange(HostOperation op, JsonObject range, JsonObject scene) {
        state.targets.enterScene(op, scene, false, false, sceneAt -> {
            List<LauncherState.Target> targets = new ArrayList<>();
            for (JsonElement track : range.getAsJsonArray("tracks")) {
                int index = trackRefs.resolve(track.getAsJsonObject(), false);
                LauncherState.Target target = state.target(new LauncherTargets.Loc(
                        index, sceneAt.scene, sceneAt.offset, trackRefs.ref(index), sceneAt.sceneRef));
                state.requireResolved(target.id(), target.scene());
                targets.add(target);
            }
            List<Track> tracks = new ArrayList<>();
            List<String> ids = new ArrayList<>();
            List<Object> slots = new ArrayList<>();
            for (LauncherState.Target target : targets) {
                tracks.add(target.track);
                ids.add(target.id());
                slots.add(target.slot.api);
            }
            Access access = port.get(op);
            Runnable check = check(op, targets.get(0));
            List<Object> holds = new ArrayList<>();
            write(
                    op,
                    access,
                    () -> access.fromRange(
                            tracks,
                            ids,
                            slots,
                            sceneAt.scene,
                            range.get("start").getAsDouble(),
                            range.get("end").getAsDouble(),
                            check,
                            beforeWrite(op, check, targets, holds)),
                    result -> {
                        holds.forEach(state::release);
                        JsonObject out = written();
                        out.add("scene", sceneAt.sceneRef);
                        JsonArray rows = result.getAsJsonArray("clips"), clips = new JsonArray();
                        for (int i = 0; i < rows.size(); i++) {
                            JsonObject entry = new JsonObject();
                            entry.add("track", targets.get(i).at.trackRef);
                            JsonElement row = rows.get(i);
                            entry.add(
                                    "ref", row.isJsonNull() ? row : clipRef(targets.get(i).at, row.getAsJsonObject()));
                            entry.add("clip", row);
                            clips.add(entry);
                        }
                        out.add("clips", clips);
                        return out;
                    });
        });
    }

    /** clips.copy of a scene onto the arranger: each of its clips at {@code start} on its own track's timeline. */
    void toArranger(HostOperation op, JsonObject scene, double start) {
        state.targets.enterScene(op, scene, false, false, at -> {
            List<JsonObject> tracks = new ArrayList<>();
            List<Object> slots = new ArrayList<>();
            for (int t = 0; t < HostLimits.TRACKS; t++) {
                Track track = state.window.at(t);
                LauncherState.Slot slot = state.slots[t][at.position()];
                if (!track.exists().get()
                        || !ArrangerModule.LANE_TYPES.contains(track.trackType().get())
                        || !slot.api.hasContent().get()) continue;
                state.requireResolved(track.channelId().get(), at.scene);
                tracks.add(trackRefs.ref(t));
                slots.add(slot.api);
            }
            if (tracks.isEmpty())
                throw Errors.notApplied(
                        Reason.TARGET_NOT_FOUND,
                        "Scene " + at.scene + " holds no clip on an audio, instrument or hybrid track.");
            copies.fromScene(op, tracks, slots, at.offset, at.sceneRef, start, op.result::complete);
        });
    }

    /** The check a native copy runs: the operation is live, the scene window has not moved, the transport is safe. */
    private Runnable check(HostOperation op, LauncherState.Target target) {
        Runnable live = state.nativeCheck(op, target);
        return () -> {
            live.run();
            state.transportSafety.recheck(op);
        };
    }

    /** The check, then the request marked dispatched and every target slot held, each hold kept in {@code holds}. */
    private Runnable beforeWrite(
            HostOperation op, Runnable check, List<LauncherState.Target> targets, List<Object> holds) {
        return () -> {
            check.run();
            op.markDispatched();
            for (LauncherState.Target target : targets) holds.add(state.hold(target, METHOD));
        };
    }

    private JsonObject clipRef(LauncherTargets.Loc at, JsonObject clip) {
        return state.targets.clipRef(at, clip.get("name").getAsString());
    }

    private static JsonObject written() {
        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        out.addProperty("selectionSideEffect", "none");
        out.addProperty("nativeUndo", true);
        out.addProperty("undoGroupingVerified", false);
        return out;
    }

    /**
     * Runs {@code work} on the native thread and shapes its result on the controller thread; a failure after the write
     * was dispatched is unknown and keeps the slots held, one before it is the request's error.
     */
    private void write(
            HostOperation op, Access access, Supplier<JsonObject> work, Function<JsonObject, JsonObject> shape) {
        access.execute(() -> {
            JsonObject result;
            try {
                result = work.get();
            } catch (RuntimeException | Error failure) {
                state.scheduler.schedule(op, () -> failed(op, failure), 0);
                return;
            }
            state.scheduler.schedule(op, () -> op.result.complete(shape.apply(result)), 0);
        });
    }

    private void failed(HostOperation op, Throwable failure) {
        if (!op.dispatched()) op.fail(failure);
        else {
            RpcException cause = Errors.cause(failure);
            op.result.complete(state.unresolved(new JsonObject(), cause.reason, cause.getMessage()));
        }
    }

    /** Whether an arranger clip copies into a slot: only one of its own track in this version. */
    static void requireSameTrack(JsonObject from, JsonObject to) {
        if (!id(from).equals(id(to)))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "An arranger clip copies into a slot of its own track in this version; copy it onto the other"
                            + " track's timeline first (to {track, start}), then into a slot there.");
    }

    private static String id(JsonObject ref) {
        return ref.getAsJsonObject("track").get("id").getAsString();
    }
}
