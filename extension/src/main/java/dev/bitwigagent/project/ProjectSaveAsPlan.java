package dev.bitwigagent.project;

import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.io.File;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.file.*;
import java.util.List;
import java.util.Set;
import java.util.stream.Collectors;
import java.util.stream.Stream;

/**
 * Host-free resolution of a project.saveAs target. Bitwig 6.1.4's save job (ewo.run, iYN.Hnt) keeps a file whose
 * parent lies inside a project folder (an ancestor holding ".bitwig-project") where it is, and otherwise creates
 * "parent/Name/" and writes "parent/Name/Name.bwproject". The requested path is always the final file, so a new
 * project must be named "dir/Name/Name.bwproject" and is dispatched as "dir/Name.bwproject". A project.save
 * {collect} plan is the open project's own file, saved in place.
 */
public final class ProjectSaveAsPlan {
    static final String EXTENSION = ".bwproject", MARKER = ".bitwig-project", BACKUPS = "auto-backups";
    static final int MAX_NAME = 128;
    final Path file, folder, dispatchPath;
    final String name;
    final boolean newFolder;
    final Stat before;
    /** The project folder's files before a collect (auto-backups left out); null for a save-as. */
    final Set<Path> contents;

    private ProjectSaveAsPlan(
            Path file, Path folder, Path dispatchPath, String name, boolean newFolder, Set<Path> contents) {
        this.file = file;
        this.folder = folder;
        this.dispatchPath = dispatchPath;
        this.name = name;
        this.newFolder = newFolder;
        this.contents = contents;
        before = Stat.of(file);
    }

    /** Static shape rules; also rejects the native template and auto-backups branches. */
    static String projectName(Path path) {
        Path fileName = path.getFileName();
        if (fileName == null || path.getParent() == null || path.getParent().getParent() == null)
            throw Errors.invalid("path must name a .bwproject file inside a folder.");
        String text = fileName.toString();
        if (!text.endsWith(EXTENSION)) throw Errors.invalid("path must end with " + EXTENSION + ".");
        String name = text.substring(0, text.length() - EXTENSION.length());
        if (name.isEmpty()
                || name.length() > MAX_NAME
                || !name.equals(name.strip())
                || name.startsWith(".")
                || name.equalsIgnoreCase("template"))
            throw Errors.invalid("Project name must be 1.." + MAX_NAME
                    + " characters without leading/trailing whitespace or a leading dot, and not 'template'.");
        if (hasBackupsPart(path)) throw Errors.invalid("Bitwig refuses to save inside an auto-backups folder.");
        return name;
    }

