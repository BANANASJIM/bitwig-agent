package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Action;
import com.bitwig.extension.controller.api.Application;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import java.util.List;

/**
 * How a clip command reaches Bitwig (H1 route A): keyboard focus is moved to the Clip Launcher on the native document
 * thread and read back, then each action is invoked; Bitwig runs an action on the selection of the focused panel, the
 * launcher cursor clip. Focus not observed on the launcher is {@code not_applied} with nothing sent. The readback and
 * the invoke are one controller-thread hop apart, so a focus change by the user in between is not seen (the action then
 * runs on the panel focused at that moment). Route B′ (dispatching from the launcher widget, focus unchanged) is not
 * probed on a host yet; it would replace this class.
 */
final class LauncherDispatch {
    private final LauncherState state;
    private final Application application;

    LauncherDispatch(LauncherState state, Application application) {
        this.state = state;
        this.application = application;
    }

    static RpcException notFocused() {
        return Errors.notApplied(
                Reason.NOT_READY,
                "Keyboard focus did not reach the Clip Launcher; nothing was sent. Show the Clip Launcher in the "
                        + "Arrange view and close any dialog, then retry.");
    }

    /**
     * Focuses the launcher, resolves every action before dispatching, promotes the slot hold via {@code beforeInvoke},
     * then invokes each action while recording attempted action ids and runs {@code dispatched}.
     */
    void dispatch(
            HostOperation op,
            LauncherState.Target target,
            ClipCommands.Access access,
            List<String> actions,
            List<String> attempted,
            Runnable beforeInvoke,
            Runnable dispatched) {
        Runnable check = state.nativeCheck(op, target);
        state.scheduler.afterNative(op, access::execute, () -> access.focusLauncher(check), focused -> {
            if (!focused) throw notFocused();
            state.cursorGuard(op, target);
            state.recheckDeclaredTransport(op);
            Action[] resolved = new Action[actions.size()];
            for (int i = 0; i < actions.size(); i++) {
                Action action = application.getAction(actions.get(i));
                if (action == null)
                    throw Errors.notApplied(
                            Reason.HOST_REFUSED,
                            "Bitwig action " + actions.get(i) + " is not available; nothing was sent.");
                resolved[i] = action;
            }
            op.markDispatched();
            beforeInvoke.run();
            for (int i = 0; i < actions.size(); i++) {
                if (i > 0) state.cursorGuard(op, target);
                attempted.add(actions.get(i));
                resolved[i].invoke();
            }
            dispatched.run();
        });
    }
}
