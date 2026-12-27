package dev.bitwigagent.project;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.FileJobsTest;
import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Host-free tests for {@link ProjectSaveAsPlan}: symlinks, case-insensitive auto-backups, and missing drive roots. */
public final class ProjectSaveAsPlanTest {
    @TempDir
    Path temp;

    @Test
    void projectFolderCanonicalizesSymlinkedProjectsRootAndHome() throws IOException {
        Path realHome = Files.createDirectories(temp.resolve("real-home"));
        Path realStudio = Files.createDirectories(realHome.resolve("Bitwig Studio"));
        Path realRoot = Files.createDirectories(realStudio.resolve("Projects"));
        Path linkHome = temp.resolve("link-home");
        Path linkRoot = temp.resolve("link-projects");
        Assumptions.assumeTrue(
                FileJobsTest.symlink(linkHome, realHome) && FileJobsTest.symlink(linkRoot, realRoot),
                "symlinks unavailable");

        // Bitwig ignores markers in home and projectsRoot even when paths arrive through symlinks.
        Files.createFile(realHome.resolve(ProjectSaveAsPlan.MARKER));
        Files.createFile(realRoot.resolve(ProjectSaveAsPlan.MARKER));

        ProjectSaveAsPlan viaLink =
                ProjectSaveAsPlan.resolve(linkRoot.resolve("Song/Song.bwproject"), realRoot, linkHome, false, false);
        assertTrue(viaLink.newFolder);
        assertEquals(linkRoot.resolve("Song.bwproject"), viaLink.dispatchPath);

        ProjectSaveAsPlan viaReal =
                ProjectSaveAsPlan.resolve(realRoot.resolve("Song/Song.bwproject"), linkRoot, linkHome, false, false);
        assertTrue(viaReal.newFolder);
        assertEquals(realRoot.resolve("Song.bwproject"), viaReal.dispatchPath);

        // Existing project folder is found canonically whether addressed through the symlink or real path.
        Path existing = Files.createDirectories(realRoot.resolve("Existing"));
        Files.createFile(existing.resolve(ProjectSaveAsPlan.MARKER));
        Files.createDirectories(existing.resolve("versions"));
        ProjectSaveAsPlan inExisting = ProjectSaveAsPlan.resolve(
                linkRoot.resolve("Existing/versions/V2.bwproject"), realRoot, linkHome, false, false);
        assertFalse(inExisting.newFolder);
        assertEquals(existing.toRealPath(), inExisting.folder);

        // A stray marker above the real projects root is refused even when accessed through a symlinked root.
        Path stray = Files.createFile(realStudio.resolve(ProjectSaveAsPlan.MARKER));
        try {
            assertRpcError(
                    "invalid_target",
                    () -> ProjectSaveAsPlan.resolve(
                            linkRoot.resolve("Fresh/Fresh.bwproject"), linkRoot, linkHome, false, false));
            assertRpcError(
                    "invalid_target",
                    () -> ProjectSaveAsPlan.resolve(
                            realRoot.resolve("Fresh/Fresh.bwproject"), linkRoot, linkHome, false, false));
        } finally {
            Files.deleteIfExists(stray);
        }

        assertNull(ProjectSaveAsPlan.projectFolder(null, realRoot, realHome));
    }

    @Test
    void autoBackupsGuardIsCaseInsensitiveInSaveAsCurrentAndCollect() throws IOException {
        for (String bad : List.of(
                "/p/MySong/Auto-Backups/v2.bwproject",
                "/p/MySong/AUTO-BACKUPS/MySong/MySong.bwproject",
                "/p/MySong/auto-Backups/v2.bwproject")) {
            assertTrue(assertInvalidParams(() -> ProjectSaveAsPlan.projectName(Path.of(TestPaths.absolute(bad))))
                    .getMessage()
                    .contains("auto-backups"));
        }

        Path home = Files.createDirectories(temp.resolve("home"));
        Path root = Files.createDirectories(home.resolve("Projects"));
        Path folder = Files.createDirectories(root.resolve("MySong"));
        Files.createFile(folder.resolve(ProjectSaveAsPlan.MARKER));
        Path song = Files.write(folder.resolve("MySong.bwproject"), new byte[] {1});

        Path mixedBackups = Files.createDirectories(folder.resolve("Auto-Backups/MySong"));
        Path backupCopy = Files.write(mixedBackups.resolve("v2.bwproject"), new byte[] {2});
        assertTrue(assertRpcError("invalid_target", () -> ProjectSaveAsPlan.current(backupCopy, root, home, false))
                .getMessage()
                .contains("auto-backups"));

        Path linkRoot = temp.resolve("symlink-projects");
        if (FileJobsTest.symlink(linkRoot, root)) {
            Path viaLinkBackup = linkRoot.resolve("MySong/Auto-Backups/MySong/v2.bwproject");
            assertTrue(
                    assertRpcError("invalid_target", () -> ProjectSaveAsPlan.current(viaLinkBackup, root, home, true))
                            .getMessage()
                            .contains("auto-backups"));
            Path linkToBackup = folder.resolve("Shortcut.bwproject");
            FileJobsTest.symlink(linkToBackup, backupCopy);
            assertTrue(
                    assertRpcError("invalid_target", () -> ProjectSaveAsPlan.current(linkToBackup, root, home, false))
                            .getMessage()
                            .contains("auto-backups"));
            Files.delete(linkToBackup);
        }

        // Collect snapshot and copied() diff must exclude mixed-case Auto-Backups directories too.
        ProjectSaveAsPlan collectPlan = ProjectSaveAsPlan.current(song, root, home, true);
        Files.write(mixedBackups.resolve("v3.bwproject"), new byte[] {3});
        Path samples = Files.createDirectories(folder.resolve("samples"));
        Files.write(samples.resolve("kick.wav"), new byte[] {4});
        assertEquals(List.of(Path.of("samples", "kick.wav").toString()), collectPlan.copied());
    }

