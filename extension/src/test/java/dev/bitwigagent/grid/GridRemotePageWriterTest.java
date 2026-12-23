package dev.bitwigagent.grid;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.grid.GridSnapshotReader.Field.*;
import static dev.bitwigagent.grid.GridSnapshotReader.Kind.*;
import static dev.bitwigagent.grid.GridSnapshotReaderTest.ContextFixture;
import static dev.bitwigagent.grid.GridSnapshotReaderTest.Fixture;
import static dev.bitwigagent.grid.GridSnapshotReaderTest.Node;
import static dev.bitwigagent.host.DeviceSources.Native.Field.TARGET;
import static dev.bitwigagent.host.DeviceSources.Native.Kind.DEVICE;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.DeviceModule;
import dev.bitwigagent.device.DirectParameters;
import dev.bitwigagent.device.ReachedRefs;
import dev.bitwigagent.device.TrackParameters;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.NativeReadContext;
import java.util.*;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;

/** Remote Controls page define/delete semantics on fake models; not evidence of native behavior. */
public final class GridRemotePageWriterTest {
    private static final UUID TRACK_ID = new UUID(3, 1), FIRST = new UUID(1, 1), SECOND = new UUID(1, 2);
    private static final Map<String, UUID> MODULES = Map.of("Mx: darkness", FIRST, "Mx: grit", SECOND);

    // ---- fake native page model ------------------------------------------------------------------------------

    private static final class Page {
        String name;
        final Object list, owner;
        final TreeMap<Integer, Slot> slots = new TreeMap<>();

        Page(String name, Object list, Object owner) {
            this.name = name;
            this.list = list;
            this.owner = owner;
        }
    }

    private static final class Slot {
        final Object target;
        final String label;

        Slot(Object target, String label) {
            this.target = target;
            this.label = label;
        }
    }

    private static final class RemoteFixture implements GridRemotePageWriter.Access, GridRemotePageWriter.Reach {
        final Fixture model = new Fixture();
        final ContextFixture context = new ContextFixture();
        final Node host = new Node(), editedPages = new Node(), otherPages = new Node();
        final List<Page> others = new ArrayList<>(), pages = new ArrayList<>(), modulePages = new ArrayList<>();
        final Node darkness, grit, panel;
        /** The device's own (direct) parameters by parameters.list id. */
        final Map<String, Object> direct = new HashMap<>();

        final Map<Object, String> names = new IdentityHashMap<>();

        boolean swapDirect;
        final Set<Object> unmappable = Collections.newSetFromMap(new IdentityHashMap<>());
        final Set<Object> ineligible = Collections.newSetFromMap(new IdentityHashMap<>());
        final List<String> calls = new ArrayList<>();
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        final GridRemotePageWriter writer;
        boolean licensed = true, visible = true, apply = true, createNothing, listsMissing;
        Runnable afterCall = () -> {};
        /** Track Controls: the native track behind its proxy, its device being the model's, and what it reaches. */
        final Object controlsTrack = new Object();

        final Node volume = new Node(FLOAT), resonance = new Node(FLOAT);
        Object createdOwner = host;
        String mixerTrack;
        /** The native device a ref inside a chain finds now: the model's device unless a test swaps it. */
        Supplier<Object> nestedDevice = () -> model.device;

        RemoteFixture() {
            context.values.put(GridParameterContext.Field.LOCK_OWNER, context.dt);
            Supplier<Object> forbidden = () -> {
                throw new AssertionError("Remote pages used scalar permission or a GUI property");
            };
            for (GridParameterContext.Field field : List.of(
                    GridParameterContext.Field.LICENSED,
                    GridParameterContext.Field.TOUCHED,
                    GridParameterContext.Field.SETTABLE,
                    GridParameterContext.Field.GUI_FLOAT)) context.values.put(field, forbidden);
            model.first.put(MODULE_NAME, "Mx: darkness");
            model.second.put(MODULE_NAME, "Mx: grit");
            darkness = model.parameter(FLOAT, model.first).put(PARAMETER_ID, "VALUE");
            grit = model.parameter(FLOAT, model.second).put(PARAMETER_ID, "VALUE");
            panel = new Node(PANEL_BOOLEAN).put(OWNER_MODULE, model.second).put(PARAMETER_ID, "BIPOLAR");
            model.first.put(CHILDREN, List.of(darkness));
            model.second.put(CHILDREN, List.of(grit, panel));
            modulePages.add(new Page("", new Object(), model.first));
            writer = new GridRemotePageWriter(model.reader, context.reader, this, this);
        }

        /** Requests are written as pageName and {moduleId|moduleName, parameterId} slots; this makes them parameter refs. */
        GridRemotePageWriter.Request request(String json) {
            JsonObject given = HostFixture.json(json), out = new JsonObject();
            out.add("target", model.source.ref());
            out.addProperty("name", given.get("pageName").getAsString());
            JsonArray slots = new JsonArray();
            for (JsonElement element : given.getAsJsonArray("slots")) {
                if (element.isJsonNull()) {
                    slots.add(element);
                    continue;
                }
                JsonObject slot = element.getAsJsonObject();
                String id = slot.has("moduleId")
                        ? slot.get("moduleId").getAsString()
                        : MODULES.getOrDefault(slot.get("moduleName").getAsString(), new UUID(9, 9))
                                .toString();
                JsonObject entry = new JsonObject();
                entry.add(
                        "parameter",
                        Refs.parameter(
                                Refs.gridModule(model.source.ref(), id, "module"),
                                slot.get("parameterId").getAsString(),
                                null));
                if (slot.has("label")) entry.add("label", slot.get("label"));
                slots.add(entry);
            }
            out.add("slots", slots);
            return GridRemotePageWriter.Request.parse(out);
        }

        JsonObject define(String json) {
            return writer.define(model.source, request(json), () -> {}, () -> op.markDispatched());
        }

        JsonObject delete(String name, int index) {
            return writer.deletePage(
                    model.source,
                    Refs.remotePage(model.source.ref(), index, name),
                    () -> {},
                    () -> op.markDispatched());
        }

