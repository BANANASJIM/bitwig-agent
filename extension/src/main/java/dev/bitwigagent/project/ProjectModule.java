package dev.bitwigagent.project;

import static dev.bitwigagent.core.HostLimits.*;
import static dev.bitwigagent.core.Results.*;

import com.bitwig.extension.controller.api.Action;
import com.bitwig.extension.controller.api.Application;
import com.bitwig.extension.controller.api.Project;
import com.google.gson.JsonArray;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.SharedData;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.recovery.JobsModule;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.Set;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;
import java.util.function.Function;

public final class ProjectModule implements HostModule, JobsModule.Source {
    static final String SAVE = "project.save", SAVE_AS = "project.saveAs", OPEN = "project.open";
    static final String ACTIVATE = "project.activateEngine";
    static final Set<String> METHODS = Set.of(SAVE, SAVE_AS, ACTIVATE, OPEN);
    static final String ACTIVATE_ACTION = "Activate Engine For Project";
    static final String SAVE_ACTION = "Save";
    static final String COLLECT = "collect", EXTERNAL = "external", PACKAGED = "packaged";

    public interface Completion {
        void completed();

        void failed(String message, boolean refused);
    }

    public interface SaveAsAccess {
        void execute(Runnable work);

        void provenance(JsonObject out);
        /** Bitwig's configured projects folder; native document thread. */
        Path projectsRoot();
        /** The open project's file, or null while it is untitled; native document thread. */
        Path projectFile(Object projectProxy);
        /**
         * Dispatch once on the native document thread, collecting external and/or packaged samples into the project
         * folder; failures before beforeDispatch are not_applied.
         */
        void save(
                Object projectProxy,
                Path dispatchPath,
                boolean collectExternal,
                boolean collectPackaged,
                Runnable beforeDispatch,
                Completion done);

        /** Opens the project file in a new tab and selects it, or selects the tab that has it; native document thread. */
        void open(Path file, Runnable beforeDispatch, Completion done);
    }

    private final Scheduler scheduler;
    private final Application application;
    private final Project project;
    private final ProjectState projectState;
    private final PortHandle<SaveAsAccess> access;
    private final Holds holds;
    /** Cleared only by the native callback: until then Bitwig may still be writing. */
    private static final String PENDING = "project.saveAs";

    private volatile SaveJob job;
    private volatile SaveJob pending;
    private final String session;
    private int sequence;

