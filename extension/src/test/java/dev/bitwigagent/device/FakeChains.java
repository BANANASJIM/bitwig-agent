package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.StepGrid;
import dev.bitwigagent.host.DeviceSources;
import java.util.*;
import java.util.function.DoubleConsumer;
import java.util.function.DoubleFunction;

/**
 * A simulated native document of chains: root devices by track and device slot, their chains and devices as plain
 * objects, edits that change those lists in place. The document thread is the caller's thread.
 */
public final class FakeChains implements NativeChains.Access, DeviceModule.Selection {
    static final class Node {
        String name, type, preset = "";
        List<Chain> chains;
        final Map<String, Param> params = new LinkedHashMap<>();
        final Param enabled = new Param("On/Off", 1);
        NativeChains.Container container = NativeChains.Container.NONE;
        /** A Selector's active chain index; null on any other device. */
        Integer active;

        final Map<Integer, Chain> pads = new HashMap<>();

        Node(String name, String type) {
            this.name = name;
            this.type = type;
        }

        Param param(String id, String name, double value) {
            Param param = new Param(name, value);
            params.put(id, param);
            return param;
        }

        /** Makes this a layer device: its chains, empty until added. */
        Node layered() {
            if (chains == null) chains = new ArrayList<>();
            if (container == NativeChains.Container.NONE) container = NativeChains.Container.CHAINS;
            return this;
        }

        /** Makes this a Selector whose active chain is {@code index}. */
        Node selector(int index) {
            layered();
            active = index;
            return this;
        }

        /** Makes this a Drum Machine: chains only on pads. */
        Node drum() {
            layered();
            container = NativeChains.Container.PADS;
            return this;
        }

        Chain pad(int pitch, String id, Node... devices) {
            Chain chain = chain(id, "Pad " + pitch, devices);
            pads.put(pitch, chain);
            return chain;
        }

        Chain chain(String id, String name, Node... devices) {
            layered();
            Chain chain = new Chain(UUID.fromString(id), name, chains.size());
            chain.devices.addAll(Arrays.asList(devices));
            chains.add(chain);
            return chain;
        }

        Chain slotChain(String id, String name, Node... devices) {
            if (chains == null) chains = new ArrayList<>();
            Chain chain = new Chain(UUID.fromString(id), name, chains.size());
            chain.mixer = false;
            chain.devices.addAll(Arrays.asList(devices));
            chains.add(chain);
            return chain;
        }
    }

    static final class Chain {
        UUID id;
        String name;
        final int index;
        final List<Node> devices = new ArrayList<>();
        final Param volume = new Param("Volume", .7), pan = new Param("Pan", .5), mute = new Param("Mute", 0);
        boolean solo, mixer = true;

        Chain(UUID id, String name, int index) {
            this.id = id;
            this.name = name;
            this.index = index;
        }
    }

    static final class Param {
        String name;
        double value;
        boolean writable = true;
        int writes;
        /** What a write leaves behind when it is not the written value (a host that clamps or ignores it). */
        Double sticks;
        /**
         * Positions of a stepped parameter (an enum), 0 for a continuous one: a write snaps to the nearest step, as
         * Bitwig 6.1.4 did with Arpeggiator Octave Range (4 steps: 0.25 read back as 0.333).
         */
        int steps;
        /** An option parameter's labels and normalized values, as its automation value range lists them; else null. */
        List<Map.Entry<String, Double>> options;
        /** An on/off parameter. */
        boolean bool;
        /**
         * What the controller API learns of each write: the value a plug-in's display text is made from when the API
         * is next asked for it; it pushes no new text while observed (6.1.10).
         */
        DoubleConsumer reported = v -> {};

        DoubleFunction<String> display = v -> String.format(Locale.ROOT, "%.1f %%", v * 100);

        Param(String name, double value) {
            this.name = name;
            this.value = value;
        }
    }

    final Map<String, Node> roots = new HashMap<>();
    /**
     * Preset files by name and the device each is a preset of: replacing that device with it loads it into the same
     * device object, which then shows the preset's name (observed on 6.1.7).
     */
    final Map<String, String> presets = new HashMap<>();
    /** Polls before an insertion appears; zero shows it right after the call. */
    int insertDelay;

