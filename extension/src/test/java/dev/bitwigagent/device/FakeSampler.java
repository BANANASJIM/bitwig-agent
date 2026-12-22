package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;

/**
 * A Sampler's sample resource as observed natively (6.1.7): a device's Sampler model holds one resource; a sliced
 * resource of a two-second sample slices all of it and keeps its slices in start order; an inserted slice is manual and
 * starts {@link SliceEdit#INSERT_LEAD} before the time asked; a moved slice becomes manual, starts exactly there and
 * takes its place in start order; a deleted slice is gone. {@link #misreport} is an injected failure: the edit is
 * called but changes nothing, so it does not read back.
 */
final class FakeSampler implements SamplerModule.Access {
    /** One slice: its start and end in seconds and whether it was made or moved by hand. */
    static final class Slice {
        double start, end;
        boolean manual;

        Slice(double start, double end, boolean manual) {
            this.start = start;
            this.end = end;
            this.manual = manual;
        }
    }

    /** One sample resource: a sliced sample's slices, a multisample's zones or a single sample. */
    static final class Resource {
        final SamplerModule.Kind kind;
        SlicingSettings settings =
                new SlicingSettings(SlicingSettings.Mode.DIVISIONS, 8, SlicingSettings.Beat.SIXTEENTH, 1, 0.7);
        /** The sliced part of the sample, in seconds; the whole two-second sample by default. */
        double rangeStart, rangeEnd = 2;

        final List<Slice> slices = new ArrayList<>();
        final List<Zone> zones = new ArrayList<>();
        SamplerModule.Sample sample;
        /**
         * A sliced sample's root key, key tracking and slice trigger: C3, on and by every key, as a Sampler sliced from a
         * dropped file reads (6.1.10).
         */
        SamplerModule.Tuning tuning = new SamplerModule.Tuning(60, true, SamplerModule.SliceTrigger.KEY_CHROMATIC);

        int firstSliceKey = 36;

        Resource(SamplerModule.Kind kind) {
            this.kind = kind;
        }
    }

    /** One multisample zone, edited in place as the host's zone is. */
    static final class Zone {
        SamplerModule.Zone now;

        Zone(SamplerModule.Zone now) {
            this.now = now;
        }
    }

    /** One Sampler model; its resource is null while it plays nothing. */
    static final class Sampler {
        Resource resource;
    }

    final Map<FakeChains.Node, Sampler> samplers = new IdentityHashMap<>();
    boolean misreport;
    int edits, transactions;
    /** The files the fake host opens as audio, by path. */
    final java.util.Set<String> audioFiles = new java.util.HashSet<>();
    /** The root key a file gives, by path (Bitwig reads a note in the file name); files not listed give none. */
    final Map<String, Integer> fileRootKeys = new java.util.HashMap<>();

    /** Makes {@code device} a Sampler playing a sliced sample with these slice starts, each a second long. */
    Resource sliced(FakeChains.Node device, double... starts) {
        Resource resource = new Resource(SamplerModule.Kind.SLICED);
        for (double start : starts) resource.slices.add(new Slice(start, start + 1, false));
        sampler(device).resource = resource;
        return resource;
    }

    Sampler sampler(FakeChains.Node device) {
        return samplers.computeIfAbsent(device, d -> new Sampler());
    }

    @Override
    public Object sampler(Object device) {
        return samplers.get(device);
    }

    @Override
    public Object resource(Object sampler) {
        return ((Sampler) sampler).resource;
    }

    @Override
    public SamplerModule.Kind kind(Object resource) {
        return ((Resource) resource).kind;
    }

    @Override
    public SamplerModule.Slicing slicing(Object sliced) {
        Resource r = (Resource) sliced;
        return new SamplerModule.Slicing(r.settings, r.rangeStart, r.rangeEnd);
    }

    @Override
    public List<Object> slices(Object sliced) {
        return new ArrayList<>(((Resource) sliced).slices);
    }

    @Override
    public SamplerModule.Slice slice(Object slice) {
        Slice s = (Slice) slice;
        return new SamplerModule.Slice(s.start, s.end, s.manual);
    }

    @Override
    public int sliceKey(Object sliced, Object slice) {
        Resource r = (Resource) sliced;
        int index = r.slices.indexOf(slice);
        if (index < 0) return -1;
        int key;
        switch (r.tuning.trigger) {
            case KEY_CHROMATIC:
                key = r.firstSliceKey + index;
                break;
            case KEY_WHITE:
                key = stepKey(r.firstSliceKey, index, false);
                break;
            case KEY_BLACK:
                key = stepKey(r.firstSliceKey, index, true);
                break;
            default:
                return -1;
        }
        return key >= 0 && key <= 127 ? key : -1;
    }

