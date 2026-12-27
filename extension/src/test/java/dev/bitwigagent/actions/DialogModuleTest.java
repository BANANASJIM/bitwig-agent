package dev.bitwigagent.actions;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.Action;
import com.bitwig.extension.controller.api.Application;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.Dialogs;
import dev.bitwigagent.host.FakeDialogs;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Host-free dialog.answer on a simulated dialog; not native acceptance. */
public final class DialogModuleTest {
    private final HostFixture f = new HostFixture();
    private final FakeDialogs fake = new FakeDialogs();
    private final DialogModule module = f.services.dialogModule(fake);
    private final List<String> invoked = new ArrayList<>();
    /** What the dialog shows once a button is pressed: none by default. */
    private Dialogs.Dialog after;

    DialogModuleTest() {
        fake.shown = FakeDialogs.TEMPO;
        f.application.on("getAction", args -> {
            FakeHost action = new FakeHost("action");
            action.on("invoke", none -> {
                invoked.add((String) args[0]);
                fake.shown = after;
                return null;
            });
            return action.proxy(Action.class);
        });
    }

    private HostOperation answer(String params) {
        HostOperation op = f.submit(module, DialogModule.METHOD, HostFixture.json(params));
        f.drain();
        return op;
    }

    /** An applied example for the result contract. */
    public static JsonObject example() {
        return new DialogModuleTest().answer("{\"button\":\"no\"}").result.join();
    }

    @Test
    void theButtonIsPressedOnceAndTheDialogObservedClosed() {
        JsonObject result = assertOutcome(
                "applied", answer("{\"button\":\"no\",\"expect\":{\"title\":\"Import Tempo Automation\"}}"));
        assertEquals(List.of("Dialog: No"), invoked);
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals("no", result.get("button").getAsString());
        assertEquals(FakeDialogs.TEMPO.json(), result.get("answered"));
        assertFalse(result.has("dialog"), "no dialog opened next");
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void aDialogThatOpensNextIsNamed() {
        after = new Dialogs.Dialog(new Object(), "Second", null, List.of("ok"));
        JsonObject result = assertOutcome("applied", answer("{\"button\":\"yes\"}"));
        assertEquals(List.of("Dialog: Yes"), invoked);
        assertEquals("Second", result.getAsJsonObject("dialog").get("title").getAsString());
    }

    @Test
    void everyButtonHasItsOwnAction() {
        fake.shown = new Dialogs.Dialog(new Object(), "All", null, List.of("yes", "no", "ok", "cancel"));
        for (String button : List.of("ok", "cancel")) {
            fake.shown = new Dialogs.Dialog(new Object(), "All", null, List.of(button));
            assertOutcome("applied", answer("{\"button\":\"" + button + "\"}"));
        }
        assertEquals(List.of("Dialog: OK", "Cancel Dialog"), invoked);
    }

    @Test
    void nothingIsPressedWithoutADialog() {
        fake.shown = null;
        assertEquals("status", assertRpcError("target_not_found", answer("{\"button\":\"no\"}")).next);
        assertTrue(invoked.isEmpty());
    }

    @Test
    void anotherDialogIsRefused() {
        RpcException stale = assertRpcError(
                "target_changed", answer("{\"button\":\"no\",\"expect\":{\"title\":\"Recover Projects\"}}"));
        assertEquals("Import Tempo Automation", stale.observed.get("title").getAsString());
        assertTrue(invoked.isEmpty());
    }

    @Test
    void aButtonTheDialogDoesNotShowIsRefused() {
        RpcException refused = assertRpcError("invalid_params", answer("{\"button\":\"ok\"}"));
        assertTrue(refused.getMessage().contains("[yes, no]"), refused.getMessage());
        assertTrue(invoked.isEmpty());
    }

    @Test
    void aHostThatCannotReadDialogsPressesNothing() {
        fake.failure = FakeDialogs.unavailable();
        assertRpcError("native_unavailable", answer("{\"button\":\"no\"}"));
        assertTrue(invoked.isEmpty());
    }

    @Test
    void aDialogThatStaysOpenIsUnknownAndHeld() {
        after = FakeDialogs.TEMPO;
        JsonObject result = assertUnknown("not_observed", answer("{\"button\":\"no\"}"));
        assertTrue(
                result.get("next").getAsString().contains("ack dialog; never answer again blindly"), result.toString());
        assertEquals(List.of("Dialog: No"), invoked, "pressed once, never again");
        assertEquals(DialogModule.HOLD, f.services.holds.list().get(0).id);
        assertRpcError("unresolved", answer("{\"button\":\"no\"}"));
        assertEquals(1, invoked.size(), "the hold refuses another answer");
    }

    @Test
    void unobservedReadDuringPollingIsNotAppliedAndBecomesUnknown() {
        f.application.on("getAction", args -> {
            FakeHost action = new FakeHost("action");
            action.on("invoke", none -> {
                invoked.add((String) args[0]);
                fake.failure = new IllegalStateException("read failed");
                return null;
            });
            return action.proxy(Action.class);
        });
        JsonObject result = assertUnknown("not_observed", answer("{\"button\":\"no\"}"));
        assertEquals(List.of("Dialog: No"), invoked);
        assertTrue(result.get("next").getAsString().contains("ack dialog"), result.toString());
        assertEquals(1, f.services.holds.list().size());
        assertTrue(f.services.holds.list().get(0).ackable);
    }

    @Test
    void transientUnobservedReadKeepsPollingUntilClosed() {
        int[] polls = {0};
        Dialogs flaky = new Dialogs(f.services.scheduler, op -> new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
            }

            @Override
            public Dialogs.Dialog open() {
                int n = polls[0]++;
                if (n < 2) return FakeDialogs.TEMPO;
                if (n == 2) throw new IllegalStateException("transient");
                return null;
            }
        });
        DialogModule m =
                new DialogModule(f.services.scheduler, f.application.proxy(Application.class), flaky, f.services.holds);
        HostOperation op = f.submit(m, DialogModule.METHOD, HostFixture.json("{\"button\":\"no\"}"));
        f.drain();
        assertOutcome("applied", op);
        assertTrue(polls[0] >= 4);
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void missingActionIsRefusedBeforeDispatchWithoutPlacingAHold() {
        f.application.on("getAction", args -> null);
        HostOperation op = answer("{\"button\":\"no\"}");
        assertRpcError("unknown_name", op);
        assertFalse(op.dispatched());
        assertTrue(f.services.holds.list().isEmpty());
    }

