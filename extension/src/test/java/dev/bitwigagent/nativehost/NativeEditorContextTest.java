package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import org.junit.jupiter.api.Test;

/** An editor passed as its own context or through the host's factory, on a stand-in host jar. */
public final class NativeEditorContextTest {
    private static final String FACTORY = "timeline.insertContext.ofEditor";

    @Test
    void anEditorThatIsAContextIsPassedItself() throws Exception {
        withHost(OwnEditor.class, false, access -> {
            Object editor = access.exactConstructor("selection.editor").newInstance();
            NativeEditorContext context = new NativeEditorContext(access);
            assertSame(editor.getClass(), context.type);
            assertSame(editor, context.of(editor));
        });
    }

    @Test
    void anyOtherEditorGoesThroughTheHostsFactory() throws Exception {
        withHost(Editor.class, true, access -> {
            Object editor = access.exactConstructor("selection.editor").newInstance();
            NativeEditorContext context = new NativeEditorContext(access);
            assertSame(access.type("timeline.insertContext"), context.type);
            Object made = context.of(editor);
            assertSame(context.type, made.getClass());
            assertSame(editor, made.getClass().getField("from").get(made));
        });
    }

    @Test
    void aTableWithoutTheFactoryFailsTheBinding() throws Exception {
        withHost(Editor.class, false, access -> {
            RpcException error = assertThrows(RpcException.class, () -> new NativeEditorContext(access));
            assertEquals("native_unavailable", error.reason.wire());
            assertTrue(error.getMessage().contains(FACTORY), error.getMessage());
        });
    }

    private static void withHost(Class<?> editor, boolean factory, StandInHost.Body body) throws Exception {
        StandInHost host = new StandInHost()
                .type("note.editorSelection", Selection.class)
                .type("timeline.insertContext", Context.class)
                .type("selection.editor", editor);
        if (factory) host.member(FACTORY, "timeline.insertContext", "make");
        host.run(body);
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