    static ProjectSaveAsPlan resolve(Path path, Path projectsRoot, Path home, boolean overwrite, boolean allowAnyPath) {
        String name = projectName(path);
        Path root = projectsRoot == null ? null : projectsRoot.toAbsolutePath().normalize();
        Path realPath = null;
        if (!allowAnyPath) {
            if (root == null || !Files.isDirectory(root))
                throw Errors.notApplied(
                        Reason.PATH_NOT_ALLOWED,
                        "Bitwig's projects folder is unknown or missing (" + root
                                + "); pass allowAnyPath:true to save elsewhere.");
            realPath = real(path);
            Path realRoot = real(root);
            if (!realPath.startsWith(realRoot) || realPath.equals(realRoot))
                throw Errors.notApplied(
                        Reason.PATH_NOT_ALLOWED,
                        "Path is outside Bitwig's projects folder " + root + "; use "
                                + String.join(File.separator, root.toString(), "<Name>", "<Name>" + EXTENSION)
                                + " or pass allowAnyPath:true.");
        }
        if (realPath == null) realPath = real(path);
        if (hasBackupsPart(realPath))
            throw Errors.notApplied(Reason.INVALID_TARGET, "Bitwig refuses to save inside an auto-backups folder.");
        Path parent = path.getParent(), owner = projectFolder(parent, root, home);
        ProjectSaveAsPlan plan;
        if (owner != null) {
            if (!Files.isDirectory(parent))
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        "Folder " + parent + " inside project folder " + owner + " does not exist.");
            plan = new ProjectSaveAsPlan(path, owner, path, name, false, null);
        } else {
            if (!parent.getFileName().toString().equals(name))
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        "Bitwig names a new project's folder after the project, so " + parent
                                + " cannot hold it as a plain folder: save to "
                                + parent.resolve(name).resolve(name + EXTENSION)
                                + " (Bitwig creates the " + name
                                + " project folder), or to a file inside an existing project"
                                + " folder (one holding " + MARKER + ").");
            Path container = parent.getParent();
            if (!Files.isDirectory(container))
                throw Errors.notApplied(Reason.INVALID_TARGET, "Folder " + container + " does not exist.");
            boolean exists = Files.exists(parent, LinkOption.NOFOLLOW_LINKS);
            if (exists && !emptyDirectory(parent))
                throw Errors.notApplied(
                        Reason.TARGET_EXISTS,
                        parent + " already exists and is not a Bitwig project folder (no " + MARKER + ").");
            plan = new ProjectSaveAsPlan(path, parent, container.resolve(path.getFileName()), name, !exists, null);
        }
        if (Files.isSymbolicLink(path) || Files.isDirectory(path))
            throw Errors.notApplied(Reason.INVALID_TARGET, path + " is a directory or symbolic link.");
        if (plan.before.exists && !overwrite)
            throw Errors.notApplied(
                    Reason.TARGET_EXISTS,
                    path
                            + " already exists; pass overwrite:true (Bitwig moves the old file into the project's auto-backups folder).");
        return plan;
    }

    static ProjectSaveAsPlan current(Path file, Path projectsRoot, Path home, boolean collect) {
        String saveAs = collect
                ? "Save it with project.saveAs {path} first, then call project.save {collect} again."
                : "Save it with project.saveAs {path} first.";
        if (file == null)
            throw Errors.notApplied(
                    Reason.INVALID_TARGET,
                    collect
                            ? "The project is untitled: Bitwig would open its Save dialog to collect."
                            : "The project is untitled: Bitwig would open its Save dialog.",
                    saveAs);
        Path root = projectsRoot == null ? null : projectsRoot.toAbsolutePath().normalize();
        Path folder = projectFolder(file.getParent(), root, home);
        if (folder == null)
            throw Errors.notApplied(
                    Reason.INVALID_TARGET,
                    file + " is not inside a project folder (no " + MARKER
                            + "): Bitwig would move it into a new folder.",
                    saveAs);
        if (inLexicalBackups(folder, file)
                || inBackups(folder, real(file.getParent()))
                || inBackups(folder, real(file)))
            throw Errors.notApplied(
                    Reason.INVALID_TARGET,
                    "The project was opened from an auto-backups copy: Bitwig would open its Save dialog.",
                    saveAs);
        String text = file.getFileName().toString();
        String name = text.endsWith(EXTENSION) ? text.substring(0, text.length() - EXTENSION.length()) : text;
        if (!collect) return new ProjectSaveAsPlan(file, folder, file, name, false, null);
        try {
            return new ProjectSaveAsPlan(file, folder, file, name, false, contents(folder));
        } catch (IOException | UncheckedIOException error) {
            throw Errors.notApplied(Reason.INVALID_TARGET, "Cannot list " + folder + ": " + error.getMessage());
        }
    }

    /**
     * Files new in the project folder since dispatch, relative to it and sorted: what the collect copied, plus anything
     * else written there during the save. Null when the folder cannot be listed now (a file or folder vanishing during
     * the walk), so a late read never turns into an error.
     */
    List<String> copied() {
        try {
            return contents(folder).stream()
                    .filter(path -> !contents.contains(path))
                    .map(path -> folder.relativize(path).toString())
                    .sorted()
                    .collect(Collectors.toList());
        } catch (IOException | UncheckedIOException error) {
            return null;
        }
    }

    /**
     * Regular files under the project folder, auto-backups left out. The pre-dispatch listing runs on Bitwig's document
     * thread (with the plan); a project folder is small, but a huge one delays that thread for the walk.
     */
    private static Set<Path> contents(Path folder) throws IOException {
        try (Stream<Path> walk = Files.walk(folder)) {
            return walk.filter(path -> !inBackups(folder, path) && Files.isRegularFile(path, LinkOption.NOFOLLOW_LINKS))
                    .collect(Collectors.toSet());
        }
    }

    private static boolean hasBackupsPart(Path path) {
        for (Path part : path) if (part.toString().equalsIgnoreCase(BACKUPS)) return true;
        return false;
    }

    private static boolean inLexicalBackups(Path realFolder, Path file) {
        for (Path p = file.toAbsolutePath().normalize(); p != null; p = p.getParent()) {
            Path parent = p.getParent();
            if (parent != null
                    && p.getFileName().toString().equalsIgnoreCase(BACKUPS)
                    && real(parent).equals(realFolder)) return true;
        }
        return false;
    }

    private static boolean inBackups(Path folder, Path path) {
        return path.startsWith(folder)
                && !path.equals(folder)
                && folder.relativize(path).getName(0).toString().equalsIgnoreCase(BACKUPS);
    }

    /**
     * Nearest ancestor holding the marker. Bitwig ignores (and deletes) markers only in home, the projects root and
     * two other fixed folders; a marker anywhere else above the root would be honoured, so it is refused, not guessed.
     */
    static Path projectFolder(Path start, Path root, Path home) {
        Path startPath = start == null ? null : real(start);
        Path rootPath = root == null ? null : real(root);
        Path homePath = home == null ? null : real(home);
        for (Path folder = startPath; folder != null; folder = folder.getParent()) {
            if (folder.equals(homePath)
                    || folder.equals(rootPath)
                    || !Files.isDirectory(folder)
                    || !Files.exists(folder.resolve(MARKER))) continue;
            if (rootPath != null && rootPath.startsWith(folder))
                throw Errors.notApplied(
                        Reason.INVALID_TARGET,
                        "Stray " + MARKER + " in " + folder
                                + " above the projects folder would make Bitwig treat it as the project folder; remove it first.");
            return folder;
        }
        return null;
    }

    private static boolean emptyDirectory(Path folder) {
        if (!Files.isDirectory(folder, LinkOption.NOFOLLOW_LINKS)) return false;
        try (DirectoryStream<Path> entries = Files.newDirectoryStream(folder)) {
            return !entries.iterator().hasNext();
        } catch (IOException error) {
            return false;
        }
    }

    /** Real path of the nearest existing ancestor plus the not-yet-existing remainder. */
    static Path real(Path path) {
        Path normalized = path.toAbsolutePath().normalize();
        Path existing = normalized, rest = null;
        while (!Files.exists(existing)) {
            Path name = existing.getFileName();
            if (name == null) return normalized;
            rest = rest == null ? name : name.resolve(rest);
            existing = existing.getParent();
        }
        try {
            Path resolved = existing.toRealPath();
            return rest == null ? resolved : resolved.resolve(rest).normalize();
        } catch (IOException error) {
            throw Errors.notApplied(Reason.INVALID_TARGET, "Cannot resolve " + path + ": " + error.getMessage());
        }
    }

    /** File evidence: written means present, nonempty and different from the pre-dispatch observation. */
    public static final class Stat {
        public final boolean exists;
        public final long size, modified;

        private Stat(boolean exists, long size, long modified) {
            this.exists = exists;
            this.size = size;
            this.modified = modified;
        }

        public static Stat of(Path file) {
            try {
                if (!Files.isRegularFile(file, LinkOption.NOFOLLOW_LINKS)) return new Stat(false, -1, -1);
                return new Stat(
                        true,
                        Files.size(file),
                        Files.getLastModifiedTime(file, LinkOption.NOFOLLOW_LINKS)
                                .toMillis());
            } catch (IOException error) {
                return new Stat(false, -1, -1);
            }
        }

        public boolean writtenSince(Stat before) {
            return exists && size > 0 && (!before.exists || modified != before.modified || size != before.size);
        }
    }
}
