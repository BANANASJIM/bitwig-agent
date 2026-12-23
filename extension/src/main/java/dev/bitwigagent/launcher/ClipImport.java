package dev.bitwigagent.launcher;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import java.util.List;

/**
 * The native side of clips.import (User Guide, Dashboard, Audio Import): Bitwig stretches a file dropped into the
 * project as the Stretch behavior setting says (Sync to Project, Original speed [neutral] or Original speed [Raw]),
 * and a drop with a modifier picks another of the three. {@link Access#insert} drops the file into the empty slot with
 * the modifier of the stretch asked; {@link Access#events} reads what the new clip's audio events became.
 */
public final class ClipImport {
    /** Bitwig's three Stretch behaviors for imported audio, each the drop modifier that picks it. */
    public enum Stretch {
        /** Sync to Project: stretched to the project tempo from the tempo Bitwig detects in the file. */
        SYNC("sync"),
        /** Original speed [neutral]: stretching on, playing at the file's own speed. */
        NEUTRAL("neutral"),
        /** Original speed [Raw]: never changes speed. */
        RAW("raw");

        public final String wire;

        Stretch(String wire) {
            this.wire = wire;
        }

        static Stretch of(String wire) {
            for (Stretch each : values()) if (each.wire.equals(wire)) return each;
            throw Errors.invalid("Unknown stretch " + wire + ".");
        }
    }

    /** The native import and readback; both run on the native document thread through {@link #execute}. */
    public interface Access extends AudioClipWrite.Executor {
        /**
         * Drops the file at {@code path} into the empty slot behind {@code slot} (track UUID checked) as Bitwig's own
         * insertion with {@code stretch}'s modifier; Bitwig reads the file and fills the slot later.
         */
        void insert(Object slot, String trackId, String path, Stretch stretch, Runnable check, Runnable beforeWrite);

        /** The audio events of the slot's clip (track UUID and clip name checked); null when it is not audio. */
        List<Event> events(Object slot, String trackId, String name, Runnable check);
    }

    /**
     * One audio event as read: its stretch mode (Bitwig's constant name), its length in beats, the seconds of audio it
     * plays, and its tempo when its warp map is linear (null for a warped event, which has no one tempo).
     */
    public static final class Event {
        public final String stretchMode;
        public final double beats, seconds;
        public final Double tempo;

        public Event(String stretchMode, double beats, double seconds, Double tempo) {
            this.stretchMode = stretchMode;
            this.beats = beats;
            this.seconds = seconds;
            this.tempo = tempo;
        }
    }

    private ClipImport() {}

    /** The events as the result's audio {events: [{stretchMode, beats, seconds, tempo}]}. */
    static JsonObject audio(List<Event> events) {
        JsonArray rows = new JsonArray();
        for (Event e : events) {
            JsonObject row = new JsonObject();
            row.addProperty("stretchMode", ClipPitch.wire(e.stretchMode));
            row.addProperty("beats", e.beats);
            row.addProperty("seconds", e.seconds);
            row.addProperty("tempo", e.tempo);
            rows.add(row);
        }
        JsonObject out = new JsonObject();
        out.add("events", rows);
        return out;
    }
}
