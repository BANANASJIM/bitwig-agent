package dev.bitwigagent.core;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import java.io.IOException;
import java.net.URI;
import java.nio.channels.SeekableByteChannel;
import java.nio.file.*;
import java.nio.file.attribute.BasicFileAttributes;
import java.nio.file.attribute.FileAttribute;
import java.nio.file.attribute.FileAttributeView;
import java.nio.file.attribute.UserPrincipalLookupService;
import java.nio.file.spi.FileSystemProvider;
import java.util.*;
import org.junit.jupiter.api.Assumptions;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** Host-free tests for {@link FileJobs}: unwritable targets, dangling symlinks, and missing Windows drive roots. */
public final class FileJobsTest {
    @TempDir
    Path temp;

    @Test
    void acceptsWritableFolderAndMissingNestedFoldersWhenAllowed() {
        FileJobs.refuseUnwritable(temp.resolve("New.mid"), "export.midi", false);
        FileJobs.refuseUnwritable(temp.resolve("a/b/New.bwpreset"), "presets.save", true);
        assertRpcError(
                "invalid_target",
                () -> FileJobs.refuseUnwritable(temp.resolve("missing/New.mid"), "export.midi", false));
    }

    @Test
    void refusesExistingFileAndDanglingTargetSymlink() throws IOException {
        Path existing = Files.writeString(temp.resolve("Taken.bwpreset"), "x");
        assertRpcError("target_exists", () -> FileJobs.refuseUnwritable(existing, "presets.save", true));

        Path brokenTarget = temp.resolve("dangling.bwpreset");
        if (symlink(brokenTarget, temp.resolve("does-not-exist")))
            assertRpcError("target_exists", () -> FileJobs.refuseUnwritable(brokenTarget, "presets.save", true));
    }

    @Test
    void refusesDanglingSymlinkParentInsteadOfClimbingToWritableAncestor() throws IOException {
        Path broken = temp.resolve("broken_link");
        Assumptions.assumeTrue(symlink(broken, temp.resolve("nonexistent_dir")), "symlinks unavailable");

        RpcException direct = assertRpcError(
                "invalid_target",
                () -> FileJobs.refuseUnwritable(broken.resolve("Pad.bwpreset"), "presets.save", true));
        assertTrue(direct.getMessage().contains("broken_link"), direct.getMessage());

        RpcException nested = assertRpcError(
                "invalid_target",
                () -> FileJobs.refuseUnwritable(broken.resolve("sub/Pad.bwpreset"), "presets.save", true));
        assertTrue(nested.getMessage().contains("broken_link"), nested.getMessage());
    }

    @Test
    void handlesValidSymlinkParentsAndRegularFileParents() throws IOException {
        Path realDir = Files.createDirectories(temp.resolve("real_dir"));
        Path goodLink = temp.resolve("good_link");
        Assumptions.assumeTrue(symlink(goodLink, realDir), "symlinks unavailable");

        FileJobs.refuseUnwritable(goodLink.resolve("Pad.bwpreset"), "presets.save", true);
        FileJobs.refuseUnwritable(goodLink.resolve("sub/Pad.bwpreset"), "presets.save", true);

        Path regularFile = Files.writeString(temp.resolve("plain_file"), "hi");
        assertRpcError(
                "invalid_target",
                () -> FileJobs.refuseUnwritable(regularFile.resolve("sub/Pad.bwpreset"), "presets.save", true));

        Path fileLink = temp.resolve("file_link");
        symlink(fileLink, regularFile);
        assertRpcError(
                "invalid_target",
                () -> FileJobs.refuseUnwritable(fileLink.resolve("sub/Pad.bwpreset"), "presets.save", true));
    }

    @Test
    void refusesMissingDriveRootWithoutNullPointerException() {
        Path nested = missingDrivePath("Z:\\", "Dir", "Pad.bwpreset");
        RpcException withCreate =
                assertRpcError("invalid_target", () -> FileJobs.refuseUnwritable(nested, "presets.save", true));
        assertTrue(withCreate.getMessage().contains("Z:\\Dir"), withCreate.getMessage());
        assertFalse(withCreate.getMessage().contains("null"), withCreate.getMessage());

        RpcException withoutCreate =
                assertRpcError("invalid_target", () -> FileJobs.refuseUnwritable(nested, "export.midi", false));
        assertTrue(withoutCreate.getMessage().contains("Z:\\Dir"), withoutCreate.getMessage());

        Path rootOnly = missingDrivePath("Z:\\");
        RpcException atRoot =
                assertRpcError("invalid_target", () -> FileJobs.refuseUnwritable(rootOnly, "presets.save", true));
        assertTrue(atRoot.getMessage().contains("Z:\\"), atRoot.getMessage());
    }

