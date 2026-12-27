package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.*;
import static dev.bitwigagent.device.DeviceFixture.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.FileJobsTest;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Host-free presets.save on the simulated Save Preset calls; not native acceptance. */
public final class PresetSaveModuleTest {
    @TempDir
    Path folder;

    private final DeviceFixture f = chain("Polymer", "Rack");
    private final DeviceFixture.Rack rack = f.rack(1);
    private final FakePresetSave job = new FakePresetSave();
    private final PresetSaveModule module = f.services.presetSave(job);

    PresetSaveModuleTest() {
        rack.layer(0, LAYER_A, "Pad", "Delay");
    }

    private HostOperation run(JsonObject params) {
        return f.finishOrError(f.submit(module, "presets.save", params));
    }

    private JsonObject save(JsonObject target, Path file, Object... more) {
        JsonObject params = params(more);
        params.add("target", target);
        params.addProperty("path", file.toString());
        return params;
    }

    /** An applied example for the result contract. */
    public static JsonObject example() {
        PresetSaveModuleTest test = new PresetSaveModuleTest();
        try {
            test.folder = Files.createTempDirectory("bwa-preset");
            Path file = test.folder.resolve("Night Pad.bwpreset");
            JsonObject result = test.run(test.save(test.f.device(0, "Polymer"), file))
                    .result
                    .join();
            Files.delete(file);
            Files.delete(test.folder);
            return result;
        } catch (IOException error) {
            throw new IllegalStateException(error);
        }
    }

    @Test
    void savesTheDeviceWithItsMetadataInANewFolder() {
        Path file = folder.resolve("Presets/Polymer/Night Pad.bwpreset");
        JsonObject params = save(
                f.device(0, "Polymer"),
                file,
                "category",
                "Pad",
                "description",
                "Slow and dark",
                "tags",
                " Warm  dark warm");
        JsonObject result = assertOutcome("applied", run(params));
        assertEquals("file_readback", result.get("verification").getAsString());
        assertEquals(file.toString(), result.get("file").getAsString());
        assertEquals("Night Pad", result.get("name").getAsString(), "the preset is named after its file");
        assertEquals(file.toFile().length(), result.get("bytes").getAsLong());
        assertEquals(f.device(0, "Polymer"), result.getAsJsonObject("ref"));
        assertEquals("fake", result.get("nativeVersion").getAsString(), "the answering host is named");
        assertEquals("Polymer", job.last.device.name, "the targeted device's document was saved");
        assertEquals("Night Pad", job.last.fields.get(PresetSaveModule.Field.NAME));
        assertEquals(FakePresetSave.DEFAULT_CREATOR, job.last.fields.get(PresetSaveModule.Field.CREATOR));
        assertEquals("Pad", job.last.fields.get(PresetSaveModule.Field.CATEGORY));
        assertEquals("dark warm", job.last.fields.get(PresetSaveModule.Field.TAGS), "the dialog's tag form");
        assertEquals("Slow and dark", job.last.fields.get(PresetSaveModule.Field.COMMENT));
        assertEquals(1, job.saves);
    }

    @Test
    void omittedFieldsKeepWhatTheDevicesPresetNames() {
        job.existingCreator = "Someone";
        assertOutcome("applied", run(save(f.device(0, "Polymer"), folder.resolve("Kept.bwpreset"))));
        assertEquals("Someone", job.last.fields.get(PresetSaveModule.Field.CREATOR));
        assertFalse(job.last.fields.containsKey(PresetSaveModule.Field.CATEGORY));
        assertFalse(job.last.fields.containsKey(PresetSaveModule.Field.TAGS));
        assertFalse(job.last.fields.containsKey(PresetSaveModule.Field.COMMENT));
        assertOutcome("applied", run(save(f.device(0, "Polymer"), folder.resolve("Mine.bwpreset"), "creator", "Me")));
        assertEquals("Me", job.last.fields.get(PresetSaveModule.Field.CREATOR), "a given creator wins");
    }

    @Test
    void savesADeviceInsideAChain() {
        JsonObject result = assertOutcome("applied", run(save(rack.deviceRef(0, 0), folder.resolve("Delay.bwpreset"))));
        assertEquals("Delay", job.last.device.name);
        assertEquals(rack.deviceRef(0, 0), result.getAsJsonObject("ref"));
    }

