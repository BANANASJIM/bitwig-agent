package dev.bitwigagent.host;

import static dev.bitwigagent.core.HostLimits.*;
import static dev.bitwigagent.core.Results.*;

import com.bitwig.extension.callback.*;
import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Positions;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.NativeChains;
import java.util.*;
import java.util.concurrent.atomic.AtomicLong;

/**
 * Resolves root device refs on fixed observed device addresses and corroborates a root device's native owner, and the
 * Track Controls device of an observed track. Devices inside chains are not observed here: {@link NativeChains} walks
 * to them natively on every request.
 */
public final class DeviceSources {
    public final Source[][] roots = new Source[TRACKS][DEVICES];
    public final List<Source> all = new ArrayList<>(TRACKS * DEVICES);
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final ProjectState projectState;
    private final TrackState[] tracks = new TrackState[TRACKS];
    private Integer trackOffset;

    public DeviceSources(TrackWindow window, TrackRefs trackRefs, ProjectState projectState) {
        this.window = window;
        this.trackRefs = trackRefs;
        this.projectState = projectState;
        window.bank().scrollPosition().addValueObserver((IntegerValueChangedCallback) value -> {
            boolean changed = trackOffset != null && trackOffset != value;
            trackOffset = value;
            if (changed) for (TrackState track : tracks) if (track != null) track.retire();
        });
        window.bank().itemCount().addValueObserver((IntegerValueChangedCallback) value -> {
            for (Source[] row : roots)
                for (Source source : row) if (source != null) source.rootReadEpoch.incrementAndGet();
        });
        for (int t = 0; t < TRACKS; t++) {
            TrackState track = new TrackState(t, window.at(t));
            tracks[t] = track;
            track.observe();
            for (int d = 0; d < DEVICES; d++) {
                Source root = new Source(track, d, (Device) window.devices(t).getItemAt(d));
                roots[t][d] = root;
                all.add(root);
                root.observe();
            }
        }
    }

    public interface Listener {
        void changed(boolean structural, boolean name);
    }

    /** A device that owns modulators and Remote Controls pages: a root device, or a track's Track Controls. */
    public interface Owner {
        JsonObject ref();

        /** What a request saw of the owner before dispatch. */
        RequestSnapshot snapshot();
    }

    /** A read of an owner queued for its native thread: check() on any thread, {@link #guard} at delivery. */
    public interface ReadTicket {
        Owner owner();

        void check();
    }

    public final class TrackState {
        public final int slot;
        public final Track proxy;
        Boolean exists;
        /** Volatile: native callbacks read it as a device's expected owner. */
        public volatile String id;
        /** Moves when the track is removed, replaced or moved, so a queued Track Controls read is refused. */
        final AtomicLong epoch = new AtomicLong();

        Integer position, offset, count;

        TrackState(int slot, Track proxy) {
            this.slot = slot;
            this.proxy = proxy;
        }

        void observe() {
            proxy.exists().addValueObserver((BooleanValueChangedCallback) value -> {
                boolean removed = Boolean.TRUE.equals(exists) && !value;
                boolean change = exists != null && exists != value;
                exists = value;
                if (removed) retire();
                else changed(change);
            });
            proxy.channelId().addValueObserver((StringValueChangedCallback) value -> {
                boolean replaced = canonicalUuid(id) && !id.equals(value);
                boolean change = id != null && !id.equals(value);
                id = (String) value;
                if (replaced) retire();
                else changed(change);
            });
            proxy.position().addValueObserver((IntegerValueChangedCallback) value -> {
                boolean change = position != null && position != value;
                boolean moved = change && position >= 0 && Boolean.TRUE.equals(exists);
                position = value;
                if (moved) retire();
                else changed(change);
            });
            window.devices(slot).scrollPosition().addValueObserver((IntegerValueChangedCallback) value -> {
                boolean change = offset != null && offset != value;
                offset = value;
                if (change && count != null && count > 0) retire();
                else changed(change);
            });
            window.devices(slot).itemCount().addValueObserver((IntegerValueChangedCallback) value -> {
                count = value;
                changed(false);
            });
        }
        // The initial unassigned position must not establish descendants before a real track address.
        boolean ready() {
            return Boolean.TRUE.equals(exists)
                    && canonicalUuid(id)
                    && position != null
                    && position >= 0
                    && offset != null
                    && count != null
                    && count >= 0
                    && trackOffset != null
                    && window.observed();
        }