        RpcException defineFailure(String json) {
            {
                RpcException error = assertThrows(RpcException.class, () -> define(json));
                return error;
            }
        }

        RpcException deleteFailure(String name) {
            return assertThrows(RpcException.class, () -> delete(name, 0));
        }

        Page userPage(String name) {
            Page page = new Page(name, editedPages, host);
            pages.add(page);
            return page;
        }

        private void call(String name) {
            calls.add(name);
            afterCall.run();
        }

        @Override
        public Object host(Object device) {
            assertTrue(device == model.device, "the host belongs to the bound device");
            return host;
        }

        @Override
        public DeviceSources.Native natives() {
            return new DeviceSources.Native(new DeviceSources.Native.Access() {
                @Override
                public boolean is(DeviceSources.Native.Kind kind, Object object) {
                    return kind == DeviceSources.Native.Kind.TRACK
                            ? object == controlsTrack
                            : kind == DeviceSources.Native.Kind.DEVICE && object == model.device;
                }

                @Override
                public Object read(DeviceSources.Native.Field field, Object object) {
                    switch (field) {
                        case TARGET:
                            return controlsTrack;
                        case TRACK_UUID:
                            return UUID.fromString(HostFixture.A);
                        case CONTROLS:
                            return model.device;
                        default:
                            throw new AssertionError(field);
                    }
                }

                @Override
                public void documentThread() {}

                @Override
                public void requireModelThread(Object object) {}
            });
        }

        @Override
        public TrackParameters parameters() {
            return new TrackParameters() {
                @Override
                public Object[] device(JsonObject ref, DeviceSources.Source root, Runnable check) {
                    return new Object[] {new Object(), resonance};
                }

                @Override
                public Object owner(JsonObject deviceRef, DeviceSources.Source root, Runnable check) {
                    assertSame(model.source, root, "found below its root device");
                    return nestedDevice.get();
                }

                @Override
                public Object mixer(Object trackProxy, String trackId, String id, Runnable check) {
                    mixerTrack = trackId;
                    return volume;
                }

                @Override
                public double value(Object parameter) {
                    return parameter == volume ? 0.25 : 0.5;
                }
            };
        }

        @Override
        public Object presetPages(Object host) {
            return listsMissing ? null : editedPages;
        }

        /** The named page is replaced by a same-named one while the write context is read. */
        void replacedDuringContextRead(String name) {
            Object undo = new Object();
            boolean[] replaced = {false};
            context.values.put(GridParameterContext.Field.UNDO, (Supplier<Object>) () -> {
                if (!replaced[0]) {
                    replaced[0] = true;
                    pages.removeIf(page -> page.name.equals(name));
                    userPage(name);
                }
                return undo;
            });
        }

        @Override
        public Object devicePages(Object host) {
            return otherPages;
        }

        @Override
        public List<Object> allPages(Object host) {
            List<Object> all = new ArrayList<>(others);
            all.addAll(pages);
            all.addAll(modulePages);
            return all;
        }

        @Override
        public List<Object> visiblePages(Object host) {
            return visible ? allPages(host) : new ArrayList<>(others);
        }

        @Override
        public List<Object> pages(Object list) {
            return new ArrayList<>(list == editedPages ? pages : others);
        }

        @Override
        public Object pageList(Object page) {
            return ((Page) page).list;
        }

        @Override
        public Object pageOwner(Object page) {
            return ((Page) page).owner;
        }

        @Override
        public String pageName(Object page) {
            return ((Page) page).name;
        }

        @Override
        public boolean licensed(Object device) {
            return licensed;
        }

        @Override
        public boolean mappable(Object parameter, Object device) {
            return device == model.device && !unmappable.contains(parameter);
        }

        @Override
        public boolean eligible(Object page, Object parameter) {
            return !ineligible.contains(parameter);
        }

        @Override
        public DirectParameters.Lookup direct() {
            return new DirectParameters.Lookup() {
                @Override
                public String[] parameterIds(Object device) {
                    assertTrue(device == model.device, "direct parameters belong to the bound device");
                    return direct.keySet().toArray(new String[0]);
                }

                @Override
                public Object parameter(Object device, String id) {
                    Object found = direct.get(id);
                    if (swapDirect) direct.put(id, new Node(FLOAT));
                    return found;
                }

                @Override
                public String parameterName(Object parameter) {
                    return names.get(parameter);
                }
            };
        }

        @Override
        public Object slot(Object page, int index) {
            return ((Page) page).slots.get(index);
        }

        @Override
        public Object slotTarget(Object slot) {
            return ((Slot) slot).target;
        }

        @Override
        public String slotLabel(Object slot) {
            return ((Slot) slot).label;
        }

        @Override
        public Object createPage(Object list) {
            assertTrue(list == editedPages, "pages are created in the preset-page list");
            call("create");
            if (createNothing) return null;
            Page page = new Page("", editedPages, createdOwner);
            pages.add(page);
            return page;
        }

        @Override
        public void renamePage(Object page, String name) {
            call("rename");
            if (apply) ((Page) page).name = name;
        }

        @Override
        public void mapSlot(Object page, int index, String label, Object parameter) {
            call("map" + index);
            Slot current = ((Page) page).slots.get(index);
            // Native: an unchanged target is a no-op, label included.
            if (apply && (current == null || current.target != parameter))
                ((Page) page).slots.put(index, new Slot(parameter, label));
        }

        @Override
        public void clearSlot(Object page, int index) {
            call("clear" + index);
            if (apply) ((Page) page).slots.remove(index);
        }

        @Override
        public void deletePage(Object list, Object page) {
            call("delete");
            if (apply) pages.remove(page);
        }
    }

    /** A define request whose slots are the device's own parameters, by id. */
    private static JsonObject defineOwn(RemoteFixture f, String... ids) {
        JsonObject[] refs = new JsonObject[ids.length];
        for (int i = 0; i < ids.length; i++) refs[i] = Refs.parameter(f.model.source.ref(), ids[i], null);
        return defineSlots(f, refs);
    }

    /** A define request whose slot k is the parameter ref k. */
    private static JsonObject defineSlots(RemoteFixture f, JsonObject... refs) {
        return defineOn(f, f.model.source.ref(), refs);
    }