    public ProjectModule(
            Scheduler scheduler,
            Application application,
            Project project,
            ProjectState projectState,
            PortHandle<SaveAsAccess> access,
            Holds holds,
            String session) {
        this.session = session;
        this.scheduler = scheduler;
        this.application = application;
        this.project = project;
        this.projectState = projectState;
        this.access = access;
        this.holds = holds;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    /** The collect flags of project.save {collect}; none for project.saveAs (the dialog's default). */
    static final class Collect {
        static final Collect NONE = new Collect(false, false);
        final boolean external, packaged;

        private Collect(boolean external, boolean packaged) {
            this.external = external;
            this.packaged = packaged;
        }

        JsonObject json() {
            JsonObject out = new JsonObject();
            out.addProperty(EXTERNAL, external);
            out.addProperty(PACKAGED, packaged);
            return out;
        }
    }

    /** project.save's collect {external?, packaged?}, at least one true. */
    static Collect collect(JsonObject params) {
        if (!params.get(COLLECT).isJsonObject())
            throw Errors.invalid("collect must be an object {external?, packaged?}.");
        JsonObject collect = params.getAsJsonObject(COLLECT);
        Params.fields(collect, Set.of(), Set.of(EXTERNAL, PACKAGED));
        boolean external = collect.has(EXTERNAL) && Params.bool(collect, EXTERNAL);
        boolean packaged = collect.has(PACKAGED) && Params.bool(collect, PACKAGED);
        if (!external && !packaged) throw Errors.invalid("collect needs external or packaged true.");
        return new Collect(external, packaged);
    }

    @Override
    public void validate(String method, JsonObject params) {
        validateParams(method, params);
    }

    static void validateParams(String method, JsonObject params) {
        if (!METHODS.contains(method)) throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown project method.");
        if (method.equals(ACTIVATE)) {
            Params.fields(params, Set.of(), Set.of());
            return;
        }
        if (method.equals(SAVE)) {
            Params.fields(params, Set.of(), Set.of(COLLECT));
            if (params.has(COLLECT)) collect(params);
            return;
        }
        if (method.equals(OPEN)) {
            Params.fields(params, Set.of("path"), Set.of());
            openedName(Params.absoluteFilePath(params, "path"));
            return;
        }
        Params.fields(params, Set.of("path"), Set.of("overwrite", "allowAnyPath"));
        ProjectSaveAsPlan.projectName(Params.absoluteFilePath(params, "path"));
        if (params.has("overwrite")) Params.bool(params, "overwrite");
        if (params.has("allowAnyPath")) Params.bool(params, "allowAnyPath");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        scheduler.check(op);
        SaveJob running;
        boolean held;
        synchronized (holds) {
            held = holds.held(PENDING);
            running = pending;
        }
        if (held)
            throw Errors.notApplied(
                    Reason.BUSY,
                    "A " + running.method + " is still running natively (" + running.target
                            + "); no request was queued.",
                    "Follow it with jobs.get " + running.id + ".");
        if (method.equals(SAVE_AS)) {
            saveAs(op, params);
            return;
        }
        if (method.equals(ACTIVATE)) {
            activateEngine(op);
            return;
        }
        if (method.equals(OPEN)) {
            open(op, Path.of(params.get("path").getAsString()));
            return;
        }
        if (params.has(COLLECT)) {
            saveInPlace(op, collect(params));
            return;
        }
        save(op);
    }

    private void activateEngine(HostOperation op) {
        if (projectState.engineActive()) {
            JsonObject done = Results.alreadyMatched();
            done.addProperty("engineActive", true);
            op.result.complete(done);
            return;
        }
        Action activate = application.getAction(ACTIVATE_ACTION);
        if (activate == null)
            throw Errors.notApplied(
                    Reason.UNKNOWN_NAME,
                    "\"" + ACTIVATE_ACTION + "\" is absent from the host catalog; use actions.list query=engine.");
        scheduler.check(op);
        op.markDispatched();
        activate.invoke();
        awaitEngine(op);
    }

    private void awaitEngine(HostOperation op) {
        scheduler.poll(op, scheduler.deadlineUntil(op), projectState::engineActive, done -> {
            if (done) {
                JsonObject result = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
                result.addProperty("engineActive", true);
                op.result.complete(result);
                return;
            }
            JsonObject result = Errors.unknownResult(
                    Errors.unknown(
                            Reason.NOT_OBSERVED,
                            "The action was dispatched once, not retried, but hasActiveEngine did not become true in time. A dialog may be blocking it, or the project may still be loading: check status.engineActive and projectReady before another attempt."));
            result.addProperty("engineActive", false);
            op.result.complete(result);
        });
    }

    private void awaitSaved(HostOperation op, long before) {
        scheduler.poll(
                op,
                scheduler.deadlineUntil(op),
                () -> projectState.modifiedSequence() > before && Boolean.FALSE.equals(projectState.modified()),
                done -> {
                    if (done) {
                        JsonObject result = Results.outcome(Outcome.APPLIED, Verification.API_READBACK);
                        result.addProperty("projectModified", false);
                        op.result.complete(result);
                        return;
                    }
                    JsonObject result = Errors.unknownResult(Errors.unknown(
                            Reason.NOT_OBSERVED,
                            "Save was dispatched once. Bitwig did not confirm completion. A Save As or recovery dialog may need attention.",
                            "Read status for projectModified and check the intended .bwproject file's modification time. "
                                    + "Look for the Dashboard even if dialogOpen is false. Do not repeat this save."));
                    result.add("projectModified", Results.modified(projectState.modified()));
                    op.result.complete(result);
                });
    }

    /** Bitwig's answer to one project.open. */
    private static final class Opening implements Completion {
        volatile boolean done, refused;
        volatile String failure;

        @Override
        public void completed() {
            done = true;
        }

        @Override
        public void failed(String message, boolean refused) {
            failure = message;
            this.refused = refused;
            done = true;
        }
    }

    /** The name Bitwig gives a project opened from this file: the file name without .bwproject. */
    static String openedName(Path file) {
        Path fileName = file.getFileName();
        String text = fileName == null ? "" : fileName.toString();
        if (!text.endsWith(ProjectSaveAsPlan.EXTENSION) || text.equals(ProjectSaveAsPlan.EXTENSION))
            throw Errors.invalid("path must name a " + ProjectSaveAsPlan.EXTENSION + " file.");
        return text.substring(0, text.length() - ProjectSaveAsPlan.EXTENSION.length());
    }

    /**
     * True when both paths resolve to the same canonical path (handling symlinks, APFS/NTFS casing, and macOS NFC/NFD
     * while keeping distinct hard links separate).
     */
    static boolean sameFile(Path a, Path b) {
        if (a == null || b == null) return false;
        if (a.equals(b)) return true;
        if (!Files.exists(a) || !Files.exists(b)) return false;
        try {
            return a.toRealPath().equals(b.toRealPath());
        } catch (IOException error) {
            return false;
        }
    }

    /**
     * Opens a project file in a new project tab, or selects the tab that has it open, so the controller follows it.
     * The selected project's own file is already_matched, nothing dispatched.
     */
    private void open(HostOperation op, Path file) {
        String name = openedName(file);
        if (!Files.isRegularFile(file))
            throw Errors.notApplied(Reason.INVALID_TARGET, file + " is not an existing project file.");
        SaveAsAccess bridge = access.get(op);
        Opening opening = new Opening();
        scheduler.afterNative(
                op,
                bridge::execute,
                () -> {
                    scheduler.check(op);
                    if (sameFile(file, bridge.projectFile(project))) return true;
                    bridge.open(
                            file,
                            () -> {
                                scheduler.check(op);
                                op.markDispatched();
                            },
                            opening);
                    return false;
                },
                already -> {
                    if (already) op.result.complete(opened(Results.alreadyMatched(), name, file, bridge));
                    else
                        scheduler.poll(
                                op,
                                scheduler.deadlineUntil(op),
                                () -> opening.done
                                        && (opening.failure != null
                                                || (name.equals(application
                                                                .projectName()
                                                                .get())
                                                        && !Boolean.FALSE.equals(projectState.readiness().ready))),
                                done -> finishOpen(op, opening, name, file, bridge, done));
                });
    }

    private void finishOpen(
            HostOperation op, Opening opening, String name, Path file, SaveAsAccess bridge, boolean settled) {
        String failure = opening.done ? opening.failure : null;
        if (failure != null && opening.refused) {
            op.result.completeExceptionally(
                    Errors.notApplied(Reason.HOST_REFUSED, "Bitwig refused to open the project: " + failure));
            return;
        }
        if (failure != null) {
            op.fail(Errors.unknown(
                    Reason.JOB_FAILED,
                    "Bitwig failed to open the project: " + failure + ". Inspect status.projectName; never retry."));
            return;
        }
        if (settled && opening.done && name.equals(application.projectName().get())) {
            scheduler.afterNative(
                    op,
                    bridge::execute,
                    () -> bridge.projectFile(project),
                    selected -> completeSelected(op, file, name, selected, bridge));
            return;
        }
        String detail = opening.done && name.equals(application.projectName().get())
                ? "Bitwig reported the project open and the project name is " + name
                        + ", but project readiness has not settled yet (" + projectState.readiness().reason
                        + "). Poll status until projectReady is true; never retry."
                : (opening.done ? "Bitwig reported the project open" : "Bitwig has not reported the project open")
                        + " but the controller's project name is not " + name
                        + " yet. A dialog (missing files, a newer version) may be waiting; inspect status.projectName,"
                        + " never retry.";
        JsonObject result = Errors.unknownResult(Errors.unknown(Reason.NOT_OBSERVED, detail));
        op.result.complete(opened(result, name, file, bridge));
    }

    private void completeSelected(HostOperation op, Path file, String name, Path selected, SaveAsAccess bridge) {
        JsonObject result = sameFile(file, selected)
                ? Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK)
                : Errors.unknownResult(Errors.unknown(
                        Reason.READBACK_MISMATCH,
                        "Bitwig reported the project open, but the selected project's file is " + selected
                                + ", not this one (a project of the same name). Inspect status, never retry."));
        result.addProperty("selectedFile", selected == null ? null : selected.toString());
        op.result.complete(opened(result, name, file, bridge));
    }

