package dev.bitwigagent;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.device.ChainExamples;
import dev.bitwigagent.device.DeviceChainModuleTest;
import dev.bitwigagent.device.PresetSaveModuleTest;
import dev.bitwigagent.device.SamplerModuleTest;
import dev.bitwigagent.launcher.ClipCommands;
import dev.bitwigagent.launcher.LauncherFake;
import dev.bitwigagent.mix.TrackReshapeModuleTest;
import dev.bitwigagent.project.FakeKeySignature;
import dev.bitwigagent.project.MidiExportModuleTest;
import dev.bitwigagent.routing.FakeRoutingPort;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;
import org.junit.jupiter.api.Test;

/**
 * The result contract on the fixture layer: an applied example of every host write, run on the simulated host,
 * satisfies the leaf rule (every applied leaf names its verification). A new write fails here until it gets an
 * example or is listed as missing one.
 */
final class ResultContractTest {
    /** One write on the fixture that applies, after {@code setup} prepares the simulated host. */
    private static final class Example {
        final Function<TestServices, HostModule> module;
        final Consumer<HostFixture> setup;
        final String params;

        Example(Function<TestServices, HostModule> module, String params) {
            this(module, f -> {}, params);
        }

        Example(Function<TestServices, HostModule> module, Consumer<HostFixture> setup, String params) {
            this.module = module;
            this.setup = setup;
            this.params = params;
        }
    }

    private static final String TRACK_B = "\"target\":" + HostFixture.track(HostFixture.B);

    private static final Function<TestServices, HostModule> LIFECYCLE = s -> s.trackLifecycle(s.sharedMix(), null);

    private static final Map<String, Example> EXAMPLES = Map.ofEntries(
            Map.entry("transport.set", new Example(TestServices::transportModule, "{\"tempo\":133}")),
            Map.entry(
                    "project.key.set",
                    new Example(s -> s.keySignature(new FakeKeySignature()), "{\"root\":\"D\",\"scale\":\"Minor\"}")),
            Map.entry(
                    "tracks.set",
                    new Example(TestServices::mix, "{" + TRACK_B + ",\"name\":\"Renamed\",\"mute\":true}")),
            Map.entry("tracks.select", new Example(TestServices::mix, "{" + TRACK_B + "}")),
            Map.entry(
                    "tracks.sends.set",
                    new Example(
                            TestServices::mix,
                            ResultContractTest::sendable,
                            "{\"target\":" + Refs.send(HostFixture.track(HostFixture.A), 0, "Reverb")
                                    + ",\"enabled\":false,\"mode\":\"PRE\"}")),
            Map.entry(
                    "tracks.insert",
                    new Example(
                            LIFECYCLE,
                            f -> f.create = factory -> f.addTrack(2, HostFixture.C, "Audio"),
                            "{\"type\":\"audio\",\"name\":\"Created\"}")),
            Map.entry(
                    "tracks.delete",
                    new Example(
                            LIFECYCLE,
                            f -> f.delete = slot -> f.removeTrack(slot, 1),
                            "{\"target\":" + HostFixture.track(HostFixture.B) + "}")),
            Map.entry(
                    "tracks.duplicate",
                    new Example(
                            LIFECYCLE,
                            ResultContractTest::duplicable,
                            "{\"target\":" + HostFixture.track(HostFixture.B) + "}")),
            Map.entry(
                    "tracks.routing.set",
                    new Example(
                            s -> s.routing(HostFixture.SPECS, routing(false)),
                            "{\"target\":" + HostFixture.track(HostFixture.A) + ",\"input\":"
                                    + FakeRoutingPort.BUS.json() + "}")),
            Map.entry(
                    "devices.sidechain.set",
                    new Example(
                            s -> s.routing(HostFixture.SPECS, routing(true)),
                            ResultContractTest::compressor,
                            "{\"target\":{\"kind\":\"sidechain\",\"device\":"
                                    + Refs.device(HostFixture.track(HostFixture.A), 0, "Compressor")
                                    + ",\"index\":0,\"id\":\"SIDECHAIN\"},\"source\":{\"kind\":\"pre_fader\",\"track\":"
                                    + HostFixture.track(HostFixture.B) + "}}")));

