package dev.bitwigagent.project;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import javax.sound.midi.InvalidMidiDataException;
import javax.sound.midi.MetaMessage;
import javax.sound.midi.MidiMessage;
import javax.sound.midi.MidiSystem;
import javax.sound.midi.Sequence;
import javax.sound.midi.ShortMessage;
import javax.sound.midi.Track;

/** A standard MIDI file read back with the JDK's parser: its type, resolution, tempo and notes per track. */
final class MidiFileReadback {
    private static final int TRACK_NAME = 0x03, SET_TEMPO = 0x51;
    private static final double MICROSECONDS_PER_MINUTE = 60_000_000.0;

    private MidiFileReadback() {}

    static JsonObject read(File file) throws IOException, InvalidMidiDataException {
        int type = MidiSystem.getMidiFileFormat(file).getType();
        Sequence sequence = MidiSystem.getSequence(file);
        JsonObject out = new JsonObject();
        out.addProperty("midiType", type);
        out.addProperty("ticksPerBeat", sequence.getResolution());
        JsonArray tracks = new JsonArray();
        Double tempo = null;
        int total = 0;
        for (Track track : sequence.getTracks()) {
            String name = null;
            int notes = 0;
            for (int i = 0; i < track.size(); i++) {
                MidiMessage message = track.get(i).getMessage();
                if (message instanceof ShortMessage) {
                    ShortMessage note = (ShortMessage) message;
                    if (note.getCommand() == ShortMessage.NOTE_ON && note.getData2() > 0) notes++;
                } else if (message instanceof MetaMessage) {
                    MetaMessage meta = (MetaMessage) message;
                    byte[] data = meta.getData();
                    if (meta.getType() == TRACK_NAME && name == null) name = new String(data, StandardCharsets.UTF_8);
                    else if (meta.getType() == SET_TEMPO && tempo == null)
                        tempo = MICROSECONDS_PER_MINUTE
                                / (((data[0] & 0xFF) << 16) | ((data[1] & 0xFF) << 8) | (data[2] & 0xFF));
                }
            }
            JsonObject row = new JsonObject();
            row.addProperty("name", name);
            row.addProperty("notes", notes);
            tracks.add(row);
            total += notes;
        }
        out.add("tracks", tracks);
        out.addProperty("notes", total);
        out.addProperty("tempo", tempo);
        return out;
    }
}