    Set<String> unknownIds = new HashSet<>();
    /** Deletes and moves the host accepts but never carries out. */
    boolean ignoreEdits;
    /** Someone else's change right after an edit of ours. */
    Runnable onEdit = () -> {};
    /** A failure of the binding itself, raised by the next chain listing. */
    RuntimeException broken;
    /** A failure of the later layer binding (mixers, Selectors, new chains), raised by each of its calls. */
    RuntimeException layersBroken;
    /** Solo and Selector writes the host accepts but never carries out. */
    boolean ignoreSwitches;
    /** A host whose solo unsolos the other chains of the same device. */
    boolean exclusiveSolo;
    /** New chains the host accepts but never creates. */
    boolean ignoreNewChains;

    int newChains;

    Node selected;
    /** Whether a selection request reaches the track's device selection. */
    boolean selectionTakes = true;

    int selections;
    int executions;
    private final List<Runnable> pending = new ArrayList<>();
    private int pendingPolls;

    static Node device(String name) {
        return new Node(name, "audio-effect");
    }

    /** The root device at {@code device} of track slot {@code track}. */
    Node root(int track, int device, Node node) {
        roots.put(track + ":" + device, node);
        return node;
    }

    @Override
    public void execute(Runnable work) {
        executions++;
        if (!pending.isEmpty() && pendingPolls-- <= 0) {
            pending.forEach(Runnable::run);
            pending.clear();
        }
        work.run();
    }

    @Override
    public void documentThread() {}

    @Override
    public Object root(DeviceSources.Source source, Runnable check) {
        check.run();
        return roots.computeIfAbsent(source.track.slot + ":" + source.slot, key -> device(source.name));
    }

    @Override
    public List<Object> chains(Object device) {
        if (broken != null) throw broken;
        List<Chain> chains = ((Node) device).chains;
        return chains == null ? null : new ArrayList<>(chains);
    }

    @Override
    public UUID chainId(Object chain) {
        return ((Chain) chain).id;
    }

    @Override
    public String chainName(Object chain) {
        return ((Chain) chain).name;
    }

    @Override
    public int chainIndex(Object chain) {
        return ((Chain) chain).index;
    }

    @Override
    public List<Object> devices(Object chain) {
        return new ArrayList<>(((Chain) chain).devices);
    }

    @Override
    public String deviceName(Object device) {
        return ((Node) device).name;
    }

    @Override
    public String deviceType(Object device) {
        return ((Node) device).type;
    }

    @Override
    public String[] parameterIds(Object device) {
        return ((Node) device).params.keySet().toArray(new String[0]);
    }

    @Override
    public Object parameter(Object device, String id) {
        return ((Node) device).params.get(id);
    }

    @Override
    public String parameterName(Object parameter) {
        return ((Param) parameter).name;
    }

    @Override
    public double value(Object parameter) {
        return ((Param) parameter).value;
    }

    @Override
    public String display(Object parameter) {
        Param param = (Param) parameter;
        return param.display.apply(param.value);
    }

    @Override
    public List<Map.Entry<String, Double>> options(Object parameter) {
        return ((Param) parameter).options;
    }

    @Override
    public StepGrid steps(Object parameter) {
        int steps = ((Param) parameter).steps;
        return steps > 0 ? StepGrid.evenly(0, steps - 1) : null;
    }

    @Override
    public boolean isBoolean(Object parameter) {
        return ((Param) parameter).bool;
    }

    @Override
    public boolean writable(Object parameter) {
        return ((Param) parameter).writable;
    }

    @Override
    public void write(Object parameter, double normalized) {
        Param param = (Param) parameter;
        param.writes++;
        param.value = param.sticks != null
                ? param.sticks
                : param.steps > 0
                        ? Math.round(normalized * (param.steps - 1)) / (double) (param.steps - 1)
                        : normalized;
        param.reported.accept(param.value);
    }

    @Override
    public Object enabled(Object device) {
        return ((Node) device).enabled;
    }

    @Override
    public Object insertion(String kind, String value) {
        if (unknownIds.contains(value)) return null;
        return kind.equals("file")
                ? device(new java.io.File(value).getName().replaceFirst("\\.[^.]*$", ""))
                : device("Inserted");
    }

    /** A device named for insertion: inserting it adds a copy, as Copy and Paste does. */
    static final class Copied {
        final Node source;

        Copied(Node source) {
            this.source = source;
        }
    }

    @Override
    public Object payload(Object device) {
        return new Copied((Node) device);
    }