    /** A define request on the device {@code target} names (below the model's root device). */
    private static JsonObject defineOn(RemoteFixture f, JsonObject target, JsonObject... refs) {
        JsonObject p = new JsonObject();
        p.add("target", target);
        p.addProperty("name", "Macros");
        JsonArray slots = new JsonArray();
        for (JsonObject ref : refs) {
            JsonObject slot = new JsonObject();
            slot.add("parameter", ref);
            slots.add(slot);
        }
        p.add("slots", slots);
        return f.writer.define(
                f.model.source, GridRemotePageWriter.Request.parse(p), () -> {}, () -> f.op.markDispatched());
    }

    @Test
    void anOwnParameterRefWithAnotherNameIsTargetChangedAndWritesNothing() {
        RemoteFixture f = new RemoteFixture();
        f.model.device.values.remove(GRAPH);
        Node cutoff = new Node(FLOAT);
        f.direct.put("CONTENTS/CUTOFF", cutoff);
        f.names.put(cutoff, "Cutoff");
        JsonObject device = f.model.source.ref();
        RpcException renamed = assertRpcError(
                "target_changed", () -> defineSlots(f, Refs.parameter(device, "CONTENTS/CUTOFF", "Resonance")));
        assertEquals(Refs.parameter(device, "CONTENTS/CUTOFF", "Cutoff"), renamed.current);
        assertTrue(f.calls.isEmpty() && !f.op.dispatched(), "nothing is written");
        JsonObject named = Refs.parameter(device, "CONTENTS/CUTOFF", "Cutoff");
        JsonObject result = defineSlots(f, named);
        assertEquals(
                named, result.getAsJsonArray("slots").get(0).getAsJsonObject().get("parameter"));
    }

    @Test
    void aDeviceInsideAChainHasItsOwnPagesDefinedReadAndDeleted() {
        RemoteFixture f = new RemoteFixture();
        f.model.device.values.remove(GRAPH);
        Node cutoff = new Node(FLOAT);
        f.direct.put("CONTENTS/CUTOFF", cutoff);
        f.names.put(cutoff, "Cutoff");
        JsonObject nested = Refs.device(
                Refs.chain(f.model.source.ref(), "00000000-0000-4000-8000-0000000000aa", "Pad"), 0, "Filter");
        JsonObject slot = Refs.parameter(nested, "CONTENTS/CUTOFF", null);
        JsonObject defined = defineOn(f, nested, slot);
        assertEquals("applied", defined.get("outcome").getAsString());
        assertEquals(Refs.remotePage(nested, 0, "Macros"), defined.get("ref"));
        assertSame(cutoff, f.pages.get(0).slots.get(0).target);

        HostFixture h = new HostFixture();
        JsonObject read = f.writer.read(f.model.source, nested, null, new ReachedRefs(h.services.sources), () -> {});
        assertEquals("nested_device_pages", read.get("scope").getAsString());
        JsonObject control = read.getAsJsonArray("controls").get(0).getAsJsonObject();
        assertEquals(
                Refs.parameter(nested, "CONTENTS/CUTOFF", "Cutoff"), control.get("parameter"), "its own parameter");
        assertRpcError(
                "target_not_found",
                () -> f.writer.read(f.model.source, nested, 3, new ReachedRefs(h.services.sources), () -> {}));
        assertRpcError(
                "unsupported_scope",
                () -> defineOn(
                        f, nested, Refs.parameter(Refs.gridModule(nested, FIRST.toString(), "module"), "VALUE", null)));
        assertRpcError(
                "unsupported_scope",
                () -> defineOn(f, nested, Refs.parameter(f.model.source.ref(), "CONTENTS/CUTOFF", null)));

        Object[] found = {f.model.device};
        f.nestedDevice = () -> found[0];
        f.afterCall = () -> found[0] = new Object();
        RpcException moved = assertThrows(
                RpcException.class,
                () -> f.writer.deletePage(f.model.source, Refs.remotePage(nested, 0, "Macros"), () -> {}, () -> {}));
        assertTrue(moved.unknown, "a device that changes after the delete is an unknown outcome");
    }

    @Test
    void aRemoteControlSlotIsFoundByItsPagesIndexAndShownName() {
        RemoteFixture f = new RemoteFixture();
        f.model.device.values.remove(GRAPH);
        Node cutoff = new Node(FLOAT);
        f.direct.put("CONTENTS/CUTOFF", cutoff);
        defineOwn(f, "CONTENTS/CUTOFF");
        JsonObject device = f.model.source.ref();
        assertSame(cutoff, f.writer.slotTarget(f.model.source, Refs.remotePage(device, 0, "Macros"), 0, () -> {}));
        assertRpcError(
                "target_not_found",
                () -> f.writer.slotTarget(f.model.source, Refs.remotePage(device, 0, "Macros"), 1, () -> {}));
        assertRpcError(
                "target_not_found",
                () -> f.writer.slotTarget(f.model.source, Refs.remotePage(device, 4, "Macros"), 0, () -> {}));
        RpcException moved = assertRpcError(
                "target_changed",
                () -> f.writer.slotTarget(f.model.source, Refs.remotePage(device, 0, "Perform"), 0, () -> {}));
        assertEquals(Refs.remotePage(device, 0, "Macros"), moved.current);
    }

    @Test
    void aListedOwnParameterWithNoNativeObjectIsTargetNotFound() {
        RemoteFixture f = new RemoteFixture();
        f.direct.put("CONTENTS/CUTOFF", null);
        assertRpcError("target_not_found", () -> defineOwn(f, "CONTENTS/CUTOFF"));
        assertTrue(f.calls.isEmpty() && !f.op.dispatched(), "nothing is written");
    }

    @Test
    void aGridDeviceTakesItsOwnAndItsModulesParametersOnOnePage() {
        RemoteFixture f = new RemoteFixture();
        Node mix = new Node(FLOAT);
        f.direct.put("CONTENTS/MIX", mix);
        JsonObject result = defineSlots(
                f,
                Refs.parameter(f.model.source.ref(), "CONTENTS/MIX", null),
                Refs.parameter(Refs.gridModule(f.model.source.ref(), FIRST.toString(), "module"), "VALUE", null));
        assertEquals("applied", result.get("outcome").getAsString());
        assertSame(mix, f.pages.get(0).slots.get(0).target);
        assertSame(f.darkness, f.pages.get(0).slots.get(1).target);
    }