    /** Creates a symlink; returns false only on Windows without symlink privileges. */
    public static boolean symlink(Path link, Path target) throws IOException {
        try {
            Files.createSymbolicLink(link, target);
            return true;
        } catch (FileSystemException error) {
            if (!System.getProperty("os.name", "").toLowerCase(Locale.ROOT).contains("win")) throw error;
            return false;
        }
    }

    /** A Path on a virtual nonexistent drive root (e.g. {@code Z:\Dir\File}) whose root has null fileName/parent. */
    public static Path missingDrivePath(String root, String... parts) {
        return new VirtualFs(root, false).make(true, parts);
    }

    /** A Path whose provider reports it exists, but {@code toRealPath()} and {@code isSameFile()} throw IOException. */
    public static Path unresolvablePath(String root, String... parts) {
        return new VirtualFs(root, true).make(true, parts);
    }

    /** Minimal virtual filesystem for cross-platform unit tests of nonexistent Windows drive roots and IO failures. */
    private static final class VirtualFs extends FileSystem {
        final String root;
        final boolean existing;
        final VirtualProvider provider = new VirtualProvider();

        VirtualFs(String root, boolean existing) {
            this.root = root;
            this.existing = existing;
        }

        Path make(boolean absolute, String... parts) {
            List<String> list = new ArrayList<>();
            for (String p : parts) if (!p.isEmpty()) list.add(p);
            return new VirtualPath(this, absolute, list);
        }

        @Override
        public FileSystemProvider provider() {
            return provider;
        }

        @Override
        public void close() {}

        @Override
        public boolean isOpen() {
            return true;
        }

        @Override
        public boolean isReadOnly() {
            return true;
        }

        @Override
        public String getSeparator() {
            return "\\";
        }

        @Override
        public Iterable<Path> getRootDirectories() {
            return List.of(make(true));
        }

        @Override
        public Iterable<FileStore> getFileStores() {
            return List.of();
        }

        @Override
        public Set<String> supportedFileAttributeViews() {
            return Set.of();
        }

        @Override
        public Path getPath(String first, String... more) {
            List<String> list = new ArrayList<>();
            boolean abs = first.startsWith(root);
            String trimmed = abs ? first.substring(root.length()) : first;
            for (String part : trimmed.split("[\\\\/]")) if (!part.isEmpty()) list.add(part);
            for (String m : more) for (String part : m.split("[\\\\/]")) if (!part.isEmpty()) list.add(part);
            return new VirtualPath(this, abs, list);
        }

        @Override
        public PathMatcher getPathMatcher(String syntaxAndPattern) {
            throw new UnsupportedOperationException();
        }

        @Override
        public UserPrincipalLookupService getUserPrincipalLookupService() {
            throw new UnsupportedOperationException();
        }

        @Override
        public WatchService newWatchService() {
            throw new UnsupportedOperationException();
        }

        private final class VirtualProvider extends FileSystemProvider {
            @Override
            public String getScheme() {
                return "virtual";
            }

            @Override
            public FileSystem newFileSystem(URI uri, Map<String, ?> env) {
                throw new UnsupportedOperationException();
            }

            @Override
            public FileSystem getFileSystem(URI uri) {
                return VirtualFs.this;
            }

            @Override
            public Path getPath(URI uri) {
                throw new UnsupportedOperationException();
            }

            @Override
            public SeekableByteChannel newByteChannel(
                    Path path, Set<? extends OpenOption> options, FileAttribute<?>... attrs) {
                throw new UnsupportedOperationException();
            }

            @Override
            public DirectoryStream<Path> newDirectoryStream(Path dir, DirectoryStream.Filter<? super Path> filter) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void createDirectory(Path dir, FileAttribute<?>... attrs) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void delete(Path path) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void copy(Path source, Path target, CopyOption... options) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void move(Path source, Path target, CopyOption... options) {
                throw new UnsupportedOperationException();
            }

            @Override
            public boolean isSameFile(Path path, Path path2) throws IOException {
                throw new IOException("simulated isSameFile I/O failure");
            }

