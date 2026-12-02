package dev.bitwigagent.host;

import dev.bitwigagent.core.Holds;
import java.util.Collection;
import java.util.List;

/**
 * The writes that make a track and attribute it afterwards (PROTOCOL: track creation). Each holds its domain from
 * dispatch until its new track is attributed; while any is held, every other one is refused, so one creation never
 * names another's track.
 */
public final class TrackFactories {
    public static final String INSERTION = "tracks.insert",
            GROUP = "tracks.group",
            DUPLICATE = "tracks.duplicate",
            SLICE = "clips.slice";
    private static final List<String> ALL = List.of(INSERTION, GROUP, DUPLICATE, SLICE);

    private TrackFactories() {}

    /** Refuses {@code refused} while a track creation is unattributed or in flight. */
    public static void requireAttributed(Holds holds, String refused) {
        for (String hold : ALL)
            if (holds.held(hold))
                throw holds.blocked(
                        hold,
                        "A prior " + hold + " operation remains unattributed; " + refused + " is refused.",
                        "Inspect tracks.list");
    }

    /** The one id in {@code after} that is not in {@code before}; null when there is none or more than one. */
    public static String added(Collection<String> before, Collection<String> after) {
        String found = null;
        for (String id : after) {
            if (before.contains(id)) continue;
            if (found != null) return null;
            found = id;
        }
        return found;
    }
}
