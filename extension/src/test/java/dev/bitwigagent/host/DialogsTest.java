package dev.bitwigagent.host;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Host-free: a project write waits for no dialog, an unknown result names the one open, status reports it. */
public final class DialogsTest {
    private final HostFixture f = new HostFixture();
    private final FakeDialogs fake = new FakeDialogs();
    private final Dialogs dialogs = f.services.dialogs(fake);

    private HostOperation admit(Dialogs dialogs, boolean[] ran) {
        HostOperation op = new HostOperation(f.tasks.after(5000));
        f.services.scheduler.schedule(op, () -> dialogs.admit(op, () -> ran[0] = true), 0);
        f.drain();
        return op;
    }

    @Test
    void aWriteIsAdmittedWhenNoDialogIsOpen() {
        boolean[] ran = {false};
        admit(dialogs, ran);
        assertTrue(ran[0]);
        assertEquals(1, fake.reads);
    }

    @Test
    void anOpenDialogRefusesTheWriteAndNamesHowToAnswerIt() {
        fake.shown = FakeDialogs.TEMPO;
        boolean[] ran = {false};
        RpcException refusal = assertRpcError("dialog_open", admit(dialogs, ran));
        assertFalse(ran[0], "nothing is sent behind the dialog");
        assertTrue(refusal.getMessage().contains("Import Tempo Automation"), refusal.getMessage());
        assertTrue(refusal.getMessage().contains("buttons yes, no"), refusal.getMessage());
        assertTrue(refusal.next.contains("dialog.answer"), refusal.next);
        assertTrue(refusal.next.contains("\"title\": \"Import Tempo Automation\""), refusal.next);
    }

    @Test
    void aDialogWithoutAMessageIsNamedByItsTitleAndButtons() {
        fake.shown = new Dialogs.Dialog(new Object(), "Export Audio", null, List.of("ok", "cancel"));
        RpcException refusal = assertRpcError("dialog_open", admit(dialogs, new boolean[] {false}));
        assertTrue(refusal.getMessage().contains("\"Export Audio\" (buttons ok, cancel)"), refusal.getMessage());
    }

    @Test
    void aHostThatCannotTellAdmitsTheWrite() {
        boolean[] ran = {false};
        admit(f.services.dialogs(null), ran);
        assertTrue(ran[0], "the simulated host has no native gate: the dialog is unobservable, not refused");
        fake.failure = FakeDialogs.unavailable();
        ran[0] = false;
        admit(dialogs, ran);
        assertTrue(ran[0], "a binding the table lacks is unobservable too");
    }

    @Test
    void anyFailureOfThePrivateReadAdmitsTheWrite() {
        RuntimeException internal = Errors.notApplied(Reason.INTERNAL, "boom");
        boolean[] ran = {false};
        fake.failure = internal;
        admit(dialogs, ran);
        assertTrue(ran[0], "a failing read is unobservable, never the write's failure");
        fake.failure = new IllegalStateException("host widget torn down");
        ran[0] = false;
        admit(dialogs, ran);
        assertTrue(ran[0]);
        fake.failure = null;
        fake.unreachable = internal;
        ran[0] = false;
        admit(dialogs, ran);
        assertTrue(ran[0], "an unreachable document thread is unobservable too");
        ran[0] = false;
        admit(
                new Dialogs(f.services.scheduler, op -> {
                    throw new IllegalStateException("binding broke");
                }),
                ran);
        assertTrue(ran[0], "a port that fails to bind for any reason is unobservable");
    }

    @Test
    void statusSeesAFailingReadAsUnobserved() {
        fake.failure = Errors.notApplied(Reason.INTERNAL, "boom");
        List<Dialogs.Seen> seen = new ArrayList<>();
        dialogs.read(new HostOperation(f.tasks.after(5000)), seen::add);
        f.drain();
        assertFalse(seen.get(0).observed);
    }

