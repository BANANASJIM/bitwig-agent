package dev.bitwigagent.nativehost;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.device.DeviceModule;
import java.lang.reflect.Method;

/**
 * A track's device selection, as the API's {@code DeviceProxy.selectInEditor} sets it: the owning track's selections
 * ({@code track.alias.selections}, then {@code track.selections.device}) select a device ({@code
 * device.selection.select}) and hold it ({@code device.selection.device}), for a root device and a device inside a
 * chain alike.
 */
final class NativeDeviceSelectionAccess implements DeviceModule.Selection {
    private final NativeHost.Access a;
    private final Class<?> owner;
    private final Method ancestor, selections, devices, select, selected;

    NativeDeviceSelectionAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        owner = a.type("track.alias");
        ancestor = a.exactMethod("device.base.ancestor", Object.class, false, Class.class);
        selections = a.exactMethod("track.alias.selections", a.type("track.selections"), false);
        devices = a.exactMethod("track.selections.device", a.type("device.selection"), false);
        select = a.exactMethod("device.selection.select", void.class, false, a.type("model.selectable"));
        selected = a.exactMethod("device.selection.device", a.type("device.base"), false);
    }

    @Override
    public void select(Object device) {
        a.invoke(select, selection(device), device);
    }

    @Override
    public boolean selected(Object device) {
        return a.invoke(selected, selection(device)) == device;
    }

    /** The device selection of the track that owns {@code device}. */
    private Object selection(Object device) {
        Object track = a.invoke(ancestor, device, owner);
        if (track == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "The device has no track whose selection can change.");
        return a.invoke(devices, a.invoke(selections, track));
    }
}