            @Override
            public boolean isHidden(Path path) {
                return false;
            }

            @Override
            public FileStore getFileStore(Path path) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void checkAccess(Path path, AccessMode... modes) throws IOException {
                if (!existing) throw new NoSuchFileException(path.toString());
            }

            @Override
            public <V extends FileAttributeView> V getFileAttributeView(
                    Path path, Class<V> type, LinkOption... options) {
                return null;
            }

            @Override
            public <A extends BasicFileAttributes> A readAttributes(Path path, Class<A> type, LinkOption... options)
                    throws IOException {
                if (!existing) throw new NoSuchFileException(path.toString());
                throw new IOException("simulated attributes failure");
            }

            @Override
            public Map<String, Object> readAttributes(Path path, String attributes, LinkOption... options) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void setAttribute(Path path, String attribute, Object value, LinkOption... options) {
                throw new UnsupportedOperationException();
            }
        }
    }

    private static final class VirtualPath implements Path {
        final VirtualFs fs;
        final boolean absolute;
        final List<String> parts;

        VirtualPath(VirtualFs fs, boolean absolute, List<String> parts) {
            this.fs = fs;
            this.absolute = absolute;
            this.parts = List.copyOf(parts);
        }

        @Override
        public FileSystem getFileSystem() {
            return fs;
        }

        @Override
        public boolean isAbsolute() {
            return absolute;
        }

        @Override
        public Path getRoot() {
            return absolute ? new VirtualPath(fs, true, List.of()) : null;
        }

        @Override
        public Path getFileName() {
            return parts.isEmpty() ? null : new VirtualPath(fs, false, List.of(parts.get(parts.size() - 1)));
        }

        @Override
        public Path getParent() {
            if (parts.isEmpty()) return null;
            if (!absolute && parts.size() == 1) return null;
            return new VirtualPath(fs, absolute, parts.subList(0, parts.size() - 1));
        }

        @Override
        public int getNameCount() {
            return parts.size();
        }

        @Override
        public Path getName(int index) {
            return new VirtualPath(fs, false, List.of(parts.get(index)));
        }

        @Override
        public Path subpath(int beginIndex, int endIndex) {
            return new VirtualPath(fs, false, parts.subList(beginIndex, endIndex));
        }

        @Override
        public boolean startsWith(Path other) {
            if (!(other instanceof VirtualPath)) return false;
            VirtualPath o = (VirtualPath) other;
            return absolute == o.absolute
                    && parts.size() >= o.parts.size()
                    && parts.subList(0, o.parts.size()).equals(o.parts);
        }

        @Override
        public boolean endsWith(Path other) {
            if (!(other instanceof VirtualPath)) return false;
            VirtualPath o = (VirtualPath) other;
            return parts.size() >= o.parts.size()
                    && parts.subList(parts.size() - o.parts.size(), parts.size())
                            .equals(o.parts);
        }

        @Override
        public Path normalize() {
            return this;
        }

        @Override
        public Path resolve(Path other) {
            VirtualPath o = (VirtualPath) other;
            if (o.absolute) return o;
            List<String> combined = new ArrayList<>(parts);
            combined.addAll(o.parts);
            return new VirtualPath(fs, absolute, combined);
        }

        @Override
        public Path relativize(Path other) {
            throw new UnsupportedOperationException();
        }

        @Override
        public URI toUri() {
            throw new UnsupportedOperationException();
        }

        @Override
        public Path toAbsolutePath() {
            return absolute ? this : new VirtualPath(fs, true, parts);
        }

        @Override
        public Path toRealPath(LinkOption... options) throws IOException {
            throw new IOException("simulated toRealPath failure for " + this);
        }

        @Override
        public WatchKey register(WatchService watcher, WatchEvent.Kind<?>[] events, WatchEvent.Modifier... modifiers) {
            throw new UnsupportedOperationException();
        }

        @Override
        public int compareTo(Path other) {
            return toString().compareTo(other.toString());
        }

        @Override
        public boolean equals(Object other) {
            if (!(other instanceof VirtualPath)) return false;
            VirtualPath o = (VirtualPath) other;
            return fs == o.fs && absolute == o.absolute && parts.equals(o.parts);
        }

        @Override
        public int hashCode() {
            return Objects.hash(fs, absolute, parts);
        }

        @Override
        public String toString() {
            return (absolute ? fs.root : "") + String.join("\\", parts);
        }
    }
}