    @Test
    void holdIsInFlightWhilePollingAndPromotesToAckableIfInvokeThrows() {
        after = FakeDialogs.TEMPO;
        HostOperation op = f.submit(module, DialogModule.METHOD, HostFixture.json("{\"button\":\"no\"}"));
        f.next();
        f.next();
        assertFalse(op.result.isDone());
        assertEquals(1, f.services.holds.list().size());
        assertFalse(f.services.holds.list().get(0).ackable);
        assertRpcError("busy", () -> f.services.holds.ack(DialogModule.HOLD));
        HostOperation concurrent = f.submit(module, DialogModule.METHOD, HostFixture.json("{\"button\":\"no\"}"));
        while (!concurrent.result.isDone()) f.next();
        assertRpcError("busy", concurrent);
        fake.shown = null;
        f.drain();
        assertOutcome("applied", op);
        assertTrue(f.services.holds.list().isEmpty());

        fake.shown = FakeDialogs.TEMPO;
        f.application.on("getAction", args -> {
            FakeHost action = new FakeHost("action");
            action.on("invoke", none -> {
                throw new IllegalStateException("host invoke exploded");
            });
            return action.proxy(Action.class);
        });
        HostOperation failed = answer("{\"button\":\"no\"}");
        assertUnknown("internal", failed);
        assertEquals(1, f.services.holds.list().size());
        assertTrue(f.services.holds.list().get(0).ackable);
    }

    @Test
    void requireClearDistinguishesBusyAndUnresolvedAtomically() {
        HostOperation op = new HostOperation(f.tasks.after(1000));
        f.services.holds.untilResult(DialogModule.HOLD, op, "active", "unresolved");
        assertRpcError("busy", () -> f.services.holds.requireClear(DialogModule.HOLD, "busy", "unresolved", "Inspect"));
        op.markDispatched();
        op.result.completeExceptionally(new IllegalStateException("failed"));
        RpcException blocked = assertRpcError(
                "unresolved", () -> f.services.holds.requireClear(DialogModule.HOLD, "busy", "unresolved", "Inspect"));
        assertTrue(blocked.next.contains("ack " + DialogModule.HOLD));
        f.services.holds.ack(DialogModule.HOLD);
        f.services.holds.requireClear(DialogModule.HOLD, "busy", "unresolved", "Inspect");
    }
}
