package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.DeviceSources;
import java.util.ArrayList;
import java.util.List;

/**
 * The refs a parameter that Track Controls reaches is read back as: the volume or pan of a track in the window, or a
 * direct parameter of a root device in it. The candidates are taken on the controller thread and matched on the
 * document thread; anything else (a device inside a chain, a track outside the window) has no ref here.
 */
public final class ReachedRefs {
    private static final List<String> MIXER = List.of("volume", "pan");
    private final List<DeviceSources.TrackState> tracks = new ArrayList<>();
    private final List<JsonObject> trackRefs = new ArrayList<>();
    private final List<DeviceSources.Source> devices = new ArrayList<>();
    private final List<JsonObject> deviceRefs = new ArrayList<>();

    /** On the controller thread: every observed track and root device of the window. */
    public ReachedRefs(DeviceSources sources) {
        for (DeviceSources.TrackState track : sources.observedTracks()) {
            tracks.add(track);
            trackRefs.add(sources.trackRef(track));
        }
        for (DeviceSources.Source device : sources.all)
            if (device.present()) {
                devices.add(device);
                deviceRefs.add(device.ref());
            }
    }

    /**
     * On the document thread: the ref of {@code parameter}, or null when it is none of the candidates. A candidate that
     * cannot be resolved natively now is skipped: the parameter is then read back without a ref.
     */
    public JsonObject ref(
            Object parameter,
            TrackParameters reach,
            DirectParameters.Lookup direct,
            DeviceSources.Native natives,
            Runnable check) {
        for (int i = 0; i < tracks.size(); i++)
            for (String id : MIXER)
                try {
                    if (reach.mixer(tracks.get(i).proxy, tracks.get(i).id, id, check) == parameter)
                        return Refs.parameter(trackRefs.get(i), id, null);
                } catch (RpcException skipped) {
                    break;
                }
        for (int i = 0; i < devices.size(); i++)
            try {
                JsonObject found = DirectParameters.find(
                        direct, natives.capture(devices.get(i), check).device, deviceRefs.get(i), parameter);
                if (found != null) return found;
            } catch (RpcException skipped) {
                // not resolvable now: no ref from this device
            }
        return null;
    }
}
