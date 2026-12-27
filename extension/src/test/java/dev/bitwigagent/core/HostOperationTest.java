package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

public final class HostOperationTest {
    private static JsonObject result(Outcome outcome) {
        JsonObject out = new JsonObject();
        out.addProperty("outcome", outcome.wire());
        return out;
    }

    @Test
    void theWitnessSeesAnUnknownResultBeforeItIsDelivered() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        List<Runnable> deliveries = new ArrayList<>();
        op.witness = (seen, unknown, deliver) -> {
            assertSame(op, seen);
            unknown.addProperty("seen", true);
            deliveries.add(deliver);
        };
        assertTrue(op.result.complete(result(Outcome.UNKNOWN)));
        assertFalse(op.result.isDone(), "held until the witness delivers it");
        deliveries.get(0).run();
        assertTrue(op.result.join().get("seen").getAsBoolean());
        assertEquals(1, deliveries.size());
    }

    @Test
    void otherResultsAreDeliveredAtOnce() {
        for (JsonObject value : List.of(result(Outcome.NOT_APPLIED), new JsonObject())) {
            HostOperation op = new HostOperation(Long.MAX_VALUE);
            op.witness = (seen, unknown, deliver) -> fail("only an unknown result is witnessed");
            assertTrue(op.result.complete(value));
            assertSame(value, op.result.join());
        }
    }

    @Test
    void aSecondUnknownCompletionIsNotWitnessedAgain() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        int[] seen = {0};
        op.witness = (operation, unknown, deliver) -> {
            seen[0]++;
            deliver.run();
        };
        op.result.complete(result(Outcome.UNKNOWN));
        assertFalse(op.result.complete(result(Outcome.UNKNOWN)));
        assertEquals(1, seen[0]);
    }

    @Test
    void isTerminalDuringWitnessAnnotationBlocksCompetingCompletionsAndExpiry() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        List<Runnable> deliveries = new ArrayList<>();
        op.witness = (operation, unknown, deliver) -> {
            unknown.addProperty("witnessed", true);
            deliveries.add(deliver);
        };
        assertFalse(op.isTerminal());
        assertTrue(op.result.complete(result(Outcome.UNKNOWN)));
        assertTrue(op.isTerminal());
        assertFalse(op.result.isDone());
        assertFalse(op.result.complete(result(Outcome.NOT_APPLIED)));
        assertFalse(op.result.completeExceptionally(Errors.notApplied(Reason.CANCELLED, "late")));
        assertFalse(((dev.bitwigagent.rpc.RpcServer.Expiring) op.result).expire());
        deliveries.get(0).run();
        assertTrue(op.result.join().get("witnessed").getAsBoolean());

        HostOperation failed = new HostOperation(Long.MAX_VALUE);
        assertTrue(failed.result.completeExceptionally(Errors.notApplied(Reason.CANCELLED, "stopped")));
        assertTrue(failed.isTerminal());
        assertFalse(failed.result.complete(result(Outcome.NOT_APPLIED)));
        assertFalse(failed.result.completeExceptionally(Errors.notApplied(Reason.DEADLINE, "late")));
        assertFalse(((dev.bitwigagent.rpc.RpcServer.Expiring) failed.result).expire());
    }

    @Test
    void markDispatchedRefusesAlreadyTerminalOperation() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        assertTrue(op.result.completeExceptionally(Errors.notApplied(Reason.CANCELLED, "stopped")));
        RpcException thrown = assertThrows(RpcException.class, op::markDispatched);
        assertEquals(Reason.INTERNAL, thrown.reason);
        assertFalse(op.dispatched());
    }

    @Test
    void childPreservesSafetyAtEnqueueAndTransportAndPropagatesDispatch() {
        HostOperation parent = new HostOperation(12345L, "arranger.list");
        SafetyObservation snapshot = new SafetyObservation(4, false, false, false);
        parent.safetyAtEnqueue = snapshot;
        parent.transport = MethodSpecs.Transport.STOPPED;

        HostOperation child = parent.child();
        HostOperation grandchild = child.child();
        assertEquals(12345L, child.deadline);
        assertEquals("arranger.list", child.inspect);
        assertSame(snapshot, child.safetyAtEnqueue);
        assertEquals(MethodSpecs.Transport.STOPPED, child.transport);
        assertFalse(parent.dispatched());
        assertFalse(child.isTerminal());
        assertFalse(grandchild.isTerminal());
        child.markDispatched();
        assertTrue(child.dispatched());
        assertTrue(parent.dispatched());
        ((dev.bitwigagent.rpc.RpcServer.Expiring) parent.result).abandon(Errors.of(Reason.DEADLINE, "timed out", true));
        assertTrue(parent.isTerminal());
        assertTrue(child.isTerminal(), "abandoning parent fences child operations");
        assertTrue(grandchild.isTerminal(), "abandoning parent fences nested child operations");
        assertTrue(child.result.isDone(), "abandoning parent completes child result");
        assertTrue(grandchild.result.isDone(), "abandoning parent completes grandchild result");
    }

    @Test
    void abandonCompletesDispatchedWitnessStalledAndReadOperationsWithoutCancelling() {
        HostOperation dispatched = new HostOperation(Long.MAX_VALUE, "status");
        boolean[] witnessed = {false};
        dispatched.witness = (o, u, deliver) -> {
            witnessed[0] = true;
            deliver.run();
        };
        dispatched.markDispatched();
        dispatched.job = dev.bitwigagent.recovery.JobsModule.job("render:7", "export.audio", "unknown");
        RpcException deadline = Errors.of(Reason.DEADLINE, "timed out", true);
        JsonObject wire = ((dev.bitwigagent.rpc.RpcServer.Expiring) dispatched.result).abandon(deadline);
        assertNotNull(wire);
        assertTrue(dispatched.isTerminal());
        assertTrue(dispatched.result.isDone());
        assertFalse(dispatched.result.isCancelled());
        assertFalse(witnessed[0]);
        JsonObject unknown = dispatched.result.join();
        assertEquals(unknown, wire);
        assertNotSame(unknown, wire, "wire payload is a defensive copy");
        assertEquals("unknown", unknown.get("outcome").getAsString());
        assertEquals("deadline", unknown.get("reason").getAsString());
        assertEquals("status", unknown.get("next").getAsString());
        assertEquals("render:7", unknown.getAsJsonObject("job").get("id").getAsString());
        assertFalse(dispatched.result.complete(result(Outcome.NOT_APPLIED)));
        assertNull(((dev.bitwigagent.rpc.RpcServer.Expiring) dispatched.result).abandon(deadline));

        HostOperation stalledWitness = new HostOperation(Long.MAX_VALUE, "status");
        List<Runnable> held = new ArrayList<>();
        stalledWitness.witness = (o, u, deliver) -> held.add(deliver);
        stalledWitness.markDispatched();
        assertTrue(stalledWitness.result.complete(result(Outcome.UNKNOWN)));
        assertTrue(stalledWitness.isTerminal());
        assertFalse(stalledWitness.result.isDone());
        assertNotNull(((dev.bitwigagent.rpc.RpcServer.Expiring) stalledWitness.result).abandon(deadline));
        assertTrue(stalledWitness.result.isDone());
        assertFalse(stalledWitness.result.isCancelled());
        assertEquals("deadline", stalledWitness.result.join().get("reason").getAsString());
        held.get(0).run();
        assertEquals("deadline", stalledWitness.result.join().get("reason").getAsString());

        HostOperation read = new HostOperation(Long.MAX_VALUE);
        RpcException readDeadline = Errors.notApplied(Reason.DEADLINE, "read timed out");
        assertNull(((dev.bitwigagent.rpc.RpcServer.Expiring) read.result).abandon(readDeadline));
        assertTrue(read.result.isCompletedExceptionally());
        assertFalse(read.result.isCancelled());
        assertEquals(Reason.DEADLINE, Errors.cause(assertThrows(RuntimeException.class, read.result::join)).reason);
        assertEquals(Reason.INTERNAL, assertThrows(RpcException.class, read::markDispatched).reason);
    }

    @Test
    void childMarkDispatchedBlocksParentExpiryAndTerminalChildDoesNotTaintParent() {
        HostOperation parent = new HostOperation(Long.MAX_VALUE, "arranger.list");
        HostOperation deadChild = parent.child();
        assertTrue(((dev.bitwigagent.rpc.RpcServer.Expiring) deadChild.result).expire());
        assertEquals(Reason.DEADLINE, assertThrows(RpcException.class, deadChild::markDispatched).reason);
        assertFalse(parent.dispatched(), "expired child must not mark parent dispatched");

        HostOperation terminalChild = parent.child();
        assertTrue(terminalChild.result.completeExceptionally(Errors.notApplied(Reason.CANCELLED, "stopped")));
        assertEquals(Reason.INTERNAL, assertThrows(RpcException.class, terminalChild::markDispatched).reason);
        assertFalse(parent.dispatched(), "terminal child must not mark parent dispatched");

        HostOperation liveChild = parent.child();
        liveChild.markDispatched();
        assertTrue(parent.dispatched());
        assertFalse(
                ((dev.bitwigagent.rpc.RpcServer.Expiring) parent.result).expire(),
                "parent cannot expire claiming nothing changed once a child dispatched");
    }
}