    private JsonObject opened(JsonObject result, String name, Path file, SaveAsAccess bridge) {
        result.addProperty("file", file.toString());
        result.addProperty("expectedProjectName", name);
        result.addProperty("projectName", application.projectName().get());
        bridge.provenance(result);
        return result;
    }

    @Override
    public void status(HostOperation op, JsonObject out, boolean full) {
        if (full) out.add("projectSaveAs", saveAsCapability(op));
    }

    /** Binding availability for status detail full; binds on first use, never dispatches. */
    JsonObject saveAsCapability(HostOperation op) {
        JsonObject result = new JsonObject();
        result.addProperty("method", SAVE_AS);
        try {
            access.get(op);
            result.addProperty("available", true);
        } catch (RpcException error) {
            if (!error.isBindingUnavailable()) throw error;
            result.addProperty("available", false);
            result.addProperty("reason", error.getMessage());
        }
        result.addProperty(
                "binding",
                "exact_" + SharedData.hostVersions()
                        + "_hash_gated_save_project_pipeline_with_native_completion_callback");
        Results.readBy(result, Verification.FILE_READBACK);
        return result;
    }

    /** One project.saveAs or project.save {collect}: its plan once resolved, and Bitwig's completion callback. */
    private final class SaveJob implements Completion {
        final String id = JobsModule.id(kind(), session, ++sequence);
        final String method, target, startedName;
        final long started = scheduler.now(), startedNameSequence;
        final Collect collect;
        volatile ProjectSaveAsPlan plan;
        volatile boolean dispatched, done, refused, returned, abandoned;
        volatile String failure;
        volatile JsonObject verified;