    @Test
    void anOwnParameterSlotOfAnotherDeviceIsRefused() {
        RemoteFixture f = new RemoteFixture();
        f.direct.put("CONTENTS/MIX", new Node(FLOAT));
        JsonObject other = f.model.source.ref().deepCopy();
        other.addProperty("index", 1);
        assertRpcError("unsupported_scope", () -> defineSlots(f, Refs.parameter(other, "CONTENTS/MIX", null)));
        assertTrue(f.calls.isEmpty() && !f.op.dispatched(), "nothing is written");
    }

    @Test
    void aDeviceWithoutAGridMapsItsOwnParametersAndDeletesThePage() {
        RemoteFixture f = new RemoteFixture();
        f.model.device.values.remove(GRAPH);
        Node cutoff = new Node(FLOAT), drive = new Node(FLOAT);
        f.direct.put("CONTENTS/CUTOFF", cutoff);
        f.direct.put("CONTENTS/DRIVE", drive);
        JsonObject result = defineOwn(f, "CONTENTS/CUTOFF", "CONTENTS/DRIVE");
        assertEquals(List.of("create", "rename", "map0", "map1"), f.calls);
        Page page = f.pages.get(0);
        assertSame(cutoff, page.slots.get(0).target);
        assertSame(drive, page.slots.get(1).target);
        assertEquals("applied", result.get("outcome").getAsString());
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals(
                Refs.parameter(f.model.source.ref(), "CONTENTS/CUTOFF", null),
                result.getAsJsonArray("slots").get(0).getAsJsonObject().get("parameter"));
        assertEquals(
                "already_matched",
                defineOwn(f, "CONTENTS/CUTOFF", "CONTENTS/DRIVE").get("outcome").getAsString());
        assertEquals("applied", f.delete("Macros", 0).get("outcome").getAsString());
        assertTrue(f.pages.isEmpty());
    }

    @Test
    void aTrackControlsPageHoldsWhatItsPageAcceptsAndCountsOnlyItsOwnPages() {
        RemoteFixture f = new RemoteFixture();
        HostFixture h = new HostFixture();
        FakeHost bank = h.tracks[0].child("createDeviceBank");
        FakeHost filter = bank.item(0);
        filter.child("exists").emit(true);
        filter.child("position").emit(0);
        filter.child("deviceType").emit("AudioEffect");
        filter.child("name").emit("Filter");
        bank.child("itemCount").emit(1);
        JsonObject track = HostFixture.track(HostFixture.A), ref = Refs.controls(track);
        DeviceSources.Owner controls = h.services.sources.owner(ref);
        f.createdOwner = f.model.device;
        f.licensed = false;
        f.names.put(f.volume, "Volume");
        f.others.add(new Page("LFO", new Object(), new Object()));
        JsonObject p = HostFixture.json("{\"name\": \"Perform\"}");
        p.add("target", ref);
        JsonArray slots = new JsonArray();
        slots.add(HostFixture.json("{\"parameter\": " + Refs.parameter(track, "volume", null) + "}"));
        slots.add(HostFixture.json("{\"label\": \"Res\", \"parameter\": "
                + Refs.parameter(Refs.device(track, 0, "Filter"), "CONTENTS/RES", null) + "}"));
        p.add("slots", slots);
        GridRemotePageWriter.Request request = GridRemotePageWriter.Request.parse(p);
        request.place(h.services.sources);
        h.tracks[1].child("createDeviceBank").child("itemCount").emit(0);
        request.slots.get(0).track = h.services.sources.track(HostFixture.track(HostFixture.B));
        JsonObject defined = f.writer.define(controls, request, () -> {}, () -> f.op.markDispatched());
        assertEquals(List.of("create", "rename", "map0", "map1"), f.calls);
        assertEquals(Refs.remotePage(ref, 0, "Perform"), defined.get("ref"), "a modulator's page is not counted");
        assertSame(f.resonance, f.pages.get(0).slots.get(1).target);
        assertEquals(
                HostFixture.A, f.mixerTrack, "the slot's track is the one its ref names, not the slot's live track");
        JsonObject read = f.writer.read(controls, ref, null, new ReachedRefs(h.services.sources), () -> {});
        assertEquals(1, read.get("pageCount").getAsInt());
        JsonObject volume = read.getAsJsonArray("controls").get(0).getAsJsonObject();
        assertEquals("Volume", volume.get("name").getAsString());
        assertEquals(0.25, volume.get("value").getAsDouble());
        assertEquals(Refs.parameter(Refs.remotePage(ref, 0, "Perform"), "0", "Volume"), volume.get("ref"));
        assertEquals(Refs.parameter(track, "volume", null), volume.get("parameter"), "a window track's volume");
        assertEquals(
                HostFixture.json("{\"location\": \"external\"}"),
                read.getAsJsonArray("controls").get(1).getAsJsonObject().get("parameter"),
                "a parameter that cannot be named in the window");
        assertEquals(
                "Res",
                read.getAsJsonArray("controls")
                        .get(1)
                        .getAsJsonObject()
                        .get("name")
                        .getAsString());
        assertFalse(read.getAsJsonArray("controls")
                .get(2)
                .getAsJsonObject()
                .get("exists")
                .getAsBoolean());
        assertRpcError(
                "target_not_found",
                () -> f.writer.read(controls, ref, 1, new ReachedRefs(h.services.sources), () -> {}));
        JsonObject deleted = f.writer.deletePage(controls, Refs.remotePage(ref, 0, "Perform"), () -> {}, () -> {});
        assertEquals("applied", deleted.get("outcome").getAsString());
        JsonObject empty = f.writer.read(controls, ref, null, new ReachedRefs(h.services.sources), () -> {});
        assertTrue(empty.get("page").isJsonNull()
                && empty.getAsJsonArray("controls").isEmpty());
        f.ineligible.add(f.volume);
        RpcException refusedSlot = assertThrows(
                RpcException.class, () -> f.writer.define(controls, request, () -> {}, () -> f.op.markDispatched()));
        assertTrue(refusedSlot.unknown && refusedSlot.reason == Reason.UNSUPPORTED_SCOPE);
        assertEquals(
                Refs.remotePage(ref, 0, "Perform"),
                Errors.unknownResult(refusedSlot).get("ref"),
                "the page left created is named so it can be deleted");
        for (JsonObject refused : new JsonObject[] {
            Refs.parameter(Refs.gridModule(Refs.device(track, 0, "Filter"), FIRST.toString(), "M"), "VALUE", null)
        }) {
            JsonObject q = HostFixture.json("{\"name\": \"Perform\"}");
            JsonArray one = new JsonArray();
            JsonObject slot = new JsonObject();
            slot.add("parameter", refused);
            one.add(slot);
            q.add("slots", one);
            assertRpcError(
                    "unsupported_scope",
                    () -> GridRemotePageWriter.Request.parse(q).place(h.services.sources));
        }
    }

