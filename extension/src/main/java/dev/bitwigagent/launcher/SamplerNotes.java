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
     * least two, in strictly ascending or strictly descending second order): second {@code seconds[i]} plays on warp
     * beat {@code beats[i]}.
     */
    public static final class Event {
        final double start, sampleStart;
        final double[] seconds, beats;

        public Event(double start, double sampleStart, double[] seconds, double[] beats) {
            if (!Double.isFinite(start) || !Double.isFinite(sampleStart) || !validAnchors(seconds, beats))
                throw new IllegalArgumentException(
                        "Warp map requires finite bounds and at least two strictly monotonic anchors.");
            this.start = start;
            this.sampleStart = sampleStart;
            this.seconds = seconds.clone();
            this.beats = beats.clone();
        }

        /**
         * Whether {@code seconds} and {@code beats} have at least two finite anchors with strictly monotonic sample
         * times and strictly ascending warp beats.
         */
        public static boolean validAnchors(double[] seconds, double[] beats) {
            if (seconds == null || beats == null || seconds.length != beats.length || seconds.length < 2) return false;
            for (int i = 0; i < seconds.length; i++)
                if (!Double.isFinite(seconds[i]) || !Double.isFinite(beats[i])) return false;
            if (seconds[1] == seconds[0]) return false;
            boolean descending = seconds[1] < seconds[0];
            for (int i = 1; i < seconds.length; i++) {
                if (!(beats[i] > beats[i - 1])) return false;
                if (descending ? !(seconds[i] < seconds[i - 1]) : !(seconds[i] > seconds[i - 1])) return false;
            }
            return true;
        }

        /** A linear event: {@code length} beats from {@code start} play its sample from sampleStart to sampleEnd. */
        public static Event linear(double start, double length, double sampleStart, double sampleEnd) {
            if (!(length > 0 && Double.isFinite(length)))
                throw new IllegalArgumentException("Linear event length must be finite and positive.");
            return new Event(start, sampleStart, new double[] {sampleStart, sampleEnd}, new double[] {0, length});
        }

        /** The clip beat at which the event plays second {@code at} of its sample. */
        double beat(double at) {
            return start + warp(at) - warp(sampleStart);
        }

        /** The warp beat of second {@code at}: on the anchors' stretch around it, the outer ones extended. */
        private double warp(double at) {
            boolean descending = seconds[1] < seconds[0];
            int i = 0;
            while (i < seconds.length - 2 && (descending ? at < seconds[i + 1] : at > seconds[i + 1])) i++;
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
            double b0 = event.beat(slice.start), b1 = event.beat(slice.end);
            double start = Math.min(b0, b1);
            out.add(Note.canonical(0, slice.key, start, Math.max(b0, b1) - start, VELOCITY));
        }
        return out;
    }
}
