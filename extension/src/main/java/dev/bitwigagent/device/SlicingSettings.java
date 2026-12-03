package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;

/**
 * A sliced sample's slicing mode and each mode's own setting, as the Sampler's Slicing panel shows them (Bitwig 6.1
 * release notes): Divisions cuts into a number of equal pieces (at most {@value #MAX_DIVISIONS}), Beats at a fixed beat
 * length on the sample's detected tempo, Onsets at transients above a sensitivity (1 uses every onset), Pitch at pitch
 * changes above a sensitivity, and Manual keeps only the slices made by hand. Every mode keeps its setting while
 * another one is active.
 */
public final class SlicingSettings {
    static final int MAX_DIVISIONS = 64;

    /** The slicing modes, as the Sampler's Slicing menu names them. */
    public enum Mode {
        DIVISIONS,
        BEATS,
        ONSETS,
        PITCH,
        MANUAL;

        String wire() {
            return name().toLowerCase(Locale.ROOT);
        }

        static Mode of(String wire) {
            return valueOf(wire.toUpperCase(Locale.ROOT));
        }
    }

    /** The beat lengths of Beats mode, named as the host's own enum names them; wire names as note values. */
    public enum Beat {
        WHOLE("1/1"),
        HALF("1/2"),
        QUARTER("1/4"),
        QUARTER_TRIPLET("1/4T"),
        EIGHT("1/8"),
        EIGHT_TRIPLET("1/8T"),
        SIXTEENTH("1/16"),
        SIXTEENTH_TRIPLET("1/16T"),
        THIRTYSECOND("1/32"),
        THIRTYSECOND_TRIPLET("1/32T");

        final String wire;

        Beat(String wire) {
            this.wire = wire;
        }

        private static final Map<String, Beat> BY_WIRE = new HashMap<>();

        static {
            for (Beat beat : values()) BY_WIRE.put(beat.wire, beat);
        }

        static Beat of(String wire) {
            return BY_WIRE.get(wire);
        }
    }

    public final Mode mode;
    public final int divisions;
    public final Beat beat;
    public final double onsetSensitivity, pitchSensitivity;

    public SlicingSettings(Mode mode, int divisions, Beat beat, double onsetSensitivity, double pitchSensitivity) {
        this.mode = mode;
        this.divisions = divisions;
        this.beat = beat;
        this.onsetSensitivity = onsetSensitivity;
        this.pitchSensitivity = pitchSensitivity;
    }

    /**
     * These settings with {@code p}'s mode and, when given, its setting: divisions for Divisions, beat for Beats and
     * sensitivity for Onsets or Pitch; the other modes' settings stay.
     */
    public SlicingSettings with(JsonObject p) {
        Mode to = Mode.of(p.get("mode").getAsString());
        double sensitivity = p.has("sensitivity") ? p.get("sensitivity").getAsDouble() : Double.NaN;
        return new SlicingSettings(
                to,
                p.has("divisions") ? p.get("divisions").getAsInt() : divisions,
                p.has("beat") ? Beat.of(p.get("beat").getAsString()) : beat,
                to == Mode.ONSETS && p.has("sensitivity") ? sensitivity : onsetSensitivity,
                to == Mode.PITCH && p.has("sensitivity") ? sensitivity : pitchSensitivity);
    }

    public void write(JsonObject out) {
        out.addProperty("mode", mode.wire());
        out.addProperty("divisions", divisions);
        out.addProperty("beat", beat.wire);
        out.addProperty("onsetSensitivity", onsetSensitivity);
        out.addProperty("pitchSensitivity", pitchSensitivity);
    }

    @Override
    public boolean equals(Object other) {
        if (!(other instanceof SlicingSettings)) return false;
        SlicingSettings o = (SlicingSettings) other;
        return mode == o.mode
                && divisions == o.divisions
                && beat == o.beat
                && onsetSensitivity == o.onsetSensitivity
                && pitchSensitivity == o.pitchSensitivity;
    }

    @Override
    public int hashCode() {
        return Objects.hash(mode, divisions, beat, onsetSensitivity, pitchSensitivity);
    }
}
