package dev.bitwigagent.project;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.Gson;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.FileJobsTest;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.recovery.JobsModule;
import java.io.IOException;
import java.nio.file.*;
import java.util.*;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;

/** Host-free project.saveAs: path planning on a temporary tree and a simulated native save; not native acceptance. */
public final class ProjectModuleTest {
    private static final List<Path> temporary = new ArrayList<>();

    @AfterAll
    static void deleteTemporaryTrees() throws Exception {
        for (Path tree : temporary) delete(tree);
    }

    @Test
    void validationIsStrict() {
        ProjectModule.validateParams(
                "project.saveAs", params(TestPaths.absolute("/home/u/Bitwig Studio/Projects/Song/Song.bwproject")));
        for (String bad : List.of(
                "relative/Song/Song.bwproject",
                "/p/Song/Song.txt",
                "/p/Song/.bwproject",
                "/p/Song/ Song.bwproject",
                "/p/Song/Song .bwproject",
                "/p/.hidden/.hidden.bwproject",
                "/p/template/template.bwproject",
                "/p/Song/auto-backups/Song/Song.bwproject",
                TestPaths.absolute("/p/Song/Auto-Backups/Song/Song.bwproject"),
                TestPaths.absolute("/p/Song/AUTO-BACKUPS/v2.bwproject"),
                "/p/../Song/Song.bwproject",
                "/Song.bwproject",
                TestPaths.absolute("/"),
                "~/Song/Song.bwproject")) invalid(params(bad), bad);
        assertInvalidParams(() -> ProjectModule.validateParams("project.open", params(TestPaths.absolute("/"))));
        assertInvalidParams(() -> ProjectModule.openedName(FileJobsTest.missingDrivePath("Z:\\")));
        invalid(new JsonObject(), "missing path");
        JsonObject extra = params("/p/Song/Song.bwproject");
        extra.addProperty("force", true);
        invalid(extra, "unknown field");
        JsonObject flag = params("/p/Song/Song.bwproject");
        flag.addProperty("overwrite", 1);
        invalid(flag, "overwrite must be boolean");
        flag = params("/p/Song/Song.bwproject");
        flag.addProperty("allowAnyPath", "yes");
        invalid(flag, "allowAnyPath must be boolean");
        JsonObject saveExtra = new JsonObject();
        saveExtra.addProperty("path", "/p/Song/Song.bwproject");
        {
            RpcException expected =
                    assertThrows(RpcException.class, () -> ProjectModule.validateParams("project.save", saveExtra));
            assertTrue(expected.reason.wire().equals("invalid_params"), "project.save still takes no parameters");
        }
    }

    @Test
    void ungatedHostIsUnavailable() throws IOException {
        HostFixture fixture = new HostFixture();
        ProjectModule module = fixture.services.projectModule(null);
        JsonObject capability = module.saveAsCapability(new HostOperation(fixture.tasks.after(5000)));
        assertTrue(
                !capability.get("available").getAsBoolean() && capability.has("reason"),
                "capabilities report the binding unavailable off the gated host");
        HostOperation op = fixture.submit(
                module,
                "project.saveAs",
                params(temp("bwa-gate").resolve("S/S.bwproject").toString()));
        fixture.next();
        assertRpcError("host_mismatch", op);
        assertTrue(fixture.services.holds.list().isEmpty(), "nothing is in flight");
    }

    @Test
    void aNativeSaveThatThrowsAfterDispatchKeepsHoldAckable() throws IOException {
        Sim sim = new Sim();
        sim.throwAfter = true;
        HostOperation op = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        JsonObject result = assertUnknown("job_failed", op);
        assertEquals(
                "saveAs:t:1",
                result.getAsJsonObject("job").get("id").getAsString(),
                "the unknown result names its job");
        assertEquals(1, sim.holds().size());
        assertTrue(sim.holds().get(0).ackable);
        assertRpcError("busy", sim.call("project.save", 5000));
        JsonObject job = sim.job("saveAs:t:1");
        assertEquals("unknown", job.get("outcome").getAsString());
        assertEquals("job_failed", job.get("reason").getAsString());
        sim.fixture.services.holds.ack("project.saveAs");
        assertTrue(sim.holds().isEmpty());
        sim.throwAfter = false;
        sim.openProject("Other");
        HostOperation save = sim.call("project.save", 5000);
        assertFalse(save.result.isCompletedExceptionally(), "project.save is admitted again");

        Sim lateCallback = new Sim();
        lateCallback.throwAfter = true;
        HostOperation failed = lateCallback.start(lateCallback.root.resolve("Late/Late.bwproject"), false);
        lateCallback.drain();
        assertUnknown("job_failed", failed);
        assertEquals(1, lateCallback.holds().size());
        lateCallback.late.completed();
        assertTrue(lateCallback.holds().isEmpty());
        assertEquals("job_failed", lateCallback.job("saveAs:t:1").get("reason").getAsString());
        lateCallback.late.failed("late failure", false);
        assertTrue(lateCallback.holds().isEmpty());
    }

    @Test
    void completedSaveStaysAppliedAfterLaterProjectEdits() throws IOException {
        Sim sim = new Sim();
        sim.fixture.project.child("isModified").emit(true);
        HostOperation op = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        assertOutcome("applied", op);
        sim.fixture.project.child("isModified").emit(true);
        sim.fixture.application.child("projectName").emit("Other");
        JsonObject job = sim.job("saveAs:t:1");
        assertEquals("applied", job.get("outcome").getAsString());
        assertEquals("file_readback", job.get("verification").getAsString());
        assertEquals("Song", job.get("projectName").getAsString());
        assertFalse(job.get("projectModified").getAsBoolean());

        Sim late = new Sim();
        late.silent = true;
        HostOperation running = late.start(late.root.resolve("Late/Late.bwproject"), false, 150);
        late.drainUntil(running);
        assertRunning(running);
        Path folder = Files.createDirectories(late.root.resolve("Late"));
        Files.createFile(folder.resolve(ProjectSaveAsPlan.MARKER));
        Files.write(folder.resolve("Late.bwproject"), new byte[] {42});
        late.fixture.project.child("isModified").emit(false);
        late.fixture.application.child("projectName").emit("Late");
        late.late.completed();
        assertEquals("applied", late.job("saveAs:t:1").get("outcome").getAsString());
        late.fixture.project.child("isModified").emit(true);
        assertEquals("applied", late.job("saveAs:t:1").get("outcome").getAsString());
    }

