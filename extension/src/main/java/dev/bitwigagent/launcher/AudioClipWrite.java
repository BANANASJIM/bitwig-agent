package dev.bitwigagent.launcher;

import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import java.util.function.Consumer;

/**
 * One native write on one audio clip, launcher or arranger, with no selection or focus (clips.slice, clips.stretch,
 * setProjectTempo, clips.fades.set). The clip is located and checked; the native part runs {@code dispatch} right
 * before it writes, which marks the request dispatched and, for a holding write, holds what it writes until it reads
 * back: the launcher slot, or arranger writes. A failure after the dispatch is unknown with that hold's next.
 */
public final class AudioClipWrite {
    /** A native port: its methods run on the native document thread through {@link #execute}. */
    public interface Executor {
        void execute(Runnable work);
    }

    /** Runs right before the write with whether the clip is audio: refuses one that is not, or marks the dispatch. */
    @FunctionalInterface
    public interface Admit {
        void admit(boolean audio);
    }

    /** The clip a write names: a launcher slot (track UUID and name checked) or an arranger clip ref. */
    public static final class Clip {
        public final Object proxy;
        public final String trackId, name;
        public final JsonObject arrangerRef;

        Clip(Object proxy, String trackId, String name, JsonObject arrangerRef) {
            this.proxy = proxy;
            this.trackId = trackId;
            this.name = name;
            this.arrangerRef = arrangerRef;
        }
    }

    /** A located write: its clip and check, where a launcher clip is, and how its hold is lifted or kept. */
    public final class Write {
        public final Clip clip;
        final Runnable check;
        /** The launcher clip's location; null for an arranger clip. */
        final LauncherTargets.Loc at;
        /** The arranger session; null for a launcher clip. */
        final ArrangerModule.Session session;

        private volatile Object hold;
        private final LauncherState.Reservation reservation;

        private Write(
                Clip clip,
                Runnable check,
                LauncherTargets.Loc at,
                ArrangerModule.Session session,
                LauncherState.Reservation reservation) {
            this.clip = clip;
            this.check = check;
            this.at = at;
            this.session = session;
            this.reservation = reservation;
        }

        /** What was written read back: the slot hold or the arranger quarantine is lifted. */
        void settle() {
            if (session != null) session.settled();
            else if (reservation != null) state.release(reservation);
            else state.release(hold);
        }

        /** An unknown result that keeps the hold, with its next step. */
        JsonObject unresolved(Reason reason, String message) {
            return session != null
                    ? session.unresolved(reason, message)
                    : state.unresolved(new JsonObject(), reason, message);
        }
    }

    /** The native part of a write on the document thread; runs {@code dispatch} right before writing. */
    interface Body<A, T> {
        T run(A access, Write write, Runnable dispatch);
    }

    /** What the native value becomes, on the controller thread; completes {@code step}. */
    interface Then<T> {
        void run(HostOperation step, Write write, T value);
    }

    private final LauncherState state;
    private final ArrangerModule arranger;

    AudioClipWrite(LauncherState state, ArrangerModule arranger) {
        this.state = state;
        this.arranger = arranger;
    }

    static void requireAudio(boolean audio, String what) {
        if (!audio) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, what + " takes an audio clip.");
    }

    /**
     * Runs {@code body} on the clip {@code ref} names under a child step of {@code op}, after {@code claim} (which may
     * refuse); {@code then} gets its value and {@code done} the step's result. With {@code holds}, the dispatch holds
     * the launcher slot ({@code method} names the hold) or arranger writes; without, it only marks the request
     * dispatched.
     */
    <A extends Executor, T> void run(
            HostOperation op,
            JsonObject ref,
            String method,
            boolean holds,
            Runnable claim,
            PortHandle<A> port,
            Body<A, T> body,
            Then<T> then,
            Consumer<JsonObject> done) {
        HostOperation step = op.child();
        if (ArrangerEdits.isArranger(ref)) {
            ArrangerModule.Session s = arranger.open(op, ref, holds);
            A access = port.get(op);
            claim.run();
            Write write = new Write(new Clip(s.track, s.id, null, ref), s.check, null, s, null);
            step.result.whenComplete((result, error) -> {
                if (error != null && !s.dispatched()) op.fail(error);
                else done.accept(s.finish(result, error));
            });
            Runnable dispatch = holds
                    ? s.beforeWrite
                    : () -> {
                        s.check.run();
                        state.recheckDeclaredTransport(step);
                        step.markDispatched();
                    };
            state.scheduler.afterNative(
                    step,
                    access::execute,
                    () -> body.run(access, write, dispatch),
                    value -> then.run(step, write, value));
            return;
        }
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.guard(op, target);
            state.recheckDeclaredTransport(op);
            state.requireResolved(target.id(), target.scene());
            A access = port.get(op);
            claim.run();
            LauncherState.Reservation reservation = holds ? state.reserve(step, target, method) : null;
            Write write = new Write(
                    new Clip(
                            target.slot.api, target.id(), target.slot.api.name().get(), null),
                    state.nativeCheck(op, target),
                    at,
                    null,
                    reservation);
            step.result.whenComplete((result, error) -> {
                if (error != null) op.fail(error);
                else {
                    if (write.hold != null && Results.outcomeOf(result) == Outcome.UNKNOWN)
                        result.addProperty(
                                "next", state.heldNext(result.get("message").getAsString()));
                    done.accept(result);
                }
            });
            try {
                state.scheduler.afterNative(
                        step,
                        access::execute,
                        () -> body.run(access, write, () -> {
                            write.check.run();
                            state.recheckDeclaredTransport(step);
                            step.markDispatched();
                            if (reservation != null) write.hold = state.promote(reservation);
                        }),
                        value -> {
                            if (reservation != null && write.hold == null) state.releaseReservation(reservation);
                            then.run(step, write, value);
                        });
            } catch (RuntimeException | Error failure) {
                if (reservation != null) state.releaseReservation(reservation);
                throw failure;
            }
        });
    }
}
