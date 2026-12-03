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
    void anyOtherReadFailureFailsTheWrite() {
        fake.failure = Errors.notApplied(Reason.INTERNAL, "boom");
        boolean[] ran = {false};
        assertRpcError("internal", admit(dialogs, ran));
        assertFalse(ran[0]);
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
            assertTrue(delivered[0]);
            assertEquals(new JsonObject(), unknown);
        }
    }
}