    @Test
    void previousJobRemainsQueryableWhileNextSavePlans() throws IOException {
        Sim sim = new Sim();
        sim.fixture.project.child("isModified").emit(true);
        HostOperation first = sim.start(sim.root.resolve("First/First.bwproject"), false);
        sim.drain();
        assertOutcome("applied", first);

        HostOperation second = sim.start(sim.root.resolve("Second/Second.bwproject"), false);
        sim.fixture.next();
        assertEquals(1, sim.document.size());
        assertEquals(1, sim.holds().size());
        JsonObject firstId = new JsonObject();
        firstId.addProperty("id", "saveAs:t:1");
        HostOperation queryFirst = sim.fixture.submit(sim.jobs, "jobs.get", firstId);
        sim.fixture.next();
        assertEquals("applied", queryFirst.result.join().get("outcome").getAsString());
        JsonObject secondId = new JsonObject();
        secondId.addProperty("id", "saveAs:t:2");
        HostOperation querySecond = sim.fixture.submit(sim.jobs, "jobs.get", secondId);
        sim.fixture.next();
        assertUnknown("not_observed", querySecond);
        HostOperation concurrent = sim.start(sim.root.resolve("Third/Third.bwproject"), false);
        sim.fixture.next();
        assertRpcError("busy", concurrent);

        sim.drain();
        assertOutcome("applied", second);
        assertEquals("applied", sim.job("saveAs:t:2").get("outcome").getAsString());
    }

    @Test
    void ackGivesUpAJobWhoseRequestReturned() throws IOException {
        Sim silent = new Sim();
        silent.silent = true;
        HostOperation running = silent.start(silent.root.resolve("Song/Song.bwproject"), false, 5000);
        silent.step();
        assertRpcError("busy", () -> silent.fixture.services.holds.ack("project.saveAs"));
        silent.drainUntil(running);
        assertRunning(running);
        silent.fixture.services.holds.ack("project.saveAs");
        assertTrue(silent.holds().isEmpty(), "ack released the save hold");
        assertEquals("running", state(silent.job("saveAs:t:1")), "jobs.get still follows it");
        assertTrue(
                silent.job("saveAs:t:1")
                        .getAsJsonObject("job")
                        .get("acknowledged")
                        .getAsBoolean(),
                "the handle says the save was acknowledged");
        silent.silent = false;
        silent.openProject("Other");
        HostOperation save = silent.call("project.save", 5000);
        assertFalse(save.result.isCompletedExceptionally(), "project.save is no longer busy");
    }

    @Test
    void aLateCallbackOfAnAckedSaveKeepsTheNextSaveHeld() throws IOException {
        Sim silent = new Sim();
        silent.silent = true;
        HostOperation first = silent.start(silent.root.resolve("Song/Song.bwproject"), false, 150);
        silent.drainUntil(first);
        ProjectModule.Completion stale = silent.late;
        silent.fixture.services.holds.ack("project.saveAs");
        HostOperation second = silent.start(silent.root.resolve("Again/Again.bwproject"), false, 150);
        silent.drainUntil(second);
        assertEquals(
                "saveAs:t:2",
                assertRunning(second).getAsJsonObject("job").get("id").getAsString());
        stale.completed();
        assertEquals(1, silent.holds().size(), "the first save's callback leaves the second save held");
        silent.late.completed();
        assertTrue(silent.holds().isEmpty(), "its own callback releases it");
    }

    @Test
    void executeFailureGivesTheJobSlotBack() throws IOException {
        Sim sim = new Sim();
        sim.executeFails = true;
        HostOperation op = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        assertRpcError("not_ready", op);
        assertTrue(sim.holds().isEmpty() && sim.dispatches == 0, "nothing was dispatched or held");
        assertUnknown("not_observed", sim.jobsGet("saveAs:t:1"));
    }

