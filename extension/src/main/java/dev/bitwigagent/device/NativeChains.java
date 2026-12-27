package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.StepGrid;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.TransportSafety;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.function.Consumer;
import java.util.function.Function;

/**
 * Chains of a device and the devices inside them, read and edited through the native document model. Nothing is
 * observed between requests: every request walks down from its verified root device, finds a chain by its UUID and a
 * device by its index, and compares the ref's fields with what it found, so a chain may hold any number of devices
 * and a device stays addressable after inserts and deletes around it. Ancestors deeper than one hop are walked the
 * same way.
 */
public final class NativeChains {
    /** Rows one list returns; a longer container reports an incomplete window. */
    static final int MAX_ITEMS = 256;

    /** The document-thread operations on chains and the devices in them; one binding per host version. */
    public interface Access extends DirectParameters.Lookup {
        void execute(Runnable work);

        void documentThread();

        /** The native root device behind an observed root device, owned by its observed track. */
        Object root(DeviceSources.Source source, Runnable check);

        /** The device's chains (layers, selector chains, drum pads with content), or null when it has none. */
        List<Object> chains(Object device);

        UUID chainId(Object chain);

        String chainName(Object chain);

        int chainIndex(Object chain);

        /** The chain's devices in order; a snapshot the caller may keep. */
        List<Object> devices(Object chain);

        String deviceName(Object device);

        /** The name of the preset loaded in the device, as the device's preset name shows it. */
        String presetName(Object device);

        /** The type as the controller API names it: instrument, audio-effect, note-effect or note-detector. */
        String deviceType(Object device);

        double value(Object parameter);

        /** The host's display text of the parameter's value, or null when it has none. */
        String display(Object parameter);

        boolean writable(Object parameter);

        /**
         * An option parameter's options in the host's order, label to normalized value, duplicate labels kept; null when
         * it has no options.
         */
        List<Map.Entry<String, Double>> options(Object parameter);

        /**
         * The normalized positions a stepped parameter can hold (an option or integer parameter), ascending; null when
         * the parameter is continuous or the host does not say.
         */
        StepGrid steps(Object parameter);

        /** Whether the parameter is an on/off parameter, whose value is 0 or 1. */
        boolean isBoolean(Object parameter);

        void write(Object parameter, double normalized);

        /** The device's On/Off parameter. */
        Object enabled(Object device);

        /** What to insert for kind and id or path, or null when the host knows no such device, plug-in or file. */
        Object insertion(String kind, String value);

        /** Inserts at {@code index} of {@code chain}; the device may appear only after this call returns. */
        void insert(Object chain, int index, Object insertion);

        void delete(Object device);

        /** Moves {@code device} to before the device now at {@code index} of its own chain (the end when index is the count). */
        void move(Object device, Object chain, int index);

        /** {@code device} as something to insert: {@link #insert} then inserts a copy of it, as Copy and Paste does. */
        Object payload(Object device);

        /** Replaces the device at {@code index} of {@code chain} with the insertion, as Bitwig's replace does. */
        void replace(Object chain, int index, Object insertion);

        /** The result's nativeVersion and nativeJarSha256. */
        void provenance(JsonObject out);

        /** The chain's mixer volume, pan and mute: direct parameters as {@link #parameter} returns them. */
        Mixer mixer(Object chain);

        /** Solos or unsolos the chain alone; other chains keep their solo state. */
        void solo(Object chain, boolean on);

        /** The index of the active chain when the device is a Selector, otherwise null. */
        Integer activeChain(Object device);

        void activeChain(Object device, int index);

        /** What a new chain of this device is: a layer or Selector chain, a Drum Machine pad's chain, or none. */
        Container container(Object device);

        /** Appends an empty chain to a {@link Container#CHAINS} device; one Undo step of its own. */
        void addChain(Object device);

        /** The chain of the Drum Machine pad for this MIDI pitch, or null when the pad has none. */
        Object padChain(Object device, int pitch);

        /** Gives the pad for this MIDI pitch an empty chain; one Undo step of its own. */
        void createPadChain(Object device, int pitch);
    }

    /** What chains.insert adds to a device. */
    public enum Container {
        CHAINS,
        PADS,
        NONE
    }

    /** A chain's mixer as read now: the three parameters and the solo state. */
    public static final class Mixer {
        public final Object volume, pan, mute;
        public final boolean solo;

        public Mixer(Object volume, Object pan, Object mute, boolean solo) {
            this.volume = volume;
            this.pan = pan;
            this.mute = mute;
            this.solo = solo;
        }
    }

