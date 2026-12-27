package dev.bitwigagent.core;

import com.google.gson.JsonObject;
import dev.bitwigagent.rpc.RpcServer;
import java.util.concurrent.CompletableFuture;
import java.util.function.Supplier;

/** One request's deadline and outcome, shared by controller and native document callbacks. */
public final class HostOperation {
    public final long deadline;
    public final CompletableFuture<JsonObject> result = new Result();
    private volatile boolean dispatched;

    private boolean expired;
    private volatile boolean terminal;
    private final HostOperation parent;
    public volatile SafetyObservation safetyAtEnqueue;
    /** The transport state the method declares in its requires; admitted before dispatch, re-checked by modules. */
    public volatile MethodSpecs.Transport transport;
    /** The long job this request dispatched, as its job descriptor; an unknown result carries it for jobs.get. */
    public volatile JsonObject job;

    public volatile Supplier<JsonObject> pending;

    /** The read an unknown result points at when it names none: the request's method spec says which. */
    public volatile String inspect;
    /** Sees this request's unknown result before it is delivered; set for writes. */
    public volatile Witness witness;

    /** Adds what it observes to an unknown result, then delivers it once. */
    @FunctionalInterface
    public interface Witness {
        void annotate(HostOperation op, JsonObject unknown, Runnable deliver);
    }

    public HostOperation(long deadline) {
        this(deadline, null);
    }

    public HostOperation(long deadline, String inspect) {
        this(deadline, inspect, null);
    }

    private HostOperation(long deadline, String inspect, HostOperation parent) {
        this.deadline = deadline;
        this.inspect = inspect;
        this.parent = parent;
    }

    public HostOperation child() {
        HostOperation step = new HostOperation(deadline, inspect, this);
        step.safetyAtEnqueue = safetyAtEnqueue;
        step.transport = transport;
        result.whenComplete((value, error) -> {
            if (!step.result.isDone())
                step.result.completeExceptionally(
                        error != null
                                ? error
                                : Errors.of(Reason.CANCELLED, "Parent operation completed.", step.dispatched()));
        });
        return step;
    }

    private final class Result extends CompletableFuture<JsonObject> implements RpcServer.Expiring {
        @Override
        public boolean complete(JsonObject value) {
            assert Results.leafRuleHolds(value) : "an applied result carries verification: " + value;
            Witness seeing = null;
            synchronized (HostOperation.this) {
                if (terminal || isDone()) return false;
                terminal = true;
                if (witness != null && value.has("outcome") && Results.outcomeOf(value) == Outcome.UNKNOWN) {
                    seeing = witness;
                    witness = null;
                }
            }
            if (seeing == null) return super.complete(value);
            seeing.annotate(HostOperation.this, value, () -> super.complete(value));
            return true;
        }

        @Override
        public boolean completeExceptionally(Throwable ex) {
            synchronized (HostOperation.this) {
                if (terminal || isDone()) return false;
                terminal = true;
            }
            return super.completeExceptionally(ex);
        }

        @Override
        public boolean expire() {
            synchronized (HostOperation.this) {
                if (dispatched || terminal || isDone()) return false;
                expired = true;
                terminal = true;
            }
            super.completeExceptionally(
                    Errors.notApplied(Reason.DEADLINE, "Nothing was dispatched before the deadline; nothing changed."));
            return true;
        }

        @Override
        public JsonObject abandon(RpcException error) {
            synchronized (HostOperation.this) {
                if (isDone()) return null;
                terminal = true;
                witness = null;
            }
            if (dispatched || error.unknown) {
                JsonObject unknown = Errors.unknownResult(error, inspect);
                if (job != null) unknown.add("job", job);
                super.complete(unknown);
                return unknown.deepCopy();
            }
            super.completeExceptionally(error);
            return null;
        }
    }

    public boolean isTerminal() {
        return terminal || result.isDone() || (parent != null && parent.isTerminal());
    }

    public boolean dispatched() {
        return dispatched;
    }

    /** Called right before the native call; an operation the transport already expired never dispatches. */
    public synchronized void markDispatched() {
        if (expired) throw Errors.notApplied(Reason.DEADLINE, "The request expired before dispatch; nothing was sent.");
        if (terminal)
            throw Errors.notApplied(
                    Reason.INTERNAL, "The request already completed before dispatch; nothing was sent.");
        if (parent != null) parent.markDispatched();
        dispatched = true;
    }

    /** Before dispatch a failure is an error (nothing changed); after it, a result with outcome unknown. */
    public void fail(Throwable error) {
        RpcException rpc = error instanceof RpcException
                ? (RpcException) error
                : Errors.notApplied(Reason.INTERNAL, "Internal failure: " + error);
        Supplier<JsonObject> handle = pending;
        if (handle != null && rpc.is(Reason.DEADLINE)) {
            result.complete(handle.get());
            return;
        }
        if (dispatched || rpc.unknown) {
            JsonObject unknown = Errors.unknownResult(rpc, inspect);
            if (job != null) unknown.add("job", job);
            result.complete(unknown);
        } else result.completeExceptionally(rpc);
    }
}