        SaveJob(String method, String target, Collect collect) {
            this.method = method;
            this.target = target;
            this.collect = collect;
            this.startedName = projectState.projectName();
            this.startedNameSequence = projectState.nameSequence();
        }

        void failWithoutRelease(String message) {
            if (done) return;
            failure = message;
            done = true;
        }

        @Override
        public void completed() {
            if (!done) done = true;
            releaseIfCurrent();
        }

        @Override
        public void failed(String message, boolean refused) {
            if (!done) {
                failure = message;
                this.refused = refused;
                done = true;
            }
            releaseIfCurrent();
        }

        /** A late callback of an acked job must not release the hold of the save that replaced it. */
        private void releaseIfCurrent() {
            synchronized (holds) {
                if (pending == this) {
                    pending = null;
                    holds.release(PENDING);
                }
            }
        }
    }

    private static final class Plan {
        final ProjectSaveAsPlan save;
        final JsonObject skipped;

        private Plan(ProjectSaveAsPlan save, JsonObject skipped) {
            this.save = save;
            this.skipped = skipped;
        }

        static Plan of(ProjectSaveAsPlan save) {
            return new Plan(save, null);
        }

        static Plan skip(JsonObject result) {
            return new Plan(null, result);
        }
    }

    private void saveAs(HostOperation op, JsonObject params) {
        Path path = Path.of(params.get("path").getAsString());
        boolean overwrite = params.has("overwrite") && params.get("overwrite").getAsBoolean();
        boolean anyPath =
                params.has("allowAnyPath") && params.get("allowAnyPath").getAsBoolean();
        Path home = Path.of(System.getProperty("user.home"));
        startSave(
                op,
                SAVE_AS,
                path.toString(),
                Collect.NONE,
                bridge -> Plan.of(ProjectSaveAsPlan.resolve(path, bridge.projectsRoot(), home, overwrite, anyPath)));
    }

