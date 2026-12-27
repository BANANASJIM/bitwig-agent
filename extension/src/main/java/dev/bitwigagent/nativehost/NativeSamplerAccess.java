package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.SamplerModule;
import dev.bitwigagent.device.SlicingSettings;
import java.io.File;
import java.io.IOException;
import java.lang.reflect.Constructor;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.EnumMap;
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
 *
 * <p>A Sampler playing a single sample becomes a sliced one by the Sampler factory's slicing ({@code
 * sampler.factory.slice}), the step Bitwig's Ctrl-drop of a sample ("Insert sliced Sampler") and its Slice to sliced
 * Sampler take after making the Sampler. The slicing mode and each mode's setting are the sliced resource's own setters
 * behind the Slicing panel; each
 * opens its own named transaction ("set_slicing_mode", "set_slicing_count", "set_slicing_rate",
 * "set_onset_sensitivity", "set_pitch_segment_sensitivity") and recomputes the computed slices, but a mode's setting
 * does so only while that mode is active, so the mode is set first. Load Sample is the resource component's own load
 * of a whole audio file (its "Load Sample" transaction), the call Bitwig's Sampler factory makes; the boolean picks the
 * new sample's key tracking. Zone ranges are the zone's setters and the root key and played region its sample's, as the
 * zone editor's inspector writes them. Several edits run in one document transaction, so they make one Undo step (the
 * transaction manager reports only the outermost begin and end). A single or sliced sample's root key and key tracking
 * (Bitwig's Keytrack toggle, a value 0..1 the inspector writes as 0 or 1 and the host reads as on when it is not 0) are
 * its own getters and setters, the ones Bitwig's own project API wraps; a sliced sample's slice assignment mode (which
 * key, the Select parameter or the velocity picks the slice) is its own getter and setter
 * ("set_slice_assignment_mode"). Only the keys that find the resource bind up front;
 * the slice reads, slice edits, slicing setters, single-sample reads, zone reads and edits and the load bind on first
 * use, so a key a host lacks fails only its own part.
 */
final class NativeSamplerAccess implements SamplerModule.Access {
    static final String PLAYER = "SAMPLE_PLAYER";
    private final NativeHost.Access a;
    private final Class<?> atomicType, samplerType, slicedType, multisampleType, singleType;
    private final Method contents, find, component, resource;
    private final LazyBinding<Slices> slices = new LazyBinding<>("Exact Sampler slice bindings unavailable: ");
    private final LazyBinding<Rates> rates = new LazyBinding<>("Exact Sampler slicing rate bindings unavailable: ");
    private final LazyBinding<Edits> edits = new LazyBinding<>("Exact Sampler slice edit bindings unavailable: ");
    private final LazyBinding<Single> single = new LazyBinding<>("Exact Sampler sample bindings unavailable: ");
    private final LazyBinding<Zones> zones = new LazyBinding<>("Exact Sampler zone bindings unavailable: ");
    private final LazyBinding<Setters> setters = new LazyBinding<>("Exact Sampler slicing setters unavailable: ");
    private final LazyBinding<ZoneSetters> zoneSetters = new LazyBinding<>("Exact Sampler zone setters unavailable: ");
    private final LazyBinding<Loading> loading = new LazyBinding<>("Exact Sampler load bindings unavailable: ");
    private final LazyBinding<Tuning> tuning = new LazyBinding<>("Exact Sampler key tracking bindings unavailable: ");
    private final LazyBinding<Tuners> tuners = new LazyBinding<>("Exact Sampler key tracking setters unavailable: ");
    private final LazyBinding<Transaction> transaction =
            new LazyBinding<>("Exact Sampler transaction bindings unavailable: ");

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

    /** The host's slicing mode constant of each mode. */
    private static final Map<SlicingSettings.Mode, String> MODES = Map.of(
            SlicingSettings.Mode.DIVISIONS, "EQUAL_DIVISION",
            SlicingSettings.Mode.BEATS, "BEAT_DIVISION",
            SlicingSettings.Mode.ONSETS, "ONSETS",
            SlicingSettings.Mode.PITCH, "PITCH",
            SlicingSettings.Mode.MANUAL, "MANUAL");

    static final class Slices {
        final Method list, mode, divisions, onsetSensitivity, rangeStart, rangeEnd;
        final Method start, end, manual, key;
        final Map<Object, SlicingSettings.Mode> modes = new IdentityHashMap<>();
        final Map<SlicingSettings.Mode, Object> modeConstants = new EnumMap<>(SlicingSettings.Mode.class);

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
            key = a.exactMethod("sample.sliced.sliceKey", int.class, false, a.type("sample.sliceItem"));
            Map<String, Object> constants = NativeHost.constants(modeType, MODES.values());
            for (Map.Entry<SlicingSettings.Mode, String> each : MODES.entrySet()) {
                modes.put(constants.get(each.getValue()), each.getKey());
                modeConstants.put(each.getKey(), constants.get(each.getValue()));
            }
        }
    }

    /** The Beats length and pitch sensitivity reads, added after the slice reads shipped. */
    private static final class Rates {
        final Method beat, pitchSensitivity;
        final Map<Object, SlicingSettings.Beat> beats = new IdentityHashMap<>();
        final Map<SlicingSettings.Beat, Object> beatConstants = new EnumMap<>(SlicingSettings.Beat.class);

        Rates(NativeHost.Access a) throws ReflectiveOperationException {
            Class<?> beatType = a.type("sample.beatRate");
            beat = a.exactMethod("sample.slicedBase.beatRate", beatType, false);
            pitchSensitivity = a.exactMethod("sample.slicedBase.pitchSensitivity", double.class, false);
            List<String> beatNames = new ArrayList<>();
            for (SlicingSettings.Beat each : SlicingSettings.Beat.values()) beatNames.add(each.name());
            Map<String, Object> rates = NativeHost.constants(beatType, beatNames);
            for (SlicingSettings.Beat each : SlicingSettings.Beat.values()) {
                beats.put(rates.get(each.name()), each);
                beatConstants.put(each, rates.get(each.name()));
            }
        }
    }

    /** The sliced resource's slicing setters, and the factory's slicing of a single-sample Sampler. */
    private static final class Setters {
        final Method slice, mode, divisions, beat, onsetSensitivity, pitchSensitivity;

        Setters(NativeHost.Access a) throws ReflectiveOperationException {
            slice = a.exactMethod("sampler.factory.slice", void.class, true, a.type("sampler.device"));
            mode = a.exactMethod("sample.slicedBase.setMode", void.class, false, a.type("sample.slicingMode"));
            divisions = a.exactMethod("sample.slicedBase.setDivisions", void.class, false, int.class);
            beat = a.exactMethod("sample.slicedBase.setBeatRate", void.class, false, a.type("sample.beatRate"));
            onsetSensitivity = a.exactMethod("sample.slicedBase.setOnsetSensitivity", void.class, false, double.class);
            pitchSensitivity = a.exactMethod("sample.slicedBase.setPitchSensitivity", void.class, false, double.class);
        }
    }

    /** A zone's range setters and its sample's root key and region setters. */
    private static final class ZoneSetters {
        final Method lowKey, highKey, lowVelocity, highVelocity, rootKey, keyTrack, start, end;

        ZoneSetters(NativeHost.Access a) throws ReflectiveOperationException {
            lowKey = a.exactMethod("sample.zoneBase.setLowKey", void.class, false, int.class);
            highKey = a.exactMethod("sample.zoneBase.setHighKey", void.class, false, int.class);
            lowVelocity = a.exactMethod("sample.zoneBase.setLowVelocity", void.class, false, int.class);
            highVelocity = a.exactMethod("sample.zoneBase.setHighVelocity", void.class, false, int.class);
            rootKey = a.exactMethod("sample.single.setRootKey", void.class, false, int.class);
            keyTrack = a.exactMethod("sample.single.setKeyTrack", void.class, false, double.class);
            start = a.exactMethod("sample.single.setStart", void.class, false, double.class);
            end = a.exactMethod("sample.single.setEnd", void.class, false, double.class);
        }
    }

    /** A single and a sliced sample's root key and key tracking reads, and a sliced one's slice trigger. */
    private static final class Tuning {
        final Method singleRootKey, singleKeyTrack, slicedRootKey, slicedKeyTrack, trigger;
        final Map<Object, SamplerModule.SliceTrigger> triggers = new IdentityHashMap<>();
        final Map<SamplerModule.SliceTrigger, Object> triggerConstants =
                new EnumMap<>(SamplerModule.SliceTrigger.class);

        Tuning(NativeHost.Access a) throws ReflectiveOperationException {
            singleRootKey = a.exactMethod("sample.single.rootKey", int.class, false);
            singleKeyTrack = a.exactMethod("sample.single.keyTrack", double.class, false);
            slicedRootKey = a.exactMethod("sample.slicedBase.rootKey", int.class, false);
            slicedKeyTrack = a.exactMethod("sample.slicedBase.keyTrack", double.class, false);
            // The slice assignment enum has exactly these five constants on 6.1.4, 6.1.7 and 6.1.10 (javap of each
            // jar).
            Class<?> type = a.type("sample.sliceAssignment");
            trigger = a.exactMethod("sample.slicedBase.sliceAssignment", type, false);
            List<String> names = new ArrayList<>();
            for (SamplerModule.SliceTrigger each : SamplerModule.SliceTrigger.values()) names.add(each.name());
            Map<String, Object> constants = NativeHost.constants(type, names);
            for (SamplerModule.SliceTrigger each : SamplerModule.SliceTrigger.values()) {
                triggers.put(constants.get(each.name()), each);
                triggerConstants.put(each, constants.get(each.name()));
            }
        }
    }

    /** A single and a sliced sample's root key and key tracking setters, and a sliced one's slice trigger setter. */
    private static final class Tuners {
        final Method singleRootKey, singleKeyTrack, slicedRootKey, slicedKeyTrack, trigger;

        Tuners(NativeHost.Access a) throws ReflectiveOperationException {
            singleRootKey = a.exactMethod("sample.single.setRootKey", void.class, false, int.class);
            singleKeyTrack = a.exactMethod("sample.single.setKeyTrack", void.class, false, double.class);
            slicedRootKey = a.exactMethod("sample.slicedBase.setRootKey", void.class, false, int.class);
            slicedKeyTrack = a.exactMethod("sample.slicedBase.setKeyTrack", void.class, false, double.class);
            trigger = a.exactMethod(
                    "sample.slicedBase.setSliceAssignment", void.class, false, a.type("sample.sliceAssignment"));
        }
    }

    /** Opening an audio file and the resource component's Load Sample. */
    private static final class Loading {
        final Constructor<?> path;
        final Method open, load;

        Loading(NativeHost.Access a) throws ReflectiveOperationException {
            Class<?> media = a.type("media.file");
            path = a.exactConstructor("io.file", File.class);
            open = a.exactMethod("media.file.open", media, true, a.type("io.file"));
            load = a.exactMethod("sampler.resourceComponent.load", void.class, false, media, boolean.class);
        }
    }

    /** The device's document and its transaction. */
    private static final class Transaction {
        final Method document, begin, end;

        Transaction(NativeHost.Access a) throws ReflectiveOperationException {
            document = a.exactMethod("device.base.document", a.type("document"), false);
            begin = a.exactMethod("document.begin", void.class, false, String.class, boolean.class);
            end = a.exactMethod("document.end", void.class, false, boolean.class);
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

    /** A single sample's name, root key, key tracking and played region. */
    private static final class Single {
        final Method name, rootKey, keyTrack, start, end;

        Single(NativeHost.Access a) throws ReflectiveOperationException {
            name = a.exactMethod("sample.single.name", String.class, false);
            rootKey = a.exactMethod("sample.single.rootKey", int.class, false);
            keyTrack = a.exactMethod("sample.single.keyTrack", double.class, false);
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

    Slices slices() {
        return slices.get(() -> new Slices(a));
    }

    private Rates rates() {
        return rates.get(() -> new Rates(a));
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
        Rates r = rates();
        return new SamplerModule.Slicing(
                new SlicingSettings(
                        b.modes.get(a.invoke(b.mode, sliced)),
                        (Integer) a.invoke(b.divisions, sliced),
                        r.beats.get(a.invoke(r.beat, sliced)),
                        (Double) a.invoke(b.onsetSensitivity, sliced),
                        (Double) a.invoke(r.pitchSensitivity, sliced)),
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
    public int sliceKey(Object sliced, Object slice) {
        return (Integer) a.invoke(slices().key, sliced, slice);
    }

    @Override
    public SamplerModule.Sample sample(Object sample) {
        Single b = single();
        return new SamplerModule.Sample(
                (String) a.invoke(b.name, sample),
                (Integer) a.invoke(b.rootKey, sample),
                (Double) a.invoke(b.keyTrack, sample) != 0,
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
    public void transaction(Object device, String label, Runnable work) {
        Transaction b = transaction.get(() -> new Transaction(a));
        Object document = a.invoke(b.document, device);
        a.invoke(b.begin, document, label, false);
        try {
            work.run();
        } finally {
            a.invoke(b.end, document, false);
        }
    }

    @Override
    public void requireSlicing() {
        setters.get(() -> new Setters(a));
        rates();
    }

    @Override
    public void sliceSample(Object device) {
        a.invoke(setters.get(() -> new Setters(a)).slice, null, device);
    }

    @Override
    public void slicing(Object sliced, SlicingSettings from, SlicingSettings to) {
        Setters b = setters.get(() -> new Setters(a));
        if (to.mode != from.mode)
            a.invoke(b.mode, sliced, slices().modeConstants.get(to.mode));
        switch (to.mode) {
            case DIVISIONS:
                if (to.divisions != from.divisions) a.invoke(b.divisions, sliced, to.divisions);
                break;
            case BEATS:
                if (to.beat != from.beat)
                    a.invoke(b.beat, sliced, rates().beatConstants.get(to.beat));
                break;
            case ONSETS:
                if (to.onsetSensitivity != from.onsetSensitivity)
                    a.invoke(b.onsetSensitivity, sliced, to.onsetSensitivity);
                break;
            case PITCH:
                if (to.pitchSensitivity != from.pitchSensitivity)
                    a.invoke(b.pitchSensitivity, sliced, to.pitchSensitivity);
                break;
            default:
        }
    }

    @Override
    public Object file(String path) {
        if (!Files.isRegularFile(Path.of(path)))
            throw Errors.notApplied(Reason.INVALID_TARGET, "No file at " + path + ".");
        Loading b = loading.get(() -> new Loading(a));
        Object ioFile = a.construct(b.path, new File(path));
        try {
            return a.invoke(b.open, null, ioFile);
        } catch (RpcException error) {
            Throwable cause = error.getCause();
            if (cause instanceof InvocationTargetException && cause.getCause() instanceof IOException) {
                String detail = cause.getCause().getMessage();
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        "Cannot open audio file " + path + (detail == null || detail.isEmpty() ? "." : ": " + detail));
            }
            throw error;
        }
    }

    @Override
    public void load(Object sampler, Object file, boolean keyTracking) {
        a.invoke(loading.get(() -> new Loading(a)).load, a.invoke(component, sampler), file, keyTracking);
    }

    @Override
    public void requireZoneEdits() {
        zoneSetters.get(() -> new ZoneSetters(a));
    }

    @Override
    public void zone(Object zone, SamplerModule.Zone from, SamplerModule.Zone to) {
        ZoneSetters b = zoneSetters.get(() -> new ZoneSetters(a));
        Object sample = a.invoke(zones().sample, zone);
        // Widen before narrowing, so a range never passes through low above high on the way.
        if (to.highKey > from.highKey) a.invoke(b.highKey, zone, to.highKey);
        if (to.lowKey != from.lowKey) a.invoke(b.lowKey, zone, to.lowKey);
        if (to.highKey < from.highKey) a.invoke(b.highKey, zone, to.highKey);
        if (to.highVelocity > from.highVelocity) a.invoke(b.highVelocity, zone, to.highVelocity);
        if (to.lowVelocity != from.lowVelocity) a.invoke(b.lowVelocity, zone, to.lowVelocity);
        if (to.highVelocity < from.highVelocity) a.invoke(b.highVelocity, zone, to.highVelocity);
        if (to.sample.rootKey != from.sample.rootKey) a.invoke(b.rootKey, sample, to.sample.rootKey);
        if (to.sample.keyTracking != from.sample.keyTracking)
            a.invoke(b.keyTrack, sample, to.sample.keyTracking ? 1.0 : 0.0);
        if (to.sample.end > from.sample.end) a.invoke(b.end, sample, to.sample.end);
        if (to.sample.start != from.sample.start) a.invoke(b.start, sample, to.sample.start);
        if (to.sample.end < from.sample.end) a.invoke(b.end, sample, to.sample.end);
    }

    private Tuners tuners() {
        return tuners.get(() -> new Tuners(a));
    }

    private Tuning tunings() {
        return tuning.get(() -> new Tuning(a));
    }

    @Override
    public SamplerModule.Tuning tuning(Object resource) {
        Tuning b = tunings();
        boolean sliced = slicedType.isInstance(resource);
        return new SamplerModule.Tuning(
                (Integer) a.invoke(sliced ? b.slicedRootKey : b.singleRootKey, resource),
                (Double) a.invoke(sliced ? b.slicedKeyTrack : b.singleKeyTrack, resource) != 0,
                sliced ? b.triggers.get(a.invoke(b.trigger, resource)) : null);
    }

    @Override
    public void requireTuning() {
        tuners();
    }

    @Override
    public void tune(Object resource, SamplerModule.Tuning from, SamplerModule.Tuning to) {
        Tuners b = tuners();
        boolean sliced = slicedType.isInstance(resource);
        if (to.rootKey != from.rootKey) a.invoke(sliced ? b.slicedRootKey : b.singleRootKey, resource, to.rootKey);
        if (to.keyTracking != from.keyTracking)
            a.invoke(sliced ? b.slicedKeyTrack : b.singleKeyTrack, resource, to.keyTracking ? 1.0 : 0.0);
        if (to.trigger != from.trigger)
            a.invoke(b.trigger, resource, tunings().triggerConstants.get(to.trigger));
    }

    @Override
    public void provenance(JsonObject out) {
        a.provenance(out);
    }
}