    /** The routing fake, running its native work at once; with the sidechain component when asked. */
    private static FakeRoutingPort routing(boolean component) {
        FakeRoutingPort port = new FakeRoutingPort();
        port.inline = true;
        port.component = component;
        return port;
    }

    /** Track A's first device is an observed Compressor. */
    private static void compressor(HostFixture f) {
        FakeHost devices = f.tracks[0].child("createDeviceBank"), device = devices.item(0);
        device.child("exists").emit(true);
        device.child("name").emit("Compressor");
        device.child("position").emit(0);
        device.child("deviceType").emit("AudioEffect");
        devices.child("itemCount").emit(1);
    }

    /** Applied examples that need a fixture of their own domain (the simulated native document of chains). */
    private static final Map<String, Supplier<JsonObject>> DOMAIN_EXAMPLES = Map.ofEntries(
            Map.entry("chains.set", ChainExamples::set),
            Map.entry("chains.insert", ChainExamples::insert),
            Map.entry("devices.duplicate", DeviceChainModuleTest::duplicateExample),
            Map.entry("devices.replace", DeviceChainModuleTest::replaceExample),
            Map.entry("export.midi", MidiExportModuleTest::example),
            Map.entry("arranger.selection.set", dev.bitwigagent.arranger.ArrangerSelectionTest::example),
            Map.entry("presets.save", PresetSaveModuleTest::example),
            Map.entry(
                    "devices.sampler.slices.insert", () -> SamplerModuleTest.example("devices.sampler.slices.insert")),
            Map.entry("devices.sampler.slices.move", () -> SamplerModuleTest.example("devices.sampler.slices.move")),
            Map.entry(
                    "devices.sampler.slices.delete", () -> SamplerModuleTest.example("devices.sampler.slices.delete")),
            Map.entry("devices.sampler.slicing.set", () -> SamplerModuleTest.example("devices.sampler.slicing.set")),
            Map.entry("devices.sampler.load", () -> SamplerModuleTest.example("devices.sampler.load")),
            Map.entry("devices.sampler.zones.set", () -> SamplerModuleTest.example("devices.sampler.zones.set")),
            Map.entry("devices.sampler.set", () -> SamplerModuleTest.example("devices.sampler.set")),
            Map.entry("tracks.convert", TrackReshapeModuleTest::convertExample),
            Map.entry("tracks.ungroup", TrackReshapeModuleTest::ungroupExample),
            Map.entry("arranger.time", dev.bitwigagent.arranger.ArrangerTimeTest::example),
            Map.entry("dialog.answer", dev.bitwigagent.actions.DialogModuleTest::example));

    /**
     * Host writes with no fixture example here yet, to fill: each is still held to the leaf rule wherever a module
     * test completes one (HostOperation asserts it under -ea), but nothing here proves an applied example exists.
     */
    private static final Set<String> MISSING = Set.of(
            "ack",
            "actions.invoke",
            "automation.clips.insert",
            "automation.points.set",
            "clips.copy",
            "clips.delete",
            "clips.import",
            "clips.launch",
            "clips.move",
            "clips.set",
            "devices.delete",
            "devices.insert",
            "devices.move",
            "devices.remote.define",
            "devices.remote.delete",
            "devices.select",
            "devices.set",
            "export.audio",
            "grid.connections.set",
            "grid.modules.delete",
            "grid.modules.insert",
            "grid.modules.replace",
            "grid.modules.move",
            "grid.modules.set",
            "grid.parameters.set",
            "grid.voicing.set",
            "markers.delete",
            "markers.insert",
            "markers.set",
            "modulators.delete",
            "modulators.insert",
            "modulators.map",
            "modulators.steps.set",
            "modulators.unmap",
            "notes.get",
            "parameters.set",
            "project.activateEngine",
            "project.open",
            "project.save",
            "project.saveAs",
            "scenes.delete",
            "scenes.duplicate",
            "scenes.insert",
            "scenes.launch",
            "scenes.set",
            "tracks.bounce",
            "tracks.group");

