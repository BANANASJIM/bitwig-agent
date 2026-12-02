package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.lang.reflect.Proxy;

/**
 * Bitwig's own Replace Module on a patch graph: {@code grid.patchGraph.replace(old, incoming, convert, completion)}
 * with convert false. Another type takes the old module's position and the cords of the port keys both have; the same
 * type copies the incoming module's state into the old one. Its completion reports success or the failure it caught.
 */
final class NativeGridReplaceAccess {
    private final NativeHost.Access bindings;
    private final Class<?> completion;
    private final Method replace, success, failure, message;

    NativeGridReplaceAccess(NativeHost.Access bindings) throws ReflectiveOperationException {
        this.bindings = bindings;
        completion = bindings.type("async.completion");
        Class<?> module = bindings.type("grid.module");
        replace = bindings.exactMethod(
                "grid.patchGraph.replace", void.class, false, module, module, boolean.class, completion);
        success = bindings.exactMethod("async.completion.succeed", void.class, false, Object.class);
        failure = bindings.exactMethod("async.completion.fail", void.class, false, Exception.class);
        message = bindings.exactMethod("async.completion.error", void.class, false, String.class);
    }

    /** Returns only once the native completion reported success; otherwise throws. */
    void replace(Object graph, Object old, Object incoming) {
        NativeGridModuleAccess.MoveCallback capture =
                new NativeGridModuleAccess.MoveCallback(success, failure, message);
        Object done = Proxy.newProxyInstance(completion.getClassLoader(), new Class<?>[] {completion}, capture);
        bindings.invoke(replace, graph, old, incoming, false, done);
        capture.requireSuccess();
    }
}
