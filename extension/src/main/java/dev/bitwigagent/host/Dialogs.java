package dev.bitwigagent.host;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import java.util.List;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/**
 * The modal dialog Bitwig shows, read natively: a project write is refused while one is open, an unknown result names
 * it, and status reports it. A host without the binding cannot tell, and then nothing is refused.
 */
public final class Dialogs {
    public interface Access {
        void execute(Runnable work);

        /** The modal dialog holding the main window's keyboard focus, or null; on the native document thread. */
        Dialog open();
    }

    /** One open dialog: the native object (its identity) and what it shows. */
    public static final class Dialog {
        public final Object identity;
        public final String title, message;
        /** The buttons it shows, by dialog.answer name. */
        public final List<String> buttons;

        public Dialog(Object identity, String title, String message, List<String> buttons) {
            this.identity = identity;
            this.title = title;
            this.message = message;
            this.buttons = buttons;
        }

        public JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty("title", title);
            out.addProperty("message", message);
            JsonArray names = new JsonArray();
            buttons.forEach(names::add);
            out.add("buttons", names);
            return out;
        }

        String describe() {
            String text = message == null ? "" : message + "; ";
            return "\"" + title + "\" (" + text + "buttons " + String.join(", ", buttons) + ")";
        }
    }

    /** What a read saw: observed false when this host cannot tell; dialog null when none is open. */
    public static final class Seen {
        public final boolean observed;
        public final Dialog dialog;

        public Seen(boolean observed, Dialog dialog) {
            this.observed = observed;
            this.dialog = dialog;
        }
    }

    static final long ANNOTATE_TIMEOUT_MS = 500;
    private static final Seen UNOBSERVED = new Seen(false, null);

    private final Scheduler scheduler;
    private final PortHandle<Access> access;

    public Dialogs(Scheduler scheduler, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.access = access;
    }

    public void read(HostOperation op, Consumer<Seen> then) {
        Access port = port(op);
        if (port == null) {
            then.accept(UNOBSERVED);
            return;
        }
        try {
            scheduler.afterNative(op, port::execute, () -> seen(port), then);
        } catch (RuntimeException | Error notScheduled) {
            then.accept(UNOBSERVED);
        }
    }

    /** Re-read and invoke in the same document task. Returning to the controller between them could retarget the action. */
    public void press(HostOperation op, Dialog expected, String button, Runnable invoke, Runnable then) {
        Access port = access.get(op);
        scheduler.runNative(op, port::execute, () -> {
            scheduler.check(op);
            Seen current = seen(port);
            if (!current.observed)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Cannot confirm which dialog is open.");
            Dialog dialog = current.dialog;
            if (dialog == null
                    || dialog.identity != expected.identity
                    || !expected.title.equals(dialog.title)
                    || !dialog.buttons.contains(button))
                throw Errors.expectMismatch(
                        "The dialog changed before the button was pressed.", dialog == null ? null : dialog.json());
            op.markDispatched();
            invoke.run();
            scheduler.schedule(op, then, 0);
        });
    }

    /** Runs {@code then} unless a dialog is observed open: that refuses the write, which would wait behind it. */
    public void admit(HostOperation op, Runnable then) {
        read(op, seen -> {
            if (seen.dialog != null) throw refusal(seen.dialog);
            then.run();
        });
    }

    public void annotate(HostOperation op, JsonObject unknown, Runnable deliver) {
        Access port = port(new HostOperation(scheduler.now() + TimeUnit.MILLISECONDS.toNanos(ANNOTATE_TIMEOUT_MS)));
        if (port == null) {
            deliver.run();
            return;
        }
        AtomicBoolean delivered = new AtomicBoolean();
        Runnable once = () -> {
            if (delivered.compareAndSet(false, true)) deliver.run();
        };
        try {
            port.execute(() -> {
                Seen seen = seen(port);
                Runnable finish = () -> {
                    if (!delivered.compareAndSet(false, true)) return;
                    try {
                        if (seen.dialog != null) unknown.add("dialog", seen.dialog.json());
                    } catch (RuntimeException | Error ignored) {
                    } finally {
                        deliver.run();
                    }
                };
                try {
                    if (!scheduler.post(finish, 0)) finish.run();
                } catch (RuntimeException | Error notPosted) {
                    finish.run();
                }
            });
            if (!delivered.get() && !scheduler.post(once, ANNOTATE_TIMEOUT_MS)) once.run();
        } catch (RuntimeException | Error notScheduled) {
            once.run();
        }
    }

    static RpcException refusal(Dialog dialog) {
        return Errors.notApplied(
                Reason.DIALOG_OPEN,
                "Bitwig shows the modal dialog " + dialog.describe()
                        + ", so this write would wait behind it; nothing was sent.",
                "Answer it with dialog.answer {\"button\": <one of its buttons>, \"expect\": {\"title\": \""
                        + dialog.title + "\"}}, or ask the user to, then retry.");
    }

    private Access port(HostOperation op) {
        try {
            return access.get(op);
        } catch (RuntimeException | Error unbound) {
            return null;
        }
    }

    private static Seen seen(Access port) {
        try {
            return new Seen(true, port.open());
        } catch (RuntimeException | Error failed) {
            return UNOBSERVED;
        }
    }
}
