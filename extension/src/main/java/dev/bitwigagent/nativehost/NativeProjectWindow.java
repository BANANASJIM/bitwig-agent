package dev.bitwigagent.nativehost;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.lang.reflect.Method;

/**
 * The application and the document window of the project behind the controller Project proxy: what Bitwig's file
 * dialogs hand to the call they make with the chosen file (app.saveProject, app.exportMidi).
 */
final class NativeProjectWindow {
    /** The open project behind the proxy, the application and the project's document window. */
    static final class Target {
        final Object app, project, window;

        private Target(Object app, Object project, Object window) {
            this.app = app;
            this.project = project;
            this.window = window;
        }
    }

    private final NativeHost.Access a;
    private final Class<?> projectType, projectProxyType;
    private final Method application, target, window;

    NativeProjectWindow(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        application = a.exactMethod("app.singleton", a.type("app"), true);
        projectType = a.type("project");
        projectProxyType = a.type("proxy.project");
        target = a.exactMethod("proxy.controlSurface.target", Object.class, false);
        window = a.exactMethod("app.documentWindow", a.type("app.projectWindow"), false, projectType);
    }

    Object app() {
        Object app = a.invoke(application, null);
        if (app == null) throw Errors.notApplied(Reason.NOT_READY, "Native application is not ready.");
        return app;
    }

    /** Native document thread. */
    Target resolve(Object projectProxy) {
        if (!projectProxyType.isInstance(projectProxy))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Controller Project is not the native project proxy.");
        Object project = a.invoke(target, projectProxy);
        if (!projectType.isInstance(project))
            throw Errors.notApplied(Reason.NOT_READY, "Controller Project proxy is not bound to an open project.");
        Object app = app(), documentWindow = a.invoke(window, app, project);
        if (documentWindow == null)
            throw Errors.notApplied(Reason.NOT_READY, "The current project has no document window.");
        return new Target(app, project, documentWindow);
    }
}