    @Test
    void planningMirrorsNativeFolderRules() throws IOException {
        Path home = temp("bwa-saveas"), root = Files.createDirectories(home.resolve("Bitwig Studio/Projects"));
        Files.createFile(root.resolve(ProjectSaveAsPlan.MARKER)); // Bitwig ignores markers in the projects root chain.
        ProjectSaveAsPlan plan =
                ProjectSaveAsPlan.resolve(root.resolve("Song/Song.bwproject"), root, home, false, false);
        assertTrue(
                plan.dispatchPath.equals(root.resolve("Song.bwproject"))
                        && plan.folder.equals(root.resolve("Song"))
                        && plan.newFolder
                        && plan.name.equals("Song")
                        && !plan.before.exists,
                "new project is dispatched as <dir>/Name.bwproject so Bitwig creates <dir>/Name/");
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Song.bwproject"), root, home, false, false));
        Files.createDirectories(root.resolve("plain"));
        RpcException plain = assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(root.resolve("plain/Song.bwproject"), root, home, false, false));
        assertTrue(
                plain.getMessage().contains("save to " + root.resolve("plain/Song/Song.bwproject")),
                "the refusal names the path that works: " + plain.getMessage());
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Song/Other.bwproject"), root, home, false, false));
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Missing/Song/Song.bwproject"), root, home, false, false));
        assertRpcError(
                "path_not_allowed",
                () -> ProjectSaveAsPlan.resolve(home.resolve("Song/Song.bwproject"), root, home, false, false));
        assertRpcError(
                "path_not_allowed",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Song/Song.bwproject"), null, home, false, false));
        Files.createDirectories(home.resolve("Elsewhere"));
        assertTrue(
                ProjectSaveAsPlan.resolve(home.resolve("Elsewhere/Song/Song.bwproject"), root, home, false, true)
                        .newFolder,
                "allowAnyPath lifts only the root check");
        Path outside = temp("bwa-outside");
        boolean linked = false;
        try {
            Files.createSymbolicLink(root.resolve("link"), outside);
            linked = true;
        } catch (FileSystemException e) {
            if (!System.getProperty("os.name", "").toLowerCase(Locale.ROOT).contains("win")) throw e;
        }
        if (linked)
            assertRpcError(
                    "path_not_allowed",
                    () -> ProjectSaveAsPlan.resolve(
                            root.resolve("link/Song/Song.bwproject"), root, home, false, false));

        Path existing = Files.createDirectories(root.resolve("Existing"));
        Path realExisting = existing.toRealPath();
        Files.createFile(existing.resolve(ProjectSaveAsPlan.MARKER));
        Files.createDirectories(existing.resolve("versions"));
        plan = ProjectSaveAsPlan.resolve(existing.resolve("Alt.bwproject"), root, home, false, false);
        assertTrue(
                plan.dispatchPath.equals(existing.resolve("Alt.bwproject"))
                        && plan.folder.equals(realExisting)
                        && !plan.newFolder,
                "inside an existing project folder the file is saved where named");
        assertTrue(
                ProjectSaveAsPlan.resolve(existing.resolve("versions/V2.bwproject"), root, home, false, false)
                        .folder
                        .equals(realExisting),
                "subfolders belong to the nearest marked project folder");
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(existing.resolve("missing/V2.bwproject"), root, home, false, false));
        Files.createDirectories(existing.resolve("Folder.bwproject"));
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(existing.resolve("Folder.bwproject"), root, home, true, false));
        Files.write(existing.resolve("Existing.bwproject"), new byte[] {1, 2, 3});
        assertRpcError(
                "target_exists",
                () -> ProjectSaveAsPlan.resolve(existing.resolve("Existing.bwproject"), root, home, false, false));
        plan = ProjectSaveAsPlan.resolve(existing.resolve("Existing.bwproject"), root, home, true, false);
        assertTrue(
                plan.before.exists && plan.before.size == 3,
                "overwrite records the previous file for change detection");

        Files.createDirectories(root.resolve("Empty"));
        plan = ProjectSaveAsPlan.resolve(root.resolve("Empty/Empty.bwproject"), root, home, false, false);
        assertTrue(
                !plan.newFolder && plan.dispatchPath.equals(root.resolve("Empty.bwproject")),
                "an empty unmarked folder is adopted like Bitwig does");
        Files.createDirectories(root.resolve("Busy"));
        Files.createFile(root.resolve("Busy/notes.txt"));
        assertRpcError(
                "target_exists",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Busy/Busy.bwproject"), root, home, true, false));

        Path stray = Files.createFile(home.resolve("Bitwig Studio").resolve(ProjectSaveAsPlan.MARKER));
        assertRpcError(
                "invalid_target",
                () -> ProjectSaveAsPlan.resolve(root.resolve("Fresh/Fresh.bwproject"), root, home, false, false));
        Files.delete(stray);

        ProjectSaveAsPlan.Stat none = ProjectSaveAsPlan.Stat.of(root.resolve("nothing.bwproject"));
        Path written = Files.write(root.resolve("w.bwproject"), new byte[] {1});
        assertTrue(
                ProjectSaveAsPlan.Stat.of(written).writtenSince(none)
                        && !ProjectSaveAsPlan.Stat.of(written).writtenSince(ProjectSaveAsPlan.Stat.of(written)),
                "a file counts as written only if new or changed and nonempty");
    }

    @Test
    void appliedSaveNeedsCallbackFileFlagAndName() throws IOException {
        Sim sim = new Sim();
        sim.fixture.project.child("isModified").emit(true);
        HostOperation op = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        JsonObject result = assertOutcome("applied", op);
        assertTrue(
                sim.dispatches == 1 && sim.dispatched.equals(sim.root.resolve("Song.bwproject")),
                "one dispatch at the planned native path");
        assertTrue(
                result.get("createdProjectFolder").getAsBoolean()
                        && !result.get("overwrote").getAsBoolean()
                        && result.get("projectName").getAsString().equals("Song")
                        && result.get("fileBytes").getAsLong() > 0
                        && !result.has("status"),
                "applied only with callback, written file, isModified=false and the new name");
        assertTrue(sim.holds().isEmpty(), "completed callback leaves nothing in flight");
        JsonObject job = sim.job("saveAs:t:1");
        assertTrue(
                job.getAsJsonObject("job").get("method").getAsString().equals("project.saveAs")
                        && state(job).equals("completed")
                        && job.get("outcome").getAsString().equals("applied")
                        && job.get("fileBytes").getAsLong() > 0,
                "jobs.get returns the save's own result with job attached");
        HostOperation again = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        assertRpcError("target_exists", again);
        assertTrue(sim.dispatches == 1, "existing target is refused before dispatch");
        assertTrue(
                sim.job("saveAs:t:1").get("outcome").getAsString().equals("applied"),
                "a save refused before dispatch keeps the previous job current");
        assertUnknown("not_observed", sim.jobsGet("saveAs:t:2"));
        // Name must change too: a stale name keeps the result unknown.
        Sim stale = new Sim();
        stale.renames = false;
        op = stale.start(stale.root.resolve("Other/Other.bwproject"), false, 150);
        stale.drainUntil(op);
        result = assertRunning(op);
        assertTrue(
                result.getAsJsonObject("job").get("id").getAsString().equals("saveAs:t:1")
                        && result.getAsJsonObject("job")
                                .getAsJsonObject("progress")
                                .get("phase")
                                .getAsString()
                                .equals("verifying"),
                "completion without the expected project name is still verifying");
        job = stale.job("saveAs:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("unknown")
                        && job.get("reason").getAsString().equals("readback_mismatch"),
                "jobs.get reports the mismatch after completion");
    }

    @Test
    void refusalsAndFailuresKeepTheirOutcome() throws IOException {
        Sim refused = new Sim();
        refused.refusal = "Project is already in the process of being saved";
        HostOperation op = refused.start(refused.root.resolve("Song/Song.bwproject"), false);
        refused.drain();
        RpcException error = assertRpcError("host_refused", op);
        assertTrue(!error.unknown && error.getMessage().contains("already"), "native refusal is an error");
        JsonObject job = refused.job("saveAs:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("not_applied")
                        && job.get("reason").getAsString().equals("host_refused")
                        && job.get("failure").getAsString().contains("already"),
                "jobs.get keeps the refusal");
        Sim failed = new Sim();
        failed.failure = "IOException: disk full";
        op = failed.start(failed.root.resolve("Song/Song.bwproject"), false);
        failed.drain();
        assertTrue(
                assertUnknown("job_failed", op).get("message").getAsString().contains("disk full"),
                "native failure after the job started is unknown");
        assertTrue(failed.holds().isEmpty(), "a failure callback also ends the job");
        assertTrue(
                failed.job("saveAs:t:1").get("outcome").getAsString().equals("unknown"),
                "jobs.get keeps the failure unknown");
    }

    @Test
    void missingCallbackStaysInFlightAndUnknown() throws IOException {
        Sim silent = new Sim();
        silent.silent = true;
        HostOperation op = silent.start(silent.root.resolve("Song/Song.bwproject"), false, 150);
        silent.drainUntil(op);
        JsonObject result = assertRunning(op);
        assertTrue(
                result.getAsJsonObject("job")
                                .getAsJsonObject("progress")
                                .get("phase")
                                .getAsString()
                                .equals("saving")
                        && result.getAsJsonObject("job").get("id").getAsString().equals("saveAs:t:1"),
                "no callback within the wait is a running handle with its job, never retried");
        assertTrue(
                silent.dispatches == 1
                        && silent.holds().size() == 1
                        && silent.holds().get(0).ackable,
                "a pending native save whose request returned is a job hold ack may give up");
        HostOperation busy = silent.start(silent.root.resolve("Again/Again.bwproject"), false);
        silent.drain();
        assertTrue(assertRpcError("busy", busy).next.contains("jobs.get saveAs:t:1"), "busy points at jobs.get");
        HostOperation save = silent.fixture.submit(silent.module, "project.save", new JsonObject());
        silent.drain();
        assertRpcError("busy", save);
        JsonObject job = silent.job("saveAs:t:1");
        assertTrue(state(job).equals("running") && !job.has("outcome"), "jobs.get reports running until the callback");
        silent.late.completed();
        assertTrue(silent.holds().isEmpty(), "a late callback ends the job");
        assertTrue(state(silent.job("saveAs:t:1")).equals("completed"), "jobs.get then evaluates the save");
    }

    @Test
    void collectValidationIsStrict() {
        for (String good : List.of("{\"external\":true}", "{\"packaged\":true,\"external\":false}"))
            ProjectModule.validateParams("project.save", collectParams(good));
        for (String bad :
                List.of("true", "{}", "{\"external\":false}", "{\"external\":1}", "{\"samples\":true}", "null"))
            assertRpcError("invalid_params", () -> ProjectModule.validateParams("project.save", collectParams(bad)));
    }

    @Test
    void collectSavesTheOpenProjectInPlaceAndListsTheCopies() throws IOException {
        Sim sim = new Sim();
        Path folder = sim.openProject("Song");
        Files.createDirectories(folder.resolve("auto-backups/Song"));
        Files.write(folder.resolve("auto-backups/Song/old.bwproject"), new byte[] {1});
        sim.fixture.project.child("isModified").emit(true);
        JsonObject result = assertOutcome("applied", sim.collect("{\"external\":true}"));
        assertTrue(
                sim.dispatches == 1 && sim.dispatched.equals(sim.file) && sim.collected[0] && !sim.collected[1],
                "one dispatch of the project's own file with the external flag");
        String expectedCopied =
                new Gson().toJson(List.of(Path.of("samples", "Song-kick.wav").toString()));
        assertEquals(expectedCopied, result.get("copied").toString(), "the copy, not the backup");
        assertEquals(
                "{\"external\":true,\"packaged\":false}", result.get("collect").toString());
        assertTrue(
                result.get("fileWritten").getAsBoolean()
                        && !result.get("createdProjectFolder").getAsBoolean(),
                "written in place");
        assertTrue(Files.exists(sim.externals.get(0)), "the original stays");
        Path moved = Files.move(folder, folder.resolveSibling("Moved"));
        JsonObject latched = sim.job("saveAs:t:1");
        assertEquals("applied", latched.get("outcome").getAsString());
        assertEquals(expectedCopied, latched.get("copied").toString());
        Files.move(moved, folder);
        JsonObject job = sim.job("saveAs:t:1");
        assertTrue(
                job.getAsJsonObject("job").get("method").getAsString().equals("project.save")
                        && job.get("outcome").getAsString().equals("applied")
                        && job.get("copied").getAsJsonArray().size() == 1,
                "jobs.get follows a collect like a save-as");
        Sim unreadable = new Sim();
        Path unreadableFolder = unreadable.openProject("Unreadable");
        unreadable.silent = true;
        assertRunning(unreadable.collect("{\"external\":true}"));
        Path movedUnreadable = Files.move(unreadableFolder, unreadableFolder.resolveSibling("MovedUnreadable"));
        unreadable.late.completed();
        assertTrue(
                unreadable.job("saveAs:t:1").get("copied").isJsonNull(),
                "a folder that cannot be listed reads null, not an error");
        Files.move(movedUnreadable, unreadableFolder);
        Sim packagedOnly = new Sim();
        packagedOnly.openProject("Kit");
        JsonObject packaged = assertOutcome("applied", packagedOnly.collect("{\"packaged\":true}"));
        assertTrue(
                !packagedOnly.collected[0]
                        && packagedOnly.collected[1]
                        && packaged.get("copied").getAsJsonArray().isEmpty(),
                "packaged alone leaves external samples where they are");
    }

    @Test
    void saveWithNothingMarkedModifiedWritesTheOwnFileThroughThePipeline() throws IOException {
        Sim sim = new Sim();
        sim.openProject("Song");
        JsonObject result = assertOutcome("applied", sim.call("project.save", 5000));
        assertTrue(
                sim.dispatches == 1 && sim.dispatched.equals(sim.file) && !sim.collected[0] && !sim.collected[1],
                "Bitwig leaves isModified false after a track's arm: the own file is saved without collecting");
        assertTrue(
                result.get("verification").getAsString().equals("file_readback")
                        && result.get("fileWritten").getAsBoolean()
                        && !result.get("projectModified").getAsBoolean()
                        && !result.has("collect")
                        && !result.has("copied"),
                "confirmed by the callback and the rewritten file, with no collect fields");
        Sim untitled = new Sim();
        JsonObject nothing = assertOutcome("already_matched", untitled.call("project.save", 5000));
        assertTrue(
                untitled.dispatches == 0 && untitled.holds().isEmpty() && !nothing.has("warnings"),
                "an untitled project has no file to write: already_matched, nothing dispatched or held");
        Sim backup = new Sim();
        Path folder = backup.openProject("Song");
        backup.file = Files.write(
                Files.createDirectories(folder.resolve("auto-backups/Song")).resolve("Song [1].bwproject"),
                new byte[] {1});
        JsonObject warned = assertOutcome("already_matched", backup.call("project.save", 5000));
        assertTrue(
                warned.get("warnings").toString().contains("may not be saved")
                        && warned.get("warnings").toString().contains("auto-backups")
                        && backup.dispatches == 0
                        && backup.holds().isEmpty(),
                "a file the pipeline cannot save in place stays already_matched with a warning");
    }

    @Test
    void saveUnmarkedReleasesHoldBeforeSchedulingASingleCompletion() throws IOException {
        Sim backup = new Sim();
        Path folder = backup.openProject("Song");
        backup.file = Files.write(
                Files.createDirectories(folder.resolve("auto-backups/Song")).resolve("Song [1].bwproject"),
                new byte[] {1});
        HostOperation op = backup.fixture.submit(
                backup.module, "project.save", new JsonObject(), backup.fixture.tasks.after(5000));
        boolean[] releasedAtCompletion = {false};
        op.result.whenComplete(
                (result, error) -> releasedAtCompletion[0] = backup.holds().isEmpty());
        backup.fixture.next();
        assertEquals(1, backup.holds().size());
        assertEquals(1, backup.document.size());
        backup.document.removeFirst().run();
        assertTrue(backup.holds().isEmpty());
        assertEquals(1, backup.fixture.tasks.size());
        backup.fixture.next();
        assertTrue(backup.fixture.tasks.isEmpty());
        assertTrue(releasedAtCompletion[0]);
        JsonObject warned = assertOutcome("already_matched", op);
        assertTrue(warned.get("warnings").toString().contains("auto-backups"));

        Sim untitled = new Sim();
        HostOperation untitledOp = untitled.fixture.submit(
                untitled.module, "project.save", new JsonObject(), untitled.fixture.tasks.after(5000));
        boolean[] untitledReleased = {false};
        untitledOp.result.whenComplete(
                (result, error) -> untitledReleased[0] = untitled.holds().isEmpty());
        untitled.fixture.next();
        untitled.document.removeFirst().run();
        assertTrue(untitled.holds().isEmpty());
        assertEquals(1, untitled.fixture.tasks.size());
        untitled.fixture.next();
        assertTrue(untitled.fixture.tasks.isEmpty());
        assertTrue(untitledReleased[0]);
        JsonObject nothing = assertOutcome("already_matched", untitledOp);
        assertFalse(nothing.has("warnings"));
    }

    @Test
    void collectRefusesWhatWouldOpenADialogOrMoveTheProject() throws IOException {
        Sim untitled = new Sim();
        RpcException error = assertRpcError("invalid_target", untitled.collect("{\"external\":true}"));
        assertTrue(
                error.getMessage().contains("untitled") && error.next.contains("project.saveAs"),
                "an untitled project is refused with project.saveAs as next");
        Sim backup = new Sim();
        Path folder = backup.openProject("Song");
        backup.file = Files.write(
                Files.createDirectories(folder.resolve("auto-backups/Song")).resolve("Song [1].bwproject"),
                new byte[] {1});
        assertTrue(
                assertRpcError("invalid_target", backup.collect("{\"external\":true}"))
                        .getMessage()
                        .contains("auto-backups"),
                "an auto-backups copy would open the Save dialog");
        backup.file = Files.write(
                Files.createDirectories(folder.resolve("auto-backups/Song/versions"))
                        .resolve("Song [2].bwproject"),
                new byte[] {1});
        assertTrue(
                assertRpcError("invalid_target", backup.collect("{\"external\":true}"))
                        .getMessage()
                        .contains("auto-backups"),
                "a versions copy inside auto-backups is refused too");
        Sim loose = new Sim();
        loose.file = Files.write(loose.home.resolve("Loose.bwproject"), new byte[] {1});
        assertTrue(
                assertRpcError("invalid_target", loose.collect("{\"external\":true}"))
                        .getMessage()
                        .contains("not inside a project folder"),
                "a file outside a project folder would be moved");
        assertTrue(
                untitled.dispatches + backup.dispatches + loose.dispatches == 0
                        && untitled.holds().isEmpty()
                        && backup.holds().isEmpty()
                        && loose.holds().isEmpty(),
                "nothing dispatched or held");
    }

    @Test
    void aFailedCollectSaysWhatMayAlreadyBeCopied() throws IOException {
        Sim failed = new Sim();
        failed.openProject("Song");
        failed.failure = "IOException: disk full";
        JsonObject result = assertUnknown("job_failed", failed.collect("{\"external\":true}"));
        assertTrue(
                result.get("message").getAsString().contains("samples it already copied"),
                "the failure names the partial copy");
        assertFalse(failed.job("saveAs:t:1").has("copied"), "a failed collect has no folder diff");
    }

    @Test
    void aRunningCollectKeepsProjectSavesBusy() throws IOException {
        Sim silent = new Sim();
        silent.openProject("Song");
        silent.silent = true;
        JsonObject result = assertRunning(silent.collect("{\"external\":true}"));
        assertEquals("saveAs:t:1", result.getAsJsonObject("job").get("id").getAsString());
        assertEquals(
                "project.save",
                result.getAsJsonObject("job").get("method").getAsString(),
                "the handle names the running method");
        HostOperation busy = silent.fixture.submit(silent.module, "project.save", new JsonObject());
        silent.drain();
        assertTrue(
                assertRpcError("busy", busy).getMessage().contains("project.save is still running"),
                "the busy message names the running method");
        assertTrue(
                silent.holds().get(0).description.contains("project.save to the open project's file"),
                "the hold names it too");
    }

    @Test
    void anOpenIsAppliedOnceBitwigReportsItAndTheControllerFollowsTheProject() throws IOException {
        Sim sim = new Sim();
        sim.openProject("Song");
        Path other = sim.root.resolve("Other/Other.bwproject");
        Files.createDirectories(other.getParent());
        Files.write(other, new byte[] {1});
        JsonObject result = assertOutcome("applied", sim.open(other, 5000));
        assertTrue(
                sim.dispatched.equals(other)
                        && result.get("projectName").getAsString().equals("Other")
                        && result.get("expectedProjectName").getAsString().equals("Other")
                        && result.get("file").getAsString().equals(other.toString()),
                "the controller reads the opened project's name: " + result);
        assertEquals(other.toString(), result.get("selectedFile").getAsString());
        assertEquals("native_readback", result.get("verification").getAsString());
        assertEquals(
                Boolean.TRUE,
                sim.fixture.services.projectState.readiness().ready,
                "project.open waits for projectReady before returning applied");
        assertOutcome("already_matched", sim.open(sim.file, 5000));
        assertEquals(1, sim.dispatches, "the open project's own file sends nothing");
    }

    @Test
    void anOpenReturnsUnknownWhenReadinessDoesNotSettleBeforeDeadline() throws IOException {
        Sim sim = new Sim();
        sim.openProject("Song");
        Path other = sim.root.resolve("Other/Other.bwproject");
        Files.createDirectories(other.getParent());
        Files.write(other, new byte[] {1});
        JsonObject result = assertUnknown("not_observed", sim.open(other, 150));
        assertTrue(
                result.get("message").getAsString().contains("readiness has not settled"),
                "deadline before 3s settle window reports unsettled readiness: " + result);
        assertEquals(Boolean.FALSE, sim.fixture.services.projectState.readiness().ready);
    }

    @Test
    void lateSaveVerificationDoesNotClearAnotherTabsSettleWindow() throws IOException {
        Sim sim = new Sim();
        sim.openProject("Draft");
        sim.silent = true;
        Path savedPath = sim.root.resolve("Song/Song.bwproject");
        HostOperation first = sim.start(savedPath, false, 150);
        sim.drainUntil(first);
        assertRunning(first);
        // Save finishes on disk while the user switches to a different tab sharing the same project name.
        Files.createDirectories(savedPath.getParent());
        Files.createFile(savedPath.getParent().resolve(ProjectSaveAsPlan.MARKER));
        Files.write(savedPath, new byte[] {42});
        sim.late.completed();
        Path otherTab = sim.root.resolve("Elsewhere/Song.bwproject");
        Files.createDirectories(otherTab.getParent());
        Files.write(otherTab, new byte[] {99});
        sim.file = otherTab;
        sim.fixture.application.child("projectName").emit("Song");
        sim.fixture.project.child("isModified").emit(false);

        JsonObject job = sim.job("saveAs:t:1");
        assertEquals("applied", job.get("outcome").getAsString());
        assertEquals(
                Boolean.FALSE,
                sim.fixture.services.projectState.readiness().ready,
                "a late save verification must not clear another tab's settle window");
    }

    @Test
    void anOpenIsAppliedOnlyWhenTheSelectedProjectIsTheFileNotOneOfTheSameName() throws IOException {
        Sim sim = new Sim();
        sim.openProject("Song");
        Path same = sim.root.resolve("Elsewhere/Song.bwproject");
        Files.createDirectories(same.getParent());
        Files.write(same, new byte[] {1});
        sim.selects = false;
        JsonObject result = assertUnknown("readback_mismatch", sim.open(same, 5000));
        assertEquals(sim.file.toString(), result.get("selectedFile").getAsString(), "the project still selected");
        sim.selects = true;
        assertOutcome("applied", sim.open(same, 5000));
        assertEquals(2, sim.dispatches);
    }

    @Test
    void openAndSaveAsMatchCanonicalPathsAcrossSymlinks() throws IOException {
        Sim sim = new Sim();
        Path linkRoot = sim.home.resolve("ProjectsLink");
        org.junit.jupiter.api.Assumptions.assumeTrue(FileJobsTest.symlink(linkRoot, sim.root), "symlinks unavailable");
        sim.canonicalizeReportedFile = true;
        sim.openProject("Song");

        Path realOther = sim.root.resolve("Other/Other.bwproject");
        Files.createDirectories(realOther.getParent());
        Files.write(realOther, new byte[] {1});
        Path linkOther = linkRoot.resolve("Other/Other.bwproject");

        JsonObject opened = assertOutcome("applied", sim.open(linkOther, 5000));
        assertEquals("native_readback", opened.get("verification").getAsString());
        assertEquals(linkOther.toString(), opened.get("file").getAsString());
        assertEquals(
                realOther.toRealPath().toString(), opened.get("selectedFile").getAsString());
        assertEquals(1, sim.dispatches);

        assertOutcome("already_matched", sim.open(linkOther, 5000));
        assertEquals(1, sim.dispatches, "symlink spelling of the selected project must hit already_matched");

        sim.fixture.project.child("isModified").emit(true);
        HostOperation saveAsOp = sim.start(linkRoot.resolve("ViaLink/ViaLink.bwproject"), false);
        sim.drain();
        assertOutcome("applied", saveAsOp);
        assertEquals(
                Boolean.TRUE,
                sim.fixture.services.projectState.readiness().ready,
                "verifyAsync settles projectReady when Bitwig reports the canonical file path");

        assertFalse(ProjectModule.sameFile(null, realOther));
        assertFalse(ProjectModule.sameFile(realOther, null));
        assertTrue(ProjectModule.sameFile(realOther, realOther));
        assertTrue(ProjectModule.sameFile(linkOther, realOther.toRealPath()));
        assertFalse(ProjectModule.sameFile(realOther, sim.root.resolve("Missing.bwproject")));
        assertFalse(ProjectModule.sameFile(sim.root.resolve("Missing.bwproject"), realOther));
        Path ioErrA = FileJobsTest.unresolvablePath("Y:\\", "A.bwproject");
        Path ioErrB = FileJobsTest.unresolvablePath("Y:\\", "B.bwproject");
        assertFalse(ProjectModule.sameFile(ioErrA, ioErrB));
    }

    @Test
    void hardLinkedProjectsInDistinctFoldersStayDistinct() throws IOException {
        Sim sim = new Sim();
        Path folderA = sim.openProject("Alpha");
        Path fileA = folderA.resolve("Alpha.bwproject");
        Path folderB = Files.createDirectories(sim.root.resolve("Beta"));
        Path fileB = folderB.resolve("Beta.bwproject");
        try {
            Files.createLink(fileB, fileA);
        } catch (UnsupportedOperationException | FileSystemException error) {
            org.junit.jupiter.api.Assumptions.assumeTrue(false, "hard links unavailable");
        }
        assertFalse(
                ProjectModule.sameFile(fileA, fileB),
                "hard links in different folders must not collapse into the same project");

        JsonObject opened = assertOutcome("applied", sim.open(fileB, 5000));
        assertEquals("Beta", opened.get("projectName").getAsString());
        assertEquals(
                1,
                sim.dispatches,
                "opening a hard-linked project in another folder must dispatch, not already_matched");

        Path sameNameB = Files.createDirectories(sim.root.resolve("Clone")).resolve("Beta.bwproject");
        Files.createLink(sameNameB, fileB);
        sim.selects = false;
        assertUnknown("readback_mismatch", sim.open(sameNameB, 5000));
        assertEquals(2, sim.dispatches);
    }

    @Test
    void anOpenThatIsRefusedFailsOrIsNotSeenIsReportedAndNeverRetried() throws IOException {
        Sim sim = new Sim();
        Path other = Files.write(sim.root.resolve("Other.bwproject"), new byte[] {1});
        assertRpcError("invalid_target", sim.open(sim.root.resolve("Missing.bwproject"), 5000));
        sim.refusal = "Application is about to quit";
        assertRpcError("host_refused", sim.open(other, 5000));
        sim.refusal = null;
        sim.failure = "IOException: unreadable";
        assertUnknown("job_failed", sim.open(other, 5000));
        sim.failure = null;
        sim.renames = false;
        sim.selects = false;
        assertUnknown("not_observed", sim.open(other, 150));
        sim.renames = true;
        sim.silent = true;
        assertTrue(
                assertUnknown("not_observed", sim.open(other, 150))
                        .get("message")
                        .getAsString()
                        .contains("has not reported"),
                "no callback by the deadline is unknown");
        assertEquals(4, sim.dispatches, "each open dispatched once");
        assertRpcError("invalid_params", () -> ProjectModule.validateParams("project.open", params("/tmp/Song.wav")));
    }

    @Test
    void saveAfterSaveAsWritesModifiedProjectThroughThePipeline() throws IOException {
        Sim sim = new Sim();
        int[] saveActions = {0};
        sim.fixture.application.on("getAction", args -> {
            FakeHost action = new FakeHost("action");
            action.on("invoke", none -> {
                saveActions[0]++;
                return null;
            });
            return action.proxy(com.bitwig.extension.controller.api.Action.class);
        });
        sim.fixture.project.child("isModified").emit(true);
        HostOperation saveAsOp = sim.start(sim.root.resolve("Song/Song.bwproject"), false);
        sim.drain();
        assertOutcome("applied", saveAsOp);
        ProjectState.Readiness afterSaveAs = sim.fixture.services.projectState.readiness();
        assertEquals(
                Boolean.TRUE,
                afterSaveAs.ready,
                "project.saveAs leaves projectReady true once the verified rename completes");
        assertTrue(
                afterSaveAs.changedMsAgo < 3000L,
                "settling saveAs keeps the real observed project-change timestamp instead of backdating it: "
                        + afterSaveAs.changedMsAgo);

        sim.fixture.project.child("isModified").emit(true);
        JsonObject saved = assertOutcome("applied", sim.call("project.save", 5000));
        assertEquals(0, saveActions[0]);
        assertEquals(2, sim.dispatches);
        assertEquals(sim.file, sim.dispatched);
        assertFalse(sim.collected[0]);
        assertFalse(sim.collected[1]);
        assertEquals("file_readback", saved.get("verification").getAsString());
        assertTrue(saved.get("fileWritten").getAsBoolean());
        assertFalse(saved.get("projectModified").getAsBoolean());
        assertEquals("Song", saved.get("projectName").getAsString());
        assertFalse(saved.has("collect"));
        assertFalse(saved.has("copied"));
        assertEquals("applied", sim.job("saveAs:t:2").get("outcome").getAsString());

        Sim unobserved = new Sim();
        unobserved.openProject("Unobserved");
        HostFixture fresh = new HostFixture();
        ProjectModule unobservedModule = fresh.services.projectModule(new ProjectModule.SaveAsAccess() {
            public void execute(Runnable work) {
                work.run();
            }

            public void provenance(JsonObject out) {
                out.addProperty("nativeVersion", "simulated");
            }

            public Path projectsRoot() {
                return unobserved.root;
            }

            public Path projectFile(Object proxy) {
                return unobserved.file;
            }

            public void save(
                    Object proxy,
                    Path path,
                    boolean external,
                    boolean packaged,
                    Runnable beforeDispatch,
                    ProjectModule.Completion done) {
                beforeDispatch.run();
                try {
                    Files.write(path, new byte[] {42, 43, 44});
                } catch (IOException error) {
                    throw new AssertionError(error);
                }
                fresh.project.child("isModified").emit(false);
                fresh.application.child("projectName").emit("Unobserved");
                done.completed();
            }

            public void open(Path path, Runnable beforeDispatch, ProjectModule.Completion done) {
                throw new AssertionError();
            }
        });
        HostOperation op = fresh.submit(unobservedModule, "project.save", new JsonObject(), fresh.tasks.after(5000));
        while (!op.result.isDone()) fresh.next();
        JsonObject result = assertOutcome("applied", op);
        assertEquals("file_readback", result.get("verification").getAsString());
        assertTrue(result.get("fileWritten").getAsBoolean());
    }

    @Test
    void modifiedSaveRefusesUntitledBackupOrLooseProjectBeforeDispatch() throws IOException {
        Sim untitled = new Sim();
        untitled.fixture.project.child("isModified").emit(true);
        RpcException error = assertRpcError("invalid_target", untitled.call("project.save", 5000));
        assertTrue(error.getMessage().contains("untitled"));
        assertFalse(error.getMessage().contains("to collect"));
        assertEquals("Save it with project.saveAs {path} first.", error.next);

        Sim backup = new Sim();
        Path folder = backup.openProject("Song");
        backup.file = Files.write(
                Files.createDirectories(folder.resolve("auto-backups/Song")).resolve("Song [1].bwproject"),
                new byte[] {1});
        backup.fixture.project.child("isModified").emit(true);
        RpcException backupError = assertRpcError("invalid_target", backup.call("project.save", 5000));
        assertTrue(backupError.getMessage().contains("auto-backups"));
        assertEquals("Save it with project.saveAs {path} first.", backupError.next);

        Sim loose = new Sim();
        loose.file = Files.write(loose.home.resolve("Loose.bwproject"), new byte[] {1});
        loose.fixture.project.child("isModified").emit(true);
        RpcException looseError = assertRpcError("invalid_target", loose.call("project.save", 5000));
        assertTrue(looseError.getMessage().contains("not inside a project folder"));
        assertEquals("Save it with project.saveAs {path} first.", looseError.next);

        assertEquals(0, untitled.dispatches + backup.dispatches + loose.dispatches);
        assertTrue(untitled.holds().isEmpty()
                && backup.holds().isEmpty()
                && loose.holds().isEmpty());
    }

    @Test
    void saveFallsBackToSaveActionWhenNativePipelineIsUnavailable() throws IOException {
        HostFixture fixture = new HostFixture();
        ProjectModule module = fixture.services.projectModulePort(op -> {
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "simulated native unavailable");
        });
        boolean[] hasAction = {false};
        boolean[] works = {true};
        int[] invocations = {0};
        fixture.application.on("getAction", args -> {
            if (!hasAction[0]) return null;
            FakeHost action = new FakeHost("action");
            action.on("invoke", none -> {
                invocations[0]++;
                if (!works[0]) return null;
                if (args[0].equals(ProjectModule.SAVE_ACTION))
                    fixture.project.child("isModified").emit(false);
                else fixture.application.child("hasActiveEngine").emit(true);
                return null;
            });
            return action.proxy(com.bitwig.extension.controller.api.Action.class);
        });
        fixture.project.child("isModified").emit(true);
        HostOperation missing = fixture.submit(module, "project.save", new JsonObject(), fixture.tasks.after(5000));
        fixture.next();
        assertRpcError("unknown_name", missing);

        hasAction[0] = true;
        HostOperation saved = fixture.submit(module, "project.save", new JsonObject(), fixture.tasks.after(5000));
        while (!saved.result.isDone()) fixture.next();
        JsonObject applied = assertOutcome("applied", saved);
        assertEquals("api_readback", applied.get("verification").getAsString());
        assertFalse(applied.get("projectModified").getAsBoolean());
        assertEquals(1, invocations[0]);

        HostOperation unmarked = fixture.submit(module, "project.save", new JsonObject(), fixture.tasks.after(5000));
        while (!unmarked.result.isDone()) fixture.next();
        JsonObject warned = assertOutcome("already_matched", unmarked);
        assertTrue(warned.get("warnings").toString().contains("simulated native unavailable"));
        assertEquals(1, invocations[0]);

        HostOperation activate =
                fixture.submit(module, "project.activateEngine", new JsonObject(), fixture.tasks.after(5000));
        while (!activate.result.isDone()) fixture.next();
        assertTrue(assertOutcome("applied", activate).get("engineActive").getAsBoolean());
        assertEquals(2, invocations[0]);

        HostOperation alreadyActive =
                fixture.submit(module, "project.activateEngine", new JsonObject(), fixture.tasks.after(5000));
        while (!alreadyActive.result.isDone()) fixture.next();
        assertOutcome("already_matched", alreadyActive);

        works[0] = false;
        fixture.project.child("isModified").emit(true);
        HostOperation pendingSave = fixture.submit(module, "project.save", new JsonObject(), fixture.tasks.after(150));
        while (!pendingSave.result.isDone()) fixture.next();
        JsonObject unconfirmed = assertUnknown("not_observed", pendingSave);
        assertTrue(unconfirmed.get("projectModified").getAsBoolean());
        String next = unconfirmed.get("next").getAsString();
        assertTrue(next.contains("status") && next.contains("projectModified"));
        assertTrue(next.contains(".bwproject") && next.contains("Dashboard") && next.contains("dialogOpen"));
        assertFalse(unconfirmed.has("dialog"));

        fixture.application.child("hasActiveEngine").emit(false);
        HostOperation pendingActivate =
                fixture.submit(module, "project.activateEngine", new JsonObject(), fixture.tasks.after(150));
        while (!pendingActivate.result.isDone()) fixture.next();
        assertFalse(assertUnknown("not_observed", pendingActivate)
                .get("engineActive")
                .getAsBoolean());
        assertEquals(4, invocations[0]);

        ProjectModule failingPort = fixture.services.projectModulePort(op -> {
            throw Errors.notApplied(Reason.NOT_READY, "simulated port failure");
        });
        HostOperation portFail =
                fixture.submit(failingPort, "project.save", new JsonObject(), fixture.tasks.after(5000));
        fixture.next();
        assertRpcError("not_ready", portFail);
    }

    /** Simulated native side: Bitwig's observable effects of a save, or a refusal/failure callback. */
    private static String state(JsonObject result) {
        return result.getAsJsonObject("job").get("state").getAsString();
    }

    private static final class Sim {
        final HostFixture fixture = new HostFixture();
        final Deque<Runnable> document = new ArrayDeque<>();
        final Path home, root;
        final ProjectModule module;
        final JobsModule jobs;
        final List<Path> externals = new ArrayList<>();
        Path dispatched, file;
        boolean[] collected;
        int dispatches;
        boolean renames = true, silent, executeFails, throwAfter, canonicalizeReportedFile;
        /** Whether an open selects the opened project (its file becomes the selected project's file), as natively. */
        boolean selects = true;

        String refusal, failure;
        ProjectModule.Completion late;

        Sim() throws IOException {
            home = temp("bwa-saveas-sim");
            root = Files.createDirectories(home.resolve("Projects"));
            module = fixture.services.projectModule(new ProjectModule.SaveAsAccess() {
                public void execute(Runnable work) {
                    if (executeFails)
                        throw Errors.notApplied(Reason.NOT_READY, "simulated: document thread unavailable");
                    document.add(work);
                }

                public void provenance(JsonObject out) {
                    out.addProperty("nativeVersion", "simulated");
                }

                public Path projectsRoot() {
                    return root;
                }

                public Path projectFile(Object proxy) {
                    if (file == null || !canonicalizeReportedFile) return file;
                    try {
                        return file.toRealPath();
                    } catch (IOException error) {
                        throw new AssertionError(error);
                    }
                }

                public void save(
                        Object proxy,
                        Path path,
                        boolean external,
                        boolean packaged,
                        Runnable beforeDispatch,
                        ProjectModule.Completion done) {
                    beforeDispatch.run();
                    collected = new boolean[] {external, packaged};
                    dispatches++;
                    dispatched = path;
                    if (throwAfter) {
                        late = done;
                        throw new IllegalStateException("simulated native save threw");
                    }
                    if (refusal != null) {
                        done.failed(refusal, true);
                        return;
                    }
                    if (failure != null) {
                        done.failed(failure, false);
                        return;
                    }
                    if (silent) {
                        late = done;
                        return;
                    }
                    try {
                        if (external || packaged || path.equals(file)) collectInPlace(path, external);
                        else {
                            Path folder = path.getParent()
                                    .resolve(path.getFileName().toString().replace(".bwproject", ""));
                            Files.createDirectories(folder);
                            Files.createFile(folder.resolve(ProjectSaveAsPlan.MARKER));
                            file = Files.write(folder.resolve(path.getFileName()), new byte[] {42});
                        }
                    } catch (IOException error) {
                        throw new AssertionError(error);
                    }
                    fixture.project.child("isModified").emit(false);
                    if (renames)
                        fixture.application
                                .child("projectName")
                                .emit(path.getFileName().toString().replace(".bwproject", ""));
                    done.completed();
                }

                /** Open as observed natively: the callback reports the project, the controller follows the new tab. */
                public void open(Path path, Runnable beforeDispatch, ProjectModule.Completion done) {
                    beforeDispatch.run();
                    dispatches++;
                    dispatched = path;
                    if (refusal != null) {
                        done.failed(refusal, true);
                        return;
                    }
                    if (failure != null) {
                        done.failed(failure, false);
                        return;
                    }
                    if (renames)
                        fixture.application
                                .child("projectName")
                                .emit(path.getFileName().toString().replace(".bwproject", ""));
                    if (selects) file = path;
                    if (silent) late = done;
                    else done.completed();
                }
            });
            jobs = new JobsModule(module);
        }

        void collectInPlace(Path path, boolean external) throws IOException {
            byte[] payload = new byte[dispatches + 1];
            Arrays.fill(payload, (byte) 42);
            Files.write(path, payload);
            if (!external) return;
            Path samples = Files.createDirectories(path.getParent().resolve("samples"));
            for (Path sample : externals) Files.copy(sample, samples.resolve(sample.getFileName()));
        }

        /** An open project at root/name/name.bwproject (marker, file) with one external sample beside the root. */
        Path openProject(String name) throws IOException {
            Path folder = Files.createDirectories(root.resolve(name));
            Files.createFile(folder.resolve(ProjectSaveAsPlan.MARKER));
            file = Files.write(folder.resolve(name + ".bwproject"), new byte[] {1});
            externals.add(Files.write(home.resolve(name + "-kick.wav"), new byte[] {7}));
            fixture.application.child("projectName").emit(name);
            fixture.project.child("isModified").emit(false);
            return folder;
        }

        HostOperation collect(String collect) {
            JsonObject p = new JsonObject();
            p.add("collect", com.google.gson.JsonParser.parseString(collect));
            HostOperation op = fixture.submit(module, "project.save", p, fixture.tasks.after(5000));
            drainUntil(op);
            return op;
        }

        HostOperation open(Path path, long timeoutMs) {
            HostOperation op =
                    fixture.submit(module, "project.open", params(path.toString()), fixture.tasks.after(timeoutMs));
            drainUntil(op);
            return op;
        }

        HostOperation start(Path path, boolean overwrite) {
            return start(path, overwrite, 5000);
        }

        HostOperation start(Path path, boolean overwrite, long timeoutMs) {
            JsonObject p = params(path.toString());
            if (overwrite) p.addProperty("overwrite", true);
            return fixture.submit(module, "project.saveAs", p, fixture.tasks.after(timeoutMs));
        }

        HostOperation call(String method, long timeoutMs) {
            HostOperation op = fixture.submit(module, method, new JsonObject(), fixture.tasks.after(timeoutMs));
            drainUntil(op);
            return op;
        }

        HostOperation jobsGet(String id) {
            JsonObject p = new JsonObject();
            p.addProperty("id", id);
            HostOperation op = fixture.submit(jobs, "jobs.get", p);
            drainUntil(op);
            return op;
        }

        JsonObject job(String id) {
            return jobsGet(id).result.join();
        }

        List<Holds.View> holds() {
            return fixture.services.holds.list();
        }

        void drain() {
            while (!fixture.tasks.isEmpty() || !document.isEmpty()) step();
        }

        void drainUntil(HostOperation op) {
            long spins = 0;
            while (!op.result.isDone() && spins++ < 100000000) step();
        }

        private void step() {
            if (!document.isEmpty()) document.removeFirst().run();
            else if (!fixture.tasks.isEmpty()) fixture.next();
        }
    }

    private static Path temp(String prefix) throws IOException {
        Path tree = Files.createTempDirectory(prefix);
        temporary.add(tree);
        return tree;
    }

    private static void delete(Path tree) throws IOException {
        try (var walk = Files.walk(tree)) {
            for (Path path : (Iterable<Path>) walk.sorted(Comparator.reverseOrder())::iterator)
                Files.deleteIfExists(path);
        }
    }

    private static JsonObject params(String path) {
        JsonObject p = new JsonObject();
        p.addProperty("path", path);
        return p;
    }

    private static JsonObject collectParams(String collect) {
        JsonObject p = new JsonObject();
        p.add("collect", com.google.gson.JsonParser.parseString(collect));
        return p;
    }

    private static void invalid(JsonObject params, String label) {
        assertRpcError("invalid_params", () -> ProjectModule.validateParams("project.saveAs", params));
    }
}