    private static int stepKey(int first, int index, boolean black) {
        int note = first;
        while (isBlack(note) != black) note++;
        for (int i = 0; i < index; i++) {
            note++;
            while (isBlack(note) != black) note++;
        }
        return note;
    }

    private static boolean isBlack(int note) {
        int pc = Math.floorMod(note, 12);
        return pc == 1 || pc == 3 || pc == 6 || pc == 8 || pc == 10;
    }

    @Override
    public SamplerModule.Sample sample(Object single) {
        return ((Resource) single).sample;
    }

    @Override
    public List<Object> zones(Object multisample) {
        return new ArrayList<>(((Resource) multisample).zones);
    }

    @Override
    public SamplerModule.Zone zone(Object zone) {
        return ((Zone) zone).now;
    }

    @Override
    public void requireEdits() {}

    @Override
    public void insert(Object sliced, double start) {
        double placed = start - SliceEdit.INSERT_LEAD;
        edit((Resource) sliced, new Slice(placed, placed + 0.1, true), true);
    }

    @Override
    public void move(Object sliced, Object slice, double start) {
        Slice s = (Slice) slice;
        s.start = start;
        s.manual = true;
        edit((Resource) sliced, s, false);
    }

    @Override
    public void delete(Object sliced, Object slice) {
        edits++;
        if (!misreport) ((Resource) sliced).slices.remove(slice);
    }

    private void edit(Resource resource, Slice slice, boolean add) {
        edits++;
        if (misreport) return;
        if (add) resource.slices.add(slice);
        resource.slices.sort(Comparator.comparingDouble(s -> s.start));
    }

    @Override
    public void transaction(Object device, String label, Runnable work) {
        transactions++;
        work.run();
    }

    @Override
    public void requireSlicing() {}

    @Override
    public void sliceSample(Object device) {
        Sampler sampler = samplers.get(device);
        sampler.resource = new Resource(SamplerModule.Kind.SLICED);
        slicing(sampler.resource, null, sampler.resource.settings);
    }

    @Override
    public void slicing(Object sliced, SlicingSettings from, SlicingSettings to) {
        edits++;
        if (misreport) return;
        Resource r = (Resource) sliced;
        r.settings = to;
        r.slices.removeIf(s -> !s.manual);
        if (to.mode == SlicingSettings.Mode.DIVISIONS)
            for (int i = 0; i < to.divisions; i++) {
                double length = (r.rangeEnd - r.rangeStart) / to.divisions;
                r.slices.add(new Slice(r.rangeStart + i * length, r.rangeStart + (i + 1) * length, false));
            }
        r.slices.sort(Comparator.comparingDouble(s -> s.start));
    }

    @Override
    public Object file(String path) {
        if (!audioFiles.contains(path))
            throw dev.bitwigagent.core.Errors.notApplied(dev.bitwigagent.core.Reason.INVALID_TARGET, "No file.");
        return path;
    }

    @Override
    public void load(Object sampler, Object file, boolean keyTracking) {
        edits++;
        if (misreport) return;
        Resource single = new Resource(SamplerModule.Kind.SAMPLE);
        // 6.1.10: with key tracking the root key is the one the file gives (a note in its name: tone_C5.wav reads 84),
        // else C3 (60); without key tracking it is C3 whatever the file gives.
        int rootKey = keyTracking ? fileRootKeys.getOrDefault(file, 60) : 60;
        single.sample = new SamplerModule.Sample(
                java.nio.file.Path.of((String) file).getFileName().toString(), rootKey, keyTracking, 0, 2);
        ((Sampler) sampler).resource = single;
    }

    @Override
    public void requireZoneEdits() {}

    @Override
    public void zone(Object zone, SamplerModule.Zone from, SamplerModule.Zone to) {
        edits++;
        if (!misreport) ((Zone) zone).now = to;
    }

    @Override
    public SamplerModule.Tuning tuning(Object resource) {
        Resource r = (Resource) resource;
        return r.kind == SamplerModule.Kind.SLICED
                ? r.tuning
                : new SamplerModule.Tuning(r.sample.rootKey, r.sample.keyTracking, null);
    }

    @Override
    public void requireTuning() {}

    @Override
    public void tune(Object resource, SamplerModule.Tuning from, SamplerModule.Tuning to) {
        edits++;
        if (misreport) return;
        Resource r = (Resource) resource;
        if (r.kind == SamplerModule.Kind.SLICED) r.tuning = to;
        else
            r.sample =
                    new SamplerModule.Sample(r.sample.name, to.rootKey, to.keyTracking, r.sample.start, r.sample.end);
    }

    @Override
    public void provenance(JsonObject out) {
        out.addProperty("nativeVersion", "fake");
    }
}
