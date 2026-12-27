package dev.bitwigagent.nativehost;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.Device;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.arranger.ArrangerSelection;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.grid.GridTopologyQuarantine;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipImport;
import dev.bitwigagent.launcher.ClipSlicer;
import dev.bitwigagent.launcher.ClipTempo;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.net.URL;
import java.net.URLClassLoader;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.jar.JarEntry;
import java.util.jar.JarOutputStream;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

final class NativeAuditFixesTest {
    private static final UUID TRACK_ID = UUID.fromString(HostFixture.A);
    private static final UUID MODULE_ID = UUID.fromString("00000000-0000-4000-8000-000000000111");
    private static final UUID TYPE_ID = UUID.fromString("00000000-0000-4000-8000-000000000222");

    private static final Class<?>[] STUBS = {
        StubApp.class,
        StubProxy.class,
        StubNode.class,
        StubProject.class,
        StubChannel.class,
        StubGroup.class,
        StubDevice.class,
        StubSelector.class,
        StubFile.class,
        StubFilePayload.class,
        StubInsertPoint.class,
        StubInterp.class,
        StubMidiType.class,
        StubCopyMode.class,
        StubAudioClip.class,
        StubEqualClip.class,
        StubSliceMode.class,
        StubTrackKind.class,
        StubSourceGroup.class,
        StubSliceSource.class,
        StubSliceDest.class,
    };

    private static final class HostLoader extends URLClassLoader {
        private final String prefix = NativeAuditFixesTest.class.getName() + "$Stub";

        HostLoader(URL jar) {
            super(new URL[] {jar}, NativeAuditFixesTest.class.getClassLoader());
        }

        @Override
        protected Class<?> loadClass(String name, boolean resolve) throws ClassNotFoundException {
            if (name.startsWith(prefix)) {
                Class<?> loaded = findLoadedClass(name);
                if (loaded == null) loaded = findClass(name);
                if (resolve) resolveClass(loaded);
                return loaded;
            }
            return super.loadClass(name, resolve);
        }
    }

    private static final class SyntheticHost implements AutoCloseable {
        final Path jar;
        final HostLoader loader;
        final NativeHost runtime;

        SyntheticHost(JsonObject table) throws Exception {
            jar = Files.createTempFile("bwa-audit-host", ".jar");
            try (JarOutputStream out = new JarOutputStream(Files.newOutputStream(jar))) {
                for (Class<?> type : STUBS) {
                    String entry = type.getName().replace('.', '/') + ".class";
                    out.putNextEntry(new JarEntry(entry));
                    try (InputStream in = NativeAuditFixesTest.class.getResourceAsStream("/" + entry)) {
                        in.transferTo(out);
                    }
                }
            }
            String hash = NativeHost.hash(jar.toRealPath(), () -> {});
            JsonArray hosts = JsonParser.parseString(
                            "[{\"version\":\"9.9.9\",\"jarSha256\":\"" + hash + "\",\"names\":\"synth\"}]")
                    .getAsJsonArray();
            loader = new HostLoader(jar.toUri().toURL());
            Object app =
                    loader.loadClass(StubApp.class.getName()).getConstructor().newInstance();
            runtime = new NativeHost(app, "9.9.9", () -> {}, hosts, name -> table);
            assertNull(runtime.access().gateError());
        }

        Object make(Class<?> stubType) throws Exception {
            return loader.loadClass(stubType.getName()).getConstructor().newInstance();
        }

        Class<?> type(Class<?> stubType) throws Exception {
            return loader.loadClass(stubType.getName());
        }

        void set(Object instance, String field, Object value) throws Exception {
            Field f = instance.getClass().getField(field);
            f.set(instance, value);
        }

        Object get(Object instance, String field) throws Exception {
            return instance.getClass().getField(field).get(instance);
        }

        @Override
        public void close() throws IOException {
            loader.close();
            Files.deleteIfExists(jar);
        }
    }