    private final Scheduler scheduler;
    private final DeviceSources sources;
    private final TransportSafety transportSafety;
    private final PortHandle<Access> access;

    public NativeChains(Scheduler scheduler, DeviceSources sources, PortHandle<Access> access) {
        this(scheduler, sources, null, access);
    }

    public NativeChains(
            Scheduler scheduler, DeviceSources sources, TransportSafety transportSafety, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.sources = sources;
        this.transportSafety = transportSafety;
        this.access = access;
    }

    /** Whether a device ref names a device inside a chain. */
    public static boolean nested(JsonObject deviceRef) {
        return deviceRef.has("chain");
    }

    /** The root device ref every chain and nested device ref descends from. */
    public static JsonObject rootDevice(JsonObject ref) {
        if ("chain".equals(Refs.kind(ref))) return rootDevice(ref.getAsJsonObject("device"));
        return nested(ref) ? rootDevice(ref.getAsJsonObject("chain")) : ref;
    }

    // ---------------------------------------------------------------- walking from the root

    /** One chain found by a walk: its ref as read now, its devices at that moment, its device and position there. */
    static final class Chain {
        final Object chain, owner;
        final JsonObject ref;
        final List<Object> devices;
        final int position;

        Chain(Object chain, JsonObject ref, List<Object> devices) {
            this(chain, ref, devices, null, -1);
        }

        Chain(Object chain, JsonObject ref, List<Object> devices, Object owner, int position) {
            this.chain = chain;
            this.ref = ref;
            this.devices = devices;
            this.owner = owner;
            this.position = position;
        }
    }

    /** One device inside a chain found by a walk. */
    static final class Device {
        final Chain chain;
        final Object device;
        final int index;
        final String name;
        final JsonObject ref;

        Device(Chain chain, Object device, int index, String name, JsonObject ref) {
            this.chain = chain;
            this.device = device;
            this.index = index;
            this.name = name;
            this.ref = ref;
        }
    }

    /**
     * Finds chains, devices and direct parameters below one native root device, comparing every ref on the way. It
     * only reads; it holds no request state, so any document-thread pass that has the root can use it.
     */
    public static class Finder {
        final Access a;
        private final JsonObject rootRef;
        private final Object root;

        public Finder(Access a, Object root, JsonObject rootRef) {
            this.a = a;
            this.root = root;
            this.rootRef = rootRef;
        }

        /** The native device a device ref names: the verified root, or a device found inside a chain. */
        public Object owner(JsonObject deviceRef) {
            if (nested(deviceRef)) return device(deviceRef, false).device;
            requireRoot(deviceRef);
            return root;
        }

        private void requireRoot(JsonObject deviceRef) {
            if (!Refs.matches(deviceRef, rootRef, false))
                throw Errors.invalid("The device is not under this request's root device.");
        }

        /** The chains of the device a ref names, or unsupported_scope when it has none. */
        List<Chain> chains(JsonObject deviceRef) {
            Object owner;
            JsonObject parent;
            if (nested(deviceRef)) {
                Device device = device(deviceRef, false);
                owner = device.device;
                parent = device.ref;
            } else {
                requireRoot(deviceRef);
                owner = root;
                parent = rootRef;
            }
            List<Object> found = a.chains(owner);
            if (found == null)
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "The device has no layers, chains or drum pads.");
            List<Chain> out = new ArrayList<>(found.size());
            for (Object chain : found)
                out.add(new Chain(
                        chain,
                        Refs.chain(parent, a.chainId(chain).toString(), a.chainName(chain)),
                        a.devices(chain),
                        owner,
                        out.size()));
            return out;
        }

        /** The chain a ref names by its UUID; its name counts only when the chain itself is the target. */
        Chain chain(JsonObject ref, boolean target) {
            String id = ref.get("id").getAsString();
            Chain found = null;
            for (Chain chain : chains(ref.getAsJsonObject("device"))) {
                if (!id.equals(chain.ref.get("id").getAsString())) continue;
                if (found != null) throw Errors.notApplied(Reason.NOT_READY, "Two chains of the device have this id.");
                found = chain;
            }
            if (found == null) throw Errors.targetNotFound(ref, "The device has no chain with this id.");
            if (!Refs.matches(ref, found.ref, target))
                throw Errors.targetChanged("The chain is not the one read.", found.ref);
            return found;
        }

