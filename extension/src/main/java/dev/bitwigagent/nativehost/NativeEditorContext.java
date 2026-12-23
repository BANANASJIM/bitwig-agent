package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;

/**
 * What an arranger clip edit or a bounce request takes for the editor it runs in. Through 6.1.10 an editor is itself a
 * timeline context ({@code timeline.insertContext}) and they take the editor. In 6.2 it is not: they take a context,
 * which Bitwig makes from the editor ({@code timeline.insertContext.ofEditor}) and which holds the editor's document,
 * not its selection (6.2 Beta 3 static analysis). The host's own types decide which one applies, so a 6.2 table without
 * the factory fails the binding.
 */
final class NativeEditorContext {
    private final NativeHost.Access a;
    private final Method make;

    /** The parameter type of the edits that take it. */
    final Class<?> type;

    NativeEditorContext(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        Class<?> editor = a.type("selection.editor"), context = a.type("timeline.insertContext");
        boolean own = context.isAssignableFrom(editor);
        type = own ? editor : context;
        make = own
                ? null
                : a.exactMethod("timeline.insertContext.ofEditor", context, true, a.type("note.editorSelection"));
    }

    Object of(Object editor) {
        return make == null ? editor : a.invoke(make, null, editor);
    }
}