    @Test
    void saveAsRefusesSymlinkResolvingIntoAutoBackupsAndCurrentRefusesLexicalAutoBackupsSymlink() throws IOException {
        Path home = Files.createDirectories(temp.resolve("sym-home"));
        Path root = Files.createDirectories(home.resolve("Projects"));
        Path song = Files.createDirectories(root.resolve("Song"));
        Files.createFile(song.resolve(ProjectSaveAsPlan.MARKER));
        Path backups = Files.createDirectories(song.resolve("Auto-Backups/Song"));

        // Save As via a symlink pointing into Auto-Backups must be refused with both allowAnyPath=false and true.
        Path insideShortcut = root.resolve("Shortcut");
        Path outsideShortcut = home.resolve("OutsideShortcut");
        Assumptions.assumeTrue(
                FileJobsTest.symlink(insideShortcut, backups) && FileJobsTest.symlink(outsideShortcut, backups),
                "symlinks unavailable");
        assertTrue(assertRpcError(
                        "invalid_target",
                        () -> ProjectSaveAsPlan.resolve(
                                insideShortcut.resolve("Take.bwproject"), root, home, false, false))
                .getMessage()
                .contains("auto-backups"));
        assertTrue(assertRpcError(
                        "invalid_target",
                        () -> ProjectSaveAsPlan.resolve(
                                outsideShortcut.resolve("Take.bwproject"), root, home, false, true))
                .getMessage()
                .contains("auto-backups"));

        // current() via a symlink pointing into Auto-Backups is also refused.
        Path backupFile = Files.write(backups.resolve("Take.bwproject"), new byte[] {1});
        assertTrue(assertRpcError(
                        "invalid_target",
                        () -> ProjectSaveAsPlan.current(insideShortcut.resolve("Take.bwproject"), root, home, false))
                .getMessage()
                .contains("auto-backups"));
        assertTrue(Files.exists(backupFile));

        // Lexical auto-backups symlink pointing to Song/archive must STILL be refused in current().
        Path otherSong = Files.createDirectories(root.resolve("OtherSong"));
        Files.createFile(otherSong.resolve(ProjectSaveAsPlan.MARKER));
        Path archive = Files.createDirectories(otherSong.resolve("archive"));
        Path archived = Files.write(archive.resolve("v2.bwproject"), new byte[] {2});
        Path lexicalBackups = otherSong.resolve("Auto-Backups");
        assertTrue(FileJobsTest.symlink(lexicalBackups, archive));

        assertTrue(assertRpcError(
                        "invalid_target",
                        () -> ProjectSaveAsPlan.current(lexicalBackups.resolve("v2.bwproject"), root, home, false))
                .getMessage()
                .contains("auto-backups"));

        Path linkRoot = home.resolve("ProjectsLink");
        assertTrue(FileJobsTest.symlink(linkRoot, root));
        assertTrue(assertRpcError(
                        "invalid_target",
                        () -> ProjectSaveAsPlan.current(
                                linkRoot.resolve("OtherSong/Auto-Backups/v2.bwproject"), root, home, false))
                .getMessage()
                .contains("auto-backups"));

        // Opening the same file directly via archive/ (not through auto-backups) remains allowed.
        assertEquals(otherSong.toRealPath(), ProjectSaveAsPlan.current(archived, root, home, false).folder);
    }

    @Test
    void realAndResolveHandleMissingWindowsDriveRootAndResolutionErrors() throws IOException {
        Path missingSong = FileJobsTest.missingDrivePath("Z:\\", "Dir", "Song", "Song.bwproject");
        assertEquals(missingSong, ProjectSaveAsPlan.real(missingSong));

        Path missingRoot = FileJobsTest.missingDrivePath("Z:\\");
        assertEquals(missingRoot, ProjectSaveAsPlan.real(missingRoot));

        Path home = Files.createDirectories(temp.resolve("drive-home"));
        Path root = Files.createDirectories(home.resolve("Projects"));
        assertRpcError("path_not_allowed", () -> ProjectSaveAsPlan.resolve(missingSong, root, home, false, false));
        assertRpcError("invalid_target", () -> ProjectSaveAsPlan.resolve(missingSong, root, home, false, true));

        Path unresolvable = FileJobsTest.unresolvablePath("Y:\\", "Dir");
        assertRpcError("invalid_target", () -> ProjectSaveAsPlan.real(unresolvable));
    }
}