    private void saveInPlace(HostOperation op, Collect collect) {
        Path home = Path.of(System.getProperty("user.home"));
        startSave(
                op,
                SAVE,
                "the open project's file",
                collect,
                bridge -> Plan.of(
                        ProjectSaveAsPlan.current(bridge.projectFile(project), bridge.projectsRoot(), home, true)));
    }

    private void save(HostOperation op) {
        boolean unmarked = Boolean.FALSE.equals(projectState.modified());
        try {
            access.get(op);
        } catch (RpcException unavailable) {
            if (!unavailable.isBindingUnavailable()) throw unavailable;
            if (unmarked) {
                op.result.complete(
                        unwritten("its Save Project pipeline is unavailable here (" + unavailable.getMessage() + ")"));
                return;
            }
            saveAction(op);
            return;
        }
        Path home = Path.of(System.getProperty("user.home"));
        startSave(op, SAVE, "the open project's file", Collect.NONE, bridge -> {
            Path file = bridge.projectFile(project);
            if (unmarked) {
                if (file == null) {
                    JsonObject done = Results.alreadyMatched();
                    done.addProperty("projectModified", false);
                    return Plan.skip(done);
                }
                try {
                    return Plan.of(ProjectSaveAsPlan.current(file, bridge.projectsRoot(), home, false));
                } catch (RpcException refused) {
                    return Plan.skip(
                            unwritten("the pipeline cannot save this file in place (" + refused.getMessage() + ")"));
                }
            }
            return Plan.of(ProjectSaveAsPlan.current(file, bridge.projectsRoot(), home, false));
        });
    }

    private void saveAction(HostOperation op) {
        Action save = application.getAction(SAVE_ACTION);
        if (save == null) throw Errors.notApplied(Reason.UNKNOWN_NAME, "Save action is absent from the host catalog.");
        long before = projectState.modifiedSequence();
        scheduler.check(op);
        op.markDispatched();
        save.invoke();
        awaitSaved(op, before);
    }

    private static JsonObject unwritten(String why) {
        JsonObject done = Results.alreadyMatched();
        done.addProperty("projectModified", false);
        Results.addWarning(
                done,
                "Nothing was written: Bitwig reports no unsaved changes, but it does not mark some changes (a track's"
                        + " arm) as modified, and " + why + ", so those may not be saved.");
        return done;
    }