        /** The device at a nested ref's index of its chain, compared by name like any device ref. */
        Device device(JsonObject ref, boolean target) {
            Chain chain = chain(ref.getAsJsonObject("chain"), false);
            int index = ref.get("index").getAsInt();
            if (index >= chain.devices.size())
                throw Errors.targetNotFound(ref, "No device is at this index of the chain.");
            Device found = at(chain, index);
            if (!Refs.matches(ref, found.ref, target))
                throw Errors.targetChanged("Another device is at this position than the one read.", found.ref);
            return found;
        }

        Device at(Chain chain, int index) {
            Object device = chain.devices.get(index);
            String name = a.deviceName(device);
            return new Device(chain, device, index, name, Refs.device(chain.ref, index, name));
        }

        boolean enabled(Device device) {
            return a.value(a.enabled(device.device)) >= .5;
        }

        /** The direct parameter a device-owned parameter ref names, on the root or a device inside a chain. */
        public Object parameter(JsonObject ref) {
            JsonObject deviceRef = ref.getAsJsonObject("owner");
            Object device;
            JsonObject owner;
            if (nested(deviceRef)) {
                Device found = device(deviceRef, false);
                device = found.device;
                owner = found.ref;
            } else {
                requireRoot(deviceRef);
                device = root;
                owner = rootRef;
            }
            return DirectParameters.resolve(a, device, owner, ref);
        }
    }

    /** One document-thread pass from the verified root device. */
    final class Walk extends Finder {
        final HostOperation op;
        final Runnable check;
        private final Root context, other;

        private Walk(HostOperation op, Access a, Root context, Root other) {
            this(op, a, context, other, op.dispatched() ? () -> scheduler.check(op) : context.check);
        }

        private Walk(HostOperation op, Access a, Root context, Root other, Runnable check) {
            super(a, enter(a, context.source, check), context.ref);
            this.op = op;
            this.check = check;
            this.context = context;
            this.other = other;
        }

        /** The finder below the root of {@code ref}: this walk's own, or the request's second root device. */
        Finder finder(JsonObject ref) {
            if (Refs.matches(rootDevice(ref), context.ref, false)) return this;
            if (other == null || !Refs.matches(rootDevice(ref), other.ref, false))
                throw Errors.invalid("The device is not under this request's root devices.");
            return new Finder(a, a.root(other.source, other.check), other.ref);
        }

        /** The chain's devices as read now, in order. */
        List<Object> now(Chain chain) {
            return a.devices(chain.chain);
        }

        /** Right before the native call that changes the document: from here on a failure is an unknown outcome. */
        void dispatch() {
            dispatch(() -> {});
        }

        /** {@link #dispatch()} after {@code guard}, the method's own safety check, runs once more right here. */
        void dispatch(Runnable guard) {
            check.run();
            if (transportSafety != null && op.transport != null && op.transport != MethodSpecs.Transport.ANY)
                transportSafety.recheck(op);
            guard.run();
            op.markDispatched();
        }
    }

    /** On the document thread, after the request's check: the native root device. */
    private static Object enter(Access a, DeviceSources.Source source, Runnable check) {
        a.documentThread();
        check.run();
        return a.root(source, check);
    }

    /** What a request resolved on the controller thread before going native. */
    private static final class Root {
        final DeviceSources.Source source;
        final DeviceSources.RootReadTicket ticket;
        final JsonObject ref;
        final Runnable check;

        Root(DeviceSources.Source source, DeviceSources.RootReadTicket ticket, Runnable check) {
            this.source = source;
            this.ticket = ticket;
            this.ref = source.ref();
            this.check = check;
        }
    }

    private Root root(HostOperation op, JsonObject ref) {
        DeviceSources.Source source = sources.device(rootDevice(ref), false);
        DeviceSources.RootReadTicket ticket = sources.rootRead(source);
        return new Root(source, ticket, () -> {
            scheduler.check(op);
            ticket.check();
        });
    }

    // ---------------------------------------------------------------- requests

    void run(HostOperation op, JsonObject ref, Function<Walk, JsonObject> work) {
        Access a = access.get(op);
        Root root = root(op, ref);
        scheduler.runNative(
                op,
                a::execute,
                () -> complete(op, root, work.apply(new Walk(op, a, root, null))),
                NativeChains::translated);
    }

    /**
     * An edit whose effect may appear after its native call returns: {@code dispatch} runs once on the document
     * thread and returns how to verify; the verification runs on every poll until it concludes or the observation
     * window ends.
     */
    void edit(HostOperation op, JsonObject ref, Function<Walk, Verify> dispatch) {
        edit(op, ref, null, false, dispatch);
    }

    void editUntilDeadline(HostOperation op, JsonObject ref, Function<Walk, Verify> dispatch) {
        edit(op, ref, null, true, dispatch);
    }

    void editUntilDeadline(HostOperation op, JsonObject ref, JsonObject also, Function<Walk, Verify> dispatch) {
        edit(op, ref, also, true, dispatch);
    }

    /**
     * {@link #edit(HostOperation, JsonObject, Function)} whose dispatch also reads below the root device of {@code also}
     * (null: none), through {@link Walk#finder}.
     */
    private void edit(
            HostOperation op, JsonObject ref, JsonObject also, boolean untilDeadline, Function<Walk, Verify> dispatch) {
        Access a = access.get(op);
        Root root = root(op, ref);
        Root other = also == null || Refs.matches(rootDevice(also), root.ref, false) ? null : root(op, also);
        long until = untilDeadline ? scheduler.deadlineUntil(op) : scheduler.observeUntil(op);
        scheduler.runNative(
                op,
                a::execute,
                () -> {
                    Walk walk = new Walk(op, a, root, other);
                    Verify verify = dispatch.apply(walk);
                    JsonObject done = verify.done(walk);
                    if (done != null) complete(op, root, done);
                    else scheduler.schedule(op, () -> poll(op, a, root, verify, until), Scheduler.POLL_MS);
                },
                NativeChains::translated);
    }

    /**
     * The preset name of each root device {@code refs} names, read natively in one document-thread pass (null for a
     * device not loaded from a preset); {@code finish} builds the result from them, delivered while every root device
     * is still the one read.
     */
    void presetNames(HostOperation op, List<JsonObject> refs, Function<List<String>, JsonObject> finish) {
        Access a = access.get(op);
        List<Root> roots = new ArrayList<>();
        for (JsonObject ref : refs) roots.add(root(op, ref));
        scheduler.afterNative(
                op,
                a::execute,
                () -> {
                    a.documentThread();
                    List<String> names = new ArrayList<>();
                    for (Root root : roots) {
                        root.check.run();
                        names.add(a.presetName(a.root(root.source, root.check)));
                    }
                    return finish.apply(names);
                },
                result -> {
                    for (Root root : roots) sources.guardRootRead(root.ticket);
                    op.result.complete(result);
                },
                NativeChains::translated);
    }

    boolean bound(HostOperation op) {
        try {
            access.get(op);
            return true;
        } catch (RpcException error) {
            if (!error.isBindingUnavailable()) throw error;
            return false;
        }
    }

    void async(HostOperation op, JsonObject ref, Consumer<Walk> work, Consumer<RuntimeException> failed) {
        Access a = access.get(op);
        Root root = root(op, ref);
        a.execute(() -> {
            try {
                work.accept(new Walk(op, a, root, null));
            } catch (RuntimeException | Error error) {
                RuntimeException ex = translated(error);
                if (!scheduler.post(() -> failed.accept(ex), 0)) failed.accept(ex);
            }
        });
    }

    interface Verify {
        JsonObject done(Walk walk);

        JsonObject timeout(Walk walk);
    }

    private void poll(HostOperation op, Access a, Root root, Verify verify, long until) {
        boolean last = scheduler.expired(until);
        scheduler.runNative(
                op,
                a::execute,
                () -> {
                    Walk walk = new Walk(op, a, root, null);
                    JsonObject done = verify.done(walk);
                    if (done == null && last) done = verify.timeout(walk);
                    if (done != null) complete(op, root, done);
                    else scheduler.schedule(op, () -> poll(op, a, root, verify, until), Scheduler.POLL_MS);
                },
                NativeChains::translated);
    }

    /** Completes on the controller thread; a read is delivered only while the root device is still the one read. */
    private void complete(HostOperation op, Root root, JsonObject result) {
        scheduler.schedule(
                op,
                () -> {
                    if (!op.dispatched()) sources.guardRootRead(root.ticket);
                    op.result.complete(result);
                },
                0);
    }

    private static RuntimeException translated(Throwable error) {
        if (error instanceof RpcException) return (RpcException) error;
        return Errors.notApplied(
                Reason.NATIVE_UNAVAILABLE,
                "Native chain access failed: " + error.getClass().getSimpleName()
                        + "; inspect the exact host binding.");
    }
}