    @Test
    void anExistingPathIsRefusedBeforeDispatch() throws IOException {
        Path file = Files.writeString(folder.resolve("Taken.bwpreset"), "keep");
        assertRpcError("target_exists", run(save(f.device(0, "Polymer"), file)));
        assertEquals("keep", Files.readString(file), "the file is untouched");
        assertNull(job.last, "refused before the device's preset document is taken");
        assertEquals(0, job.saves);
    }

    @Test
    void aReadOnlyFolderIsRefusedBeforeDispatch() {
        Assumptions.assumeFalse(
                System.getProperty("os.name", "").toLowerCase(Locale.ROOT).contains("win"),
                "Windows directory read-only attribute does not block creating child files");
        Path locked = folder.resolve("locked");
        assertTrue(locked.toFile().mkdir() && locked.toFile().setWritable(false));
        assertRpcError("invalid_target", run(save(f.device(0, "Polymer"), locked.resolve("sub/New.bwpreset"))));
        assertEquals(0, job.saves);
        assertTrue(locked.toFile().setWritable(true));
    }

    @Test
    void aDanglingSymlinkParentIsRefusedBeforeDispatch() throws IOException {
        Path broken = folder.resolve("broken_link");
        Assumptions.assumeTrue(FileJobsTest.symlink(broken, folder.resolve("missing")), "symlinks unavailable");
        assertRpcError("invalid_target", run(save(f.device(0, "Polymer"), broken.resolve("Pad.bwpreset"))));
        assertRpcError("invalid_target", run(save(f.device(0, "Polymer"), broken.resolve("sub/Pad.bwpreset"))));
        assertEquals(0, job.saves);
    }

    @Test
    void anotherDeviceAtThePositionIsRefused() {
        assertRpcError("target_changed", run(save(f.device(0, "Polymer 2"), folder.resolve("New.bwpreset"))));
        assertEquals(0, job.saves);
    }

    @Test
    void aJobThatEndsWithoutAFileIsUnknownAndNamesBitwigsDialog() {
        job.endsWithoutFile = true;
        JsonObject result =
                assertUnknown("job_failed", run(save(f.device(0, "Polymer"), folder.resolve("X.bwpreset"))));
        assertTrue(result.get("next").getAsString().contains("OK"), "the dialog to close is named: " + result);
        assertFalse(result.has("bytes"), "no file, no size: " + result);
        neverResend(result);
        assertEquals(1, job.saves, "saved once, never retried");
    }

    @Test
    void aHeaderThatDoesNotParseIsUnknown() {
        job.brokenHeader = true;
        JsonObject result =
                assertUnknown("readback_mismatch", run(save(f.device(0, "Polymer"), folder.resolve("Odd.bwpreset"))));
        assertTrue(result.has("bytes"), "the written file is described: " + result);
        neverResend(result);
    }

    @Test
    void aHeaderWithoutTheWrittenMetadataIsUnknown() {
        job.dropCategory = true;
        JsonObject result = assertUnknown(
                "readback_mismatch",
                run(save(f.device(0, "Polymer"), folder.resolve("Odd.bwpreset"), "category", "Pad")));
        assertTrue(result.get("message").getAsString().contains("preset_category"), result.toString());
    }

    @Test
    void aJobThatNeverEndsIsUnknownAtTheDeadline() {
        job.neverEnds = true;
        Path file = folder.resolve("Slow.bwpreset");
        HostOperation op = f.finishOrError(
                f.submit(module, "presets.save", save(f.device(0, "Polymer"), file), f.host.tasks.after(500)));
        JsonObject result = assertUnknown("deadline", op);
        assertEquals(file.toString(), result.get("file").getAsString());
        assertTrue(result.has("bytes"), "the file as it is now is described: " + result);
        neverResend(result);
    }

    private static void neverResend(JsonObject result) {
        String next = result.get("next").getAsString().toLowerCase(Locale.ROOT);
        assertTrue(next.contains("never retry") && !next.contains("resend") && !next.contains("try again"), next);
    }

