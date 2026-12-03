package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.device.TrackParameters;
import dev.bitwigagent.host.DeviceSources;
import java.lang.reflect.Method;

/**
 * The one native lookup of a parameter by ref outside a device's own modulators and Grid: a device's direct parameter
 * through {@link NativeChains.Finder} from its root device, and a track's {@code mixer.channel.volume/pan} on
 * {@code track.channel.mixer()} of the track's channel ({@link NativeTrackResolver#channel}).
 */
final class NativeTrackParameters implements TrackParameters {
    private final NativeHost.Access a;
    private final NativeTrackResolver resolver;
    private final LazyBinding<NativeChainAccess> chains = new LazyBinding<>("Native chain binding unavailable: ");
    private final Method mixer, volume, pan;

    NativeTrackParameters(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        resolver = new NativeTrackResolver(a);
        mixer = a.exactMethod("track.channel.mixer", a.type("mixer.channel"), false);
        volume = a.exactMethod("mixer.channel.volume", a.type("mixer.volume"), false);
        pan = a.exactMethod("mixer.channel.pan", a.type("mixer.pan"), false);
    }

    NativeChainAccess chains() {
        return chains.get(() -> new NativeChainAccess(a));
    }

    @Override
    public Object[] device(JsonObject ref, DeviceSources.Source root, Runnable check) {
        NativeChains.Finder finder = finder(root, check);
        return new Object[] {finder.owner(ref.getAsJsonObject("owner")), finder.parameter(ref)};
    }

    @Override
    public Object owner(JsonObject deviceRef, DeviceSources.Source root, Runnable check) {
        return finder(root, check).owner(deviceRef);
    }

    private NativeChains.Finder finder(DeviceSources.Source root, Runnable check) {
        NativeChainAccess access = chains();
        return new NativeChains.Finder(access, access.root(root, check), root.ref());
    }

    @Override
    public Object mixer(Object trackProxy, String trackId, String id, Runnable check) {
        check.run();
        return mixer(
                resolver.channel(resolver.resolve(
                        trackProxy, trackId, NativeTrackResolver.Kind.CHANNEL, NativeTrackResolver.Kind.GROUP)),
                id);
    }

    /** The volume or pan of a mixer channel. */
    Object mixer(Object channel, String id) {
        Object strip = a.invoke(mixer, channel);
        if (strip == null) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no native mixer channel.");
        return a.invoke(id.equals("volume") ? volume : pan, strip);
    }

    @Override
    public double value(Object parameter) {
        return chains().value(parameter);
    }
}