        void retire() {
            epoch.incrementAndGet();
            for (Source source : roots[slot]) if (source != null) source.retire();
        }

        void changed(boolean structural) {
            if (structural) epoch.incrementAndGet();
            for (Source source : roots[slot]) if (source != null) source.changed(structural, false);
        }
    }

    /** The hidden Track Controls device of an observed track: the master track's are the project's. */
    public final class Controls implements Owner {
        public final TrackState track;

        Controls(TrackState track) {
            this.track = track;
        }

        @Override
        public JsonObject ref() {
            return Refs.controls(trackRefs.ref(track.slot));
        }

        @Override
        public RequestSnapshot snapshot() {
            return new RequestSnapshot().with(track.epoch::get);
        }
    }

    public final class Source implements Owner {
        public final TrackState track;
        public final int slot;
        public final Device device;
        public final List<Listener> listeners = new ArrayList<>(2);
        public Boolean exists, plugin;
        public String name, type;
        public Integer position;
        /** Volatile: native document callbacks read revision across threads through {@link RequestSnapshot}. */
        public volatile long epoch, revision;

        public long nameSequence;
        final AtomicLong rootReadEpoch = new AtomicLong();
        public boolean established;
        // Legacy root direct callbacks can precede Value callbacks. This getter snapshot
        // preserves that root-only bank-proxy policy without marking metadata observed.
        String directTrackId, directName;
        int directPosition;

        Source(TrackState track, int slot, Device device) {
            this.track = track;
            this.slot = slot;
            this.device = device;
            listeners.add((structural, renamed) -> rootReadEpoch.incrementAndGet());
        }

        void observe() {
            device.exists().addValueObserver((BooleanValueChangedCallback) value -> {
                boolean removed = Boolean.TRUE.equals(exists) && !value;
                boolean change = exists != null && exists != value;
                exists = value;
                if (removed) retire();
                else changed(change, false);
            });
            device.position().addValueObserver((IntegerValueChangedCallback) value -> {
                boolean change = position != null && position != value;
                boolean moved = change && position >= 0 && Boolean.TRUE.equals(exists);
                position = value;
                if (moved) retire();
                else changed(change, false);
            });
            device.deviceType().addValueObserver((EnumValueChangedCallback) value -> {
                String observed = device.deviceType().get();
                boolean change = type != null && !type.equals(observed);
                boolean replaced = change && !type.isEmpty() && Boolean.TRUE.equals(exists);
                type = observed;
                if (replaced) retire();
                else changed(change, false);
            });
            device.isPlugin().addValueObserver((BooleanValueChangedCallback) value -> plugin = value);
            device.name().addValueObserver((StringValueChangedCallback) value -> {
                boolean change = name != null && !name.equals(value);
                name = (String) value;
                nameSequence++;
                changed(false, change);
            });
        }

        /** Whether the device is a VST2, VST3 or CLAP plug-in. */
        public boolean plugin() {
            return Boolean.TRUE.equals(plugin);
        }

        public boolean metadataReady() {
            return exists != null && name != null && position != null && type != null && plugin != null;
        }

        public boolean present() {
            boolean ready = metadataReady()
                    && Boolean.TRUE.equals(exists)
                    && !name.isEmpty()
                    && !type.isEmpty()
                    && track.ready()
                    && position == track.offset + slot;
            if (ready) established = true;
            return ready;
        }

        public boolean directReady() {
            reconcileRootDirectContext();
            return present()
                    && track.proxy.exists().get()
                    && device.exists().get()
                    && Objects.equals(track.id, track.proxy.channelId().get())
                    && Objects.equals(name, device.name().get())
                    && position == device.position().get();
        }

