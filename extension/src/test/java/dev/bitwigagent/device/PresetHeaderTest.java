package dev.bitwigagent.device;

import static org.junit.jupiter.api.Assertions.*;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Arrays;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** The plain preset header reader on synthetic files; the real layout is the one FakePresetSave writes. */
final class PresetHeaderTest {
    @TempDir
    Path folder;

    @Test
    void onlyAHeaderThatParsesToItsEndIsRead() throws IOException {
        Path whole = folder.resolve("whole.bwpreset");
        FakePresetSave job = new FakePresetSave();
        Object document = job.document(FakeChains.device("Polymer"));
        job.set(document, PresetSaveModule.Field.CATEGORY, "Pad");
        job.save(document, whole);
        assertEquals("Pad", PresetHeader.read(whole).get("preset_category"));
        byte[] bytes = Files.readAllBytes(whole);
        Path cut = Files.write(folder.resolve("cut.bwpreset"), Arrays.copyOf(bytes, bytes.length / 4));
        assertNull(PresetHeader.read(cut), "a truncated block");
        Path plain = Files.write(folder.resolve("plain.bwpreset"), "BtWg no block".getBytes(StandardCharsets.US_ASCII));
        assertNull(PresetHeader.read(plain), "no meta block");
        assertNull(PresetHeader.read(folder), "not a readable file");
    }
}
