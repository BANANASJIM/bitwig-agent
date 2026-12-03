package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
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
 * named transaction, one Undo step. Times are seconds from the start of the sample.
 */
final class NativeSamplerAccess implements SamplerModule.Access {
    static final String PLAYER = "SAMPLE_PLAYER";
    private final NativeHost.Access a;
    private final Class<?> atomicType, samplerType, slicedType, multisampleType;
    private final Method contents,
            find,
            component,
            resource,
            slices,
            mode,
            divisions,
            onsetSensitivity,
            rangeStart,
            rangeEnd,
            start,
            end,
            manual;
    private final Method insert, move, delete;
    private final Method zones,
            lowKey,
            highKey,
            lowVelocity,
            highVelocity,
            zoneSample,
            name,
            rootKey,
            sampleStart,
            sampleEnd;
    private final Map<Object, SamplerModule.Mode> modes = new IdentityHashMap<>();

    NativeSamplerAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        atomicType = a.type("device.atomic");
        samplerType = a.type("sampler");
        slicedType = a.type("sample.sliced");
        multisampleType = a.type("sample.multisample");
        Class<?> modeType = a.type("sample.slicingMode");
        contents = a.exactMethod("device.atomic.contents", a.type("device.atomContents"), false);
        find = a.exactMethod("device.contentsList.find", a.type("document.identified"), false, String.class);
        component = a.exactMethod("sampler.resourceComponent", a.type("sampler.resourceComponent"), false);
        resource = a.exactMethod("sampler.resourceSlot.resource", a.type("sample.resource"), false);
        slices = a.exactMethod("sample.slicedBase.slices", List.class, false);
        mode = a.exactMethod("sample.slicedBase.mode", modeType, false);
        divisions = a.exactMethod("sample.slicedBase.divisions", int.class, false);
        onsetSensitivity = a.exactMethod("sample.slicedBase.onsetSensitivity", double.class, false);
        rangeStart = a.exactMethod("sample.slicedBase.rangeStart", double.class, false);
        rangeEnd = a.exactMethod("sample.slicedBase.rangeEnd", double.class, false);
        start = a.exactMethod("sample.slice.start", double.class, false);
        end = a.exactMethod("sample.slice.end", double.class, false);
        manual = a.exactMethod("sample.sliceBase.manual", boolean.class, false);
        Class<?> sliceType = a.type("sample.slice");
        insert = a.exactMethod("sample.slicedBase.insertSlice", void.class, false, double.class);
        move = a.exactMethod("sample.slicedBase.moveSlice", void.class, false, sliceType, double.class);
        delete = a.exactMethod("sample.slicedBase.removeSlice", void.class, false, sliceType);
        zones = a.exactMethod("sample.multisample.zones", List.class, false);
        lowKey = a.exactMethod("sample.zoneBase.lowKey", int.class, false);
        highKey = a.exactMethod("sample.zoneBase.highKey", int.class, false);
        lowVelocity = a.exactMethod("sample.zoneBase.lowVelocity", int.class, false);
        highVelocity = a.exactMethod("sample.zoneBase.highVelocity", int.class, false);
        zoneSample = a.exactMethod("sample.zoneBase.sample", a.type("sample.zoneSample"), false);
        name = a.exactMethod("sample.single.name", String.class, false);
        rootKey = a.exactMethod("sample.single.rootKey", int.class, false);
        sampleStart = a.exactMethod("sample.single.start", double.class, false);
        sampleEnd = a.exactMethod("sample.single.end", double.class, false);
        Map<String, Object> constants =
                NativeHost.constants(modeType, List.of("EQUAL_DIVISION", "BEAT_DIVISION", "ONSETS", "PITCH", "MANUAL"));
        modes.put(constants.get("EQUAL_DIVISION"), SamplerModule.Mode.DIVISIONS);
        modes.put(constants.get("BEAT_DIVISION"), SamplerModule.Mode.BEATS);
        modes.put(constants.get("ONSETS"), SamplerModule.Mode.ONSETS);
        modes.put(constants.get("PITCH"), SamplerModule.Mode.PITCH);
        modes.put(constants.get("MANUAL"), SamplerModule.Mode.MANUAL);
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
        return SamplerModule.Kind.SAMPLE;
    }

    @Override
    public SamplerModule.Slicing slicing(Object sliced) {
        return new SamplerModule.Slicing(
                modes.get(a.invoke(mode, sliced)),
                (Integer) a.invoke(divisions, sliced),
                (Double) a.invoke(onsetSensitivity, sliced),
                (Double) a.invoke(rangeStart, sliced),
                (Double) a.invoke(rangeEnd, sliced));
    }

    @Override
    public List<Object> slices(Object sliced) {
        return new ArrayList<>((List<?>) a.invoke(slices, sliced));
    }

    @Override
    public SamplerModule.Slice slice(Object slice) {
        return new SamplerModule.Slice(
                (Double) a.invoke(start, slice), (Double) a.invoke(end, slice), (Boolean) a.invoke(manual, slice));
    }

    @Override
    public SamplerModule.Sample sample(Object single) {
        return new SamplerModule.Sample(
                (String) a.invoke(name, single),
                (Integer) a.invoke(rootKey, single),
                (Double) a.invoke(sampleStart, single),
                (Double) a.invoke(sampleEnd, single));
    }

    @Override
    public List<Object> zones(Object multisample) {
        return new ArrayList<>((List<?>) a.invoke(zones, multisample));
    }

    @Override
    public SamplerModule.Zone zone(Object zone) {
        return new SamplerModule.Zone(
                (Integer) a.invoke(lowKey, zone),
                (Integer) a.invoke(highKey, zone),
                (Integer) a.invoke(lowVelocity, zone),
                (Integer) a.invoke(highVelocity, zone),
                sample(a.invoke(zoneSample, zone)));
    }

    @Override
    public void insert(Object sliced, double at) {
        a.invoke(insert, sliced, at);
    }

    @Override
    public void move(Object sliced, Object slice, double at) {
        a.invoke(move, sliced, slice, at);
    }

    @Override
    public void delete(Object sliced, Object slice) {
        a.invoke(delete, sliced, slice);
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }
}