    private void startSave(
            HostOperation op, String method, String target, Collect collect, Function<SaveAsAccess, Plan> planner) {
        SaveAsAccess bridge = access.get(op);
        SaveJob next = new SaveJob(method, target, collect);
        String held = "A " + next.method + " to " + next.target
                + " has no native completion callback yet; follow it with jobs.get " + next.id + ".";
        synchronized (holds) {
            pending = next;
            holds.job(PENDING, () -> held, () -> next.returned, () -> {
                next.abandoned = true;
                if (pending == next) pending = null;
                holds.release(PENDING);
            });
        }
        op.result.whenComplete((result, error) -> next.returned = true);
        try {
            bridge.execute(() -> {
                try {
                    scheduler.check(op);
                    Plan planned = planner.apply(bridge);
                    if (planned.save == null) {
                        abandon(next);
                        scheduler.schedule(op, () -> op.result.complete(planned.skipped), 0);
                        return;
                    }
                    next.plan = planned.save;
                    bridge.save(
                            project,
                            next.plan.dispatchPath,
                            next.collect.external,
                            next.collect.packaged,
                            () -> {
                                scheduler.check(op);
                                op.markDispatched();
                                op.job = JobsModule.job(next.id, next.method, "unknown");
                                next.dispatched = true;
                                job = next;
                            },
                            next);
                    op.pending = () -> running(next, next.done ? "verifying" : "saving");
                    scheduler.schedule(op, () -> awaitSaveAs(op, next, bridge), 0);
                } catch (RuntimeException | Error error) {
                    if (!next.dispatched) {
                        abandon(next);
                        scheduler.fail(op, error);
                        return;
                    }
                    next.failWithoutRelease(Errors.diagnostic(error));
                    Runnable finish = () -> finishSaveAs(op, next, bridge);
                    if (!scheduler.post(finish, 0)) finish.run();
                }
            });
        } catch (RuntimeException | Error error) {
            abandon(next);
            throw error;
        }
    }

    /** A save that failed before dispatch gives the job slot back. */
    private void abandon(SaveJob next) {
        synchronized (holds) {
            if (pending == next) {
                pending = null;
                holds.release(PENDING);
            }
        }
    }

    private void awaitSaveAs(HostOperation op, SaveJob current, SaveAsAccess bridge) {
        scheduler.poll(
                op,
                scheduler.deadlineUntil(op),
                () -> current.done
                        && (current.failure != null || current.verified != null || saveObserved(current.plan)),
                done -> finishSaveAs(op, current, bridge));
    }

    private void verifyAsync(HostOperation op, SaveJob current, SaveAsAccess bridge, Consumer<JsonObject> onResult) {
        JsonObject cached = current.verified;
        if (cached != null) {
            onResult.accept(cached.deepCopy());
            return;
        }
        if (!saveObserved(current.plan)) {
            onResult.accept(null);
            return;
        }
        scheduler.afterNative(
                op,
                bridge::execute,
                () -> bridge.projectFile(project),
                selected -> onResult.accept(verify(current, bridge, sameFile(current.plan.file, selected))));
    }

    private JsonObject verify(SaveJob current, SaveAsAccess bridge, boolean settleReady) {
        JsonObject cached = current.verified;
        if (cached != null) return cached.deepCopy();
        if (!saveObserved(current.plan)) return null;
        if (settleReady)
            projectState.settleExpectedName(current.plan.name, current.startedName, current.startedNameSequence);
        JsonObject result = Results.outcome(Outcome.APPLIED, Verification.FILE_READBACK);
        evidence(result, current, bridge);
        current.verified = result;
        return result.deepCopy();
    }

    private boolean saveObserved(ProjectSaveAsPlan plan) {
        return ProjectSaveAsPlan.Stat.of(plan.file).writtenSince(plan.before)
                && Boolean.FALSE.equals(projectState.modified())
                && plan.name.equals(application.projectName().get());
    }

    private void finishSaveAs(HostOperation op, SaveJob current, SaveAsAccess bridge) {
        // One snapshot per poll: failure is written before done, so it is stable once done is seen.
        boolean done = current.done;
        String failure = done ? current.failure : null;
        if (failure != null) {
            String prefix = "Native save " + (current.refused ? "refused" : "failed") + ": " + failure;
            if (current.refused)
                op.result.completeExceptionally(
                        Errors.notApplied(Reason.HOST_REFUSED, prefix + ". Nothing was written."));
            else
                op.fail(
                        Errors.unknown(
                                Reason.JOB_FAILED,
                                prefix
                                        + (current.plan.contents != null
                                                ? ". Bitwig restores the previous project file from its backup; samples it already copied may be in the project folder and the project may refer to some of them; inspect the folder and status."
                                                : ". Bitwig restores a previous file from its backup, but the open project may already carry the new name/path and the project folder may exist; inspect status and the folder.")));
            return;
        }
        if (done) {
            verifyAsync(
                    op,
                    current,
                    bridge,
                    verified -> op.result.complete(verified != null ? verified : running(current, "verifying")));
            return;
        }
        op.result.complete(running(current, "saving"));
    }

