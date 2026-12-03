package dev.bitwigagent.host;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.util.List;

/** The modal dialog a simulated host shows: open() answers {@link #shown}, or throws {@link #failure}. */
public final class FakeDialogs implements Dialogs.Access {
    /** Import Tempo Automation as Bitwig 6.1.7 shows it (native probe). */
    public static final Dialogs.Dialog TEMPO = new Dialogs.Dialog(
            new Object(),
            "Import Tempo Automation",
            "Would you like to import the tempo automation from song.mid?",
            List.of("yes", "no"));

    public Dialogs.Dialog shown;
    public RuntimeException failure;
    /** Thrown by execute: the document thread cannot be reached. */
    public RuntimeException unreachable;

    public int reads;

    public static RuntimeException unavailable() {
        return Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Bitwig 0.0 has no native binding for ui.dialog.");
    }

    @Override
    public void execute(Runnable work) {
        if (unreachable != null) throw unreachable;
        work.run();
    }

    @Override
    public Dialogs.Dialog open() {
        reads++;
        if (failure != null) throw failure;
        return shown;
    }
}
