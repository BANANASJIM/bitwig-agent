package dev.bitwigagent.launcher;

import java.util.ArrayList;
import java.util.List;

/**
 * The note clip that plays a sliced Sampler made from one audio event: one note per slice, on the key the Sampler plays
 * it with, from the slice's start to its end, mapped from seconds of the sample file to the clip's beats through the
 * event's linear warp map (the event's sample start is its start, its sample end its end).
 */
public final class SamplerNotes {
    /** Bitwig's own slice note clips play every slice at full velocity. */
    static final int VELOCITY = 127;

    /** The audio event: its start and length in the clip's beats and the seconds of the sample it plays. */
    public static final class Event {
        final double start, length, sampleStart, sampleEnd;

        public Event(double start, double length, double sampleStart, double sampleEnd) {
            this.start = start;
            this.length = length;
            this.sampleStart = sampleStart;
            this.sampleEnd = sampleEnd;
        }

        /** The clip beat at which the event plays second {@code seconds} of its sample. */
        double beat(double seconds) {
            return start + (seconds - sampleStart) * length / (sampleEnd - sampleStart);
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

    /** The notes that play {@code slices}, in slice order. */
    public static List<Note> notes(Event event, List<Slice> slices) {
        List<Note> out = new ArrayList<>();
        for (Slice slice : slices) {
            double start = event.beat(slice.start);
            out.add(Note.canonical(0, slice.key, start, event.beat(slice.end) - start, VELOCITY));
        }
        return out;
    }
}
