package dev.bitwigagent.nativehost;

import java.lang.reflect.Method;
import java.lang.reflect.Modifier;
import java.util.Set;

/**
 * Maps a modulation source to a parameter: {@code (target, amount, enabled, transfer, scale source)}, which opens a
 * named model undo transaction around the source's mapping write. Through 6.1.10 that is the public final wrapper
 * {@code modulation.sourceBase.map}. 6.2 dropped the wrapper and made the write it called public ({@code
 * modulation.source.map}, 6.2 Beta 3 static analysis); its table says so with an explicit null for the wrapper.
 */
final class NativeModulationMap {
    private NativeModulationMap() {}

    /** The method, which every one of {@code sources} must run as inspected: none may override it. */
    static Method bind(NativeHost.Access a, Set<Class<?>> sources) throws ReflectiveOperationException {
        Class<?>[] args = {
            a.type("parameter"), double.class, boolean.class, a.type("modulation.transfer"), a.type("modulation.source")
        };
        if (!a.decidedAbsent("modulation.sourceBase.map")) {
            Method wrapper = a.exactMethod("modulation.sourceBase.map", void.class, false, args);
            if (!Modifier.isFinal(wrapper.getModifiers()))
                throw new NoSuchMethodException("Inspected public final modulation wrappers changed.");
            return wrapper;
        }
        Method map = a.exactMethod("modulation.source.map", void.class, false, args);
        for (Class<?> source : sources)
            if (!source.getMethod(map.getName(), args).equals(map))
                throw new NoSuchMethodException("A modulation source overrides the inspected mapping write.");
        return map;
    }
}
