package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.assertNull;

import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashSet;
import java.util.Set;

/** A host jar of test classes and its name table, for the bindings one key or type of a host decides. */
final class StandInHost {
    interface Body {
        void run(NativeHost.Access access) throws Exception;
    }

    private final Set<Class<?>> types = new LinkedHashSet<>();
    private final JsonObject classes = new JsonObject(), members = new JsonObject();

    StandInHost() {
        type("app", NativeHostTest.App.class);
        type("model.executor", NativeHostTest.Executor.class);
        type("model.object", NativeHostTest.Executor.class);
        member("app.singleton", "app", "q1");
        member("app.asyncExec", "app", "q2");
        member("app.isDocumentThread", "app", "q3");
        member("model.executor.isModelThread", "model.executor", "q5");
        member("model.object.executor", "model.object", "q6");
    }

    /** Binds the key to the class, whose supertypes among the test classes come along. */
    StandInHost type(String key, Class<?> type) {
        classes.addProperty(key, type.getName());
        add(type);
        return this;
    }

    /** Puts classes in the jar that the table does not name. */
    StandInHost unnamed(Class<?>... unnamed) {
        for (Class<?> type : unnamed) add(type);
        return this;
    }

    private void add(Class<?> type) {
        if (type == null || type.getClassLoader() != StandInHost.class.getClassLoader() || !types.add(type)) return;
        add(type.getSuperclass());
        for (Class<?> parent : type.getInterfaces()) add(parent);
    }

    StandInHost member(String key, String owner, String name) {
        JsonObject member = new JsonObject();
        member.addProperty("owner", owner);
        member.addProperty("name", name);
        members.add(key, member);
        return this;
    }

    /** The explicit null of a member the host is known not to have. */
    StandInHost absent(String key) {
        members.add(key, JsonNull.INSTANCE);
        return this;
    }

    void run(Body body) throws Exception {
        Path jar = NativeHostTest.hostJar(types.toArray(new Class<?>[0]));
        JsonObject table = new JsonObject();
        table.add("classes", classes);
        table.add("members", members);
        JsonArray hosts = JsonParser.parseString("[{\"version\":\"9.9.9\",\"jarSha256\":\""
                        + NativeHost.hash(jar.toRealPath(), () -> {}) + "\",\"names\":\"names_9_9_9\"}]")
                .getAsJsonArray();
        try (URLClassLoader loader =
                new URLClassLoader(new URL[] {jar.toUri().toURL()}, ClassLoader.getPlatformClassLoader())) {
            Object host = loader.loadClass(NativeHostTest.App.class.getName())
                    .getConstructor()
                    .newInstance();
            NativeHost.Access access = new NativeHost(host, "9.9.9", () -> {}, hosts, name -> table).access();
            assertNull(access.gateError());
            body.run(access);
        } finally {
            Files.delete(jar);
        }
    }
}
