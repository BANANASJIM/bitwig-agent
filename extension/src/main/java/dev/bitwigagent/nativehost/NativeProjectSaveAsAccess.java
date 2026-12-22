package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.project.ProjectModule;
import java.io.File;
import java.lang.reflect.*;
import java.nio.file.Path;
import java.util.EnumSet;
import java.util.Set;

/**
 * Exact bindings for the Save Project pipeline without its file dialog: app.saveProject(window, File, boolean, boolean,
 * task) is what the dialog's fileDialogClosed callback calls with the chosen file, and what Collect and Save calls with
 * the project's own file. The flags collect external and packaged samples into the project folder; both false is the
 * Save dialog's default. The project's file (document.filePath, empty while untitled) is bound on first use. The task
 * callback reports refusal (async.task.refused(String)), failure (async.task.failed(Exception)) or completion
 * (async.task.completed() or async.task.succeeded(Object)).
 *
 * <p>Open: app.openProject(path, delegate, flags, completion) is the application's open of a document by path, as
 * Bitwig's own integration tests open a project: the application as the project's delegate and the flag SELECT. A file
 * already open selects its tab; otherwise Bitwig opens the project in a new tab. The completion reports success
 * (async.completion.succeed), a refusal (async.completion.error(String), e.g. while quitting) or a failure
 * (async.completion.fail(Exception)). Bound on first use, so a host without the keys fails only the open.
 */
public final class NativeProjectSaveAsAccess implements ProjectModule.SaveAsAccess {
    private final NativeHost.Access a;
    private final NativeProjectWindow windows;
    private final String completed, failed, refused, succeeded;
    private final Class<?> callbackType;
    private final Method save, projectsRoot, saving;
    private final LazyBinding<Method> filePath = new LazyBinding<>("Exact project file binding unavailable: ");
    private final LazyBinding<Opener> opener = new LazyBinding<>("Exact project open binding unavailable: ");

    final class Opener {
        final Class<?> completion;
        final Method open, succeed, error, fail;
        final Set<?> select;

        Opener() throws ReflectiveOperationException {
            completion = a.type("async.completion");
            open = a.exactMethod(
                    "app.openProject",
                    void.class,
                    false,
                    String.class,
                    a.type("project.delegate"),
                    Set.class,
                    completion);
            succeed = a.exactMethod("async.completion.succeed", void.class, false, Object.class);
            error = a.exactMethod("async.completion.error", void.class, false, String.class);
            fail = a.exactMethod("async.completion.fail", void.class, false, Exception.class);
            select = flags(a.type("app.openFlag"));
        }

        @SuppressWarnings({"unchecked", "rawtypes"})
        private Set<?> flags(Class<?> type) {
            return EnumSet.of(Enum.valueOf((Class) type, "SELECT"));
        }
    }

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
        return path == null || path.isEmpty() ? null : Path.of(path);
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

    /** The open bindings, bound on first use. */
    Opener opener() {
        return opener.get(Opener::new);
    }

    @Override
    public void open(Path file, Runnable beforeDispatch, ProjectModule.Completion done) {
        a.documentThread();
        Opener o = opener();
        Object app = windows.app();
        Object callback = Proxy.newProxyInstance(
                o.completion.getClassLoader(), new Class<?>[] {o.completion}, (proxy, method, args) -> {
                    if (method.equals(o.succeed)) done.completed();
                    else if (method.equals(o.error)) done.failed(String.valueOf(args[0]), true);
                    else if (method.equals(o.fail))
                        done.failed(args[0] == null ? "unknown error" : Errors.diagnostic((Throwable) args[0]), false);
                    else if (method.getName().equals("hashCode")) return System.identityHashCode(proxy);
                    else if (method.getName().equals("equals")) return proxy == args[0];
                    else if (method.getName().equals("toString")) return "bitwig-agent project open callback";
                    else throw new UnsupportedOperationException(method.toString());
                    return null;
                });
        beforeDispatch.run();
        a.invoke(o.open, app, file.toString(), app, o.select, callback);
    }
}
