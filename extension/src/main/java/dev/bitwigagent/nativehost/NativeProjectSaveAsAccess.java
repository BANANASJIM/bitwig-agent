package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.project.ProjectModule;
import java.io.File;
import java.lang.reflect.*;
import java.nio.file.Path;
import java.util.Set;

/**
 * Exact bindings for the Save Project pipeline without its file dialog: app.saveProject(window, File, boolean, boolean,
 * task) is what the dialog's fileDialogClosed callback calls with the chosen file, and what Collect and Save calls with
 * the project's own file. The flags collect external and packaged samples into the project folder; both false is the
 * Save dialog's default. The project's file (document.filePath, empty while untitled) is bound on first use. The task
 * callback reports refusal (async.task.refused(String)), failure (async.task.failed(Exception)) or completion
 * (async.task.completed() or async.task.succeeded(Object)).
 */
public final class NativeProjectSaveAsAccess implements ProjectModule.SaveAsAccess {
    private final NativeHost.Access a;
    private final NativeProjectWindow windows;
    private final String completed, failed, refused, succeeded;
    private final Class<?> callbackType;
    private final Method save, projectsRoot, saving;
    private final LazyBinding<Method> filePath = new LazyBinding<>("Exact project file binding unavailable: ");

    /** The exact bindings, or native_unavailable when a descriptor does not match the loaded host. */
    NativeProjectSaveAsAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        windows = new NativeProjectWindow(a);
        callbackType = a.type("async.task");
        if (!callbackType.isInterface() || !Modifier.isPublic(callbackType.getModifiers()))
            throw new NoSuchMethodException("Save callback type is not a public interface");
        completed = a.name("async.task.completed") + "()";
        failed = a.name("async.task.failed") + "(java.lang.Exception)";
        refused = a.name("async.task.refused") + "(java.lang.String)";
        succeeded = a.name("async.task.succeeded") + "(java.lang.Object)";
        Set<String> callbackMethods = Set.of(completed, failed, refused, succeeded);
        for (Method method : callbackType.getMethods()) {
            if (!callbackMethods.contains(signature(method)))
                throw new NoSuchMethodException("Unexpected save callback method: " + signature(method));
        }
        callbackType.getMethod(a.name("async.task.completed"));
        callbackType.getMethod(a.name("async.task.failed"), Exception.class);
        callbackType.getMethod(a.name("async.task.refused"), String.class);
        save = a.exactMethod(
                "app.saveProject",
                void.class,
                false,
                a.type("ui.window"),
                File.class,
                boolean.class,
                boolean.class,
                callbackType);
        projectsRoot = a.exactMethod("app.projectsRoot", File.class, false);
        saving = a.exactMethod("document.saving", boolean.class, false);
    }

    private static String signature(Method method) {
        StringBuilder text = new StringBuilder(method.getName()).append('(');
        Class<?>[] types = method.getParameterTypes();
        for (int i = 0; i < types.length; i++) text.append(i == 0 ? "" : ",").append(types[i].getName());
        return text.append(')').toString();
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }

    @Override
    public Path projectsRoot() {
        a.documentThread();
        File root = (File) a.invoke(projectsRoot, windows.app());
        return root == null ? null : root.toPath();
    }

    @Override
    public Path projectFile(Object projectProxy) {
        a.documentThread();
        Object project = windows.resolve(projectProxy).project;
        String path = (String) a.invoke(filePath(), project);
        return path.isEmpty() ? null : Path.of(path);
    }

    /** The project's file path getter, bound on first use. */
    Method filePath() {
        return filePath.get(() -> a.exactMethod("document.filePath", String.class, false));
    }

    @Override
    public void save(
            Object projectProxy,
            Path file,
            boolean collectExternal,
            boolean collectPackaged,
            Runnable beforeDispatch,
            ProjectModule.Completion done) {
        a.documentThread();
        NativeProjectWindow.Target project = windows.resolve(projectProxy);
        if (Boolean.TRUE.equals(a.invoke(saving, project.project)))
            throw Errors.notApplied(Reason.BUSY, "Bitwig is already saving this project.");
        Object callback = Proxy.newProxyInstance(
                callbackType.getClassLoader(), new Class<?>[] {callbackType}, (proxy, method, args) -> {
                    String signature = signature(method);
                    if (signature.equals(completed) || signature.equals(succeeded)) {
                        done.completed();
                        return null;
                    }
                    if (signature.equals(refused)) {
                        done.failed(String.valueOf(args[0]), true);
                        return null;
                    }
                    if (signature.equals(failed)) {
                        Throwable error = (Throwable) args[0];
                        done.failed(error == null ? "unknown error" : Errors.diagnostic(error), false);
                        return null;
                    }
                    switch (signature) {
                        case "hashCode()":
                            return System.identityHashCode(proxy);
                        case "equals(java.lang.Object)":
                            return proxy == args[0];
                        case "toString()":
                            return "bitwig-agent project save callback";
                        default:
                            throw new UnsupportedOperationException(method.toString());
                    }
                });
        beforeDispatch.run();
        a.invoke(save, project.app, project.window, file.toFile(), collectExternal, collectPackaged, callback);
    }
}