    private static JsonObject baseTable() {
        JsonObject classes = new JsonObject();
        JsonObject members = new JsonObject();
        String app = StubApp.class.getName();
        String proxy = StubProxy.class.getName();
        String node = StubNode.class.getName();
        String channel = StubChannel.class.getName();
        String group = StubGroup.class.getName();
        String device = StubDevice.class.getName();
        String selector = StubSelector.class.getName();
        String file = StubFile.class.getName();
        String filePayload = StubFilePayload.class.getName();
        String insertPoint = StubInsertPoint.class.getName();

        classes.addProperty("app", app);
        classes.addProperty("application", app);
        classes.addProperty("proxy", proxy);
        classes.addProperty("project", StubProject.class.getName());
        classes.addProperty("track.channel", channel);
        classes.addProperty("track.group", group);
        classes.addProperty("device", device);
        classes.addProperty("device.chainSelector", selector);
        classes.addProperty("io.file", file);
        classes.addProperty("insertion.filePayload", filePayload);
        classes.addProperty("insertion.deviceChain", insertPoint);
        classes.addProperty("automation.interpolation", StubInterp.class.getName());
        classes.addProperty("clip.copyMode", StubCopyMode.class.getName());

        for (String key : List.of(
                "model.executor",
                "model.object",
                "model.node",
                "model.context",
                "model.defaultContext",
                "model.thread",
                "model.lock",
                "document",
                "document.undo",
                "document.channel",
                "track",
                "track.alias",
                "track.root",
                "mixer.channel",
                "mixer.volume",
                "mixer.pan",
                "parameter",
                "parameter.target",
                "parameter.controller",
                "parameter.booleanController",
                "parameter.onOff",
                "parameter.range",
                "parameter.floatDefinition",
                "automation.target",
                "automation.reference",
                "automation.lane",
                "automation.laneSet",
                "automation.lanes",
                "automation.laneContent",
                "automation.timeline",
                "event",
                "automation.value",
                "automation.point",
                "clip",
                "clip.event",
                "clip.instrument",
                "clip.audio",
                "clip.pattern",
                "clip.patternUsers",
                "clip.timing",
                "clip.playStart",
                "clip.playStop",
                "time.range",
                "model.floatProperty",
                "model.booleanProperty",
                "arranger.lane",
                "arranger.mainLane",
                "arranger.clipTimeline",
                "arranger.noteClip",
                "note",
                "note.polyTimeline",
                "note.keyRow",
                "note.selection",
                "timeline.insertContext",
                "launcher.laneSlot",
                "launcher.slot",
                "async.task",
                "device.base",
                "device.chainSet",
                "device.layeredChains",
                "device.chainContainer",
                "device.drumChains",
                "device.drumPad",
                "device.padSlot",
                "chain",
                "chain.channel",
                "chain.deviceList",
                "model.objectProperty",
                "model.valueProperty",
                "model.integerValue",
                "model.enum",
                "model.enumValue",
                "channel.mixer",
                "channel.volume",
                "channel.pan",
                "channel.mute",
                "parameter.chainSelector",
                "insertion.list",
                "insertion.anchor",
                "insertion.payload",
                "insertion.modifiers",
                "insertion.point",
                "insertion.copyKind",
                "insertion.devicesPayload",
                "plugins.vst2Reader",
                "plugins.vst3Reader",
                "plugins.clapReader",
                "plugins.entry",
                "grid.patchGraph",
                "grid.module",
                "grid.moduleDescriptor",
                "grid.input",
                "grid.output")) {
            classes.addProperty(key, node);
        }

        addMember(members, "app.singleton", "app", "singleton");
        addMember(members, "app.asyncExec", "app", "asyncExec");
        addMember(members, "app.isDocumentThread", "app", "isDocumentThread");
        addMember(members, "application.singleton", "application", "singleton");
        addMember(members, "application.resource", "application", "resource");

        addMember(members, "proxy.controlSurface.deepestTarget", "proxy", "deepestTarget");
        addMember(members, "proxy.controlSurface.target", "proxy", "deepestTarget");
        addMember(members, "proxy.clipSlot.clip", "proxy", "clip");

        for (String[] m : new String[][] {
            {"model.executor.isModelThread", "model.executor", "isModelThread"},
            {"model.object.executor", "model.object", "executor"},
            {"model.node.deleted", "model.node", "deleted"},
            {"model.object.context", "model.object", "context"},
            {"model.object.ancestor", "model.object", "ancestor"},
            {"model.context.root", "model.context", "root"},
            {"model.context.initialized", "model.context", "initialized"},
            {"model.context.disposed", "model.context", "disposed"},
            {"model.context.isContextThread", "model.context", "isContextThread"},
            {"model.context.currentThread", "model.context", "currentThread"},
            {"model.defaultContext.thread", "model.defaultContext", "thread"},
            {"model.thread.context", "model.thread", "context"},
            {"document.channel.uuid", "document.channel", "uuid"},
            {"track.group.alias", "track.group", "alias"},
            {"track.alias.uuid", "track.alias", "aliasUuid"},
            {"document.channel.parent", "document.channel", "parent"},
            {"launcher.trackSlot.track", "model.object", "slotTrack"},
            {"project.rootTrack", "project", "rootTrack"},
            {"track.channel.mixer", "track.channel", "mixer"},
            {"mixer.channel.volume", "mixer.channel", "volume"},
            {"mixer.channel.pan", "mixer.channel", "pan"},
            {"track.channel.automationLanes", "track.channel", "automationLanes"},
            {"automation.reference.of", "automation.reference", "refOf"},
            {"automation.reference.range", "automation.reference", "refRange"},
            {"automation.laneSet.find", "automation.laneSet", "findLane"},
            {"automation.laneSet.add", "automation.laneSet", "addLane"},
            {"automation.lane.content", "automation.lane", "laneContent"},
            {"automation.laneContent.points", "automation.laneContent", "points"},
            {"automation.timeline.range", "automation.timeline", "timelineRange"},
            {"event.list.events", "model.object", "events"},
            {"event.timed.start", "event", "start"},
            {"value.scale.normalized", "parameter.range", "normalized"},
            {"automation.value.interpolation", "automation.value", "interpolation"},
            {"automation.point.curve", "automation.point", "curve"},
            {"parameter.range.newPoint", "parameter.range", "newPoint"},
            {"automation.timeline.insert", "automation.timeline", "insertPoint"},
            {"timeline.remove", "model.object", "removeEvent"},
            {"project.begin", "project", "begin"},
            {"project.end", "project", "end"},
            {"automation.laneSet.lanes", "automation.laneSet", "lanesList"},
            {"automation.lane.parameter", "automation.lane", "laneParameter"},
            {"parameter.target.name", "parameter.target", "paramName"},
            {"event.enduring.length", "event", "length"},
            {"automation.clip.points", "model.object", "points"},
            {"automation.decimalPoint.spread", "automation.point", "spread"},
            {"automation.decimalPoint.setSpread", "automation.point", "setSpread"},
            {"parameter.floatDefinition.min", "parameter.floatDefinition", "min"},
            {"parameter.floatDefinition.max", "parameter.floatDefinition", "max"},
            {"track.channel.mainLane", "track.channel", "mainLane"},
            {"arranger.clipLane.timeline", "arranger.mainLane", "clipTimeline"},
            {"clip.name", "clip.event", "clipName"},
            {"clip.rename", "clip.event", "rename"},
            {"note.muted", "clip.event", "muted"},
            {"note.setMuted", "clip.event", "setMuted"},
            {"event.timed.setStart", "event", "setStart"},
            {"event.enduring.setLength", "event", "setLength"},
            {"timeline.insert", "model.object", "timelineInsert"},
            {"timeline.delete", "model.object", "timelineDelete"},
            {"arranger.noteClip.create", "arranger.noteClip", "createClip"},
            {"note.create", "note", "createNote"},
            {"note.clip.add", "clip.event", "addNote"},
            {"note.clipContent.notes", "clip.event", "noteTimeline"},
            {"note.polyTimeline.rows", "note.polyTimeline", "rows"},
            {"note.keyRow.channel", "note.keyRow", "rowChannel"},
            {"note.keyRow.key", "note.keyRow", "rowKey"},
            {"note.event.velocity", "note", "velocity"},
            {"arranger.lane.copyFromLauncher", "arranger.lane", "copyFromLauncher"},
            {"clip.event.arrangeLength", "clip.event", "arrangeLength"},
            {"launcher.laneSlot.lane", "launcher.laneSlot", "slotLane"},
            {"clip.slot", "clip", "clipSlot"},
            {"clip.timed.timing", "clip.event", "timing"},
            {"clip.playRange.start", "clip.timing", "playStart"},
            {"clip.playRange.stop", "clip.timing", "playStop"},
            {"clip.loopSettings.range", "clip.timing", "loopRange"},
            {"clip.loopSettings.enabled", "clip.timing", "loopEnabled"},
            {"time.positioned.position", "model.object", "position"},
            {"time.sized.duration", "model.object", "duration"},
            {"model.floatProperty.get", "model.floatProperty", "floatGet"},
            {"model.booleanProperty.get", "model.booleanProperty", "boolGet"},
            {"event.timed.copy", "event", "copyEvent"},
            {"clip.event.makeUnique", "clip.event", "makeUnique"},
            {"clip.event.pattern", "clip.event", "pattern"},
            {"clip.pattern.users", "clip.pattern", "patternUsers"},
            {"clip.patternUsers.count", "clip.patternUsers", "userCount"},
            {"device.grid", "device", "grid"},
            {"grid.patchGraph.modules", "grid.patchGraph", "modules"},
            {"grid.module.id", "grid.module", "moduleId"},
            {"grid.module.key", "grid.module", "moduleKey"},
            {"grid.module.x", "grid.module", "x"},
            {"grid.module.y", "grid.module", "y"},
            {"grid.module.descriptor", "grid.module", "descriptor"},
            {"grid.moduleDescriptor.typeId", "grid.moduleDescriptor", "typeId"},
            {"grid.module.inputs", "grid.module", "inputs"},
            {"grid.module.outputs", "grid.module", "outputs"},
            {"grid.module.graph", "grid.module", "moduleGraph"},
            {"grid.input.source", "grid.input", "inputSource"},
            {"grid.input.key", "grid.input", "inputKey"},
            {"grid.output.key", "grid.output", "outputKey"},
            {"model.node.path", "model.node", "path"},
            {"model.element.project", "model.object", "project"},
            {"model.element.skipped", "model.object", "falseFlag"},
            {"project.state.closing", "project", "falseFlag"},
            {"project.state.saving", "project", "falseFlag"},
            {"document.undo.of", "document.undo", "undoOf"},
            {"document.undo.executing", "document.undo", "falseFlag"},
            {"document.undo.active", "document.undo", "falseFlag"},
            {"document.undo.recording", "document.undo", "falseFlag"},
            {"device.element.lock", "model.object", "lock"},
            {"model.lock.owner", "model.lock", "lockOwner"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }

        JsonObject table = new JsonObject();
        table.add("classes", classes);
        table.add("members", members);
        return table;
    }

    private static void addChainMembers(JsonObject members) {
        for (String[] m : new String[][] {
            {"device.innerChains", "device", "innerChains"},
            {"chain.devices", "chain", "chainDevices"},
            {"device.list.items", "chain.deviceList", "items"},
            {"device.layeredChains.chains", "device.layeredChains", "listedChains"},
            {"model.tree.descendants", "model.object", "descendants"},
            {"chain.base.id", "chain", "uuid"},
            {"document.channel.name", "document.channel", "nameProp"},
            {"document.channel.index", "document.channel", "indexProp"},
            {"model.property.get", "model.objectProperty", "propGet"},
            {"device.base.name", "device.base", "nameProp"},
            {"device.base.type", "device.base", "typeProp"},
            {"model.enumValue.id", "model.enumValue", "enumId"},
            {"device.base.enabled", "device.base", "enabledParam"},
            {"device.base.parameterIds", "device.base", "paramIds"},
            {"device.base.parameter", "device.base", "param"},
            {"parameter.target.read", "parameter.target", "readDouble"},
            {"parameter.target.write", "parameter.target", "writeDouble"},
            {"parameter.target.writable", "parameter.target", "writable"},
            {"parameter.controller.display", "parameter.controller", "display"},
            {"device.base.document", "device.base", "document"},
            {"document.begin", "document", "begin"},
            {"document.delete", "document", "deleteObjects"},
            {"document.end", "document", "end"},
            {"insertion.point.insert", "insertion.point", "doInsert"},
            {"insertion.modifiers.none", "insertion.modifiers", "NONE"},
            {"insertion.copyKind.copy", "insertion.copyKind", "COPY_KIND"},
            {"insertion.modifiers.with", "insertion.modifiers", "withModifier"},
            {"insertion.devicesPayload.of", "insertion.devicesPayload", "devicesPayloadOf"},
            {"plugins.readers.vst2", "plugins.vst2Reader", "reader"},
            {"plugins.readers.vst3", "plugins.vst3Reader", "reader"},
            {"plugins.readers.clap", "plugins.clapReader", "reader"},
            {"plugins.vst2Reader.plugins", "plugins.vst2Reader", "pluginsById"},
            {"plugins.vst3Reader.plugins", "plugins.vst3Reader", "pluginsByStr"},
            {"plugins.clapReader.plugins", "plugins.clapReader", "pluginsByStr"},
            {"plugins.entry.file", "plugins.entry", "pluginFile"},
            {"document.channel.mixer", "document.channel", "chainMixer"},
            {"channel.mixer.volume", "channel.mixer", "volume"},
            {"channel.mixer.pan", "channel.mixer", "pan"},
            {"channel.mixer.mute", "channel.mixer", "mute"},
            {"channel.mixer.solo", "channel.mixer", "soloState"},
            {"channel.mixer.setSolo", "channel.mixer", "setSolo"},
            {"device.chainSelector.parameter", "device.chainSelector", "selectorParam"},
            {"parameter.chainSelector.index", "parameter.chainSelector", "selectorIndexProp"},
            {"model.integerValue.get", "model.integerValue", "intGet"},
            {"model.integerValue.set", "model.integerValue", "intSet"},
            {"device.chainContainer.addChain", "device.chainContainer", "addChain"},
            {"device.drumChains.padByKey", "device.drumChains", "padByKey"},
            {"device.padSlot.chain", "device.padSlot", "padChain"},
            {"device.padSlot.createEmptyChain", "device.padSlot", "createEmptyChain"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
    }

    private static void addMember(JsonObject members, String key, String owner, String name) {
        JsonObject entry = new JsonObject();
        entry.addProperty("owner", owner);
        entry.addProperty("name", name);
        members.add(key, entry);
    }

    @Test
    void automationLanesHandlesNullParameterWithoutChainsAndZeroSpanSpreadReturnsZero() throws Exception {
        JsonObject table = baseTable();
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeAutomationAccess access = new NativeAutomationAccess(host.runtime.access());
            Object project = host.make(StubProject.class);
            Object channel = host.make(StubChannel.class);
            host.set(channel, "uuid", TRACK_ID);
            host.set(channel, "project", project);
            Object laneSet = host.make(StubNode.class);
            host.set(laneSet, "project", project);
            host.set(channel, "lanes", laneSet);

            Object mixer = host.make(StubNode.class);
            Object volumeParam = host.make(StubNode.class);
            host.set(volumeParam, "name", "Volume");
            host.set(volumeParam, "project", project);
            host.set(volumeParam, "trackOwner", channel);
            host.set(mixer, "vol", volumeParam);
            host.set(channel, "mix", mixer);

            Object orphanedLane = host.make(StubNode.class);
            Object orphanedContent = host.make(StubNode.class);
            Object orphanedTimeline = host.make(StubNode.class);
            host.set(orphanedLane, "content", orphanedContent);
            host.set(orphanedContent, "timeline", orphanedTimeline);

            Object volumeLane = host.make(StubNode.class);
            Object volumeContent = host.make(StubNode.class);
            Object volumeTimeline = host.make(StubNode.class);
            Object zeroRange = host.make(StubNode.class);
            host.set(zeroRange, "minVal", 10.0);
            host.set(zeroRange, "maxVal", 10.0);
            Object point = host.make(StubNode.class);
            host.set(point, "startVal", 0.0);
            host.set(point, "normVal", 0.5);
            host.set(point, "spreadVal", 4.0);
            host.set(point, "interpVal", host.type(StubInterp.class).getEnumConstants()[1]);
            host.set(volumeTimeline, "range", zeroRange);
            host.set(volumeTimeline, "eventList", new ArrayList<>(List.of(point)));
            host.set(volumeContent, "timeline", volumeTimeline);
            host.set(volumeLane, "param", volumeParam);
            host.set(volumeLane, "content", volumeContent);
            host.set(volumeParam, "range", zeroRange);

            host.set(laneSet, "laneList", List.of(orphanedLane, volumeLane));
            host.set(laneSet, "foundLane", volumeLane);

            Object trackProxy = Proxy.newProxyInstance(
                    host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> channel);

            JsonObject volRef = Refs.parameter(Refs.track(TRACK_ID.toString(), "Track 0"), "volume", "Volume");
            AutomationModule.Target volTarget = automationTarget(AutomationModule.Target.Kind.VOLUME, volRef);
            AutomationModule.Lanes listed =
                    access.lanes(trackProxy, TRACK_ID.toString(), List.of(volTarget), List.of(), () -> {});
            List<?> rows = (List<?>) readField(listed, "lanes");
            assertEquals(2, rows.size());
            assertNull(readField(rows.get(0), "name"));
            assertEquals(-1, readField(rows.get(0), "candidate"));
            assertEquals(true, readField(rows.get(0), "readable"));
            assertEquals(List.of(), readField(rows.get(0), "points"));
            assertEquals("Volume", readField(rows.get(1), "name"));
            assertEquals(0, readField(rows.get(1), "candidate"));
            List<?> lanePoints = (List<?>) readField(rows.get(1), "points");
            assertEquals(1, lanePoints.size());
            assertEquals(0.0, ((AutomationLane.Point) lanePoints.get(0)).spread);

            AutomationLane.Observed observed =
                    access.read(trackProxy, TRACK_ID.toString(), volTarget, List.of(), () -> {});
            assertEquals(1, observed.points.size());
            assertEquals(0.0, observed.points.get(0).spread);

            host.set(volumeTimeline, "range", null);
            assertRpcError(
                    "native_unavailable",
                    () -> access.lanes(trackProxy, TRACK_ID.toString(), List.of(volTarget), List.of(), () -> {}));
            assertRpcError(
                    "native_unavailable",
                    () -> access.read(trackProxy, TRACK_ID.toString(), volTarget, List.of(), () -> {}));
        }
    }

    @Test
    void onlyMissingMidiParametersCanReachAutomationPlanning() throws Exception {
        JsonObject table = baseTable();
        JsonObject classes = table.getAsJsonObject("classes"), members = table.getAsJsonObject("members");
        classes.addProperty("midi.parameters", StubNode.class.getName());
        classes.addProperty("midi.parameter", StubNode.class.getName());
        classes.addProperty("midi.parameterType", StubMidiType.class.getName());
        addMember(members, "track.channel.midiParameters", "track.channel", "mixer");
        addMember(members, "midi.parameters.find", "midi.parameters", "midiParameter");
        addMember(members, "midi.parameters.obtain", "midi.parameters", "midiParameter");
        addMember(members, "midi.parameters.list", "midi.parameters", "items");
        addMember(members, "midi.parameter.channel", "midi.parameter", "intGet");
        addMember(members, "midi.parameter.type", "midi.parameter", "midiType");
        addMember(members, "midi.parameter.number", "midi.parameter", "intGet");
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeAutomationAccess access = new NativeAutomationAccess(host.runtime.access());
            Object project = host.make(StubProject.class);
            Object channel = host.make(StubChannel.class);
            host.set(channel, "uuid", TRACK_ID);
            host.set(channel, "project", project);
            host.set(channel, "mix", host.make(StubNode.class));
            host.set(channel, "lanes", channel);
            Object proxy = Proxy.newProxyInstance(
                    host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> channel);
            JsonObject track = Refs.track(TRACK_ID.toString(), "Track");
            AutomationModule.Target volume =
                    automationTarget(AutomationModule.Target.Kind.VOLUME, Refs.parameter(track, "volume", "Volume"));
            assertRpcError(
                    "native_unavailable", () -> access.read(proxy, TRACK_ID.toString(), volume, List.of(), () -> {}));
            assertRpcError(
                    "native_unavailable",
                    () -> access.edit(
                            proxy,
                            TRACK_ID.toString(),
                            volume,
                            List.of(),
                            before -> fail("planned without a parameter"),
                            () -> {},
                            () -> fail("dispatched")));
            AutomationModule.Target midi =
                    automationTarget(AutomationModule.Target.Kind.MIDI, Refs.parameter(track, "midi/1/cc/7", "CC7"));
            AutomationLane.Observed empty = access.read(proxy, TRACK_ID.toString(), midi, List.of(), () -> {});
            assertFalse(empty.exists);
            assertTrue(empty.points.isEmpty());
            assertRpcError(
                    "unsupported_unit", () -> access.read(proxy, TRACK_ID.toString(), midi, List.of("1"), () -> {}));
            assertRpcError(
                    "cancelled",
                    () -> access.edit(
                            proxy,
                            TRACK_ID.toString(),
                            midi,
                            List.of(),
                            before -> {
                                throw Errors.notApplied(Reason.CANCELLED, "stop at planning");
                            },
                            () -> {},
                            () -> fail("dispatched")));
        }
    }

    @Test
    void missingTransportParameterIsRejectedBeforeReferenceLookup() throws Exception {
        JsonObject table = baseTable();
        JsonObject classes = table.getAsJsonObject("classes"), members = table.getAsJsonObject("members");
        classes.addProperty("proxy.project", StubProxy.class.getName());
        for (String key : List.of(
                "project.transport",
                "transport.tempo",
                "transport.timeSignature",
                "project.tonalSpace",
                "project.keySignature",
                "project.rootKeyParam",
                "project.scaleParam")) classes.addProperty(key, StubNode.class.getName());
        addMember(members, "project.state.transport", "project", "rootTrack");
        addMember(members, "project.transport.automationLanes", "project.transport", "automationLanes");
        for (String key : List.of(
                "project.transport.tempo",
                "project.transport.timeSignature",
                "project.transport.tonalSpace",
                "project.tonalSpaceBase.keySignature",
                "project.keySignatureBase.rootKey",
                "project.keySignatureBase.scale")) addMember(members, key, "model.object", "volume");
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeAutomationAccess access = new NativeAutomationAccess(host.runtime.access());
            Object project = host.make(StubProject.class);
            host.set(project, "project", project);
            host.set(project, "lanes", project);
            Object proxy = Proxy.newProxyInstance(
                    host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> project);
            JsonObject ref = new JsonObject();
            ref.addProperty("id", "tempo");
            AutomationModule.Target target = AutomationModule.Target.transport(ref);
            RpcException failure =
                    assertRpcError("native_unavailable", () -> access.read(proxy, null, target, List.of(), () -> {}));
            assertTrue(failure.getMessage().contains("automation parameter"));
            host.set(project, "vol", project);
            AutomationLane.Observed empty = access.read(proxy, null, target, List.of(), () -> {});
            assertFalse(empty.exists);
            assertTrue(empty.points.isEmpty());
        }
    }

    @Test
    void arrangerRenameVerifiesTheOriginalClipInTheReturnedLane() throws Exception {
        try (SyntheticHost host = new SyntheticHost(baseTable())) {
            NativeArrangerAccess access = new NativeArrangerAccess(host.runtime.access());
            Object[] lane = setupArrangerLane(host);
            Object clip = host.make(StubEqualClip.class), replacement = host.make(StubEqualClip.class);
            assertTrue(NativeArrangerAccess.contains(List.of(clip), clip));
            assertFalse(NativeArrangerAccess.contains(List.of(replacement), clip));
            host.set(replacement, "name", "After");
            List<Object> clips = new ArrayList<>();
            host.set(lane[1], "eventList", clips);
            JsonObject ref = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track"), 0, "Before");
            JsonObject args = new JsonObject();
            args.addProperty("name", "After");
            for (Runnable detach : List.<Runnable>of(clips::clear, () -> clips.set(0, replacement))) {
                clips.clear();
                clips.add(clip);
                host.set(clip, "name", "Before");
                host.set(clip, "onRename", detach);
                RpcException failure = assertThrows(
                        RpcException.class, () -> access.edit(lane[2], ref, "rename", args, () -> {}, () -> {}));
                assertEquals("After", host.get(clip, "name"));
                assertTrue(failure.unknown && failure.is(Reason.READBACK_MISMATCH));
            }
            host.set(clip, "name", "Before");
            host.set(replacement, "startVal", -4.0);
            clips.add(clip);
            host.set(clip, "onRename", null);
            host.set(clip, "ignoreRename", true);
            RpcException unchanged = assertThrows(
                    RpcException.class, () -> access.edit(lane[2], ref, "rename", args, () -> {}, () -> {}));
            assertTrue(unchanged.unknown && unchanged.is(Reason.READBACK_MISMATCH));
            host.set(clip, "ignoreRename", false);
            JsonObject result = access.edit(lane[2], ref, "rename", args, () -> {}, () -> {});
            assertEquals("applied", result.get("outcome").getAsString());
            assertEquals(1, result.getAsJsonObject("clip").get("clipIndex").getAsInt());
            assertEquals("After", result.getAsJsonObject("clip").get("name").getAsString());
        }
    }

    @Test
    void alreadyMatchingRenameDoesNotReportAnUnknownWriteIfTheClipDisappears() throws Exception {
        try (SyntheticHost host = new SyntheticHost(baseTable())) {
            NativeArrangerAccess access = new NativeArrangerAccess(host.runtime.access());
            Object[] lane = setupArrangerLane(host);
            Object clip = host.make(StubNode.class);
            host.set(clip, "name", "Beat");
            List<Object> clips = new ArrayList<>(List.of(clip));
            host.set(lane[1], "eventList", clips);
            host.set(clip, "onNameRead", (Runnable) clips::clear);
            JsonObject ref = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track"), 0, "Beat");
            assertRpcError(
                    "target_changed",
                    () -> access.edit(lane[2], ref, "rename", ref, () -> {}, () -> fail("dispatched")));
        }
    }

    @Test
    void arrangerMakeUniqueVerifiesTwoClipAliasPairsAfterDetaching() throws Exception {
        JsonObject table = baseTable();
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeArrangerCopyAccess copyAccess = new NativeArrangerCopyAccess(host.runtime.access());
            Object[] lane = setupArrangerLane(host);
            Object project = lane[0], timeline = lane[1], trackProxy = lane[2];

            Object clip = host.make(StubNode.class);
            host.set(clip, "project", project);
            host.set(clip, "startVal", 0.0);
            host.set(clip, "lengthVal", 4.0);
            host.set(clip, "name", "Beat");
            host.set(timeline, "eventList", new ArrayList<>(List.of(clip)));

            JsonObject clipRef = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track 0"), 0.0, "Beat");

            Object sharedNormal = host.make(StubNode.class);
            host.set(sharedNormal, "userCountVal", 2);
            Object freshPattern = host.make(StubNode.class);
            host.set(freshPattern, "userCountVal", 1);
            host.set(clip, "pat", sharedNormal);
            host.set(clip, "onMakeUnique", (Runnable) () -> {
                try {
                    host.set(sharedNormal, "userCountVal", 1);
                    host.set(clip, "pat", freshPattern);
                } catch (Exception e) {
                    throw new RuntimeException(e);
                }
            });
            JsonObject ok = copyAccess.makeUnique(trackProxy, clipRef, () -> {}, () -> {});
            assertTrue(ok.get("changed").getAsBoolean());
            assertEquals(1, ok.get("patternClips").getAsInt());

            JsonObject alreadyUnique = copyAccess.makeUnique(trackProxy, clipRef, () -> {}, () -> {
                throw new AssertionError("already-unique clip must not dispatch");
            });
            assertFalse(alreadyUnique.get("changed").getAsBoolean());
            assertEquals(1, alreadyUnique.get("patternClips").getAsInt());

            Object siblingDetached = host.make(StubNode.class);
            host.set(siblingDetached, "userCountVal", 2);
            host.set(clip, "pat", siblingDetached);
            host.set(clip, "onMakeUnique", (Runnable) () -> {
                try {
                    host.set(siblingDetached, "userCountVal", 1);
                } catch (Exception e) {
                    throw new RuntimeException(e);
                }
            });
            RpcException siblingErr = assertThrows(
                    RpcException.class, () -> copyAccess.makeUnique(trackProxy, clipRef, () -> {}, () -> {}));
            assertTrue(siblingErr.is(Reason.READBACK_MISMATCH) && siblingErr.unknown);

            Object stillSharedBefore = host.make(StubNode.class);
            host.set(stillSharedBefore, "userCountVal", 2);
            Object stillSharedAfter = host.make(StubNode.class);
            host.set(stillSharedAfter, "userCountVal", 2);
            host.set(clip, "pat", stillSharedBefore);
            host.set(clip, "onMakeUnique", (Runnable) () -> {
                try {
                    host.set(stillSharedBefore, "userCountVal", 1);
                    host.set(clip, "pat", stillSharedAfter);
                } catch (Exception e) {
                    throw new RuntimeException(e);
                }
            });
            RpcException sharedErr = assertThrows(
                    RpcException.class, () -> copyAccess.makeUnique(trackProxy, clipRef, () -> {}, () -> {}));
            assertTrue(sharedErr.is(Reason.READBACK_MISMATCH) && sharedErr.unknown);
        }
    }

    @Test
    void nativeGridAdapterAckTopologyReleasesHoldWhenInsertionBindingFailed() throws Exception {
        JsonObject table = baseTable();
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeGridAdapter adapter = new NativeGridAdapter(host.runtime.access());
            assertFalse(adapter.capabilities()
                    .getAsJsonObject("moduleInsert")
                    .get("available")
                    .getAsBoolean());

            Object project = host.make(StubProject.class);
            Object track = host.make(StubChannel.class);
            host.set(track, "uuid", TRACK_ID);
            host.set(track, "project", project);
            Object device = host.make(StubDevice.class);
            host.set(device, "project", project);
            host.set(device, "trackOwner", track);
            Object graph = host.make(StubNode.class);
            host.set(graph, "project", project);
            host.set(device, "gridObj", graph);
            Object module = host.make(StubNode.class);
            Object descriptor = host.make(StubNode.class);
            host.set(descriptor, "typeUuid", TYPE_ID);
            host.set(module, "project", project);
            host.set(module, "uuid", MODULE_ID);
            host.set(module, "name", "mod_0");
            host.set(module, "descObj", descriptor);
            host.set(module, "graphOwner", graph);
            host.set(graph, "moduleList", List.of(module));

            DeviceSources.Source source = HostFixture.freshRootSource(TRACK_ID);
            Device fakeDeviceProxy = (Device) Proxy.newProxyInstance(
                    host.loader,
                    new Class<?>[] {Device.class, host.type(StubProxy.class)},
                    (p, m, a) -> m.getName().equals("deepestTarget") ? device : null);
            Field deviceField = DeviceSources.Source.class.getField("device");
            deviceField.setAccessible(true);
            deviceField.set(source, fakeDeviceProxy);

            GridTopologyQuarantine quarantine = new GridTopologyQuarantine();
            Method deviceMethod = GridTopologyQuarantine.class.getDeclaredMethod("device", UUID.class, Object.class);
            deviceMethod.setAccessible(true);
            String deviceKey = (String) deviceMethod.invoke(null, TRACK_ID, graph);
            String owner = (String) callMethod(quarantine, "reserve", new Class<?>[] {String.class}, deviceKey);
            callMethod(
                    quarantine,
                    "poison",
                    new Class<?>[] {String.class, String.class, JsonObject.class},
                    owner,
                    deviceKey,
                    new JsonObject());
            try {
                JsonObject result = adapter.ackTopology(source, deviceKey, () -> {});
                assertEquals("applied", result.get("outcome").getAsString());
                assertNull(callMethod(quarantine, "origin", new Class<?>[] {String.class}, deviceKey));
            } finally {
                String remaining = (String) callMethod(quarantine, "detail", new Class<?>[] {String.class}, deviceKey);
                if (remaining != null)
                    callMethod(quarantine, "ack", new Class<?>[] {String.class, String.class}, deviceKey, remaining);
            }
        }
    }