    /**
     * Launcher note writes, run on the launcher fixture with the native note binding: params name the clip at scene 0
     * (an existing clip named Riff for notes.set, an empty slot for clips.insert).
     */
    private static final Map<String, Function<LauncherFake, JsonObject>> LAUNCHER = Map.of(
            "notes.set",
                    f -> HostFixture.json("{\"target\":" + f.clip(0)
                            + ",\"notes\":[{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1}]}"),
            "clips.record",
                    f -> {
                        f.armed = true;
                        return HostFixture.json("{\"target\":" + f.slot(0) + "}");
                    },
            "clips.insert",
                    f -> HostFixture.json("{\"to\":" + f.slot(0) + ",\"loop\":{\"length\":4},\"name\":\"Riff\","
                            + "\"notes\":[{\"beat\":0,\"pitch\":60,\"velocity\":90,\"duration\":1}]}"),
            "clips.slice",
                    f -> {
                        f.slots[0].content = true;
                        f.slots[0].name = "Loop";
                        return HostFixture.json("{\"target\":" + f.clip(0) + ",\"to\":\"slicedSampler\"}");
                    },
            "clips.consolidate",
                    f -> {
                        f.arranger.add(8, 4, "Verse");
                        f.arranger.add(12, 4, "Chorus");
                        return HostFixture.json("{\"targets\":[" + Refs.arrangerClip(f.track(), 8, "Verse") + ","
                                + Refs.arrangerClip(f.track(), 12, "Chorus") + "]}");
                    });

    /** Track B duplicates into a new audio track C right after it. */
    private static void duplicable(HostFixture f) {
        f.tracks[1].on("duplicate", args -> {
            f.mutation();
            f.addTrack(2, HostFixture.C, "Audio");
            return null;
        });
    }

    /** Track A's first send feeds the effect track Reverb and reads its enabled state back. */
    private static void sendable(HostFixture f) {
        f.addTrack(2, HostFixture.C, "Effect");
        f.tracks[2].child("name").data = "Reverb";
        f.tracks[0].child("sendBank").item(0).child("isEnabled").data = true;
    }

    /** Clip content edits and playback on the launcher fixture ("Riff" in scene 0), each an applied example. */
    private static final Map<String, Function<LauncherFake, String>> CLIP_EXAMPLES = Map.of(
            "launcher.stop", f -> "{\"target\":" + f.track() + "}",
            "launcher.returnToArrangement", f -> "{\"target\":\"all\"}",
            "clips.transpose", f -> "{\"target\":" + f.clip(0) + ",\"semitones\":2}",
            "clips.quantize", f -> "{\"target\":" + f.clip(0) + ",\"amount\":1}",
            "clips.transform", f -> "{\"targets\":[" + f.clip(0) + "],\"op\":\"doubleContent\"}",
            "clips.fades.set",
                    f -> "{\"target\":" + Refs.arrangerClip(f.track(), 8, "Verse") + ",\"out\":{\"length\":1}}",
            "clips.pitch", f -> "{\"target\":" + f.clip(0) + ",\"semitones\":-12}",
            "clips.split",
                    f -> {
                        f.arranger.add(8, 8, "Verse");
                        return "{\"target\":" + Refs.arrangerClip(f.track(), 8, "Verse") + ",\"at\":[12]}";
                    },
            "clips.duplicate",
                    f -> {
                        f.onAction = id -> {
                            f.slots[1].name = "Riff";
                            f.observeContent(1, true);
                        };
                        return "{\"target\":" + f.clip(0) + "}";
                    },
            "clips.gain",
                    f -> {
                        f.commands.kind = ClipCommands.Kind.AUDIO;
                        return "{\"target\":" + f.clip(0) + ",\"deltaDb\":-2}";
                    });

    /** Bitwig clip commands with nothing to read back on the launcher fixture's audio clip: each answers sent. */
    private static final Map<String, Function<LauncherFake, String>> CLIP_SENT =
            Map.of("clips.stretch", f -> "{\"target\":" + f.clip(0) + ",\"tempo\":\"detected\"}");

