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
        SamplerModule.Mode mode = SamplerModule.Mode.DIVISIONS;
        /** The sliced part of the sample, in seconds; the whole two-second sample by default. */
        double rangeStart, rangeEnd = 2;

        final List<Slice> slices = new ArrayList<>();
        final List<SamplerModule.Zone> zones = new ArrayList<>();
        SamplerModule.Sample sample;

        Resource(SamplerModule.Kind kind) {
            this.kind = kind;
        }
    }

    /** One Sampler model; its resource is null while it plays nothing. */
    static final class Sampler {
        Resource resource;
    }

    final Map<FakeChains.Node, Sampler> samplers = new IdentityHashMap<>();
    boolean misreport;
    int edits;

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
        return new SamplerModule.Slicing(r.mode, 8, 1, r.rangeStart, r.rangeEnd);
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
    public SamplerModule.Sample sample(Object single) {
        return ((Resource) single).sample;
    }

    @Override
    public List<Object> zones(Object multisample) {
        return new ArrayList<>(((Resource) multisample).zones);
    }

    @Override
    public SamplerModule.Zone zone(Object zone) {
        return (SamplerModule.Zone) zone;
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
    public void provenance(JsonObject out) {
        out.addProperty("nativeVersion", "fake");
    }
}