    @Test
    void sidechainTraversalClosesDescendantsOnSuccessAndBothLimits() throws Exception {
        JsonObject table = baseTable();
        JsonObject classes = table.getAsJsonObject("classes"), members = table.getAsJsonObject("members");
        classes.addProperty("track.kind", StubTrackKind.class.getName());
        classes.addProperty("routing.sourceGroup", StubSourceGroup.class.getName());
        classes.addProperty("routing.channel", StubChannel.class.getName());
        for (String key : List.of(
                "track.mixer",
                "model.labelled",
                "modulator",
                "routing.destinationSelector",
                "routing.sourceSelector",
                "routing.destination",
                "routing.bus",
                "routing.named",
                "routing.source",
                "routing.audioDestination",
                "routing.noteDestination",
                "routing.preFader",
                "routing.postFader",
                "routing.trackNotes",
                "routing.component",
                "routing.audioSidechain",
                "routing.noteSidechain",
                "routing.pluginSidechain",
                "routing.audioIn",
                "routing.selectable",
                "routing.allInputs",
                "routing.keyboardInput",
                "routing.onscreenKeyboard")) classes.addProperty(key, StubNode.class.getName());
        for (String key : List.of(
                "routing.channel.output",
                "routing.channel.input",
                "routing.channel.audioInput",
                "routing.channel.noteInput",
                "routing.channel.preFader",
                "routing.channel.postFader",
                "routing.channel.notes",
                "document.allInputs",
                "document.keyboardInput",
                "document.onscreenKeyboard",
                "routing.selectable.selector")) addMember(members, key, "model.object", "mixer");
        for (String selector : List.of("routing.destinationSelector", "routing.sourceSelector")) {
            addMember(members, selector + ".current", selector, "mixer");
            addMember(members, selector + ".set", selector, "setBus");
            addMember(members, selector + ".clear", selector, "clearBus");
            addMember(members, selector + ".accepts", selector, "accepts");
        }
        addMember(members, "track.mixer.channel", "track.mixer", "channel");
        addMember(members, "routing.channel.kind", "routing.channel", "trackKind");
        addMember(members, "routing.bus.owner", "routing.bus", "channel");
        addMember(members, "routing.named.name", "routing.named", "paramName");
        addMember(members, "model.tree.descendants", "model.object", "descendants");
        addMember(members, "routing.component.kinds", "routing.component", "kinds");
        addMember(members, "model.labelled.id", "model.labelled", "paramName");
        addMember(members, "model.labelled.label", "model.labelled", "paramName");
        addMember(members, "modulator.id", "modulator", "uuid");
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeRoutingAccess access = new NativeRoutingAccess(host.runtime.access());
            Object device = host.make(StubDevice.class), component = host.make(StubNode.class);
            host.set(component, "trackOwner", device);
            int[] closed = {0};
            host.set(device, "descendants", Stream.of(new Object(), component).onClose(() -> closed[0]++));
            List<?> parts = (List<?>) callMethod(access, "parts", new Class<?>[] {Object.class}, device);
            assertEquals(1, parts.size());
            assertEquals(1, closed[0]);
            for (Object repeated : List.of(component, new Object())) {
                host.set(
                        device,
                        "descendants",
                        Stream.generate(() -> repeated)
                                .limit(NativeRoutingAccess.MAX_COMPONENTS * 4 + 1)
                                .onClose(() -> closed[0]++));
                InvocationTargetException failure = assertThrows(
                        InvocationTargetException.class,
                        () -> callMethod(access, "parts", new Class<?>[] {Object.class}, device));
                assertTrue(
                        assertInstanceOf(RpcException.class, failure.getCause()).is(Reason.OUT_OF_BOUNDS));
            }
            assertEquals(3, closed[0]);
        }
    }

    @Test
    void nativeChainAccessNullChecksMixerAndSelectorOnWrites() throws Exception {
        JsonObject table = baseTable();
        addChainMembers(table.getAsJsonObject("members"));
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeChainAccess chains = new NativeChainAccess(host.runtime.access());

            Object chainNoMixer = host.make(StubNode.class);
            assertRpcError("native_unavailable", () -> chains.solo(chainNoMixer, true));

            Object chainWithMixer = host.make(StubNode.class);
            Object mixer = host.make(StubNode.class);
            host.set(chainWithMixer, "mix", mixer);
            chains.solo(chainWithMixer, true);
            assertEquals(Boolean.TRUE, host.get(mixer, "soloVal"));

            Object deviceNoSelector = host.make(StubDevice.class);
            host.set(deviceNoSelector, "inner", host.make(StubNode.class));
            assertRpcError("native_unavailable", () -> chains.activeChain(deviceNoSelector, 1));

            Object deviceWithSelector = host.make(StubDevice.class);
            Object selector = host.make(StubSelector.class);
            Object selParam = host.make(StubNode.class);
            Object indexProp = host.make(StubNode.class);
            host.set(deviceWithSelector, "inner", selector);
            assertNull(chains.activeChain(deviceWithSelector));
            assertRpcError("native_unavailable", () -> chains.activeChain(deviceWithSelector, 1));
            host.set(selector, "selParam", selParam);
            host.set(selParam, "idxProp", indexProp);
            chains.activeChain(deviceWithSelector, 2);
            assertEquals(2, chains.activeChain(deviceWithSelector));
            assertEquals(2, host.get(indexProp, "intVal"));
        }
    }

    @Test
    void importedAudioUsesAbsoluteSecondsAndOnlyReportsTempoForPositiveLinearSpans() throws Exception {
        JsonObject table = baseTable();
        addAudioModelTable(table);
        JsonObject classes = table.getAsJsonObject("classes"), members = table.getAsJsonObject("members");
        addChainMembers(members);
        classes.addProperty("insertion.launcherClip", StubInsertPoint.class.getName());
        classes.addProperty("insertion.callback", StubNode.class.getName());
        classes.addProperty("audio.stretchMode", StubInterp.class.getName());
        for (String mode : List.of("stretched", "originalSpeed", "raw"))
            addMember(members, "insertion.audioImport." + mode, "insertion.copyKind", "COPY_KIND");
        addMember(members, "insertion.point.insertFile", "insertion.point", "insertFile");
        addMember(members, "audio.event.stretchMode", "model.object", "interpolation");
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeClipImportAccess access = new NativeClipImportAccess(host.runtime.access());
            Object project = host.make(StubProject.class), channel = host.make(StubChannel.class);
            host.set(channel, "project", project);
            host.set(channel, "uuid", TRACK_ID);
            Object clip = host.make(StubAudioClip.class);
            host.set(clip, "project", project);
            host.set(clip, "trackOwner", channel);
            host.set(clip, "name", "Audio");
            Object proxy =
                    Proxy.newProxyInstance(host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> clip);
            Object content = host.make(StubNode.class), lane = host.make(StubNode.class);
            host.set(clip, "content", content);
            host.set(content, "audioLaneList", List.of(lane));
            List<Object> events = new ArrayList<>();
            for (double end : new double[] {0, 4, 8, 1}) {
                Object event = host.make(StubNode.class);
                host.set(event, "lengthVal", 8.0);
                host.set(event, "sampleStartField", 4.0);
                host.set(event, "sampleEndField", end);
                host.set(event, "warpMapObj", event);
                host.set(event, "warpPoints", end == 1 ? List.of(1, 2, 3) : List.of(1, 2));
                events.add(event);
            }
            host.set(lane, "eventList", events);
            List<ClipImport.Event> actual = access.events(proxy, TRACK_ID.toString(), "Audio", () -> {});
            assertEquals(4, actual.size());
            assertEquals(4.0, actual.get(0).seconds);
            assertEquals(120.0, actual.get(0).tempo);
            assertEquals(0.0, actual.get(1).seconds);
            assertNull(actual.get(1).tempo);
            assertEquals(4.0, actual.get(2).seconds);
            assertEquals(120.0, actual.get(2).tempo);
            assertEquals(3.0, actual.get(3).seconds);
            assertNull(actual.get(3).tempo);
        }
    }

    @Test
    void clipTempoUsesAbsoluteSampleSpanForReversedAndZeroLengthAudioEvents() throws Exception {
        JsonObject table = baseTable();
        addAudioModelTable(table);
        JsonObject classes = table.getAsJsonObject("classes");
        JsonObject members = table.getAsJsonObject("members");
        for (String key : List.of("selection.items", "selection.itemHandler", "stretch.clipOperation")) {
            classes.addProperty(key, StubNode.class.getName());
        }
        for (String[] m : new String[][] {
            {"stretch.clipOperation.create", "stretch.clipOperation", "createStretchOp"},
            {"stretch.operation.setTempo", "stretch.clipOperation", "setStretchTempo"},
            {"stretch.operation.setKeepEnd", "stretch.clipOperation", "setStretchKeepEnd"},
            {"stretch.operation.perform", "stretch.clipOperation", "performStretch"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeClipTempoAccess access = new NativeClipTempoAccess(host.runtime.access());
            Object[] lane = setupArrangerLane(host);
            Object project = lane[0], timeline = lane[1], trackProxy = lane[2];

            Object clip = host.make(StubAudioClip.class);
            host.set(clip, "project", project);
            host.set(clip, "startVal", 0.0);
            host.set(clip, "lengthVal", 8.0);
            host.set(clip, "name", "Rev");
            host.set(timeline, "eventList", new ArrayList<>(List.of(clip)));

            Object audioContent = host.make(StubNode.class);
            Object audioLane = host.make(StubNode.class);
            Object reversedEvent = host.make(StubNode.class);
            Object zeroEvent = host.make(StubNode.class);
            Object warpMap = host.make(StubNode.class);
            host.set(warpMap, "warpPoints", List.of(host.make(StubNode.class), host.make(StubNode.class)));
            host.set(reversedEvent, "warpMapObj", warpMap);
            host.set(reversedEvent, "lengthVal", 8.0);
            host.set(reversedEvent, "sampleStartField", 4.0);
            host.set(reversedEvent, "sampleEndField", 0.0);
            host.set(zeroEvent, "warpMapObj", warpMap);
            host.set(zeroEvent, "lengthVal", 8.0);
            host.set(zeroEvent, "sampleStartField", 2.0);
            host.set(zeroEvent, "sampleEndField", 2.0);
            host.set(audioLane, "eventList", new ArrayList<>(List.of(reversedEvent)));
            host.set(audioContent, "audioLaneList", List.of(audioLane));
            host.set(clip, "content", audioContent);

            JsonObject clipRef = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track 0"), 0.0, "Rev");
            AudioClipWrite.Clip target = arrangerClip(trackProxy, clipRef);

            ClipTempo.Stretched stretched = access.stretch(target, 140.0, true, () -> {}, events -> {});
            Object beforeEvents = readField(stretched, "before");
            Object afterEvents = readField(stretched, "after");
            Double[] beforeTempo = (Double[]) readField(beforeEvents, "tempo");
            Double[] afterTempo = (Double[]) readField(afterEvents, "tempo");
            assertEquals(120.0, beforeTempo[0], 1e-6);
            assertEquals(140.0, afterTempo[0], 1e-6);
            assertTrue((Boolean) callMethod(stretched, "matches", new Class<?>[] {double.class}, 140.0));

            host.set(audioLane, "eventList", new ArrayList<>(List.of(zeroEvent)));
            ClipTempo.Events zeroEvents = access.stretchBindings().events(clip);
            Double[] zeroTempo = (Double[]) readField(zeroEvents, "tempo");
            assertNull(zeroTempo[0]);
        }
    }

    @Test
    void arrangerSelectionAccessHandlesEmptyProxyListWithoutIndexing() throws Exception {
        JsonObject table = baseTable();
        JsonObject classes = table.getAsJsonObject("classes");
        JsonObject members = table.getAsJsonObject("members");
        for (String key :
                List.of("selection.document", "selection.arranger", "selection.arrangerObjects", "selection.time")) {
            classes.addProperty(key, StubNode.class.getName());
        }
        for (String[] m : new String[][] {
            {"project.state.selections", "project", "selectionsObj"},
            {"selection.document.arranger", "selection.document", "arrangerObj"},
            {"selection.panel.objects", "selection.arranger", "objectsObj"},
            {"selection.panel.time", "selection.arranger", "timeObj"},
            {"selection.base.items", "model.object", "items"},
            {"selection.editable.set", "model.object", "setSelection"},
            {"selection.timeBase.setRange", "selection.time", "setTimeRange"},
            {"selection.timeBase.from", "selection.time", "timeFrom"},
            {"selection.timeBase.to", "selection.time", "timeTo"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeArrangerSelectionAccess access = new NativeArrangerSelectionAccess(host.runtime.access());
            boolean[] checked = new boolean[2];
            ArrangerSelection.Selected empty = access.selection(List.of(), List.of(), () -> checked[0] = true);
            assertTrue(checked[0]);
            assertTrue(((List<?>) readField(empty, "clipRows")).isEmpty());
            assertTrue(((List<?>) readField(empty, "timeTracks")).isEmpty());
            assertRpcError(
                    "unsupported_scope",
                    () -> access.select(
                            List.of(), List.of(), new JsonArray(), new int[0], 0, 0, () -> checked[1] = true));
            assertTrue(checked[1]);
        }
    }

    @Test
    void groupParentReadbackRejectsDetachedParentsAndMissingProjects() throws Exception {
        try (SyntheticHost host = new SyntheticHost(baseTable())) {
            NativeTrackResolver resolver = new NativeTrackResolver(host.runtime.access());
            Object group = host.make(StubGroup.class), parent = host.make(StubGroup.class);
            Map<String, Object> groups = Map.of("group", group);
            for (Object value : new Object[] {null, parent}) {
                host.set(group, "parentGroup", value);
                RpcException failure = assertThrows(RpcException.class, () -> resolver.parentIds(groups));
                assertTrue(!failure.unknown && failure.is(Reason.TARGET_CHANGED));
            }
            host.set(parent, "project", host.make(StubProject.class));
            host.set(parent, "uuid", TRACK_ID);
            assertEquals(
                    TRACK_ID.toString(), resolver.parentIds(groups).get("group").getAsString());
        }
    }

    @Test
    void trackReshapeConvertRestoresOnlyMatchingChannelTargets() throws Exception {
        JsonObject table = baseTable();
        JsonObject classes = table.getAsJsonObject("classes");
        JsonObject members = table.getAsJsonObject("members");
        classes.addProperty("track.player", StubChannel.class.getName());
        for (String key :
                List.of("selection.document", "selection.tracks", "selection.descriptor", "selection.channels")) {
            classes.addProperty(key, StubNode.class.getName());
        }
        for (String[] m : new String[][] {
            {"project.state.selections", "project", "selectionsObj"},
            {"selection.documentBase.tracks", "selection.document", "tracksSelectionObj"},
            {"selection.base.items", "model.object", "selectedItems"},
            {"selection.editable.set", "model.object", "setSelection"},
            {"selection.objects.descriptor", "model.object", "selectionDescriptor"},
            {"selection.descriptor.invoke", "selection.descriptor", "invokeCommand"},
            {"track.player.hasAudioClips", "track.player", "falseFlag"},
            {"track.player.hasNoteClips", "track.player", "falseFlag"},
            {"track.groupNode.ungroup", "track.group", "ungroupNow"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeTrackReshapeAccess access = new NativeTrackReshapeAccess(host.runtime.access());
            Object project = host.make(StubProject.class);
            Object track = host.make(StubChannel.class);
            Object other = host.make(StubChannel.class);
            Object rebuilt = host.make(StubChannel.class);
            host.set(track, "uuid", TRACK_ID);
            host.set(track, "project", project);
            host.set(other, "project", project);
            host.set(rebuilt, "project", project);
            Object sel = host.make(StubNode.class);
            host.set(project, "selectionsObjVal", project);
            host.set(project, "tracksSelObj", sel);
            host.set(rebuilt, "uuid", TRACK_ID);
            Object wrongId = host.make(StubChannel.class), wrongKind = host.make(StubGroup.class);
            host.set(wrongId, "uuid", MODULE_ID);
            host.set(wrongKind, "uuid", TRACK_ID);
            Object[] currentTarget = {track};
            boolean[] failProxy = {false};
            Object proxy =
                    Proxy.newProxyInstance(host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> {
                        if (failProxy[0]) throw new IllegalStateException("disposed proxy");
                        return currentTarget[0];
                    });
            for (Object next : new Object[] {null, wrongId, wrongKind, track, rebuilt}) {
                currentTarget[0] = track;
                failProxy[0] = false;
                host.set(sel, "selectionList", List.of(other, track));
                host.set(sel, "onCommand", (Runnable) () -> currentTarget[0] = next);
                JsonObject result =
                        access.convert(proxy, TRACK_ID.toString(), 6919, (au, no) -> true, () -> {}, () -> {});
                boolean valid = next == track || next == rebuilt;
                assertEquals(valid, result.get("selectionRestored").getAsBoolean());
                assertEquals(valid ? List.of(other, next) : List.of(other), host.get(sel, "selectionList"));
            }
            currentTarget[0] = track;
            failProxy[0] = false;
            host.set(sel, "selectionList", List.of(other, track));
            host.set(sel, "onCommand", (Runnable) () -> failProxy[0] = true);
            JsonObject disposed =
                    access.convert(proxy, TRACK_ID.toString(), 6919, (au, no) -> true, () -> {}, () -> {});
            assertFalse(disposed.get("selectionRestored").getAsBoolean());
            assertEquals(List.of(other), host.get(sel, "selectionList"));

            currentTarget[0] = track;
            failProxy[0] = false;
            host.set(sel, "selectionList", List.of(other, track));
            host.set(sel, "onCommand", (Runnable) () -> {
                failProxy[0] = true;
                throw new IllegalArgumentException("dispatch failed");
            });
            RpcException dispatchFailure = assertThrows(
                    RpcException.class,
                    () -> access.convert(proxy, TRACK_ID.toString(), 6919, (au, no) -> true, () -> {}, () -> {}));
            assertTrue(dispatchFailure.is(Reason.NATIVE_UNAVAILABLE));
            assertEquals(List.of(other), host.get(sel, "selectionList"));

            currentTarget[0] = track;
            failProxy[0] = false;
            host.set(sel, "selectionList", List.of(other));
            host.set(sel, "onCommand", (Runnable) () -> currentTarget[0] = wrongId);
            JsonObject result = access.convert(proxy, TRACK_ID.toString(), 6919, (au, no) -> true, () -> {}, () -> {});
            assertTrue(result.get("selectionRestored").getAsBoolean());
            assertEquals(List.of(other), host.get(sel, "selectionList"));
        }
    }

    @Test
    void clipSliceSamplerChecksGuardAndAdmissionBeforeConstructingSource() throws Exception {
        JsonObject table = baseTable();
        addAudioModelTable(table);
        JsonObject classes = table.getAsJsonObject("classes");
        JsonObject members = table.getAsJsonObject("members");
        classes.addProperty("sampler.device", StubDevice.class.getName());
        classes.addProperty("slice.mode", StubSliceMode.class.getName());
        classes.addProperty("track.kind", StubTrackKind.class.getName());
        classes.addProperty("slice.launcherSource", StubSliceSource.class.getName());
        classes.addProperty("slice.arrangerSource", StubSliceSource.class.getName());
        classes.addProperty("slice.drumMachine", StubSliceDest.class.getName());
        classes.addProperty("slice.multisample", StubSliceDest.class.getName());
        for (String key : List.of(
                "note.clipContent",
                "note.clip",
                "note.rowOwner",
                "note.rows",
                "slice.slicer",
                "slice.source",
                "device.atomic",
                "device.atomContents",
                "document.identified",
                "sampler",
                "sampler.resourceComponent",
                "sample.resource",
                "sample.sliced",
                "sample.multisample",
                "sample.single",
                "sample.sliceItem",
                "media.file",
                "track.player",
                "track.mixer")) {
            classes.addProperty(key, StubNode.class.getName());
        }
        for (String[] m : new String[][] {
            {"track.root.tracks", "track.root", "rootTracks"},
            {"slice.slicer.of", "slice.slicer", "slicerOf"},
            {"slice.splitter.slices", "model.object", "splitSlices"},
            {"slice.destination.create", "model.object", "createSliceDest"},
            {"device.atomic.contents", "device.atomic", "atomContents"},
            {"device.contentsList.find", "model.object", "findAtom"},
            {"sampler.resourceComponent", "sampler", "resComp"},
            {"sampler.resourceSlot.resource", "model.object", "resVal"},
            {"note.rowOwner.rows", "note.rowOwner", "noteTimeline"},
            {"note.rowEvents.delete", "model.object", "timelineDelete"},
            {"launcher.emptySlot.createClip", "model.object", "createEmpty"},
            {"clip.lengthRange", "model.object", "timing"},
            {"time.range.setLength", "time.range", "setLength"},
            {"model.floatProperty.set", "model.floatProperty", "setFloat"},
            {"audio.event.file", "model.object", "mediaFile"},
            {"sampler.factory.create", "model.object", "createSampler"},
            {"sampler.factory.slice", "model.object", "sliceSampler"},
            {"track.root.create", "track.root", "createTrack"},
            {"track.groupNode.add", "model.object", "addTrack"},
            {"track.channel.devices", "track.channel", "deviceListObj"},
            {"device.list.insert", "chain.deviceList", "insertDevice"},
            {"device.named.name", "model.object", "clipName"},
            {"sample.slice.start", "model.object", "sampleStartVal"},
            {"sample.slice.end", "model.object", "sampleEndVal"},
            {"sample.sliced.sliceKey", "sample.sliced", "sliceKey"},
            {"slice.source.start", "slice.source", "start"},
            {"slice.source.end", "slice.source", "length"},
            {"slice.source.place", "slice.source", "placeClip"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
        try (SyntheticHost host = new SyntheticHost(table)) {
            NativeClipSliceAccess access = new NativeClipSliceAccess(host.runtime.access());
            Class<?> sourceType = host.type(StubSliceSource.class);
            sourceType.getField("constructed").setInt(null, 0);

            Object[] lane = setupArrangerLane(host);
            Object project = lane[0], timeline = lane[1], trackProxy = lane[2];

            Object noteClip = host.make(StubNode.class);
            host.set(noteClip, "project", project);
            host.set(noteClip, "startVal", 0.0);
            host.set(noteClip, "lengthVal", 4.0);
            host.set(noteClip, "name", "Midi");
            host.set(timeline, "eventList", new ArrayList<>(List.of(noteClip)));

            JsonObject noteRef = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track 0"), 0.0, "Midi");

            AudioClipWrite.Clip noteTarget = arrangerClip(trackProxy, noteRef);
            assertRpcError(
                    "unsupported_scope",
                    () -> access.sampler(
                            noteTarget,
                            () -> {},
                            (audio, count) -> {
                                if (!audio) throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "not audio");
                            },
                            null));
            assertEquals(0, sourceType.getField("constructed").getInt(null));

            Object audioClip = host.make(StubAudioClip.class);
            host.set(audioClip, "project", project);
            host.set(audioClip, "startVal", 0.0);
            host.set(audioClip, "lengthVal", 4.0);
            host.set(audioClip, "name", "Loop");
            Object audioContent = host.make(StubNode.class);
            Object audioLane = host.make(StubNode.class);
            Object audioEvent = host.make(StubNode.class);
            Object warpMap = host.make(StubNode.class);
            host.set(warpMap, "warpPoints", List.of(host.make(StubNode.class), host.make(StubNode.class)));
            host.set(audioEvent, "warpMapObj", warpMap);
            host.set(audioEvent, "lengthVal", 4.0);
            host.set(audioEvent, "sampleStartField", 0.0);
            host.set(audioEvent, "sampleEndField", 2.0);
            host.set(audioLane, "eventList", new ArrayList<>(List.of(audioEvent)));
            host.set(audioContent, "audioLaneList", List.of(audioLane));
            host.set(audioClip, "content", audioContent);
            host.set(timeline, "eventList", new ArrayList<>(List.of(audioClip)));
            JsonObject audioRef = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track 0"), 0.0, "Loop");

            ClipSlicer.Sampled sampled =
                    access.sampler(arrangerClip(trackProxy, audioRef), () -> {}, (audio, count) -> {}, null);
            assertNotNull(sampled);
            assertEquals(1, sourceType.getField("constructed").getInt(null));
        }
    }

    private static void addAudioModelTable(JsonObject table) {
        JsonObject classes = table.getAsJsonObject("classes");
        JsonObject members = table.getAsJsonObject("members");
        classes.addProperty("clip.audio", StubAudioClip.class.getName());
        for (String key : List.of(
                "audio.content",
                "audio.warpMap",
                "selection.document",
                "selection.arranger",
                "selection.arrangerObjects")) {
            classes.addProperty(key, StubNode.class.getName());
        }
        for (String[] m : new String[][] {
            {"clip.audio.content", "clip.audio", "audioContent"},
            {"audio.content.lanes", "audio.content", "audioLanes"},
            {"audio.lane.events", "model.object", "events"},
            {"audio.event.warpMap", "model.object", "warpMap"},
            {"project.state.selections", "project", "selectionsObj"},
            {"selection.document.arranger", "selection.document", "arrangerObj"},
            {"selection.panel.objects", "selection.arranger", "objectsObj"},
            {"audio.event.sampleStart", "model.object", "sampleStartVal"},
            {"audio.event.sampleEnd", "model.object", "sampleEndVal"},
            {"audio.warpMap.points", "audio.warpMap", "warpPointList"},
        }) {
            addMember(members, m[0], m[1], m[2]);
        }
    }

    private static Object[] setupArrangerLane(SyntheticHost host) throws Exception {
        Object project = host.make(StubProject.class);
        Object channel = host.make(StubChannel.class);
        host.set(channel, "uuid", TRACK_ID);
        host.set(channel, "project", project);
        Object mainLane = host.make(StubNode.class);
        Object timeline = host.make(StubNode.class);
        host.set(mainLane, "project", project);
        host.set(timeline, "project", project);
        host.set(channel, "lane", mainLane);
        host.set(mainLane, "timeline", timeline);
        Object trackProxy =
                Proxy.newProxyInstance(host.loader, new Class<?>[] {host.type(StubProxy.class)}, (p, m, a) -> channel);
        return new Object[] {project, timeline, trackProxy};
    }

    private static AudioClipWrite.Clip arrangerClip(Object proxy, JsonObject ref) throws Exception {
        Constructor<AudioClipWrite.Clip> ctor = AudioClipWrite.Clip.class.getDeclaredConstructor(
                Object.class, String.class, String.class, JsonObject.class);
        ctor.setAccessible(true);
        return ctor.newInstance(proxy, null, null, ref);
    }

    private static AutomationModule.Target automationTarget(AutomationModule.Target.Kind kind, JsonObject ref)
            throws Exception {
        Constructor<AutomationModule.Target> ctor = AutomationModule.Target.class.getDeclaredConstructor(
                AutomationModule.Target.Kind.class,
                DeviceSources.Source.class,
                JsonObject.class,
                AutomationModule.Target.Clip.class,
                AutomationLane.Span.class,
                JsonObject.class,
                Object.class);
        ctor.setAccessible(true);
        return ctor.newInstance(kind, null, ref, null, null, null, null);
    }

    private static Object readField(Object target, String name) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        return f.get(target);
    }

    private static Object callMethod(Object target, String name, Class<?>[] types, Object... args) throws Exception {
        Method m = target.getClass().getDeclaredMethod(name, types);
        m.setAccessible(true);
        return m.invoke(target, args);
    }

    public static final class StubApp {
        public static final StubApp INSTANCE = new StubApp();

        public static StubApp singleton() {
            return INSTANCE;
        }

        public void asyncExec(Runnable work) {
            work.run();
        }

        public boolean isDocumentThread() {
            return true;
        }

        public File resource(UUID id) {
            return null;
        }
    }

    public interface StubProxy {
        Object deepestTarget();

        StubNode clip();
    }

    public enum StubMidiType {
        PITCH_BEND,
        CHANNEL_PRESSURE,
        CHANNEL_CONTROLLER
    }

    public enum StubInterp {
        HOLD,
        LINEAR
    }

    public enum StubCopyMode {
        COPY
    }

    public enum StubSliceMode {
        ONSET,
        BAR,
        HALF_NOTE,
        QUARTER_NOTE,
        EIGHTH_NOTE,
        SIXTEENTH_NOTE,
        THIRTY_TWO_NOTE
    }

    public enum StubTrackKind {
        INSTRUMENT,
        AUDIO,
        HYBRID
    }

    public enum StubSourceGroup {
        HARDWARE_NOTE_SOURCES,
        HARDWARE_AUDIO_SOURCES,
        TRACK_AUDIO_SOURCES,
        TRACK_NOTE_SOURCES
    }

    public static final class StubAudioClip extends StubNode {}

    public static final class StubEqualClip extends StubNode {
        @Override
        public boolean equals(Object other) {
            return other instanceof StubEqualClip;
        }

        @Override
        public int hashCode() {
            return 1;
        }
    }

    public static final class StubSliceSource extends StubNode {
        public static int constructed;

        public StubSliceSource(StubNode clip) {
            constructed++;
        }
    }

    public static final class StubSliceDest extends StubNode {
        public StubSliceDest(StubNode root) {}
    }

    public static final class StubFile {
        public StubFile(File f) {}
    }

    public static final class StubFilePayload extends StubNode {
        public StubFilePayload(StubFile f) {}
    }

    public static final class StubInsertPoint extends StubNode {
        public StubInsertPoint(StubNode slot, StubNode callback) {}

        public StubInsertPoint(StubNode list, int index, StubNode anchor) {}

        public StubInsertPoint(StubNode list, int index, boolean replace, boolean flag, StubNode anchor) {}
    }

    public static class StubProject extends StubNode {}

    public static class StubChannel extends StubNode {}

    public static class StubGroup extends StubNode {}

    public static class StubDevice extends StubNode {}

    public static class StubSelector extends StubNode {}

    public static class StubNode {
        public static final StubNode NONE = new StubNode();
        public static final StubNode COPY_KIND = new StubNode();

        public UUID uuid;
        public UUID typeUuid;
        public String name = "";
        public StubNode project;
        public StubNode trackOwner;
        public StubNode lanes;
        public StubNode mix;
        public StubNode vol;
        public StubNode foundLane;
        public StubNode content;
        public StubNode timeline;
        public StubNode range;
        public StubNode param;
        public StubNode lane;
        public StubNode pat;
        public StubNode gridObj;
        public StubNode descObj;
        public StubNode graphOwner;
        public StubNode inner;
        public StubNode selParam;
        public StubNode idxProp;
        public StubNode warpMapObj;
        public StubNode selectionsObjVal;
        public StubNode tracksSelObj;
        public List<Object> laneList = List.of();
        public List<Object> eventList = new ArrayList<>();
        public List<Object> moduleList = List.of();
        public List<Object> audioLaneList = List.of();
        public List<Object> warpPoints = List.of();
        public List<Object> selectionList = new ArrayList<>();
        public List<Object> rootTrackList = new ArrayList<>();
        public double startVal;
        public double lengthVal;
        public double sampleStartField;
        public double sampleEndField;
        public double normVal;
        public double spreadVal;
        public double minVal;
        public double maxVal = 1.0;
        public int userCountVal = 1;
        public int intVal;
        public boolean soloVal;
        public StubInterp interpVal = StubInterp.LINEAR;
        public Runnable onMakeUnique;
        public Runnable onRename;
        public boolean ignoreRename;
        public Runnable onCommand;
        public double stretchTempo;
        public List<?> stretchClips;

        public boolean isModelThread() {
            return true;
        }

        public StubNode executor() {
            return this;
        }

        public boolean deleted() {
            return false;
        }

        public StubNode context() {
            return project == null ? this : project;
        }

        public Object ancestor(Class<?> type) {
            if (project != null && type == project.getClass()) return project;
            if (trackOwner != null && type.isInstance(trackOwner)) return trackOwner;
            if (project != null && type.isInstance(project)) return project;
            return null;
        }

        public StubNode root() {
            return project == null ? this : project;
        }

        public boolean initialized() {
            return true;
        }

        public boolean disposed() {
            return false;
        }

        public boolean isContextThread() {
            return true;
        }

        public StubNode currentThread() {
            return context();
        }

        public StubNode thread() {
            return context();
        }

        public UUID uuid() {
            return uuid;
        }

        public StubNode alias() {
            return this;
        }

        public UUID aliasUuid() {
            return uuid;
        }

        public StubGroup parentGroup;

        public StubGroup parent() {
            return parentGroup;
        }

        public StubNode slotTrack() {
            return trackOwner;
        }

        public StubNode rootTrack() {
            return this;
        }

        public StubNode mixer() {
            return mix;
        }

        public StubNode chainMixer() {
            return mix;
        }

        public StubNode volume() {
            return vol;
        }

        public StubNode pan() {
            return vol;
        }

        public StubNode mute() {
            return vol;
        }

        public boolean soloState() {
            return soloVal;
        }

        public void setSolo(boolean on) {
            soloVal = on;
        }

        public StubNode midiParameter(int channel, StubMidiType type, int number) {
            return null;
        }

        public StubMidiType midiType() {
            return StubMidiType.CHANNEL_CONTROLLER;
        }

        public StubNode automationLanes() {
            return lanes;
        }

        public static StubNode refOf(StubNode param) {
            return param;
        }

        public StubNode refRange() {
            return range;
        }

        public StubNode findLane(StubNode ref) {
            return foundLane;
        }

        public StubNode addLane(StubNode ref, boolean a, boolean b, boolean c) {
            return foundLane;
        }

        public StubNode laneContent() {
            return content;
        }

        public StubNode points() {
            return timeline;
        }

        public StubNode timelineRange() {
            return range;
        }

        public List<?> events() {
            return eventList;
        }

        public double start() {
            return startVal;
        }

        public double normalized(StubNode value) {
            return value.normVal;
        }

        public StubInterp interpolation() {
            return interpVal;
        }

        public double curve() {
            return 0.0;
        }

        public StubNode newPoint(double beat, double value, StubInterp interp, double curve) {
            return new StubNode();
        }

        public void insertPoint(StubNode event, int index) {}

        public void removeEvent(StubNode event) {}

        public void begin(String label, boolean flag) {}

        public void end(boolean flag) {}

        public List<?> lanesList() {
            return laneList;
        }

        public StubNode laneParameter() {
            return param;
        }

        public String paramName() {
            return name;
        }

        public double length() {
            return lengthVal;
        }

        public double spread() {
            return spreadVal;
        }

        public void setSpread(double s) {
            spreadVal = s;
        }

        public double min() {
            return minVal;
        }

        public double max() {
            return maxVal;
        }

        public StubNode mainLane() {
            return lane;
        }

        public StubNode clipTimeline() {
            return timeline;
        }

        public Runnable onNameRead;

        public String clipName() {
            if (onNameRead != null) onNameRead.run();
            return name;
        }

        public void rename(String next) {
            if (ignoreRename) return;
            name = next;
            if (onRename != null) onRename.run();
        }

        public boolean muted() {
            return false;
        }

        public void setMuted(boolean m) {}

        public void setStart(double s) {
            startVal = s;
        }

        public void setLength(double l) {
            lengthVal = l;
        }

        public void timelineInsert(StubNode e, boolean a, boolean b, StubNode ctx) {}

        public void timelineDelete(Collection<?> c) {}

        public static StubNode createClip(double s, double l) {
            return new StubNode();
        }

        public static StubNode createNote(double a, double b, double c) {
            return new StubNode();
        }

        public void addNote(StubNode n, int ch, int k, StubNode sel) {}

        public StubNode noteTimeline() {
            return this;
        }

        public List<?> rows() {
            return List.of();
        }

        public int rowChannel() {
            return 0;
        }

        public int rowKey() {
            return 60;
        }

        public double velocity() {
            return 1.0;
        }

        public void copyFromLauncher(
                List<?> slots,
                StubNode anchor,
                double start,
                StubCopyMode mode,
                boolean flag,
                StubNode sel,
                StubNode task) {}

        public double arrangeLength() {
            return lengthVal;
        }

        public StubNode slotLane() {
            return lane;
        }

        public StubNode clipSlot() {
            return this;
        }

        public StubNode timing() {
            return this;
        }

        public StubNode playStart() {
            return this;
        }

        public StubNode playStop() {
            return this;
        }

        public StubNode loopRange() {
            return this;
        }

        public StubNode loopEnabled() {
            return this;
        }

        public StubNode position() {
            return this;
        }

        public StubNode duration() {
            return this;
        }

        public double floatGet() {
            return 0.0;
        }

        public boolean boolGet() {
            return false;
        }

        public StubNode copyEvent() {
            return new StubNode();
        }

        public void makeUnique() {
            if (onMakeUnique != null) onMakeUnique.run();
        }

        public StubNode pattern() {
            return pat;
        }

        public StubNode patternUsers() {
            return this;
        }

        public int userCount() {
            return userCountVal;
        }

        public StubNode grid() {
            return gridObj;
        }

        public Stream<?> modules() {
            return moduleList.stream();
        }

        public UUID moduleId() {
            return uuid;
        }

        public String moduleKey() {
            return name;
        }

        public int x() {
            return 1;
        }

        public int y() {
            return 2;
        }

        public StubNode descriptor() {
            return descObj;
        }

        public UUID typeId() {
            return typeUuid;
        }

        public Stream<?> inputs() {
            return Stream.empty();
        }

        public Stream<?> outputs() {
            return Stream.empty();
        }

        public StubNode moduleGraph() {
            return graphOwner;
        }

        public StubNode inputSource() {
            return null;
        }

        public String inputKey() {
            return "";
        }

        public String outputKey() {
            return "";
        }

        public String path() {
            return "/grid";
        }

        public StubNode project() {
            return project;
        }

        public boolean falseFlag() {
            return false;
        }

        public static StubNode undoOf(StubNode model) {
            return model;
        }

        public StubNode lock() {
            return this;
        }

        public StubNode lockOwner() {
            return null;
        }

        public StubNode innerChains() {
            return inner;
        }

        public StubNode chainDevices() {
            return this;
        }

        public List<?> items() {
            return List.of();
        }

        public List<?> listedChains() {
            return List.of();
        }

        public Stream<?> descendants = Stream.empty();

        public static Stream<?> descendants(StubNode n, Class<?> c, String s) {
            return n.descendants;
        }

        public StubChannel channel() {
            return null;
        }

        public StubTrackKind trackKind() {
            return StubTrackKind.INSTRUMENT;
        }

        public void setBus(StubNode bus) {}

        public void clearBus() {}

        public boolean accepts(Object bus) {
            return true;
        }

        public EnumSet<StubSourceGroup> kinds() {
            return EnumSet.noneOf(StubSourceGroup.class);
        }

        public StubNode nameProp() {
            return this;
        }

        public StubNode indexProp() {
            return this;
        }

        public Object propGet() {
            return name;
        }

        public StubNode typeProp() {
            return this;
        }

        public String enumId() {
            return "audio_to_audio";
        }

        public StubNode enabledParam() {
            return this;
        }

        public String[] paramIds() {
            return new String[0];
        }

        public StubNode param(String id) {
            return null;
        }

        public double readDouble() {
            return 0.0;
        }

        public void writeDouble(double v) {}

        public boolean writable() {
            return true;
        }

        public String display() {
            return "";
        }

        public StubNode document() {
            return this;
        }

        public void deleteObjects(Collection<?> items) {}

        public boolean insertFile(File file, StubNode mods, StubNode task) {
            return true;
        }

        public boolean doInsert(StubNode payload, StubNode mods, StubNode listener) {
            return true;
        }

        public StubNode withModifier(StubNode kind, boolean flag) {
            return this;
        }

        public static StubNode devicesPayloadOf(List<?> list) {
            return new StubNode();
        }

        public static StubNode reader() {
            return new StubNode();
        }

        public List<?> pluginsById(int id) {
            return List.of();
        }

        public List<?> pluginsByStr(String id) {
            return List.of();
        }

        public StubFile pluginFile() {
            return null;
        }

        public StubNode selectorParam() {
            return selParam;
        }

        public StubNode selectorIndexProp() {
            return idxProp;
        }

        public int intGet() {
            return intVal;
        }

        public void intSet(int v) {
            intVal = v;
        }

        public void addChain() {}

        public StubNode padByKey(int key) {
            return this;
        }

        public StubNode padChain() {
            return null;
        }

        public void createEmptyChain() {}

        public StubNode audioContent() {
            return content;
        }

        public List<?> audioLanes() {
            return audioLaneList;
        }

        public StubNode warpMap() {
            return warpMapObj;
        }

        public List<?> warpPointList() {
            return warpPoints;
        }

        public double sampleStartVal() {
            return sampleStartField;
        }

        public double sampleEndVal() {
            return sampleEndField;
        }

        public StubNode selectionsObj() {
            return selectionsObjVal == null ? this : selectionsObjVal;
        }

        public StubNode arrangerObj() {
            return this;
        }

        public StubNode objectsObj() {
            return this;
        }

        public StubNode timeObj() {
            return this;
        }

        public StubNode tracksSelectionObj() {
            return tracksSelObj == null ? this : tracksSelObj;
        }

        public List<?> selectedItems() {
            return selectionList;
        }

        public void setSelection(Collection<?> items) {
            selectionList = new ArrayList<>(items);
        }

        public void setTimeRange(double from, double to) {}

        public double timeFrom() {
            return 0.0;
        }

        public double timeTo() {
            return 0.0;
        }

        public StubNode selectionDescriptor() {
            return this;
        }

        public Object invokeCommand(StubNode sel, int command, List<?> args) {
            if (sel.onCommand != null) sel.onCommand.run();
            return null;
        }

        public void ungroupNow() {}

        public static StubNode createStretchOp(List<?> clips, StubNode sel, StubNode handler) {
            StubNode op = new StubNode();
            op.stretchClips = clips;
            return op;
        }

        public void setStretchTempo(double tempo) {
            stretchTempo = tempo;
        }

        public void setStretchKeepEnd(boolean keepEnd) {}

        public void performStretch() {
            if (stretchClips == null) return;
            for (Object clipObj : stretchClips) {
                StubNode c = (StubNode) clipObj;
                if (c.content == null) continue;
                for (Object laneObj : c.content.audioLaneList) {
                    for (Object evObj : ((StubNode) laneObj).eventList) {
                        StubNode ev = (StubNode) evObj;
                        double span = Math.abs(ev.sampleEndField - ev.sampleStartField);
                        ev.lengthVal = stretchTempo * span / 60.0;
                    }
                }
            }
        }

        public List<?> rootTracks() {
            return rootTrackList;
        }

        public static StubNode slicerOf(StubSliceMode mode, double sensitivity) {
            return new StubNode();
        }

        public List<?> splitSlices(StubNode source) {
            return List.of();
        }

        public void createSliceDest(List<?> cut, int max) {}

        public StubNode atomContents() {
            return this;
        }

        public StubNode findAtom(String id) {
            return this;
        }

        public StubNode resComp() {
            return this;
        }

        public StubNode resVal() {
            return this;
        }

        public void createEmpty() {}

        public void setFloat(double v) {}

        public StubNode mediaFile() {
            return this;
        }

        public static StubDevice createSampler(StubNode media, double start, double end, boolean track) {
            StubDevice s = new StubDevice();
            s.name = "Sampler";
            return s;
        }

        public static void sliceSampler(StubDevice device) {}

        public StubNode createTrack(StubTrackKind kind) {
            StubNode t = new StubNode();
            t.uuid = UUID.randomUUID();
            return t;
        }

        public void addTrack(StubNode track) {
            rootTrackList.add(track);
        }

        public StubNode deviceListObj() {
            return this;
        }

        public void insertDevice(StubDevice device, int index, boolean flag, StubNode task) {}

        public int sliceKey(StubNode item) {
            return 36;
        }

        public void placeClip(StubNode clip, StubNode track) {}
    }
}
