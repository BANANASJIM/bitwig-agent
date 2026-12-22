package dev.bitwigagent.actions;

import com.bitwig.extension.controller.api.Action;
import com.bitwig.extension.controller.api.Application;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.Dialogs;
import java.util.Map;
import java.util.Set;

/** dialog.answer: one button of the open modal dialog, pressed through Bitwig's own dialog actions. */
public final class DialogModule implements HostModule {
    static final String METHOD = "dialog.answer";
    static final String HOLD = "dialog";
    /** Bitwig's actions that press a dialog's buttons, by button name. */
    static final Map<String, String> ACTIONS =
            Map.of("yes", "Dialog: Yes", "no", "Dialog: No", "ok", "Dialog: OK", "cancel", "Cancel Dialog");

    private final Scheduler scheduler;
    private final Application application;
    private final Dialogs dialogs;
    private final Holds holds;

    public DialogModule(Scheduler scheduler, Application application, Dialogs dialogs, Holds holds) {
        this.scheduler = scheduler;
        this.application = application;
        this.dialogs = dialogs;
        this.holds = holds;
    }

    @Override
    public Set<String> methods() {
        return Set.of(METHOD);
    }

    @Override
    public void validate(String method, JsonObject params) {
        Params.fields(params, Set.of("button"), Set.of("expect"));
        Params.string(params, "button");
        if (params.has("expect")) Params.fields(params.getAsJsonObject("expect"), Set.of("title"), Set.of());
    }

    private void requireFree() {
        if (!holds.held(HOLD)) return;
        for (Holds.View hold : holds.list())
            if (hold.id.equals(HOLD) && !hold.ackable)
                throw Errors.notApplied(Reason.BUSY, "Another dialog.answer is waiting for a dialog to close.");
        throw holds.blocked(HOLD, "An earlier dialog.answer has an unknown outcome.", "Inspect status.dialog");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        requireFree();
        String button = params.get("button").getAsString();
        dialogs.read(op, seen -> {
            requireFree();
            if (!seen.observed)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "This host's dialogs cannot be read natively.");
            Dialogs.Dialog dialog = seen.dialog;
            if (dialog == null) throw Errors.notApplied(Reason.TARGET_NOT_FOUND, "No modal dialog is open.", "status");
            if (params.has("expect")) expect(dialog, params.getAsJsonObject("expect"));
            if (!dialog.buttons.contains(button))
                throw Errors.invalid("The dialog \"" + dialog.title + "\" shows the buttons " + dialog.buttons + ".");
            String actionName = ACTIONS.get(button);
            Action action = application.getAction(actionName);
            if (action == null)
                throw Errors.notApplied(
                        Reason.UNKNOWN_NAME, "Dialog action \"" + actionName + "\" is absent from the host catalog.");
            String unresolved =
                    "dialog.answer " + button + " on \"" + dialog.title + "\" was not observed to close it.";
            op.markDispatched();
            holds.inFlight(
                    HOLD, op, "dialog.answer " + button + " on \"" + dialog.title + "\" is waiting for it to close.");
            op.result.whenComplete((result, error) -> {
                if (holds.release(HOLD, op)) holds.place(HOLD, unresolved);
            });
            action.invoke();
            awaitClosed(op, dialog, button, unresolved, scheduler.observeUntil(op));
        });
    }

    private static void expect(Dialogs.Dialog dialog, JsonObject expect) {
        if (dialog.title.equals(expect.get("title").getAsString())) return;
        JsonObject observed = new JsonObject();
        observed.addProperty("title", dialog.title);
        throw Errors.expectMismatch("The open dialog is another one: \"" + dialog.title + "\".", observed);
    }

    private void awaitClosed(HostOperation op, Dialogs.Dialog dialog, String button, String unresolved, long until) {
        dialogs.read(op, seen -> {
            if (seen.observed && (seen.dialog == null || seen.dialog.identity != dialog.identity)) {
                holds.release(HOLD, op);
                JsonObject out = new JsonObject();
                Results.stamp(out, Outcome.APPLIED, Verification.NATIVE_READBACK);
                out.addProperty("button", button);
                out.add("answered", dialog.json());
                if (seen.dialog != null) out.add("dialog", seen.dialog.json());
                op.result.complete(out);
            } else if (scheduler.expired(until)) {
                holds.release(HOLD, op);
                holds.place(HOLD, unresolved);
                throw Errors.unknown(
                        Reason.NOT_OBSERVED,
                        "Bitwig's \"" + ACTIONS.get(button) + "\" was invoked once, but the dialog \"" + dialog.title
                                + "\" was not observed closed.",
                        "Inspect status.dialog, then ack " + HOLD + "; never answer again blindly.");
            } else scheduler.schedule(op, () -> awaitClosed(op, dialog, button, unresolved, until), Scheduler.POLL_MS);
        });
    }
}
