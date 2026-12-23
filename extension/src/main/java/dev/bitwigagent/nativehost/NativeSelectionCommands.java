package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.function.IntConsumer;

/**
 * Dispatches a command id on a channel selection. Through 6.1.10 the selection's descriptor does it ({@code
 * selection.objects.descriptor}, {@code selection.descriptor.invoke(selection, id, [])}). In 6.2 the selection takes
 * the id itself ({@code selection.objects.invoke(id, [])}), with the same ids (6.2 Beta 3 static analysis); its table
 * says so with an explicit null for {@code selection.objects.descriptor}.
 */
final class NativeSelectionCommands {
    private final NativeHost.Access a;
    private final Method descriptor, invoke;

    NativeSelectionCommands(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        if (a.decidedAbsent("selection.objects.descriptor")) {
            descriptor = null;
            invoke = a.exactMethod("selection.objects.invoke", Object.class, false, int.class, List.class);
            return;
        }
        descriptor = a.exactMethod("selection.objects.descriptor", a.type("selection.descriptor"), false);
        invoke = a.exactMethod(
                "selection.descriptor.invoke",
                Object.class,
                false,
                a.type("selection.channels"),
                int.class,
                List.class);
    }

    /** The commands of this selection; nothing is dispatched until an id is given. */
    IntConsumer of(Object selection) {
        if (descriptor == null) return id -> a.invoke(invoke, selection, id, new ArrayList<>());
        Object commands = a.invoke(descriptor, selection);
        return id -> a.invoke(invoke, commands, selection, id, new ArrayList<>());
    }
}
