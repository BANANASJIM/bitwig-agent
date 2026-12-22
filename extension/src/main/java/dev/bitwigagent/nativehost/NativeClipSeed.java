package dev.bitwigagent.nativehost;

import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonPrimitive;
import java.lang.reflect.Method;

final class NativeClipSeed {
    private static final class Methods {
        final Method get, set;

        Methods(NativeHost.Access a) throws ReflectiveOperationException {
            Class<?> clipType = a.type("clip.event");
            get = a.exactMethod("clip.launch.seed", int.class, false);
            set = a.exactMethod("clip.launch.setSeed", void.class, false, int.class);
            if (!get.getDeclaringClass().isAssignableFrom(clipType)
                    || !set.getDeclaringClass().isAssignableFrom(clipType))
                throw new NoSuchMethodException("The seed accessors are not declared on the clip class.");
        }
    }

    private final NativeHost.Access a;
    private final LazyBinding<Methods> binding = new LazyBinding<>("Clip seed bindings unavailable: ");

    NativeClipSeed(NativeHost.Access a) {
        this.a = a;
    }

    boolean available() {
        return binding.unavailable(() -> new Methods(a)) == null;
    }

    Methods bind() {
        return binding.get(() -> new Methods(a));
    }

    int readRaw(Object clip) {
        return (Integer) a.invoke(bind().get, clip);
    }

    JsonElement read(Object clip) {
        int value = readRaw(clip);
        return value == 0 ? JsonNull.INSTANCE : new JsonPrimitive(value);
    }

    void write(Object clip, int value) {
        a.invoke(bind().set, clip, value);
    }

    static int wireToNative(JsonElement value) {
        return value == null || value.isJsonNull() ? 0 : value.getAsInt();
    }
}
