package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.bitwigagent.core.RpcException;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;

/** An editor passed as its own context or through the host's factory, on a stand-in host jar. */
public final class NativeEditorContextTest {
    private static final String FACTORY = "timeline.insertContext.ofEditor";

    @Test
    void anEditorThatIsAContextIsPassedItself() throws Exception {
        withHost(OwnEditor.class, false, (access, editor) -> {
            NativeEditorContext context = new NativeEditorContext(access);
            assertSame(editor.getClass(), context.type);
            assertSame(editor, context.of(editor));
        });
    }

    @Test
    void anyOtherEditorGoesThroughTheHostsFactory() throws Exception {
        withHost(Editor.class, true, (access, editor) -> {
            NativeEditorContext context = new NativeEditorContext(access);
            assertSame(access.type("timeline.insertContext"), context.type);
            Object made = context.of(editor);
            assertSame(context.type, made.getClass());
            assertSame(editor, made.getClass().getField("from").get(made));
        });
    }

    @Test
    void aTableWithoutTheFactoryFailsTheBinding() throws Exception {
        withHost(Editor.class, false, (access, editor) -> {
            RpcException error = assertThrows(RpcException.class, () -> new NativeEditorContext(access));
            assertEquals("native_unavailable", error.reason.wire());
            assertTrue(error.getMessage().contains(FACTORY), error.getMessage());
        });
    }

    private interface Body {
        void run(NativeHost.Access access, Object editor) throws Exception;
    }

    private static void withHost(Class<?> editor, boolean factory, Body body) throws Exception {
        Path jar = NativeHostTest.hostJar(
                NativeHostTest.App.class,
                NativeHostTest.Executor.class,
                Selection.class,
                Context.class,
                Editor.class,
                OwnEditor.class);
        JsonObject classes = new JsonObject(), members = new JsonObject();
        classes.addProperty("app", NativeHostTest.App.class.getName());
        classes.addProperty("model.executor", NativeHostTest.Executor.class.getName());
        classes.addProperty("model.object", NativeHostTest.Executor.class.getName());
        classes.addProperty("note.editorSelection", Selection.class.getName());
        classes.addProperty("timeline.insertContext", Context.class.getName());
        classes.addProperty("selection.editor", editor.getName());
        member(members, "app.singleton", "app", "q1");
        member(members, "app.asyncExec", "app", "q2");
        member(members, "app.isDocumentThread", "app", "q3");
        member(members, "model.executor.isModelThread", "model.executor", "q5");
        member(members, "model.object.executor", "model.object", "q6");
        if (factory) member(members, FACTORY, "timeline.insertContext", "make");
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
            NativeHost runtime = new NativeHost(host, "9.9.9", () -> {}, hosts, name -> table);
            assertNull(runtime.access().gateError());
            body.run(
                    runtime.access(),
                    loader.loadClass(editor.getName()).getConstructor().newInstance());
        } finally {
            Files.delete(jar);
        }
    }

    private static void member(JsonObject members, String key, String owner, String name) {
        JsonObject member = new JsonObject();
        member.addProperty("owner", owner);
        member.addProperty("name", name);
        members.add(key, member);
    }

    public interface Selection {}

    public static class Context {
        public Selection from;

        public static Context make(Selection editor) {
            Context out = new Context();
            out.from = editor;
            return out;
        }
    }

    public static final class Editor implements Selection {}

    public static final class OwnEditor extends Context implements Selection {}
}