    private JsonObject running(SaveJob current, String phase) {
        return JobsModule.running(
                current.id,
                current.method,
                phase,
                TimeUnit.NANOSECONDS.toMillis(scheduler.now() - current.started),
                current.abandoned);
    }

    private void evidence(JsonObject result, SaveJob current, SaveAsAccess bridge) {
        ProjectSaveAsPlan plan = current.plan;
        ProjectSaveAsPlan.Stat file = ProjectSaveAsPlan.Stat.of(plan.file);
        result.addProperty("file", plan.file.toString());
        result.addProperty("projectFolder", plan.folder.toString());
        result.addProperty("createdProjectFolder", plan.newFolder);
        result.addProperty("overwrote", plan.before.exists);
        result.addProperty("fileWritten", file.writtenSince(plan.before));
        if (file.exists) result.addProperty("fileBytes", file.size);
        result.addProperty("expectedProjectName", plan.name);
        result.addProperty("projectName", application.projectName().get());
        result.add("projectModified", Results.modified(projectState.modified()));
        if (plan.contents != null) {
            result.add(COLLECT, current.collect.json());
            // Only a finished, successful save has a meaningful folder diff; an unreadable folder reads as null.
            if (current.done && current.failure == null) {
                List<String> files = plan.copied();
                if (files == null) result.add("copied", JsonNull.INSTANCE);
                else {
                    JsonArray copied = new JsonArray();
                    files.forEach(copied::add);
                    result.add("copied", copied);
                }
            }
        }
        bridge.provenance(result);
        result.addProperty("verificationScope", "native_callback_file_and_model_flags_not_reopen");
    }

    @Override
    public String kind() {
        return "saveAs";
    }

    /** The current save: a running handle until Bitwig's callback, then the original call's result evaluated now. */
    @Override
    public void job(HostOperation op, String id) {
        scheduler.check(op);
        SaveJob current = job;
        if (current == null || !current.dispatched || !current.id.equals(id)) {
            JobsModule.lost(op, id);
            return;
        }
        if (!current.done) {
            op.result.complete(running(current, "saving"));
            return;
        }
        SaveAsAccess bridge = access.get(op);
        String failure = current.failure;
        if (failure == null) {
            verifyAsync(op, current, bridge, verified -> completeJob(op, current, bridge, null, verified));
            return;
        }
        completeJob(op, current, bridge, failure, null);
    }

    private void completeJob(
            HostOperation op, SaveJob current, SaveAsAccess bridge, String failure, JsonObject verified) {
        if (verified != null) {
            op.result.complete(JobsModule.ended(verified, current.id, current.method, "completed", current.abandoned));
            return;
        }
        JsonObject row = new JsonObject();
        Outcome outcome = failure != null ? current.refused ? Outcome.NOT_APPLIED : Outcome.UNKNOWN : Outcome.UNKNOWN;
        Results.stamp(row, outcome, Verification.FILE_READBACK);
        if (failure != null) {
            row.addProperty("reason", (current.refused ? Reason.HOST_REFUSED : Reason.JOB_FAILED).wire());
            row.addProperty("failure", failure);
        } else row.addProperty("reason", Reason.READBACK_MISMATCH.wire());
        evidence(row, current, bridge);
        op.result.complete(JobsModule.ended(row, current.id, current.method, "completed", current.abandoned));
    }
}
