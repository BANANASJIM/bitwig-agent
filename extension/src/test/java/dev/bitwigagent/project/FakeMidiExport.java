package dev.bitwigagent.project;

import com.google.gson.JsonObject;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.LinkedHashMap;
import java.util.Map;
import javax.sound.midi.InvalidMidiDataException;
import javax.sound.midi.MetaMessage;
import javax.sound.midi.MidiEvent;
import javax.sound.midi.MidiSystem;
import javax.sound.midi.Sequence;
import javax.sound.midi.ShortMessage;
import javax.sound.midi.Track;

/**
 * A simulated Export MIDI job as observed natively (6.1.7 probe P-D): a type 1 file at 960 ticks per beat, one named
 * track per track with content, tempo and time signature in the first, then the completion callback; or, when Bitwig
 * fails (a missing folder), the callback without a file. The coordinator-requested branches beyond that: a job that
 * never calls back, and one that writes bytes that are not MIDI.
 */
public final class FakeMidiExport implements MidiExportModule.Access {
    private static final int TEMPO = 0x51, TRACK_NAME = 0x03, TIME_SIGNATURE = 0x58, QUARTER_US = 500_000;

    /** Note count by track name, in export order. */
    final Map<String, Integer> tracks = new LinkedHashMap<>();

    boolean failWithoutFile, neverCallBack, writeNonMidi;
    int dispatches;

    @Override
    public void execute(Runnable work) {
        work.run();
    }

    @Override
    public void provenance(JsonObject out) {
        out.addProperty("nativeVersion", "fake");
    }

    @Override
    public void export(Object projectProxy, Path file, Runnable beforeDispatch, Runnable done) {
        beforeDispatch.run();
        dispatches++;
        if (neverCallBack) return;
        if (writeNonMidi) {
            try {
                Files.writeString(file, "not a MIDI file");
            } catch (IOException error) {
                throw new UncheckedIOException(error);
            }
        } else if (!failWithoutFile) write(file);
        done.run();
    }

    private void write(Path file) {
        try {
            Sequence sequence = new Sequence(Sequence.PPQ, 960);
            for (Map.Entry<String, Integer> entry : tracks.entrySet()) {
                Track track = sequence.createTrack();
                track.add(meta(TRACK_NAME, entry.getKey().getBytes(StandardCharsets.UTF_8)));
                if (sequence.getTracks().length == 1) {
                    track.add(meta(
                            TEMPO,
                            new byte[] {(byte) (QUARTER_US >> 16), (byte) (QUARTER_US >> 8), (byte) QUARTER_US}));
                    track.add(meta(TIME_SIGNATURE, new byte[] {4, 2, 24, 8}));
                }
                for (int i = 0; i < entry.getValue(); i++) {
                    track.add(new MidiEvent(new ShortMessage(ShortMessage.NOTE_ON, 0, 60 + i, 100), i * 960L));
                    track.add(new MidiEvent(new ShortMessage(ShortMessage.NOTE_OFF, 0, 60 + i, 100), i * 960L + 480));
                }
            }
            MidiSystem.write(sequence, 1, file.toFile());
        } catch (InvalidMidiDataException error) {
            throw new IllegalStateException(error);
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }

    private static MidiEvent meta(int type, byte[] data) throws InvalidMidiDataException {
        return new MidiEvent(new MetaMessage(type, data, data.length), 0);
    }
}
