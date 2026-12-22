package dev.bitwigagent.project;

import com.bitwig.extension.controller.api.Project;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.FileJobs;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;
import javax.sound.midi.InvalidMidiDataException;

/**
 * export.midi: Bitwig's Export MIDI job to an explicit new file, started by the call its file dialog makes with the
 * chosen file, so no setting changes. Confirmed by the job's completion callback and the file read back as MIDI.
 */
public final class MidiExportModule implements HostModule {
    static final String METHOD = "export.midi";
    private static final String JOB = "Export MIDI job";
    private static final Set<String> EXTENSIONS = Set.of(".mid", ".midi");
    private static final String NO_NOTES =
            "The arranger has no notes: the file holds track names and the tempo only. Launcher clips are not exported; put them on the arranger with clips.copy.";

    public interface Access {
        void execute(Runnable work);

        void provenance(JsonObject out);

        /**
         * Starts the job for the project behind the proxy on the native document thread; failures before
         * beforeDispatch are not_applied. done runs once when the job ends, whether or not it wrote the file.
         */
        void export(Object projectProxy, Path file, Runnable beforeDispatch, Runnable done);
    }

    private final Scheduler scheduler;
    private final Project project;
    private final PortHandle<Access> access;

    public MidiExportModule(Scheduler scheduler, Project project, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.project = project;
        this.access = access;
    }

    @Override
    public Set<String> methods() {
        return Set.of(METHOD);
    }

    @Override
    public void validate(String method, JsonObject params) {
        Params.fields(params, Set.of("path"), Set.of());
        String name = Params.absoluteFilePath(params, "path").getFileName().toString();
        int dot = name.lastIndexOf('.');
        if (dot < 0 || !EXTENSIONS.contains(name.substring(dot).toLowerCase(Locale.ROOT)))
            throw Errors.invalid("path must name a .mid or .midi file.");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        scheduler.check(op);
        Path file = Path.of(params.get("path").getAsString());
        Access bridge = access.get(op);
        AtomicBoolean done = new AtomicBoolean();
        bridge.execute(() -> {
            try {
                scheduler.check(op);
                bridge.export(
                        project,
                        file,
                        () -> {
                            scheduler.check(op);
                            FileJobs.refuseUnwritable(file, METHOD, false);
                            op.markDispatched();
                        },
                        () -> done.set(true));
                scheduler.schedule(
                        op,
                        () -> scheduler.poll(
                                op, scheduler.deadlineUntil(op), done::get, ended -> finish(op, bridge, file, ended)),
                        0);
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, error);
            }
        });
    }

    private void finish(HostOperation op, Access bridge, Path file, boolean ended) {
        if (ended && !Files.exists(file)) {
            op.fail(FileJobs.endedWithoutFile(JOB, file));
            return;
        }
        JsonObject result;
        if (!ended) result = FileJobs.notEnded(JOB, file);
        else {
            try {
                result = MidiFileReadback.read(file.toFile());
                Results.stamp(result, Outcome.APPLIED, Verification.FILE_READBACK);
                if (result.get("notes").getAsInt() == 0) Results.addWarning(result, NO_NOTES);
            } catch (IOException | InvalidMidiDataException error) {
                result = Errors.unknownResult(Errors.unknown(
                        Reason.READBACK_MISMATCH,
                        "Bitwig wrote " + file + " but it does not read back as MIDI: " + Errors.diagnostic(error),
                        "Inspect the file; never retry."));
            }
            FileJobs.described(result, file);
        }
        bridge.provenance(result);
        op.result.complete(result);
    }
}
