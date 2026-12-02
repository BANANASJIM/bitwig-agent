package dev.bitwigagent.automation;

/**
 * The MIDI parameter behind a track's MIDI automation lane, as a track-owned parameter ref names it:
 * {@code midi/<channel 1-16>/cc/<number>}, {@code midi/<channel>/pitchBend} or {@code midi/<channel>/pressure}. Bitwig
 * keys the parameter by channel (0-based), message type and number (0 unless Control Change); NRPN lanes have no ref.
 */
public final class MidiLane {
    private static final String PREFIX = "midi/";

    /** The message types a ref can name, by the names of Bitwig's own MIDI parameter type constants. */
    public enum Type {
        PITCH_BEND("pitchBend"),
        CHANNEL_PRESSURE("pressure"),
        CHANNEL_CONTROLLER("cc");

        final String word;

        Type(String word) {
            this.word = word;
        }
    }

    /** 0-based, as Bitwig stores it; the ref shows it from 1 as the UI does. */
    public final int channel;

    public final Type type;
    public final int number;

    private MidiLane(int channel, Type type, int number) {
        this.channel = channel;
        this.type = type;
        this.number = number;
    }

    static boolean names(String id) {
        return id.startsWith(PREFIX);
    }

    /** The lane an id the schema has accepted names. */
    public static MidiLane parse(String id) {
        String[] part = id.split("/");
        int channel = Integer.parseInt(part[1]) - 1;
        for (Type type : Type.values())
            if (type.word.equals(part[2]))
                return new MidiLane(channel, type, type == Type.CHANNEL_CONTROLLER ? Integer.parseInt(part[3]) : 0);
        throw new IllegalArgumentException("Not a MIDI lane id: " + id);
    }

    /** The ref id of Bitwig's parameter of this channel, type name and number, or null for a type no ref names. */
    public static String id(int channel, String type, int number) {
        for (Type t : Type.values())
            if (t.name().equals(type))
                return PREFIX + (channel + 1) + "/" + t.word + (t == Type.CHANNEL_CONTROLLER ? "/" + number : "");
        return null;
    }
}