        /** A direct-parameter callback arrived: keeps the root getter context it came in while a device is there. */
        public void directObserved() {
            reconcileRootDirectContext();
            if (directTrackId == null
                    && track.proxy.exists().get()
                    && device.exists().get()) {
                directTrackId = track.proxy.channelId().get();
                directName = device.name().get();
                directPosition = device.position().get();
            }
        }

        private boolean rootDirectMoved() {
            return !track.proxy.exists().get()
                    || !device.exists().get()
                    || !Objects.equals(directTrackId, track.proxy.channelId().get())
                    || directPosition != device.position().get();
        }

        private void reconcileRootDirectContext() {
            if (directTrackId != null
                    && (rootDirectMoved()
                            || !Objects.equals(directName, device.name().get()))) changed(false, false);
        }

        void changed(boolean structural, boolean renamed) {
            // Initial absence/default metadata is not a physical replacement.
            boolean hadDirectContext = directTrackId != null;
            if (hadDirectContext) {
                // Before full metadata establishment, agreeing first notifications are not
                // replacements of the root getter tuple captured by an actual direct callback.
                structural = (structural && established) || rootDirectMoved();
                renamed |= !Objects.equals(directName, device.name().get());
                if (structural) {
                    directTrackId = null;
                    directName = null;
                } else if (renamed) directName = device.name().get();
            }
            boolean retired = structural && (established || hadDirectContext);
            if (retired) epoch++;
            if (retired || renamed) revision++;
            if (present()) established = true;
            for (Listener listener : listeners) listener.changed(retired, renamed);
        }

        void retire() {
            changed(true, false);
        }

        public String projectName() {
            return DeviceSources.this.projectName();
        }

        @Override
        public JsonObject ref() {
            return Refs.device(trackRefs.ref(track.slot), position, name);
        }

        @Override
        public RequestSnapshot snapshot() {
            return RequestSnapshot.of(this);
        }
    }

    public String projectName() {
        return projectState.projectName();
    }

    /** Whether a device ref names a track's Track Controls rather than a device in a chain. */
    public static boolean controls(JsonObject ref) {
        return ref.has("role");
    }

    /** The owner a device ref names: a root device as {@link #device} resolves it, or a track's Track Controls. */
    public Owner owner(JsonObject ref) {
        return controls(ref) ? new Controls(track(ref.getAsJsonObject("track"))) : device(ref, false);
    }

    /** The tracks of the window whose identity is observed. */
    public List<TrackState> observedTracks() {
        List<TrackState> out = new ArrayList<>();
        for (TrackState track : tracks) if (track.ready()) out.add(track);
        return out;
    }

    public JsonObject trackRef(TrackState track) {
        return trackRefs.ref(track.slot);
    }

    /** The observed track a track ref names, refused while its identity is unobserved. */
    public TrackState track(JsonObject trackRef) {
        TrackState track = tracks[trackRefs.locate(trackRef)];
        if (!track.ready() || !trackRef.get("id").getAsString().equals(track.id))
            throw Errors.notApplied(Reason.NOT_READY, "The track's identity has not been observed yet.");
        return track;
    }

    /** The device a ref names: stale when it is gone or another device is there now, not_ready while unobserved. */
    public Source device(JsonObject ref, boolean target) {
        Source source = locate(ref);
        JsonObject current = source.ref();
        if (!Refs.matches(ref, current, target))
            throw Errors.targetChanged("Another device is at this position than the one read.", current);
        return source;
    }

