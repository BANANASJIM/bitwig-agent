package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.device.SamplerModule;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

/**
 * A Sampler's sample resource (Bitwig user guide, Sampler; 6.1 release notes: slicing in every play mode, manual slices
 * in any slicing mode). A built-in device's contents hold its atoms by id; a Sampler's atom {@value #PLAYER} is the
 * Sampler model, the lookup Bitwig's own Assign Multi Sample makes (6.1.7 {@code afS}). Its resource component's current
 * resource is a sliced sample, a multisample or a single sample (6.1.7 native probe: "Slice to sliced Sampler" makes a
 * sliced one). The slice edits are the sliced resource's public insert, move and remove manual slice operations behind
 * the host's "Create sample slice", "Move sample slice" and "Delete sample slice" mouse actions; each opens its own
 * named transaction, one Undo step. Times are seconds from the start of the sample. Only the keys that find the
 * resource bind up front; the slice reads, slice edits, single-sample reads and zone reads bind on first use, so a key
 * a host lacks fails only its own part.
 */
final class NativeSamplerAccess implements SamplerModule.Access {
    static final String PLAYER = "SAMPLE_PLAYER";
    private final NativeHost.Access a;
    private final Class<?> atomicType, samplerType, slicedType, multisampleType, singleType;
    private final Method contents, find, component, resource;
    private final LazyBinding<Slices> slices = new LazyBinding<>("Exact Sampler slice bindings unavailable: ");
    private final LazyBinding<Edits> edits = new LazyBinding<>("Exact Sampler slice edit bindings unavailable: ");
    private final LazyBinding<Single> single = new LazyBinding<>("Exact Sampler sample bindings unavailable: ");
    private final LazyBinding<Zones> zones = new LazyBinding<>("Exact Sampler zone bindings unavailable: ");

    NativeSamplerAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        atomicType = a.type("device.atomic");
        samplerType = a.type("sampler");
        slicedType = a.type("sample.sliced");
        multisampleType = a.type("sample.multisample");
        singleType = a.type("sample.single");
        contents = a.exactMethod("device.atomic.contents", a.type("device.atomContents"), false);
        find = a.exactMethod("device.contentsList.find", a.type("document.identified"), false, String.class);
        component = a.exactMethod("sampler.resourceComponent", a.type("sampler.resourceComponent"), false);
        resource = a.exactMethod("sampler.resourceSlot.resource", a.type("sample.resource"), false);
    }

    /** A sliced resource's slicing settings and slices. */
    private static final class Slices {
        final Method list, mode, divisions, onsetSensitivity, rangeStart, rangeEnd, start, end, manual;
        final Map<Object, SamplerModule.Mode> modes = new IdentityHashMap<>();

        Slices(NativeHost.Access a) throws ReflectiveOperationException {
            Class<?> modeType = a.type("sample.slicingMode");
            list = a.exactMethod("sample.slicedBase.slices", List.class, false);
            mode = a.exactMethod("sample.slicedBase.mode", modeType, false);
            divisions = a.exactMethod("sample.slicedBase.divisions", int.class, false);
            onsetSensitivity = a.exactMethod("sample.slicedBase.onsetSensitivity", double.class, false);
            rangeStart = a.exactMethod("sample.slicedBase.rangeStart", double.class, false);
            rangeEnd = a.exactMethod("sample.slicedBase.rangeEnd", double.class, false);
            start = a.exactMethod("sample.slice.start", double.class, false);
            end = a.exactMethod("sample.slice.end", double.class, false);
            manual = a.exactMethod("sample.sliceBase.manual", boolean.class, false);
            Map<String, Object> constants = NativeHost.constants(
                    modeType, List.of("EQUAL_DIVISION", "BEAT_DIVISION", "ONSETS", "PITCH", "MANUAL"));
            modes.put(constants.get("EQUAL_DIVISION"), SamplerModule.Mode.DIVISIONS);
            modes.put(constants.get("BEAT_DIVISION"), SamplerModule.Mode.BEATS);
            modes.put(constants.get("ONSETS"), SamplerModule.Mode.ONSETS);
            modes.put(constants.get("PITCH"), SamplerModule.Mode.PITCH);
            modes.put(constants.get("MANUAL"), SamplerModule.Mode.MANUAL);
        }
    }

    /** The sliced resource's insert, move and remove manual slice. */
    private static final class Edits {
        final Method insert, move, delete;

        Edits(NativeHost.Access a) throws ReflectiveOperationException {
            Class<?> sliceType = a.type("sample.slice");
            insert = a.exactMethod("sample.slicedBase.insertSlice", void.class, false, double.class);
            move = a.exactMethod("sample.slicedBase.moveSlice", void.class, false, sliceType, double.class);
            delete = a.exactMethod("sample.slicedBase.removeSlice", void.class, false, sliceType);
        }
    }

    /** A single sample's name, root key and played region. */
    private static final class Single {
        final Method name, rootKey, start, end;

        Single(NativeHost.Access a) throws ReflectiveOperationException {
            name = a.exactMethod("sample.single.name", String.class, false);
            rootKey = a.exactMethod("sample.single.rootKey", int.class, false);
            start = a.exactMethod("sample.single.start", double.class, false);
            end = a.exactMethod("sample.single.end", double.class, false);
        }
    }

    /** A multisample's zones: key and velocity ranges and the zone's sample. */
    private static final class Zones {
        final Method list, lowKey, highKey, lowVelocity, highVelocity, sample;

        Zones(NativeHost.Access a) throws ReflectiveOperationException {
            list = a.exactMethod("sample.multisample.zones", List.class, false);
            lowKey = a.exactMethod("sample.zoneBase.lowKey", int.class, false);
            highKey = a.exactMethod("sample.zoneBase.highKey", int.class, false);
            lowVelocity = a.exactMethod("sample.zoneBase.lowVelocity", int.class, false);
            highVelocity = a.exactMethod("sample.zoneBase.highVelocity", int.class, false);
            sample = a.exactMethod("sample.zoneBase.sample", a.type("sample.zoneSample"), false);
        }
    }

    private Slices slices() {
        return slices.get(() -> new Slices(a));
    }

    private Edits edits() {
        return edits.get(() -> new Edits(a));
    }

    private Single single() {
        return single.get(() -> new Single(a));
    }

    private Zones zones() {
        return zones.get(() -> new Zones(a));
    }

    @Override
    public Object sampler(Object device) {
        a.documentThread();
        if (!atomicType.isInstance(device)) return null;
        Object atom = a.invoke(find, a.invoke(contents, device), PLAYER);
        return samplerType.isInstance(atom) ? atom : null;
    }

    @Override
    public Object resource(Object sampler) {
        return a.invoke(resource, a.invoke(component, sampler));
    }

    @Override
    public SamplerModule.Kind kind(Object resource) {
        if (slicedType.isInstance(resource)) return SamplerModule.Kind.SLICED;
        if (multisampleType.isInstance(resource)) return SamplerModule.Kind.MULTISAMPLE;
        if (singleType.isInstance(resource)) return SamplerModule.Kind.SAMPLE;
        throw Errors.notApplied(
                Reason.UNSUPPORTED_SCOPE,
                "The Sampler plays a sample resource of an unknown kind: "
                        + resource.getClass().getName() + ".");
    }

    @Override
    public SamplerModule.Slicing slicing(Object sliced) {
        Slices b = slices();
        return new SamplerModule.Slicing(
                b.modes.get(a.invoke(b.mode, sliced)),
                (Integer) a.invoke(b.divisions, sliced),
                (Double) a.invoke(b.onsetSensitivity, sliced),
                (Double) a.invoke(b.rangeStart, sliced),
                (Double) a.invoke(b.rangeEnd, sliced));
    }

    @Override
    public List<Object> slices(Object sliced) {
        return new ArrayList<>((List<?>) a.invoke(slices().list, sliced));
    }

    @Override
    public SamplerModule.Slice slice(Object slice) {
        Slices b = slices();
        return new SamplerModule.Slice((Double) a.invoke(b.start, slice), (Double) a.invoke(b.end, slice), (Boolean)
                a.invoke(b.manual, slice));
    }

    @Override
    public SamplerModule.Sample sample(Object sample) {
        Single b = single();
        return new SamplerModule.Sample(
                (String) a.invoke(b.name, sample),
                (Integer) a.invoke(b.rootKey, sample),
                (Double) a.invoke(b.start, sample),
                (Double) a.invoke(b.end, sample));
    }

    @Override
    public List<Object> zones(Object multisample) {
        return new ArrayList<>((List<?>) a.invoke(zones().list, multisample));
    }

    @Override
    public SamplerModule.Zone zone(Object zone) {
        Zones b = zones();
        return new SamplerModule.Zone(
                (Integer) a.invoke(b.lowKey, zone),
                (Integer) a.invoke(b.highKey, zone),
                (Integer) a.invoke(b.lowVelocity, zone),
                (Integer) a.invoke(b.highVelocity, zone),
                sample(a.invoke(b.sample, zone)));
    }

    @Override
    public void requireEdits() {
        edits();
    }

    @Override
    public void insert(Object sliced, double at) {
        a.invoke(edits().insert, sliced, at);
    }

    @Override
    public void move(Object sliced, Object slice, double at) {
        a.invoke(edits().move, sliced, slice, at);
    }

    @Override
    public void delete(Object sliced, Object slice) {
        a.invoke(edits().delete, sliced, slice);
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }
}
