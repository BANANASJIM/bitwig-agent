package dev.bitwigagent.nativehost;

import static dev.bitwigagent.host.DeviceSources.Native.Field.*;

import dev.bitwigagent.host.DeviceSources;
import java.lang.reflect.Method;
import java.util.EnumMap;
import java.util.function.UnaryOperator;

/**
 * Exact public descriptors for native root-device ownership, independent of Grid, and a track's hidden Track Controls
 * device: {@code track.mixer.controls()}, which a group delegates to its own channel and which every channel creates on
 * initialization and deserialization.
 */
final class NativeDeviceTargetAccess implements DeviceSources.Native.Access {
    private final NativeHost.Access bindings;
    private final LazyBinding<Method> controls = new LazyBinding<>("Track Controls binding unavailable: ");
    private final EnumMap<DeviceSources.Native.Kind, Class<?>> kinds = new EnumMap<>(DeviceSources.Native.Kind.class);
    private final EnumMap<DeviceSources.Native.Field, UnaryOperator<Object>> readers =
            new EnumMap<>(DeviceSources.Native.Field.class);

    NativeDeviceTargetAccess(NativeHost.Access bindings) throws ReflectiveOperationException {
        this.bindings = bindings;
        NativeTrackResolver resolver = new NativeTrackResolver(bindings);
        kinds.put(DeviceSources.Native.Kind.DEVICE, bindings.type("device"));
        kinds.put(DeviceSources.Native.Kind.TRACK, resolver.trackType());
        kinds.put(DeviceSources.Native.Kind.ALIASED_TRACK, resolver.groupType());
        kinds.put(DeviceSources.Native.Kind.CHANNEL_ALIAS, resolver.aliasType());
        readers.put(TARGET, resolver::target);
        readers.put(OWNER_TRACK, device -> resolver.owner(device, resolver.trackType()));
        readers.put(TRACK_ALIAS, resolver::alias);
        readers.put(TRACK_UUID, resolver::uuid);
        readers.put(ALIAS_UUID, resolver::aliasUuid);
        readers.put(CONTROLS, track -> bindings.invoke(controls(), track));
    }

    /** Added after both entries shipped: resolved on first use. */
    Method controls() {
        return controls.get(() -> bindings.exactMethod("track.mixer.controls", bindings.type("trackControls"), false));
    }

    @Override
    public boolean is(DeviceSources.Native.Kind kind, Object object) {
        return kinds.get(kind).isInstance(object);
    }

    @Override
    public Object read(DeviceSources.Native.Field field, Object object) {
        return readers.get(field).apply(object);
    }

    @Override
    public void documentThread() {
        bindings.documentThread();
    }

    @Override
    public void requireModelThread(Object object) {
        bindings.requireModelThread(object);
    }
}