    @Test
    void validationIsStrict() {
        JsonObject target = Refs.device(f.trackRef, 0, "Polymer");
        for (String bad : new String[] {
            "relative/A.bwpreset", "/p/A.txt", "/p/.bwpreset", "/p/../A.bwpreset", TestPaths.absolute("/")
        }) assertInvalidParams(() -> module.validate("presets.save", params("target", target, "path", bad)));
        assertInvalidParams(() -> module.validate(
                "presets.save", save(target, Path.of(TestPaths.absolute("/p/A.bwpreset")), "tags", " \t ")));
        JsonObject extra = save(target, Path.of(TestPaths.absolute("/p/A.bwpreset")), "overwrite", true);
        assertInvalidParams(() -> module.validate("presets.save", extra));
        module.validate("presets.save", save(target, Path.of(TestPaths.absolute("/p/A.BWPRESET"))));
    }

    @Test
    void anUngatedHostIsUnavailable() {
        PresetSaveModule ungated = f.services.presetSave(null);
        Path file = folder.resolve("A.bwpreset");
        assertRpcError(
                "host_mismatch",
                f.finishOrError(f.submit(ungated, "presets.save", save(f.device(0, "Polymer"), file))));
        assertFalse(Files.exists(file));
    }

    private PresetSaveModule.Access wrapped(
            java.util.function.Consumer<Runnable> exec, java.util.function.BooleanSupplier ended) {
        return new PresetSaveModule.Access() {
            @Override
            public void execute(Runnable work) {
                exec.accept(work);
            }

            @Override
            public Object document(Object device) {
                return job.document(device);
            }

            @Override
            public String creator(Object document) {
                return job.creator(document);
            }

            @Override
            public String defaultCreator() {
                return job.defaultCreator();
            }

            @Override
            public void set(Object document, PresetSaveModule.Field field, String value) {
                job.set(document, field, value);
            }

            @Override
            public void save(Object document, Path file) {
                job.save(document, file);
            }

            @Override
            public boolean ended(Object document) {
                return ended.getAsBoolean();
            }

            @Override
            public void provenance(JsonObject out) {
                job.provenance(out);
            }
        };
    }

    @Test
    void pollGatesOverlappingExecuteCallsAndMarshalsCheckFailures() {
        java.util.List<Runnable> deferred = new java.util.ArrayList<>();
        boolean[] throwOnEnded = {false};
        PresetSaveModule.Access gated = wrapped(deferred::add, () -> {
            if (throwOnEnded[0]) throw new IllegalStateException("ended check failed");
            return job.ended(job.last);
        });
        PresetSaveModule m = f.services.presetSave(gated);
        Path file = folder.resolve("Gated.bwpreset");
        HostOperation op = f.submit(m, "presets.save", save(f.device(0, "Polymer"), file));
        f.host.next();
        f.host.next();
        f.host.next();
        f.host.next();
        assertEquals(1, deferred.size());
        deferred.remove(0).run();
        f.host.next();
        assertEquals(1, deferred.size());
        throwOnEnded[0] = true;
        deferred.remove(0).run();
        f.finishOrError(op);
        assertUnknown("internal", op);

        PresetSaveModule.Access syncThrow = wrapped(
                work -> {
                    throw new IllegalStateException("queue unavailable");
                },
                () -> false);
        HostOperation failed = f.finishOrError(f.submit(
                f.services.presetSave(syncThrow),
                "presets.save",
                save(f.device(0, "Polymer"), folder.resolve("Sync.bwpreset"))));
        assertUnknown("internal", failed);

        java.util.List<Runnable> errDeferred = new java.util.ArrayList<>();
        PresetSaveModule.Access endedError = wrapped(errDeferred::add, () -> {
            throw new AssertionError("ended assertion error");
        });
        HostOperation opErr = f.submit(
                f.services.presetSave(endedError),
                "presets.save",
                save(f.device(0, "Polymer"), folder.resolve("Err.bwpreset")));
        f.host.next();
        f.host.next();
        assertEquals(1, errDeferred.size());
        errDeferred.remove(0).run();
        f.finishOrError(opErr);
        assertUnknown("internal", opErr);

        PresetSaveModule.Access syncErr = wrapped(
                work -> {
                    throw new AssertionError("queue assertion error");
                },
                () -> false);
        HostOperation failedErr = f.finishOrError(f.submit(
                f.services.presetSave(syncErr),
                "presets.save",
                save(f.device(0, "Polymer"), folder.resolve("SyncErr.bwpreset"))));
        assertUnknown("internal", failedErr);
    }
}