    @Test
    void anOwnParameterThatIsGoneOrChangesIsRefusedAndAGridSlotNeedsAGrid() {
        RemoteFixture f = new RemoteFixture();
        f.model.device.values.remove(GRAPH);
        f.direct.put("CONTENTS/CUTOFF", new Node(FLOAT));
        assertRpcError("target_not_found", () -> defineOwn(f, "CONTENTS/GONE"));
        assertRpcError("kind_mismatch", () -> f.define(TWO));
        f.swapDirect = true;
        assertRpcError("target_changed", () -> defineOwn(f, "CONTENTS/CUTOFF"));
        assertTrue(f.calls.isEmpty() && !f.op.dispatched(), "nothing is written");
        RemoteFixture grid = new RemoteFixture();
        grid.direct.put("CONTENTS/MIX", new Node(FLOAT));
        assertRpcError("invalid_params", () -> defineOwn(grid, "CONTENTS/MIX", "CONTENTS/MIX"));
    }

    private static final String TWO =
            "{\"pageName\":\"Macros\",\"slots\":[{\"moduleName\":\"Mx: darkness\",\"parameterId\":\"VALUE\",\"label\":\"darkness\"},"
                    + "{\"moduleId\":\"" + SECOND + "\",\"parameterId\":\"VALUE\"}]}";

    @Test
    void createsANamedPageAndMapsSlots() {
        RemoteFixture f = new RemoteFixture();
        f.others.add(new Page("Other", f.otherPages, f.host));
        JsonObject result = f.define(TWO);
        Page page = f.pages.get(0);
        assertTrue(
                f.calls.equals(List.of("create", "rename", "map0", "map1")) && f.op.dispatched(),
                "create, name, then map each slot in order");
        assertTrue(
                page.name.equals("Macros")
                        && page.slots.get(0).target == f.darkness
                        && page.slots.get(0).label.equals("darkness")
                        && page.slots.get(1).target == f.grit
                        && page.slots.get(1).label.isEmpty()
                        && page.slots.size() == 2,
                "slots hold the bound native parameters and labels");
        assertTrue(
                result.get("created").getAsBoolean()
                        && result.get("verification").getAsString().equals("native_readback")
                        && result.getAsJsonObject("page")
                                .get("name")
                                .getAsString()
                                .equals("Macros")
                        && result.getAsJsonObject("page").get("pageIndex").getAsInt() == 1
                        && result.getAsJsonObject("page").get("visible").getAsBoolean()
                        && result.getAsJsonArray("operations").size() == 4
                        && result.get("nativeUndo").getAsBoolean()
                        && !result.get("undoGroupingVerified").getAsBoolean(),
                "result reports the visible page index, operations and undo scope");
        JsonArray slots = result.getAsJsonArray("slots");
        assertTrue(
                slots.size() == 8
                        && slots.get(0)
                                .getAsJsonObject()
                                .getAsJsonObject("parameter")
                                .getAsJsonObject("owner")
                                .get("id")
                                .getAsString()
                                .equals(FIRST.toString())
                        && slots.get(2).isJsonNull(),
                "slots echo the parameter refs they hold; unnamed slots are null");
        JsonObject ref = result.getAsJsonObject("ref");
        assertTrue(
                ref.get("kind").getAsString().equals("remotePage")
                        && ref.get("index").getAsInt() == 1
                        && ref.get("name").getAsString().equals("Macros"),
                "the result carries the ref of the page, at its visible index");
        JsonArray names = result.getAsJsonArray("pages");
        assertTrue(
                names.size() == 3
                        && names.get(0).getAsString().equals("Other")
                        && names.get(1).getAsString().equals("Macros")
                        && names.get(2).getAsString().equals("Mx: darkness"),
                "visible page names show module pages by module name");
        RemoteFixture empty = new RemoteFixture();
        JsonObject named = empty.define("{\"pageName\":\"Empty\",\"slots\":[null]}");
        assertTrue(
                empty.calls.equals(List.of("create", "rename"))
                        && named.getAsJsonArray("slots").get(0).isJsonNull(),
                "a page may be created empty");
    }

