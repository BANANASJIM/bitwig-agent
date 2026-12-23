package dev.bitwigagent.project;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** The MIDI file parser on bytes written here; MidiExportModuleTest reads files the JDK's writer made. */
public final class MidiFileReadbackTest {
    private static final String END = "00 FF 2F 00";

    @TempDir
    Path folder;

    @Test
    void readsNamesTempoAndNotesUnderRunningStatus() throws Exception {
        JsonObject read = read(
                header(1, 2, "01 E0"),
                track("00 FF 03 04 4D 61 69 6E 00 FF 51 03 07 A1 20 00 FF 51 03 0F 42 40 " + END),
                chunk("junk", "01 02 03"),
                // Note on, running-status note on, note on with velocity 0, program change, pressure, sysex, note off.
                track("00 90 3C 64 81 00 40 64 00 3C 00 00 C0 05 00 D0 10 00 F0 02 01 F7 00 80 40 00 " + END));
        assertEquals(
                "{\"midiType\":1,\"ticksPerBeat\":480,\"tracks\":[{\"name\":\"Main\",\"notes\":0},"
                        + "{\"name\":null,\"notes\":2}],\"notes\":2,\"tempo\":120.0}",
                read.toString());
    }

    @Test
    void anSmpteDivisionGivesItsTicksPerFrame() throws Exception {
        assertEquals(
                40, read(header(0, 1, "E7 28"), track(END)).get("ticksPerBeat").getAsInt());
    }

    @Test
    void aMalformedFileIsAnIoError() {
        for (byte[][] file : new byte[][][] {
            {bytes("00 01 02 03 00 00 00 06")},
            {bytes("4D 54 68 64 00 00 00 02 00 01")},
            {header(1, 2, "01 E0"), track(END)},
            {header(1, 1, "01 E0"), track("00 3C 64")},
            {header(1, 1, "01 E0"), track("00 90 3C")},
            {header(1, 1, "01 E0"), track("FF FF FF FF 00")},
            {header(1, 1, "01 E0"), track("00 FF 03 40 41")},
            {header(1, 1, "01 E0"), bytes("4D 54 72 6B 7F 00 00 00 00")},
        }) assertThrows(IOException.class, () -> read(file));
    }

    private JsonObject read(byte[]... parts) throws IOException {
        ByteArrayOutputStream all = new ByteArrayOutputStream();
        for (byte[] part : parts) all.write(part);
        File file = Files.write(folder.resolve("test.mid"), all.toByteArray()).toFile();
        return MidiFileReadback.read(file);
    }

    private static byte[] header(int type, int tracks, String division) {
        return chunk("MThd", String.format("00 %02X 00 %02X %s", type, tracks, division));
    }

    private static byte[] track(String events) {
        return chunk("MTrk", events);
    }

    private static byte[] chunk(String kind, String content) {
        byte[] data = bytes(content), out = new byte[data.length + 8];
        System.arraycopy(kind.getBytes(StandardCharsets.US_ASCII), 0, out, 0, 4);
        out[7] = (byte) data.length;
        System.arraycopy(data, 0, out, 8, data.length);
        return out;
    }

    private static byte[] bytes(String hex) {
        String[] parts = hex.split(" ");
        byte[] out = new byte[parts.length];
        for (int i = 0; i < parts.length; i++) out[i] = (byte) Integer.parseInt(parts[i], 16);
        return out;
    }
}
