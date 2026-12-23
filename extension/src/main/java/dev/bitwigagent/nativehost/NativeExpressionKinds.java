package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.util.Collection;
import java.util.Map;

/**
 * The note expression kinds (PRESSURE, TRANSPOSE, ...) as the host's expression calls take them. Through 6.1.10 a kind
 * is a constant of the enum {@code note.expression}. In 6.2 {@code note.expression} is an interface and the enum is
 * {@code note.expressionType}, with the same constant names; Bitwig makes the kind of a type with {@code
 * note.expression.ofType} (6.2 Beta 3 static analysis). The host's own class decides which one applies, so a 6.2 table
 * without these keys fails the binding. The constants are looked up when binding, a 6.2 kind when it is used.
 */
final class NativeExpressionKinds {
    private final NativeHost.Access a;
    private final Map<String, Object> constants;
    private final Method ofType;

    /** The parameter type of the calls that take a kind. */
    final Class<?> type;

    NativeExpressionKinds(NativeHost.Access a, Collection<String> names) throws ReflectiveOperationException {
        this.a = a;
        type = a.type("note.expression");
        if (type.isEnum()) {
            ofType = null;
            constants = NativeHost.constants(type, names);
            return;
        }
        Class<?> types = a.type("note.expressionType"), made = a.type("note.expressionBase");
        if (!type.isAssignableFrom(made))
            throw new NoSuchMethodException("The host's expression kinds are not note.expression.");
        ofType = a.exactMethod("note.expression.ofType", made, true, types);
        constants = NativeHost.constants(types, names);
    }

    Object of(String name) {
        Object constant = constants.get(name);
        return ofType == null ? constant : a.invoke(ofType, null, constant);
    }
}