    /**
     * The root device a ref locates, refused when it is gone or unobserved; its compared fields are the caller's to
     * check. A device inside a chain is {@link NativeChains}' to resolve; a method that does not support one gets
     * unsupported_scope here.
     */
    Source locate(JsonObject ref) {
        if (NativeChains.nested(ref))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "This method does not support a device inside a chain.");
        int index = ref.get("index").getAsInt();
        JsonObject trackRef = ref.getAsJsonObject("track");
        TrackState track = tracks[trackRefs.locate(trackRef)];
        Source source = rootAt(track, index);
        if (!trackRef.get("id").getAsString().equals(track.id))
            throw Errors.notApplied(Reason.NOT_READY, "The track's identity has not been observed yet.");
        if (!Boolean.TRUE.equals(source.exists) || source.position != index)
            throw Errors.targetNotFound(ref, "No device is at this index.");
        if (!source.present()) throw Errors.notApplied(Reason.NOT_READY, "Device name has not been observed.");
        return source;
    }

    private Source rootAt(TrackState track, int index) {
        if (track.offset == null)
            throw Errors.notApplied(Reason.NOT_READY, "Root device window has not been observed.");
        int slot = index - track.offset;
        if (slot < 0 || slot >= DEVICES)
            throw Errors.notApplied(Reason.OUTSIDE_WINDOW, "Device is outside the root device window.");
        Source source = roots[track.slot][slot];
        if (!source.metadataReady() || !track.ready())
            throw Errors.notApplied(Reason.NOT_READY, "Device metadata/window has not been observed.");
        return source;
    }

    /** The read ticket of a resolved owner. */
    public ReadTicket read(Owner owner) {
        return owner instanceof Source ? rootRead((Source) owner) : new ControlsTicket((Controls) owner);
    }

    /** At delivery: the owner is still the one the read was queued for. */
    public void guard(ReadTicket ticket) {
        if (ticket instanceof RootReadTicket) {
            guardRootRead((RootReadTicket) ticket);
            return;
        }
        ticket.check();
        ControlsTicket controls = (ControlsTicket) ticket;
        TrackState track = controls.owner.track;
        if (!track.ready()
                || !controls.trackId.equals(track.id)
                || !track.proxy.exists().get()
                || !controls.trackId.equals(track.proxy.channelId().get()))
            throw Errors.notApplied(Reason.TARGET_CHANGED, "Observed track changed before read delivery.");
    }

    /** The read ticket of a resolved root device. */
    public RootReadTicket rootRead(Source source) {
        if (source.position >= source.track.count)
            throw Errors.targetNotFound(source.ref(), "The device is outside the observed device count.");
        RootReadTicket ticket = new RootReadTicket(source, trackOffset, window.total());
        guardRootRead(ticket);
        return ticket;
    }

    /** A ticket for every observed root device of {@code trackId}, for callers that find a device by identity. */
    public List<RootReadTicket> rootReads(String trackId) {
        List<RootReadTicket> out = new ArrayList<>();
        for (Source source : roots[window.trackSlot(trackId)])
            if (source != null && source.metadataReady() && source.present()) out.add(rootRead(source));
        return out;
    }

    public boolean hasTrack(String trackId) {
        return window.observed() && window.find(trackId) >= 0;
    }

    public boolean completeTrackWindow() {
        if (!window.observed() || trackOffset == null || trackOffset != 0 || window.offset() != 0) return false;
        int total = window.total();
        if (total < 0 || total > TRACKS) return false;
        int ready = 0;
        for (int t = 0; t < TRACKS; t++) {
            Track proxy = window.at(t);
            if (!proxy.exists().get()) continue;
            TrackState state = tracks[t];
            if (!state.ready() || !proxy.channelId().get().equals(state.id)) return false;
            ready++;
        }
        return ready == total;
    }

    public boolean completeDeviceWindow(String trackId, int readCount) {
        int slot = window.find(trackId);
        if (slot < 0) return false;
        TrackState track = tracks[slot];
        return track.ready() && track.offset == 0 && track.count <= DEVICES && readCount == track.count;
    }

    public void guardRootRead(RootReadTicket ticket) {
        ticket.check();
        Source source = ticket.source;
        TrackState track = source.track;
        if (!source.present()
                || !Objects.equals(track.id, ticket.trackId)
                || !Objects.equals(source.name, ticket.name)
                || source.position != ticket.index
                || trackOffset != ticket.trackOffset
                || track.offset != ticket.deviceOffset
                || track.count != ticket.deviceCount
                || track.position != ticket.trackPosition
                || !track.proxy.exists().get()
                || !ticket.trackId.equals(track.proxy.channelId().get())
                || track.proxy.position().get() != ticket.trackPosition
                || window.offset() != ticket.trackOffset
                || window.total() != ticket.trackCount
                || window.devices(track.slot).scrollPosition().get() != ticket.deviceOffset
                || window.devices(track.slot).itemCount().get() != ticket.deviceCount
                || !source.device.exists().get()
                || source.device.position().get() != ticket.index
                || !ticket.name.equals(source.device.name().get())
                || !ticket.type.equals(source.device.deviceType().get()))
            throw Errors.notApplied(Reason.TARGET_CHANGED, "Observed root device changed before read delivery.");
        ticket.check();
    }

    private static final class ControlsTicket implements ReadTicket {
        final Controls owner;
        final String trackId;
        private final long generation;

        ControlsTicket(Controls owner) {
            this.owner = owner;
            trackId = owner.track.id;
            generation = owner.track.epoch.get();
        }

        @Override
        public Owner owner() {
            return owner;
        }

        @Override
        public void check() {
            if (owner.track.epoch.get() != generation)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED, "Observed track changed while its read was queued or running.");
        }
    }

    public static final class RootReadTicket implements ReadTicket {
        public final Source source;
        private final AtomicLong epoch;
        private final long generation;
        final Device device;
        final String trackId, name, type;
        final int index, trackOffset, trackCount, deviceOffset, deviceCount, trackPosition;

        RootReadTicket(Source source, int trackOffset, int trackCount) {
            this.source = source;
            epoch = source.rootReadEpoch;
            generation = epoch.get();
            device = source.device;
            trackId = source.track.id;
            name = source.name;
            type = source.type;
            index = source.position;
            this.trackOffset = trackOffset;
            this.trackCount = trackCount;
            deviceOffset = source.track.offset;
            deviceCount = source.track.count;
            trackPosition = source.track.position;
        }

        @Override
        public Owner owner() {
            return source;
        }

        @Override
        public void check() {
            if (epoch.get() != generation)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED, "Observed root device changed while its read was queued or running.");
        }
    }

    /** The index a position names in a track's root chain; an anchor must be a root device of that track. */
    public int insertionIndex(JsonObject trackRef, JsonElement position) {
        TrackState track = tracks[trackRefs.locate(trackRef)];
        if (track.count == null) throw Errors.notApplied(Reason.NOT_READY, "The device count is not observed yet.");
        return Positions.index(position, track.count, anchor -> {
            if (NativeChains.nested(anchor)) throw Errors.invalid("The anchor device is not in this parent.");
            Source source = device(anchor, false);
            if (source.track != track) throw Errors.invalid("The anchor device is not in this parent.");
            return source.position;
        });
    }

    static boolean canonicalUuid(String value) {
        if (value == null) return false;
        try {
            return UUID.fromString(value).toString().equalsIgnoreCase(value);
        } catch (IllegalArgumentException error) {
            return false;
        }
    }

    /** The native root device behind a device proxy and its owning track, corroborated within one document callback. */
    public static final class Native {
        public enum Kind {
            DEVICE,
            TRACK,
            ALIASED_TRACK,
            CHANNEL_ALIAS
        }

        public enum Field {
            TARGET,
            OWNER_TRACK,
            TRACK_ALIAS,
            TRACK_UUID,
            ALIAS_UUID,
            /** A native track's Track Controls device. */
            CONTROLS
        }

        public interface Access {
            boolean is(Kind kind, Object object);

            Object read(Field field, Object object);

            void documentThread();

            void requireModelThread(Object object);
        }

        private final Access a;

        public Native(Access access) {
            a = access;
        }

        /** A root device's native device, or a track's Track Controls; either way its owning track is corroborated. */
        public Capture capture(Owner owner, Runnable check) {
            return owner instanceof Source ? capture((Source) owner, check) : capture((Controls) owner, check);
        }

        /** The Track Controls device of the native track behind the observed track proxy. */
        private Capture capture(Controls controls, Runnable check) {
            a.documentThread();
            check.run();
            UUID expected = trackUuid(controls.track);
            Object track = a.read(Field.TARGET, controls.track.proxy);
            if (!a.is(Kind.TRACK, track))
                throw Errors.targetNotFound(controls.ref(), "The track has no native target.");
            a.requireModelThread(track);
            Object identity = trackIdentity(track);
            requireTrackUuid(track, identity, expected);
            Object device = a.read(Field.CONTROLS, track);
            if (!a.is(Kind.DEVICE, device))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "The track has no Track Controls device.");
            a.requireModelThread(device);
            check.run();
            return new Capture(controls, device, track, identity, expected);
        }

        /** The owner is the Source's observed track. */
        private Capture capture(Source source, Runnable check) {
            a.documentThread();
            check.run();
            UUID expected = trackUuid(source.track);
            Object device = a.read(Field.TARGET, source.device);
            if (device == null) throw Errors.targetNotFound(source.ref(), "The device has no native target.");
            if (!a.is(Kind.DEVICE, device))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "The device is not a mapped root device.");
            a.requireModelThread(device);
            Object owner = owningTrack(device), identity = trackIdentity(owner);
            requireTrackUuid(owner, identity, expected);
            check.run();
            return new Capture(source, device, owner, identity, expected);
        }

        public void guard(Capture before, Runnable check) {
            if (before.source instanceof Controls) {
                Capture now = capture(before.source, check);
                if (now.device != before.device || now.owner != before.owner || now.identity != before.identity)
                    throw changed("Another Track Controls device is behind this ref than the one read.");
                return;
            }
            Source source = (Source) before.source;
            a.documentThread();
            check.run();
            if (!before.trackId.equals(trackUuid(source.track)))
                throw changed("Another track is observed for this device than the one read.");
            if (a.read(Field.TARGET, source.device) != before.device)
                throw changed("Another device is behind this ref than the one read.");
            a.requireModelThread(before.device);
            Object owner = owningTrack(before.device), identity = trackIdentity(owner);
            requireTrackUuid(owner, identity, before.trackId);
            if (owner != before.owner || identity != before.identity)
                throw changed("Another track owns this device than the one read.");
            check.run();
        }

        /** The one failure of an identity that moved under a request: the object behind the ref is not the one read. */
        private static RpcException changed(String message) {
            return Errors.targetChanged(message, null);
        }

        private static UUID trackUuid(TrackState track) {
            String id = track.id;
            if (!canonicalUuid(id))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "The device's track UUID is not observed.");
            return UUID.fromString(id);
        }

        private Object owningTrack(Object device) {
            Object owner = a.read(Field.OWNER_TRACK, device);
            if (!a.is(Kind.TRACK, owner))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "The device has no mapped native track.");
            a.requireModelThread(owner);
            return owner;
        }

        private Object trackIdentity(Object owner) {
            if (!a.is(Kind.ALIASED_TRACK, owner)) return owner;
            Object alias = a.read(Field.TRACK_ALIAS, owner);
            if (!a.is(Kind.CHANNEL_ALIAS, alias))
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "The device's track channel alias is missing or unsupported.");
            a.requireModelThread(alias);
            return alias;
        }

        private void requireTrackUuid(Object owner, Object identity, UUID expected) {
            Object value = a.read(a.is(Kind.ALIASED_TRACK, owner) ? Field.ALIAS_UUID : Field.TRACK_UUID, identity);
            if (!(value instanceof UUID))
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "The device's native track UUID is missing or unsupported.");
            if (!expected.equals(value)) throw changed("Another track owns this device than the one read.");
        }

        public static final class Capture {
            final Owner source;
            public final Object device, owner, identity;
            public final UUID trackId;

            public Capture(Owner source, Object device, Object owner, Object identity, UUID trackId) {
                this.source = source;
                this.device = device;
                this.owner = owner;
                this.identity = identity;
                this.trackId = trackId;
            }
        }
    }
}
