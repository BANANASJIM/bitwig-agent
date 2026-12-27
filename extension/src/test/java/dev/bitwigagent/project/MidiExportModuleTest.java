package dev.bitwigagent.project;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.HostOperation;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Host-free export.midi on a simulated Export MIDI job; not native acceptance. */
public final class MidiExportModuleTest {
    @TempDir
    Path folder;

    private final HostFixture f = new HostFixture();
    private final FakeMidiExport job = new FakeMidiExport();
    private final MidiExportModule module = f.services.midiExport(job);

    private HostOperation run(Path path) {
        HostOperation op = f.submit(module, "export.midi", params(path.toString()));
        f.drain();
        return op;
    }

    private static JsonObject params(String path) {
        JsonObject params = new JsonObject();
        params.addProperty("path", path);
        return params;
    }

    /** An applied example for the result contract: two tracks with notes. */
    public static JsonObject example() {
        MidiExportModuleTest test = new MidiExportModuleTest();
        try {
            test.folder = Files.createTempDirectory("bwa-midi");
            test.job.tracks.put("Lead", 2);
            Path file = test.folder.resolve("Song.mid");
            JsonObject result = test.run(file).result.join();
            Files.delete(file);
            Files.delete(test.folder);
            return result;
        } catch (IOException error) {
            throw new IllegalStateException(error);
        }
    }

    @Test
    void writesTheFileAndReportsItsTracksAsRead() {
        job.tracks.put("Lead", 3);
        job.tracks.put("Bass", 2);
        job.tracks.put("Pad", 0);
        Path file = folder.resolve("Song.mid");
        JsonObject result = assertOutcome("applied", run(file));
        assertEquals("file_readback", result.get("verification").getAsString());
        assertEquals(file.toString(), result.get("file").getAsString());
        assertEquals(file.toFile().length(), result.get("bytes").getAsLong());
        assertEquals(1, result.get("midiType").getAsInt());
        assertEquals(960, result.get("ticksPerBeat").getAsInt());
        assertEquals(120.0, result.get("tempo").getAsDouble(), 1e-9);
        assertEquals(5, result.get("notes").getAsInt());
        JsonArray tracks = result.getAsJsonArray("tracks");
        assertEquals(3, tracks.size());
        assertEquals("Lead", tracks.get(0).getAsJsonObject().get("name").getAsString());
        assertEquals(3, tracks.get(0).getAsJsonObject().get("notes").getAsInt());
        assertEquals("Bass", tracks.get(1).getAsJsonObject().get("name").getAsString());
        assertEquals(2, tracks.get(1).getAsJsonObject().get("notes").getAsInt());
        assertEquals(0, tracks.get(2).getAsJsonObject().get("notes").getAsInt());
        assertFalse(result.has("warnings"), "notes were exported");
        assertEquals("fake", result.get("nativeVersion").getAsString(), "the answering host is named");
    }

    @Test
    void anArrangerWithoutNotesStillWritesAFileAndWarns() {
        job.tracks.put("Lead", 0);
        JsonObject result = assertOutcome("applied", run(folder.resolve("Empty.midi")));
        assertEquals(0, result.get("notes").getAsInt());
        assertTrue(
                result.getAsJsonArray("warnings").get(0).getAsString().contains("clips.copy"),
                "the warning names the fix for launcher clips: " + result);
    }

    @Test
    void anExistingPathIsRefusedBeforeDispatch() throws IOException {
        Path file = Files.writeString(folder.resolve("Taken.mid"), "keep");
        assertRpcError("target_exists", run(file));
        assertEquals("keep", Files.readString(file), "the file is untouched");
        assertEquals(0, job.dispatches);
    }

    @Test
    void aMissingFolderIsRefusedBeforeDispatch() {
        assertRpcError("invalid_target", run(folder.resolve("missing/Song.mid")));
        assertEquals(0, job.dispatches);
    }

    @Test
    void aJobThatEndsWithoutAFileIsUnknownAndNamesBitwigsDialog() {
        job.failWithoutFile = true;
        JsonObject result = assertUnknown("job_failed", run(folder.resolve("Song.mid")));
        assertTrue(result.get("next").getAsString().contains("OK"), "the dialog to close is named: " + result);
        neverResend(result);
        assertEquals(1, job.dispatches, "dispatched once, never retried");
    }

    @Test
    void aJobThatNeverCallsBackIsUnknownAtTheDeadline() {
        job.neverCallBack = true;
        Path file = folder.resolve("Song.mid");
        HostOperation op = f.submit(module, "export.midi", params(file.toString()), f.tasks.after(500));
        f.drain();
        JsonObject result = assertUnknown("deadline", op);
        assertEquals(file.toString(), result.get("file").getAsString());
        assertFalse(result.has("bytes"), "no file, no size: " + result);
        neverResend(result);
    }

    @Test
    void aFileThatIsNotMidiIsUnknown() {
        job.writeNonMidi = true;
        JsonObject result = assertUnknown("readback_mismatch", run(folder.resolve("Song.mid")));
        assertTrue(result.has("bytes"), "the written file is described: " + result);
        neverResend(result);
    }

    private static void neverResend(JsonObject result) {
        String next = result.get("next").getAsString().toLowerCase(java.util.Locale.ROOT);
        assertTrue(next.contains("never retry") && !next.contains("resend") && !next.contains("try again"), next);
    }

    @Test
    void validationIsStrict() {
        for (String bad :
                new String[] {"relative/Song.mid", "/p/Song.txt", "/p/Song", "/p/../Song.mid", TestPaths.absolute("/")})
            assertInvalidParams(() -> module.validate("export.midi", params(bad)));
        assertInvalidParams(() -> module.validate("export.midi", new JsonObject()));
        JsonObject extra = params(TestPaths.absolute("/p/Song.mid"));
        extra.addProperty("overwrite", true);
        assertInvalidParams(() -> module.validate("export.midi", extra));
        module.validate("export.midi", params(TestPaths.absolute("/p/Song.MID")));
    }

    @Test
    void anUngatedHostIsUnavailable() {
        MidiExportModule ungated = f.services.midiExport(null);
        HostOperation op = f.submit(
                ungated, "export.midi", params(folder.resolve("Song.mid").toString()));
        f.drain();
        assertRpcError("host_mismatch", op);
        assertFalse(Files.exists(folder.resolve("Song.mid")));
    }
}
