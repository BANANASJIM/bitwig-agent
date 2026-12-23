package dev.bitwigagent.project;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.io.File;
import java.io.IOException;
import java.nio.BufferUnderflowException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

/**
 * A standard MIDI file read back: its type, resolution, tempo and notes per track. Parsed here because the Java runtime
 * Bitwig 6.2 bundles has no {@code java.desktop} module, and so no {@code javax.sound.midi}.
 */
final class MidiFileReadback {
    private static final int HEADER = 0x4D546864, TRACK = 0x4D54726B; // "MThd", "MTrk"
    private static final int HEADER_BYTES = 6, TEMPO_BYTES = 3, VARIABLE_BYTES = 4;
    private static final int STATUS = 0x80, COMMAND = 0xF0, META = 0xFF, SYSEX = 0xF0, SYSEX_END = 0xF7;
    private static final int NOTE_ON = 0x90, PROGRAM_CHANGE = 0xC0, CHANNEL_PRESSURE = 0xD0;
    private static final int TRACK_NAME = 0x03, SET_TEMPO = 0x51;
    private static final double MICROSECONDS_PER_MINUTE = 60_000_000.0;

    private Double tempo;

    private MidiFileReadback() {}

    /** An IOException also means that the file is not a well-formed standard MIDI file. */
    static JsonObject read(File file) throws IOException {
        try {
            return new MidiFileReadback().parse(ByteBuffer.wrap(Files.readAllBytes(file.toPath())));
        } catch (BufferUnderflowException | IllegalArgumentException error) {
            throw new IOException("The MIDI file ends inside a chunk or an event.", error);
        }
    }

    private JsonObject parse(ByteBuffer in) throws IOException {
        if (in.getInt() != HEADER) throw new IOException("The file has no MIDI header.");
        int headerBytes = in.getInt();
        if (headerBytes < HEADER_BYTES) throw new IOException("The MIDI header is too short.");
        JsonObject out = new JsonObject();
        out.addProperty("midiType", in.getShort());
        int count = in.getShort() & 0xFFFF, division = in.getShort();
        // A negative division is SMPTE time: frames per second in the high byte, ticks per frame in the low one.
        out.addProperty("ticksPerBeat", division < 0 ? division & 0xFF : division);
        skip(in, headerBytes - HEADER_BYTES);
        JsonArray tracks = new JsonArray();
        int total = 0;
        while (tracks.size() < count) {
            int kind = in.getInt(), length = in.getInt();
            ByteBuffer chunk = in.slice();
            chunk.limit(length);
            skip(in, length);
            if (kind != TRACK) continue;
            JsonObject row = track(chunk);
            total += row.get("notes").getAsInt();
            tracks.add(row);
        }
        out.add("tracks", tracks);
        out.addProperty("notes", total);
        out.addProperty("tempo", tempo);
        return out;
    }

    private JsonObject track(ByteBuffer in) throws IOException {
        String name = null;
        int notes = 0, running = 0;
        while (in.hasRemaining()) {
            variable(in);
            int status = in.get(in.position()) & 0xFF;
            if (status >= STATUS) in.get();
            else status = running;
            if (status == META) {
                int type = in.get() & 0xFF;
                byte[] data = new byte[variable(in)];
                in.get(data);
                if (type == TRACK_NAME && name == null) name = new String(data, StandardCharsets.UTF_8);
                else if (type == SET_TEMPO && tempo == null && data.length == TEMPO_BYTES)
                    tempo = MICROSECONDS_PER_MINUTE
                            / (((data[0] & 0xFF) << 16) | ((data[1] & 0xFF) << 8) | (data[2] & 0xFF));
            } else if (status == SYSEX || status == SYSEX_END) {
                skip(in, variable(in));
            } else if (status >= STATUS && status < SYSEX) {
                running = status;
                int command = status & COMMAND;
                in.get();
                boolean single = command == PROGRAM_CHANGE || command == CHANNEL_PRESSURE;
                if (!single && in.get() > 0 && command == NOTE_ON) notes++;
            } else {
                throw new IOException("The MIDI track has an event without a status.");
            }
        }
        JsonObject row = new JsonObject();
        row.addProperty("name", name);
        row.addProperty("notes", notes);
        return row;
    }

    /** A variable-length quantity: seven bits per byte, high bit set on all but the last. */
    private static int variable(ByteBuffer in) throws IOException {
        int value = 0;
        for (int i = 0; i < VARIABLE_BYTES; i++) {
            int next = in.get();
            value = value << 7 | next & 0x7F;
            if (next >= 0) return value;
        }
        throw new IOException("The MIDI track has a quantity of more than four bytes.");
    }

    private static void skip(ByteBuffer in, int bytes) {
        in.position(in.position() + bytes);
    }
}