    private static JsonObject run(String method, Example example) {
        HostFixture f = new HostFixture();
        example.setup.accept(f);
        HostOperation op = f.submit(example.module.apply(f.services), method, HostFixture.json(example.params));
        while (!op.result.isDone()) {
            assertFalse(f.tasks.isEmpty(), method + " waits with nothing scheduled");
            f.next();
        }
        return op.result.join();
    }

    private static boolean applies(JsonElement node) {
        if (node.isJsonArray()) {
            for (JsonElement child : node.getAsJsonArray()) if (applies(child)) return true;
            return false;
        }
        if (!node.isJsonObject()) return false;
        JsonObject object = node.getAsJsonObject();
        if (object.has("outcome") && object.get("outcome").getAsString().equals("applied")) return true;
        for (JsonElement child : object.asMap().values()) if (applies(child)) return true;
        return false;
    }

    @Test
    void everyHostWriteHasAnExampleOrIsListedAsMissingOne() {
        Set<String> writes = new TreeSet<>();
        for (String method : HostFixture.SPECS.methods())
            if (!HostFixture.SPECS.get(method).readOnly) writes.add(method);
        Set<String> listed = new TreeSet<>(EXAMPLES.keySet());
        listed.addAll(LAUNCHER.keySet());
        listed.addAll(DOMAIN_EXAMPLES.keySet());
        listed.addAll(CLIP_EXAMPLES.keySet());
        listed.addAll(CLIP_SENT.keySet());
        listed.addAll(MISSING);
        assertEquals(writes, listed);
        assertEquals(
                EXAMPLES.size()
                        + LAUNCHER.size()
                        + CLIP_EXAMPLES.size()
                        + CLIP_SENT.size()
                        + DOMAIN_EXAMPLES.size()
                        + MISSING.size(),
                listed.size(),
                "each write is listed once");
    }

    @Test
    void everyAppliedExampleNamesItsVerificationOnEveryAppliedLeaf() {
        for (Map.Entry<String, Example> example : EXAMPLES.entrySet()) {
            JsonObject result = run(example.getKey(), example.getValue());
            assertTrue(applies(result), example.getKey() + " example does not apply: " + result);
            assertTrue(Results.leafRuleHolds(result), example.getKey() + ": " + result);
        }
        for (Map.Entry<String, Function<LauncherFake, JsonObject>> example : LAUNCHER.entrySet()) {
            LauncherFake f = LauncherFake.withNativeNotes();
            if (example.getKey().equals("notes.set")) {
                f.slots[0].content = true;
                f.slots[0].name = "Riff";
            }
            JsonObject result = f.call(example.getKey(), example.getValue().apply(f));
            assertTrue(applies(result), example.getKey() + " example does not apply: " + result);
            assertTrue(Results.leafRuleHolds(result), example.getKey() + ": " + result);
        }
        for (Map.Entry<String, Supplier<JsonObject>> example : DOMAIN_EXAMPLES.entrySet()) {
            JsonObject result = example.getValue().get();
            assertTrue(applies(result), example.getKey() + " example does not apply: " + result);
            assertTrue(Results.leafRuleHolds(result), example.getKey() + ": " + result);
        }
    }

    @Test
    void everyClipContentEditNamesItsVerificationOnEveryAppliedLeaf() {
        for (Map.Entry<String, Function<LauncherFake, String>> example : CLIP_EXAMPLES.entrySet()) {
            LauncherFake f = LauncherFake.riff();
            JsonObject result =
                    f.call(example.getKey(), HostFixture.json(example.getValue().apply(f)));
            assertTrue(applies(result), example.getKey() + " example does not apply: " + result);
            assertTrue(Results.leafRuleHolds(result), example.getKey() + ": " + result);
        }
        for (Map.Entry<String, Function<LauncherFake, String>> sent : CLIP_SENT.entrySet()) {
            LauncherFake f = LauncherFake.riff();
            f.commands.kind = ClipCommands.Kind.AUDIO;
            JsonObject result =
                    f.call(sent.getKey(), HostFixture.json(sent.getValue().apply(f)));
            assertEquals("sent", result.get("outcome").getAsString(), sent.getKey());
            assertFalse(result.has("verification"), sent.getKey());
        }
    }
}