    @Test
    void anUnknownResultIsAlwaysDelivered() {
        for (RuntimeException failure :
                List.<RuntimeException>of(Errors.notApplied(Reason.INTERNAL, "boom"), new IllegalStateException())) {
            for (boolean unreachable : new boolean[] {false, true}) {
                fake.failure = unreachable ? null : failure;
                fake.unreachable = unreachable ? failure : null;
                JsonObject unknown = new JsonObject();
                boolean[] delivered = {false};
                dialogs.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> delivered[0] = true);
                f.drain();
                assertTrue(delivered[0], "the held unknown result reaches the caller: " + failure);
                assertEquals(new JsonObject(), unknown);
            }
        }
    }

    @Test
    void readReportsWhatWasSeen() {
        List<Dialogs.Seen> seen = new ArrayList<>();
        HostOperation op = new HostOperation(f.tasks.after(5000));
        dialogs.read(op, seen::add);
        f.drain();
        fake.shown = FakeDialogs.TEMPO;
        dialogs.read(op, seen::add);
        f.drain();
        f.services.dialogs(null).read(op, seen::add);
        assertTrue(seen.get(0).observed && seen.get(0).dialog == null);
        assertSame(FakeDialogs.TEMPO, seen.get(1).dialog);
        assertFalse(seen.get(2).observed);
    }

    @Test
    void anUnknownResultNamesTheOpenDialog() {
        fake.shown = FakeDialogs.TEMPO;
        JsonObject unknown = new JsonObject();
        boolean[] delivered = {false};
        dialogs.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> delivered[0] = true);
        assertFalse(delivered[0]);
        f.drain();
        assertTrue(delivered[0]);
        assertEquals(FakeDialogs.TEMPO.json(), unknown.get("dialog"));
        assertEquals(
                "Import Tempo Automation",
                unknown.getAsJsonObject("dialog").get("title").getAsString());
    }

    @Test
    void anUnknownResultIsDeliveredUnchangedWithoutADialog() {
        for (Dialogs host : List.of(dialogs, f.services.dialogs(null))) {
            JsonObject unknown = new JsonObject();
            boolean[] delivered = {false};
            host.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> delivered[0] = true);
            f.drain();
            assertTrue(delivered[0]);
            assertEquals(new JsonObject(), unknown);
        }
    }

    @Test
    void annotateDeliversInlineWhenSchedulerIsClosed() {
        fake.shown = FakeDialogs.TEMPO;
        f.services.scheduler.close();
        JsonObject unknown = new JsonObject();
        boolean[] delivered = {false};
        dialogs.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> delivered[0] = true);
        assertTrue(delivered[0]);
        assertEquals(FakeDialogs.TEMPO.json(), unknown.get("dialog"));
    }

    @Test
    void annotateBindsLazilyThroughCheckedPortOnFirstUnknownWrite() {
        fake.shown = FakeDialogs.TEMPO;
        Dialogs checked = new Dialogs(f.services.scheduler, op -> {
            f.services.scheduler.check(op);
            return fake;
        });
        HostOperation op = new HostOperation(f.tasks.after(5000));
        op.witness = checked::annotate;
        op.markDispatched();
        op.fail(Errors.of(Reason.NOT_OBSERVED, "not observed", true));
        f.drain();
        JsonObject result = op.result.join();
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals(FakeDialogs.TEMPO.json(), result.get("dialog"));
    }

    @Test
    void annotateBindsLazilyWithFreshDeadlineWhenOperationAlreadyExpired() {
        fake.shown = FakeDialogs.TEMPO;
        long[] seenDeadline = {0L};
        Dialogs checked = new Dialogs(f.services.scheduler, op -> {
            seenDeadline[0] = op.deadline;
            f.services.scheduler.check(op);
            return fake;
        });
        HostOperation op = new HostOperation(f.tasks.after(100));
        f.tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(250));
        assertTrue(f.services.scheduler.expired(op.deadline), "request deadline is already in the past");
        long nowAtFail = f.tasks.now();
        op.witness = checked::annotate;
        op.markDispatched();
        op.fail(Errors.of(Reason.DEADLINE, "deadline expired", true));
        f.drain();
        assertEquals(
                nowAtFail + java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(Dialogs.ANNOTATE_TIMEOUT_MS),
                seenDeadline[0],
                "lazy port binding gets a fresh bounded annotate deadline");
        JsonObject result = op.result.join();
        assertEquals("unknown", result.get("outcome").getAsString());
        assertEquals("deadline", result.get("reason").getAsString());
        assertEquals(FakeDialogs.TEMPO.json(), result.get("dialog"));
    }

    @Test
    void errorsFromPortOpenExecuteJsonAndSchedulerStillDeliverUnknownOnce() {
        Dialogs portError = new Dialogs(f.services.scheduler, op -> {
            throw new AssertionError("binding error");
        });
        boolean[] ran = {false};
        admit(portError, ran);
        assertTrue(ran[0]);
        JsonObject unknown = new JsonObject();
        int[] deliveries = {0};
        portError.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> deliveries[0]++);
        assertEquals(1, deliveries[0]);

        Dialogs openError = f.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
            }

            @Override
            public Dialogs.Dialog open() {
                throw new AssertionError("open error");
            }
        });
        ran[0] = false;
        admit(openError, ran);
        assertTrue(ran[0]);
        HostOperation opOpen = new HostOperation(f.tasks.after(5000));
        opOpen.witness = openError::annotate;
        opOpen.markDispatched();
        opOpen.fail(Errors.of(Reason.NOT_OBSERVED, "not observed", true));
        f.drain();
        assertTrue(opOpen.result.isDone());
        assertEquals("unknown", opOpen.result.join().get("outcome").getAsString());

        Dialogs execError = f.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                throw new AssertionError("execute error");
            }

            @Override
            public Dialogs.Dialog open() {
                return FakeDialogs.TEMPO;
            }
        });
        ran[0] = false;
        admit(execError, ran);
        assertTrue(ran[0]);
        HostOperation opExec = new HostOperation(f.tasks.after(5000));
        opExec.witness = execError::annotate;
        opExec.markDispatched();
        opExec.fail(Errors.of(Reason.NOT_OBSERVED, "not observed", true));
        f.drain();
        assertTrue(opExec.result.isDone());
        assertEquals("unknown", opExec.result.join().get("outcome").getAsString());

        Dialogs execRunsThenThrows = f.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
                f.drain();
                throw new AssertionError("post-execute error");
            }

            @Override
            public Dialogs.Dialog open() {
                return FakeDialogs.TEMPO;
            }
        });
        deliveries[0] = 0;
        execRunsThenThrows.annotate(new HostOperation(f.tasks.after(5000)), new JsonObject(), () -> deliveries[0]++);
        assertEquals(1, deliveries[0]);

        Dialogs brokenDialog = f.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
            }

            @Override
            public Dialogs.Dialog open() {
                return new Dialogs.Dialog(new Object(), "Broken", null, null);
            }
        });
        deliveries[0] = 0;
        JsonObject brokenUnknown = new JsonObject();
        brokenDialog.annotate(new HostOperation(f.tasks.after(5000)), brokenUnknown, () -> deliveries[0]++);
        f.drain();
        assertEquals(1, deliveries[0]);
        assertEquals(new JsonObject(), brokenUnknown);

        HostFixture tornDown = new HostFixture();
        FakeDialogs tornDialogsFake = new FakeDialogs();
        tornDialogsFake.shown = FakeDialogs.TEMPO;
        Dialogs tornDialogs = tornDown.services.dialogs(tornDialogsFake);
        tornDown.host.on("scheduleTask", args -> {
            throw new AssertionError("host schedule error");
        });
        HostOperation opPost = new HostOperation(tornDown.tasks.after(5000));
        opPost.witness = tornDialogs::annotate;
        opPost.markDispatched();
        opPost.fail(Errors.of(Reason.NOT_OBSERVED, "not observed", true));
        assertTrue(opPost.result.isDone());
        JsonObject postedResult = opPost.result.join();
        assertEquals("unknown", postedResult.get("outcome").getAsString());
        assertEquals(FakeDialogs.TEMPO.json(), postedResult.get("dialog"));
    }

    @Test
    void annotateFallbackDeliversUnknownOnceWhenDocumentThreadDropsRunnable() {
        List<Runnable> dropped = new ArrayList<>();
        Dialogs stalled = f.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                dropped.add(work);
            }

            @Override
            public Dialogs.Dialog open() {
                return FakeDialogs.TEMPO;
            }
        });
        JsonObject unknown = new JsonObject();
        int[] deliveries = {0};
        long start = f.tasks.now();
        stalled.annotate(new HostOperation(f.tasks.after(5000)), unknown, () -> deliveries[0]++);
        assertEquals(1, dropped.size());
        assertEquals(0, deliveries[0]);
        assertEquals(1, f.tasks.size());
        f.drain();
        assertEquals(1, deliveries[0]);
        assertEquals(
                java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(Dialogs.ANNOTATE_TIMEOUT_MS), f.tasks.now() - start);
        assertEquals(new JsonObject(), unknown);
        dropped.get(0).run();
        f.drain();
        assertEquals(1, deliveries[0]);
        assertEquals(new JsonObject(), unknown);

        HostFixture closedFixture = new HostFixture();
        Dialogs closing = closedFixture.services.dialogs(new Dialogs.Access() {
            @Override
            public void execute(Runnable work) {
                closedFixture.services.scheduler.close();
            }

            @Override
            public Dialogs.Dialog open() {
                return FakeDialogs.TEMPO;
            }
        });
        int[] closedDeliveries = {0};
        closing.annotate(
                new HostOperation(closedFixture.tasks.after(5000)), new JsonObject(), () -> closedDeliveries[0]++);
        assertEquals(1, closedDeliveries[0]);
    }
}
