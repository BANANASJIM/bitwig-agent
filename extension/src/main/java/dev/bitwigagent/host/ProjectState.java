package dev.bitwigagent.host;

import com.bitwig.extension.callback.BooleanValueChangedCallback;
import com.bitwig.extension.callback.StringValueChangedCallback;
import com.bitwig.extension.controller.api.Application;
import com.bitwig.extension.controller.api.Project;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import java.util.concurrent.TimeUnit;

/** What the controller has observed about the open project: name settle, modified flag and audio engine. */
public final class ProjectState {
    /** A name change (extension start, project switch/recovery, Save As) opens a settle window in which writes may land in a transient project. */
    public static final long SETTLE_NANOS = TimeUnit.MILLISECONDS.toNanos(3000);

    private final Application application;
    private final TrackWindow window;
    private final Scheduler scheduler;
    private volatile boolean nameObserved;
    private volatile String observedName;
    private volatile long changedAt;
    private volatile long nameSequence;
    private volatile long settledSequence = -1;
    private volatile Boolean modified;
    private volatile long modifiedSequence;

    public ProjectState(Application application, Project project, TrackWindow window, Scheduler scheduler) {
        this.application = application;
        this.window = window;
        this.scheduler = scheduler;
        project.isModified().addValueObserver((BooleanValueChangedCallback) value -> {
            modified = value;
            modifiedSequence++;
        });
        application.projectName().markInterested();
        application.projectName().addValueObserver((StringValueChangedCallback) value -> {
            String name = String.valueOf(value);
            if (!nameObserved || !name.equals(observedName)) {
                changedAt = scheduler.now();
                nameSequence++;
            }
            observedName = name;
            nameObserved = true;
        });
        application.hasActiveEngine().markInterested();
    }

    /** ready is true/false/null (null: project name never observed). Heuristic: the public API has no project-loaded event,
     *  so readiness is "name observed, track bank sized, no name change in the last SETTLE_NANOS". Controller thread only. */
    public Readiness readiness() {
        long now = scheduler.now();
        long seq = nameSequence;
        Long sinceMs = nameObserved ? TimeUnit.NANOSECONDS.toMillis(now - changedAt) : null;
        if (!nameObserved) return new Readiness(null, "project_name_unobserved", sinceMs);
        if (now - changedAt < SETTLE_NANOS && settledSequence != seq)
            return new Readiness(false, "project_changed_settling", sinceMs);
        if (!window.observed()) return new Readiness(false, "track_bank_unobserved", sinceMs);
        return new Readiness(true, "settled", sinceMs);
    }

    public static final class Readiness {
        public final Boolean ready;
        public final String reason;
        public final Long changedMsAgo;

        Readiness(Boolean ready, String reason, Long changedMsAgo) {
            this.ready = ready;
            this.reason = reason;
            this.changedMsAgo = changedMsAgo;
        }
    }

    /** Structure writes refuse while the project is observed not ready; unknown (null) does not block. */
    public void requireReady() {
        Readiness r = readiness();
        if (Boolean.FALSE.equals(r.ready))
            throw Errors.notApplied(
                    Reason.NOT_READY,
                    "Project is not ready (" + r.reason
                            + "): it was just opened, recovered or renamed, so this write could land in a transient project. Poll status until projectReady is true, then re-discover targets; nothing was written.");
    }

    public boolean engineActive() {
        return application.hasActiveEngine().get();
    }

    /** Launching with an inactive audio engine silently produces no playback and silent captures. */
    public void requireEngineActive(String what) {
        if (!engineActive())
            throw Errors.notApplied(
                    Reason.ENGINE_INACTIVE,
                    "The audio engine is not active for this project, so " + what + " would not sound or be observed. "
                            + "Run project.activateEngine (or the \"Activate Engine For Project\" action), confirm status.engineActive=true, then retry; nothing changed.");
    }

    /** Observed Project.isModified(); null until the first callback, never a getter default. */
    public String projectName() {
        return nameObserved ? observedName : null;
    }

    public Boolean modified() {
        return modified;
    }

    public long modifiedSequence() {
        return modifiedSequence;
    }

    public long nameSequence() {
        return nameSequence;
    }

    /**
     * Exempts only the name transition completed by a verified agent-initiated save/saveAs from the heuristic settle
     * window, without altering the observed project-change timestamp.
     */
    public void settleExpectedName(String expectedName, String startedName, long startedSequence) {
        long seq = nameSequence;
        long expectedSeq = expectedName.equals(startedName) ? startedSequence : startedSequence + 1;
        if (nameObserved && expectedName.equals(observedName) && seq == expectedSeq) settledSequence = seq;
    }
}
