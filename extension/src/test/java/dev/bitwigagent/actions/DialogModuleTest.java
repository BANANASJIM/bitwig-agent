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
    void aReplacementEvenWithTheSameTitleAndButtonsCannotReceiveTheAnswer() {
        Dialogs.Dialog first = FakeDialogs.TEMPO;
        for (Dialogs.Dialog replacement : new Dialogs.Dialog[] {
            new Dialogs.Dialog(new Object(), first.title, first.message, first.buttons),
            new Dialogs.Dialog(first.identity, "Changed", null, first.buttons),
            new Dialogs.Dialog(first.identity, first.title, null, List.of("yes")),
            null
        }) {
            fake.shown = first;
            HostOperation op = f.submit(
                    module,
                    DialogModule.METHOD,
                    HostFixture.json("{\"button\":\"no\",\"expect\":{\"title\":\"Import Tempo Automation\"}}"));
            f.next(); // first native observation is waiting to return to the controller
            fake.shown = replacement;
            f.drain();
            assertRpcError("target_changed", op);
            assertFalse(op.dispatched());
            assertTrue(invoked.isEmpty());
            assertTrue(f.services.holds.list().isEmpty());
        }
    }

    @Test
    void theFinalCheckAndInvocationShareOneDocumentTask() {
        List<Runnable> queue = new ArrayList<>();
        Dialogs queued = new Dialogs(f.services.scheduler, op -> new Dialogs.Access() {
            public void execute(Runnable work) {
                queue.add(work);
            }

            public Dialogs.Dialog open() {
                return fake.open();
            }
        });
        DialogModule answering = new DialogModule(
                f.services.scheduler, f.application.proxy(Application.class), queued, f.services.holds);
        HostOperation op = f.start(answering, DialogModule.METHOD, HostFixture.json("{\"button\":\"yes\"}"));
        queue.remove(0).run();
        f.drain();
        assertTrue(invoked.isEmpty());
        assertFalse(op.dispatched());
        assertRpcError("busy", () -> f.services.holds.ack(DialogModule.HOLD));
        queue.remove(0).run();
        assertEquals(2, fake.reads);
        assertEquals(List.of("Dialog: Yes"), invoked);
        f.drain();
        queue.remove(0).run();
        f.drain();
        assertOutcome("applied", op);
    }

    @Test
    void aFailedIdentityReadDoesNotPressAnything() {
        HostOperation op = f.submit(module, DialogModule.METHOD, HostFixture.json("{\"button\":\"yes\"}"));
        f.next();
        fake.failure = FakeDialogs.unavailable();
        f.drain();
        assertRpcError("native_unavailable", op);
        assertFalse(op.dispatched());
        assertTrue(invoked.isEmpty());
        assertTrue(f.services.holds.list().isEmpty());
    }
}
