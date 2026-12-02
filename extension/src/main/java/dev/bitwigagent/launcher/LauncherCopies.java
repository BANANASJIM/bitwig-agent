package dev.bitwigagent.launcher;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Verification;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * Copies from the arranger into the Clip Launcher: Bitwig's own model call behind its paste of arranger clips into a
 * slot, given the clip directly: the call does not use the clipboard (code path), and the selection reads unchanged,
 * the copy is in the slot when the call returns and one Undo removes it (C1 native probe, 6.1.4 and 6.1.7). The
 * written slot is held until it reads back.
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
    }

    private final LauncherState state;
    private final PortHandle<Access> port;

    public LauncherCopies(LauncherState state, PortHandle<Access> port) {
        this.state = state;
        this.port = port;
    }

    /** clips.copy of an arranger clip into an empty slot of its own track. */
    void fromArranger(HostOperation op, JsonObject from, JsonObject to) {
        state.targets.enterSlot(op, to, false, at -> {
            LauncherState.Target target = state.target(at);
            state.requireResolved(target.id(), target.scene());
            Access access = port.get(op);
            Runnable live = state.nativeCheck(op, target);
            Runnable check = () -> {
                live.run();
                state.transportSafety.recheck(op);
            };
            Object[] hold = new Object[1];
            write(
                    op,
                    access,
                    () -> access.fromArranger(target.track, from, target.slot.api, target.scene(), check, () -> {
                        check.run();
                        op.markDispatched();
                        hold[0] = state.hold(target, "clips.copy");
                    }),
                    result -> {
                        state.release(hold[0]);
                        String name = result.getAsJsonObject("clip").get("name").getAsString();
                        JsonObject out = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                        out.add("ref", state.targets.clipRef(at, name));
                        out.add("clip", result.get("clip"));
                        out.add("source", from);
                        out.addProperty("selectionSideEffect", "none");
                        out.addProperty("nativeUndo", true);
                        out.addProperty("undoGroupingVerified", false);
                        return out;
                    });
        });
    }

    /**
     * Runs {@code work} on the native thread and shapes its result on the controller thread; a failure after the write
     * was dispatched is unknown and keeps the slot held, one before it is the request's error.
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