    /** A new device with the source's name, type and, copied the same way, its chains. */
    private static Node copy(Node source) {
        Node copy = new Node(source.name, source.type);
        copy.container = source.container;
        if (source.chains != null) {
            copy.chains = new ArrayList<>();
            for (Chain chain : source.chains) {
                Chain inner = new Chain(UUID.randomUUID(), chain.name, chain.index);
                inner.mixer = chain.mixer;
                for (Node device : chain.devices) inner.devices.add(copy(device));
                copy.chains.add(inner);
            }
        }
        return copy;
    }

    private static Node inserted(Object insertion) {
        return insertion instanceof Copied ? copy(((Copied) insertion).source) : (Node) insertion;
    }

    @Override
    public void insert(Object chain, int index, Object insertion) {
        Runnable add = () -> {
            ((Chain) chain).devices.add(index, inserted(insertion));
            onEdit.run();
        };
        if (insertDelay == 0) add.run();
        else {
            pending.add(add);
            pendingPolls = insertDelay;
        }
    }

    @Override
    public void replace(Object chain, int index, Object insertion) {
        if (ignoreEdits) return;
        Node replaced = ((Chain) chain).devices.get(index), node = inserted(insertion);
        if (replaced.name.equals(presets.get(node.name))) replaced.preset = node.name;
        else ((Chain) chain).devices.set(index, node);
        onEdit.run();
    }

    @Override
    public String presetName(Object device) {
        if (broken != null) throw broken;
        return ((Node) device).preset;
    }

    @Override
    public void delete(Object device) {
        if (ignoreEdits) return;
        for (Node root : roots.values()) remove(root, (Node) device);
        onEdit.run();
    }

    private static boolean remove(Node owner, Node device) {
        if (owner.chains == null) return false;
        for (Chain chain : owner.chains) {
            if (chain.devices.remove(device)) return true;
            for (Node inner : chain.devices) if (remove(inner, device)) return true;
        }
        return false;
    }

    @Override
    public void move(Object device, Object chain, int index) {
        if (ignoreEdits) return;
        List<Node> devices = ((Chain) chain).devices;
        int from = devices.indexOf(device);
        devices.remove(from);
        devices.add(index > from ? index - 1 : index, (Node) device);
        onEdit.run();
    }

    @Override
    public void provenance(JsonObject out) {
        out.addProperty("nativeVersion", "simulated");
        out.addProperty("nativeJarSha256", "simulated");
    }

    @Override
    public void select(Object device) {
        selections++;
        if (selectionTakes) selected = (Node) device;
    }

    @Override
    public boolean selected(Object device) {
        return selected == device;
    }

    private void layers() {
        if (layersBroken != null) throw layersBroken;
    }

    @Override
    public NativeChains.Mixer mixer(Object chain) {
        layers();
        Chain c = (Chain) chain;
        return c.mixer ? new NativeChains.Mixer(c.volume, c.pan, c.mute, c.solo) : null;
    }

    @Override
    public void solo(Object chain, boolean on) {
        layers();
        if (ignoreSwitches) return;
        if (exclusiveSolo && on)
            for (Node root : roots.values())
                if (root.chains != null && root.chains.contains(chain))
                    root.chains.forEach(other -> other.solo = false);
        ((Chain) chain).solo = on;
    }

    @Override
    public Integer activeChain(Object device) {
        layers();
        return ((Node) device).active;
    }

    @Override
    public void activeChain(Object device, int index) {
        layers();
        if (!ignoreSwitches) ((Node) device).active = index;
    }

    @Override
    public NativeChains.Container container(Object device) {
        layers();
        return ((Node) device).container;
    }

    @Override
    public void addChain(Object device) {
        layers();
        Node node = (Node) device;
        Runnable add = () -> {
            if (ignoreNewChains) return;
            newChains++;
            node.chain(UUID.randomUUID().toString(), "Layer " + (node.chains.size() + 1));
            onEdit.run();
        };
        if (insertDelay == 0) add.run();
        else {
            pending.add(add);
            pendingPolls = insertDelay;
        }
    }

    @Override
    public Object padChain(Object device, int pitch) {
        layers();
        return ((Node) device).pads.get(pitch);
    }

    @Override
    public void createPadChain(Object device, int pitch) {
        layers();
        if (ignoreNewChains) return;
        newChains++;
        ((Node) device).pad(pitch, UUID.randomUUID().toString());
        onEdit.run();
    }
}