    @Test
    void conflictsAreRefusedBeforeDispatch() {
        RemoteFixture f = new RemoteFixture();
        f.userPage("Macros");
        JsonObject upserted = f.define(TWO);
        assertTrue(
                !upserted.get("created").getAsBoolean() && !f.calls.contains("create"),
                "an existing preset page of that name is changed, not refused");
        RpcException error;
        RemoteFixture preset = new RemoteFixture();
        preset.others.add(new Page("Macros", preset.otherPages, preset.host));
        error = preset.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("target_exists")
                        && error.getMessage().contains("device")
                        && preset.calls.isEmpty(),
                "a same-named device page is never replaced");
        RemoteFixture module = new RemoteFixture();
        error = module.defineFailure(TWO.replace("\"pageName\":\"Macros\"", "\"pageName\":\"Mx: darkness\""));
        assertTrue(
                error.reason.wire().equals("target_exists")
                        && error.getMessage().contains("module")
                        && module.calls.isEmpty(),
                "a name shown by a Grid module page conflicts");
        RemoteFixture twice = new RemoteFixture();
        twice.userPage("Macros");
        twice.userPage("Macros");
        error = twice.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("ambiguous_name") && twice.calls.isEmpty(),
                "several same-named preset pages are ambiguous");
    }

    @Test
    void replaceEditsOnlyDifferingSlots() {
        RemoteFixture f = new RemoteFixture();
        Page page = f.userPage("Macros");
        page.slots.put(0, new Slot(f.darkness, "darkness"));
        page.slots.put(1, new Slot(f.darkness, "old"));
        page.slots.put(3, new Slot(f.grit, ""));
        JsonObject result = f.define("{\"pageName\":\"Macros\",\"slots\":[{\"moduleId\":\"" + FIRST
                + "\",\"parameterId\":\"VALUE\"},{\"moduleName\":\"Mx: grit\",\"parameterId\":\"VALUE\"}]}");
        assertTrue(
                f.calls.equals(List.of("map1", "clear3"))
                        && !result.get("created").getAsBoolean()
                        && page.slots.size() == 2
                        && page.slots.get(1).target == f.grit
                        && result.get("verification").getAsString().equals("native_readback"),
                "replace maps changed slots and clears slots the request leaves empty, keeping matching ones");
        f.calls.clear();
        f.op = new HostOperation(Long.MAX_VALUE);
        result = f.define("{\"pageName\":\"Macros\",\"slots\":[{\"moduleId\":\"" + FIRST
                + "\",\"parameterId\":\"VALUE\"},{\"moduleName\":\"Mx: grit\",\"parameterId\":\"VALUE\"}]}");
        assertTrue(
                f.calls.isEmpty()
                        && !f.op.dispatched()
                        && !result.get("mutationDispatched").getAsBoolean()
                        && result.get("outcome").getAsString().equals("already_matched"),
                "an identical replace is a verified no-op");
        page.slots.put(0, new Slot(f.darkness, "old"));
        f.calls.clear();
        String labelled = "{\"pageName\":\"Macros\",\"slots\":[{\"moduleId\":\"" + FIRST
                + "\",\"parameterId\":\"VALUE\",\"label\":\"darkness\"},{\"moduleName\":\"Mx: grit\",\"parameterId\":\"VALUE\"}]}";
        f.define(labelled);
        assertTrue(
                f.calls.equals(List.of("clear0", "map0"))
                        && page.slots.get(0).label.equals("darkness"),
                "a label-only change clears and remaps the slot (the native map ignores an unchanged target)");
        f.calls.clear();
        JsonObject kept = f.define(labelled.replace(",\"label\":\"darkness\"", ""));
        assertTrue(
                kept.getAsJsonArray("slots")
                        .get(0)
                        .getAsJsonObject()
                        .get("label")
                        .getAsString()
                        .equals("darkness"),
                "the readback shows the label that stays");
        assertTrue(
                f.calls.isEmpty() && page.slots.get(0).label.equals("darkness"),
                "a slot left without a label keeps the one it has");
        page.slots.put(0, new Slot(f.grit, ""));
        f.define(labelled.replace(",\"label\":\"darkness\"", ""));
        assertTrue(
                f.calls.equals(List.of("map0")) && page.slots.get(0).target == f.darkness,
                "a slot that holds another parameter is mapped to the requested one");
        RemoteFixture upsert = new RemoteFixture();
        result = upsert.define(TWO);
        assertTrue(
                result.get("created").getAsBoolean() && upsert.calls.get(0).equals("create"),
                "replace creates the page when none exists");
        RemoteFixture refused = new RemoteFixture();
        refused.userPage("Macros");
        refused.ineligible.add(refused.grit);
        RpcException error = refused.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("unsupported_scope") && !error.unknown && refused.calls.isEmpty(),
                "an existing page's eligibility is checked before dispatch");
    }

    @Test
    void slotResolutionFailures() {
        RemoteFixture f = new RemoteFixture();
        assertTrue(
                f.defineFailure("{\"pageName\":\"P\",\"slots\":[{\"moduleName\":\"Nope\",\"parameterId\":\"VALUE\"}]}")
                        .reason
                        .wire()
                        .equals("target_not_found"),
                "an unknown module name is not found");
        RpcException error;
        RemoteFixture g = new RemoteFixture();
        assertTrue(
                g.defineFailure("{\"pageName\":\"P\",\"slots\":[{\"moduleId\":\"" + FIRST
                                + "\",\"parameterId\":\"MISSING\"}]}")
                        .reason
                        .wire()
                        .equals("target_not_found"),
                "a missing parameter is not found");
        error = g.defineFailure(
                "{\"pageName\":\"P\",\"slots\":[{\"moduleId\":\"" + SECOND + "\",\"parameterId\":\"BIPOLAR\"}]}");
        assertTrue(
                error.reason.wire().equals("unsupported_scope")
                        && error.getMessage().contains("scalar"),
                "boolean panels are not remote-mappable");
        g.unmappable.add(g.grit);
        assertTrue(
                g.defineFailure("{\"pageName\":\"P\",\"slots\":[{\"moduleId\":\"" + SECOND
                                + "\",\"parameterId\":\"VALUE\"}]}")
                        .reason
                        .wire()
                        .equals("unsupported_scope"),
                "a parameter outside the device or not mappable is refused");
        error = g.defineFailure("{\"pageName\":\"P\",\"slots\":[{\"moduleId\":\"" + FIRST
                + "\",\"parameterId\":\"VALUE\"}," + "{\"moduleName\":\"Mx: darkness\",\"parameterId\":\"VALUE\"}]}");
        assertTrue(
                error.reason.wire().equals("invalid_params") && g.calls.isEmpty(),
                "the same parameter in two slots is refused after resolution");
    }

    @Test
    void licenseAndContextGates() {
        RemoteFixture f = new RemoteFixture();
        f.licensed = false;
        assertTrue(
                f.defineFailure(TWO).reason.wire().equals("unsafe_state") && f.calls.isEmpty(),
                "an unlicensed device is refused");
        RemoteFixture undo = new RemoteFixture();
        undo.context.values.put(GridParameterContext.Field.UNDO_ACTIVE, true);
        assertTrue(
                undo.defineFailure(TWO).reason.wire().equals("unsafe_state") && undo.calls.isEmpty(),
                "an active undo change gates the write");
        RemoteFixture skipped = new RemoteFixture();
        skipped.context.override(skipped.model.device, GridParameterContext.Field.CIU, true);
        assertTrue(
                skipped.defineFailure(TWO).reason.wire().equals("unsafe_state") && skipped.calls.isEmpty(),
                "the device skip predicate gates the write");
        RemoteFixture project = new RemoteFixture();
        project.context.override(project.editedPages, NativeReadContext.Field.PROJECT, new Object());
        assertTrue(
                project.defineFailure(TWO).reason.wire().equals("target_changed") && project.calls.isEmpty(),
                "a page list of another project is refused");
        RemoteFixture lock = new RemoteFixture();
        lock.context.values.put(GridParameterContext.Field.LOCK_OWNER, new Object());
        assertTrue(
                lock.defineFailure(TWO).reason.wire().equals("unsafe_state") && lock.calls.isEmpty(),
                "a foreign device lock owner gates the write");
        RemoteFixture ownerless = new RemoteFixture();
        ownerless.context.lockHasOwner = false;
        ownerless.context.values.put(GridParameterContext.Field.LOCK_OWNER, new Object());
        ownerless.define(TWO);
        assertTrue(!ownerless.calls.isEmpty(), "a host without lock owners is not gated by the lock");
        RemoteFixture uninitialized = new RemoteFixture();
        uninitialized.context.values.put(NativeReadContext.Field.INITIALIZED, false);
        assertRpcError("unsafe_state", () -> uninitialized.define(TWO));
        RemoteFixture rooted = new RemoteFixture();
        rooted.context.values.put(NativeReadContext.Field.ROOT, new Object());
        assertRpcError("target_changed", () -> rooted.define(TWO));
        RemoteFixture thread = new RemoteFixture();
        thread.editedPages.threadAllowed = false;
        assertTrue(
                thread.defineFailure(TWO).reason.wire().equals("native_unavailable") && thread.calls.isEmpty(),
                "the model thread predicate gates the page list");
    }

    @Test
    void failuresAfterDispatchAreUnknown() {
        RemoteFixture thrown = new RemoteFixture();
        thrown.afterCall = () -> {
            if (thrown.calls.size() == 3) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "native map failure");
        };
        RpcException error = thrown.defineFailure(TWO);
        assertTrue(
                error.unknown && thrown.calls.equals(List.of("create", "rename", "map0")) && thrown.op.dispatched(),
                "a native failure after dispatch is unknown and nothing is retried or rolled back");
        RemoteFixture unread = new RemoteFixture();
        unread.apply = false;
        error = unread.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("readback_mismatch") && error.unknown, "an unobserved page name is unknown");
        RemoteFixture none = new RemoteFixture();
        none.createNothing = true;
        error = none.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("readback_mismatch")
                        && error.unknown
                        && none.calls.equals(List.of("create")),
                "a native create that yields no page is unknown");
        RemoteFixture refused = new RemoteFixture();
        refused.ineligible.add(refused.grit);
        error = refused.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("unsupported_scope")
                        && error.unknown
                        && error.getMessage().contains("devices.remote.delete")
                        && refused.calls.equals(List.of("create", "rename")),
                "a new page refusing a slot stops before mapping and says how to clean up");
        RemoteFixture hidden = new RemoteFixture();
        hidden.afterCall = () -> {
            if (hidden.calls.size() == 4) hidden.visible = false;
        };
        error = hidden.defineFailure(TWO);
        assertTrue(
                error.reason.wire().equals("readback_mismatch") && error.unknown,
                "a page missing from the visible list fails verification");
    }

    @Test
    void pageChangesAroundDispatchAreCaught() {
        RemoteFixture lists = new RemoteFixture();
        lists.listsMissing = true;
        assertRpcError("native_unavailable", () -> lists.define(TWO));
        RemoteFixture replaced = new RemoteFixture();
        replaced.userPage("Macros");
        replaced.replacedDuringContextRead("Macros");
        assertRpcError("target_changed", () -> replaced.define(TWO));
        RemoteFixture deleted = new RemoteFixture();
        deleted.userPage("Macros");
        deleted.replacedDuringContextRead("Macros");
        assertRpcError("target_changed", () -> deleted.delete("Macros", 1));
        assertTrue(replaced.calls.isEmpty() && deleted.calls.isEmpty(), "a page changed before dispatch is untouched");
        RemoteFixture moved = new RemoteFixture();
        moved.userPage("Macros");
        moved.afterCall = () -> moved.model.proxy.put(TARGET, new Node(DEVICE));
        assertTrue(moved.deleteFailure("Macros").unknown, "a target change after the native delete is unknown");
        RemoteFixture changed = new RemoteFixture();
        changed.afterCall = () -> {
            if (changed.calls.size() == 4) changed.model.proxy.put(TARGET, new Node(DEVICE));
        };
        RpcException swapped = changed.defineFailure(TWO);
        assertTrue(
                swapped.unknown && swapped.reason.wire().equals("target_changed"),
                "a device change after the define dispatched keeps its own reason");
        RemoteFixture dropped = new RemoteFixture();
        dropped.afterCall = () -> {
            if (dropped.calls.size() == 4) dropped.pages.clear();
        };
        RpcException error = dropped.defineFailure(TWO);
        assertTrue(
                error.unknown && error.reason.wire().equals("readback_mismatch"),
                "a defined page that left the preset list is unknown");
    }

    @Test
    void unnamedPagesMatchTheirShownName() {
        RemoteFixture f = new RemoteFixture();
        f.userPage("");
        f.userPage("");
        f.others.add(new Page("", f.otherPages, f.host));
        f.define(TWO.replace("\"pageName\":\"Macros\"", "\"pageName\":\"Perform\""));
        assertTrue(!f.calls.contains("create"), "an unnamed first preset page shows as Perform and is the one edited");
        RpcException error;
        assertTrue(
                f.defineFailure(TWO.replace("\"pageName\":\"Macros\"", "\"pageName\":\"Page 1\""))
                        .getMessage()
                        .contains("device"),
                "an unnamed device page shows as Page <n>");
        JsonObject result = f.delete("Page 2", 2);
        assertTrue(
                f.pages.size() == 1
                        && result.getAsJsonArray("pages").get(1).getAsString().equals("Perform"),
                "delete and the page list use the shown names of unnamed pages");
    }

    @Test
    void deletesOnlyPresetPages() {
        RemoteFixture f = new RemoteFixture();
        f.userPage("Keep");
        Page doomed = f.userPage("Macros");
        JsonObject result = f.delete("Macros", 1);
        assertTrue(
                f.calls.equals(List.of("delete"))
                        && !f.pages.contains(doomed)
                        && f.pages.size() == 1
                        && f.op.dispatched()
                        && result.get("deletedPage").getAsString().equals("Macros")
                        && result.get("verification").getAsString().equals("native_readback")
                        && result.getAsJsonArray("pages").size() == 2,
                "a named preset page is deleted and verified absent");
        RemoteFixture missing = new RemoteFixture();
        assertTrue(
                missing.deleteFailure("Macros").reason.wire().equals("target_not_found") && missing.calls.isEmpty(),
                "a missing page is not found");
        RemoteFixture preset = new RemoteFixture();
        preset.others.add(new Page("Macros", preset.otherPages, preset.host));
        assertTrue(
                preset.deleteFailure("Macros").reason.wire().equals("unsupported_scope") && preset.calls.isEmpty(),
                "device pages are not deleted");
        assertTrue(
                preset.deleteFailure("Mx: darkness").reason.wire().equals("unsupported_scope"),
                "module pages are not deleted");
        RemoteFixture stuck = new RemoteFixture();
        stuck.apply = false;
        stuck.userPage("Macros");
        RpcException error = stuck.deleteFailure("Macros");
        assertTrue(
                error.reason.wire().equals("readback_mismatch") && error.unknown,
                "a page still listed after delete is unknown");
        RemoteFixture undo = new RemoteFixture();
        undo.userPage("Macros");
        undo.context.values.put(GridParameterContext.Field.UNDO_EXECUTING, true);
        assertTrue(
                undo.deleteFailure("Macros").reason.wire().equals("unsafe_state") && undo.calls.isEmpty(),
                "delete shares the write gates");
    }

    private static final String DEVICE_REF = "{\"kind\":\"device\",\"track\":{\"kind\":\"track\",\"id\":\"" + TRACK_ID
            + "\",\"name\":\"Grid\"},\"index\":0,\"name\":\"Poly Grid\"}";
    private static final String PARAMETER = "{\"kind\":\"parameter\",\"owner\":{\"kind\":\"gridModule\",\"device\":"
            + DEVICE_REF + ",\"id\":\"" + FIRST + "\",\"name\":\"Mx\"},\"id\":\"VALUE\"}";
    private static final String SLOT = "{\"parameter\":" + PARAMETER + ",\"label\":\"knob\"}";
    private static final String PAGE_REF =
            "{\"kind\":\"remotePage\",\"device\":" + DEVICE_REF + ",\"index\":1,\"name\":\"Macros\"}";

    @Test
    void requestBounds() {
        GridRemotePageWriter.Request request =
                GridRemotePageWriter.Request.parse(HostFixture.json("{\"name\":\"" + "p".repeat(256) + "\",\"slots\":["
                        + String.join(",", Collections.nCopies(7, "null")) + "," + SLOT + "]}"));
        assertTrue(
                request.slots.size() == 8
                        && request.slots.get(0) == null
                        && request.slots.get(7).moduleId.equals(FIRST),
                "eight slots with nulls parse to the module and parameter their refs name");
        assertTrue(
                GridRemotePageWriter.Request.parse(
                                HostFixture.json("{\"name\":\"P\",\"slots\":[" + SLOT.replace("VALUE", "") + "]}"))
                        .slots
                        .get(0)
                        .parameterId
                        .isEmpty(),
                "an empty parameter id is valid");
        assertRpcError(
                "unsupported_scope",
                () -> GridRemotePageWriter.Request.parse(HostFixture.json(
                        "{\"name\":\"P\",\"slots\":[" + SLOT.replace("gridModule", "modulator") + "]}")));
        assertRpcError(
                "invalid_params",
                () -> GridRemotePageWriter.Request.parse(
                        HostFixture.json("{\"name\":\"P\",\"slots\":[" + SLOT + "," + SLOT + "]}")));
    }

    @Test
    void moduleValidationAndRegistration() {
        String target = "\"target\":" + DEVICE_REF + ",";
        GridModule.validateParams(
                "devices.remote.define",
                HostFixture.json("{" + target + "\"name\":\"Macros\",\"slots\":[null," + SLOT + "]}"));
        GridModule.validateParams("devices.remote.delete", HostFixture.json("{\"target\":" + PAGE_REF + "}"));
        assertInvalidParams(() -> GridModule.validateParams(
                "devices.remote.define", HostFixture.json("{" + target + "\"name\":\"Macros\"}")));
        assertInvalidParams(() -> GridModule.validateParams(
                "devices.remote.define", HostFixture.json("{" + target + "\"pageName\":\"Macros\",\"slots\":[null]}")));
        assertInvalidParams(() -> GridModule.validateParams(
                "devices.remote.delete", HostFixture.json("{\"target\":" + DEVICE_REF + "}")));
        assertInvalidParams(() -> GridModule.validateParams(
                "devices.remote.delete", HostFixture.json("{\"target\":" + PAGE_REF + ",\"pageName\":\"Macros\"}")));
        assertTrue(
                GridModule.METHODS.contains("devices.remote.define")
                        && GridModule.METHODS.contains("devices.remote.delete")
                        && !DeviceModule.METHODS.contains("devices.remote.define"),
                "remote page methods are registered once, on the native Grid module");
    }

    // ---- helpers ---------------------------------------------------------------------------------------------

}
