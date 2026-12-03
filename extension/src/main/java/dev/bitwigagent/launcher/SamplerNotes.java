package dev.bitwigagent.launcher;

import java.util.ArrayList;
import java.util.List;

/**
 * The note clip that plays a sliced Sampler made from one audio event: one note per slice, on the key the Sampler plays
 * it with, from the slice's start to its end, mapped from seconds of the sample file to the clip's beats through the
 * event's warp map: a linear one plays its sample start at its start and its sample end at its end, a warped one moves
 * through its beat markers, each a second of the sample on a beat, straight between them and past the outer ones along
 * the outer stretches. The Sampler plays each slice at the sample's own speed, as it does for a linear event.
 */
public final class SamplerNotes {
    /** Bitwig's own slice note clips play every slice at full velocity. */
    static final int VELOCITY = 127;
    /**
     * The highest MIDI key: a slice past it (from C1, the 93rd slice on) has key -1 in Bitwig's slice key lookup and
     * gets no note (6.1.10: a vocoder loop sliced at every onset made 128 slices, and a note clip with all of them did
     * not read back).
     */
    static final int MAX_KEY = 127;

    /**
     * The audio event: the clip beat at which it plays its sample start, that second, and its warp map's anchors (at
     * least two, in second order): second {@code seconds[i]} plays on warp beat {@code beats[i]}.
     */
    public static final class Event {
        final double start, sampleStart;
        final double[] seconds, beats;

        public Event(double start, double sampleStart, double[] seconds, double[] beats) {
            this.start = start;
            this.sampleStart = sampleStart;
            this.seconds = seconds;
            this.beats = beats;
        }

        /** A linear event: {@code length} beats from {@code start} play its sample from sampleStart to sampleEnd. */
        public static Event linear(double start, double length, double sampleStart, double sampleEnd) {
            return new Event(start, sampleStart, new double[] {sampleStart, sampleEnd}, new double[] {0, length});
        }

        /** The clip beat at which the event plays second {@code seconds} of its sample. */
        double beat(double at) {
            return start + warp(at) - warp(sampleStart);
        }

        /** The warp beat of second {@code at}: on the anchors' stretch around it, the outer ones extended. */
        private double warp(double at) {
            int i = 0;
            while (i < seconds.length - 2 && at > seconds[i + 1]) i++;
            return beats[i] + (at - seconds[i]) * (beats[i + 1] - beats[i]) / (seconds[i + 1] - seconds[i]);
        }
    }

    /** One slice of the Sampler: its start and end in seconds of the sample and the key that plays it. */
    public static final class Slice {
        final double start, end;
        final int key;

        public Slice(double start, double end, int key) {
            this.start = start;
            this.end = end;
            this.key = key;
        }
    }

    private SamplerNotes() {}

    /** The notes that play {@code slices} on a MIDI key, in slice order. */
    public static List<Note> notes(Event event, List<Slice> slices) {
        List<Note> out = new ArrayList<>();
        for (Slice slice : slices) {
            if (slice.key < 0 || slice.key > MAX_KEY) continue;
            double start = event.beat(slice.start);
            out.add(Note.canonical(0, slice.key, start, event.beat(slice.end) - start, VELOCITY));
        }
        return out;
    }
}
