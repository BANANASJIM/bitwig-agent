package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.host.DeviceSources;

/**
 * The native parameters a Track Controls modulator or Remote Controls page can reach beyond its own device: a device's
 * direct parameter anywhere below a root device, and a track's volume or pan. Document thread only.
 */
public interface TrackParameters {
    /** {device, parameter}: a device-owned parameter ref's native parameter and the device it is on. */
    Object[] device(JsonObject ref, DeviceSources.Source root, Runnable check);

    /** A track's volume or pan ({@code id}), on the track itself or a group's own channel. */
    Object mixer(Object trackProxy, String trackId, String id, Runnable check);

    /** The parameter's normalized value. */
    double value(Object parameter);

    /** A track-owned parameter ref that names a volume or pan; a MIDI lane's parameter is only an automation lane. */
    static JsonObject mixer(JsonObject ref) {
        String id = ref.get("id").getAsString();
        if (!id.equals("volume") && !id.equals("pan"))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, "A MIDI lane's parameter is written with automation.points only.");
        return ref;
    }
}
