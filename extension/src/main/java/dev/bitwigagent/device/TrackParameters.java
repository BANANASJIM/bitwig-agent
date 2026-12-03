package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.host.DeviceSources;

/**
 * The native parameters a Track Controls modulator or Remote Controls page can reach beyond its own device: a device's
 * direct parameter anywhere below a root device, and a track's volume or pan. Document thread only.
 */
public interface TrackParameters {
    /** {device, parameter}: a device-owned parameter ref's native parameter and the device it is on. */
    Object[] device(JsonObject ref, DeviceSources.Source root, Runnable check);

    /** The native device a device ref names: {@code root} itself or a device inside one of its chains. */
    Object owner(JsonObject deviceRef, DeviceSources.Source root, Runnable check);

    /** A track's volume or pan ({@code id}), on the track itself or a group's own channel. */
    Object mixer(Object trackProxy, String trackId, String id, Runnable check);

    /** The parameter's normalized value. */
    double value(Object parameter);

    /**
     * Where a parameter that Track Controls reaches is, found on the controller thread: the track whose volume or pan
     * it is, or the root device of the device it is on.
     */
    final class Place {
        public final DeviceSources.Source root;
        public final DeviceSources.TrackState track;

        private Place(DeviceSources.Source root, DeviceSources.TrackState track) {
            this.root = root;
            this.track = track;
        }

        /** The place of a track- or device-owned parameter ref; any other owner is outside what it reaches here. */
        public static Place of(DeviceSources sources, JsonObject ref) {
            JsonObject owner = ref.getAsJsonObject("owner");
            switch (Refs.kind(owner)) {
                case "track":
                    return new Place(null, sources.track(owner));
                case "device":
                    return new Place(
                            sources.device(NativeChains.nested(owner) ? NativeChains.rootDevice(owner) : owner, false),
                            null);
                default:
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE,
                            "Track Controls does not reach a Grid module control or another device's modulator here.");
            }
        }
    }
}
