package dev.bitwigagent.render;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.project.ProjectSaveAsPlan;
import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Set;

/**
 * Host-free export.audio targets, staging and output checks. Bitwig renders into a hidden folder next to the targets
 * (same filesystem); each file is verified there and only then renamed onto its target, so a target holds nothing or a
 * complete file. Bitwig 6.1.4 is given extensionless base paths: the WAV writer
 * (WuK) appends ".wav" and the encoder (dip) appends "." + fileType, so the files are base + ".wav" / ".flac"; mp3,
 * ogg and opus are expected the same way (base + ".mp3" / ".ogg" / ".opus"), not yet confirmed on a native host.
 */
final class RenderPlan {
    static final int MAX_NAME = 128;
    static final String STAGING_PREFIX = ".bwa-export-";
    /** The pre-render observation of a file that does not exist (a staged file is always new). */
    private static final ProjectSaveAsPlan.Stat ABSENT = ProjectSaveAsPlan.Stat.of(Path.of(""));

    static final Set<String> COMPRESSED = Set.of("mp3", "ogg", "opus");
    final Path directory;
    final List<Path> bases = new ArrayList<>(), files = new ArrayList<>();
    /** Per file: its type and the index of the source it renders. */
    final List<String> types = new ArrayList<>();

    final List<Integer> sources = new ArrayList<>();
    final List<ProjectSaveAsPlan.Stat> before = new ArrayList<>();
    /** The folder Bitwig renders into; null until {@link #stage()} and after {@link #discard()}. */
    private Path staging;

    private RenderPlan(Path directory) {
        this.directory = directory;
    }

    private static final String ILLEGAL_NAME_CHARS = "/\\<>:\"|?*";
    private static final Set<String> WINDOWS_RESERVED_NAMES = Set.of(
            "CON",
            "PRN",
            "AUX",
            "NUL",
            "COM1",
            "COM2",
            "COM3",
            "COM4",
            "COM5",
            "COM6",
            "COM7",
            "COM8",
            "COM9",
            "COM\u00b9",
            "COM\u00b2",
            "COM\u00b3",
            "LPT1",
            "LPT2",
            "LPT3",
            "LPT4",
            "LPT5",
            "LPT6",
            "LPT7",
            "LPT8",
            "LPT9",
            "LPT\u00b9",
            "LPT\u00b2",
            "LPT\u00b3");

    private static boolean hasIllegalNameChar(String name) {
        for (int i = 0; i < name.length(); i++) {
            if (ILLEGAL_NAME_CHARS.indexOf(name.charAt(i)) >= 0) return true;
        }
        return false;
    }

    private static boolean isWindowsReserved(String name) {
        int dot = name.indexOf('.');
        String stem = (dot < 0 ? name : name.substring(0, dot)).stripTrailing();
        return WINDOWS_RESERVED_NAMES.contains(stem.toUpperCase(Locale.ROOT));
    }

    static String baseName(String name) {
        if (name.isEmpty()
                || name.length() > MAX_NAME
                || !name.equals(name.strip())
                || name.startsWith(".")
                || hasIllegalNameChar(name)
                || name.codePoints().anyMatch(Character::isISOControl)
                || isWindowsReserved(name))
            throw Errors.invalid("baseName must be 1.." + MAX_NAME
                    + " characters without '/', '\\', '<', '>', ':', '\"', '|', '?', '*', "
                    + "control characters, a leading dot, surrounding whitespace or a Windows reserved device name.");
        return name;
    }

    /** One file per source and type: baseName for one source, baseName-01, -02, ... in source order for several. */
    static RenderPlan export(Path directory, String baseName, int sources, List<String> types, boolean overwrite) {
        baseName(baseName);
        if (!Files.isDirectory(directory))
            throw Errors.notApplied(
                    Reason.INVALID_TARGET, "directory " + directory + " does not exist or is not a directory.");
        if (!Files.isWritable(directory))
            throw Errors.notApplied(Reason.INVALID_TARGET, "directory " + directory + " is not writable.");
        RenderPlan plan = new RenderPlan(directory);
        for (int i = 0; i < sources; i++) {
            Path base = directory.resolve(sources == 1 ? baseName : baseName + String.format("-%02d", i + 1));
            plan.bases.add(base);
            for (String type : types) {
                plan.files.add(directory.resolve(base.getFileName() + "." + type));
                plan.types.add(type);
                plan.sources.add(i);
            }
        }
        plan.refresh(overwrite);
        return plan;
    }

    /** Re-run the existence rules and take the pre-dispatch observation (called again right before dispatch). */
    void refresh(boolean overwrite) {
        before.clear();
        for (Path file : files) {
            if (Files.isSymbolicLink(file) || Files.isDirectory(file))
                throw Errors.notApplied(Reason.INVALID_TARGET, file + " is a directory or symbolic link.");
            ProjectSaveAsPlan.Stat stat = ProjectSaveAsPlan.Stat.of(file);
            if (stat.exists && !overwrite)
                throw Errors.notApplied(
                        Reason.TARGET_EXISTS, file + " already exists; pass overwrite:true to replace it.");
            before.add(stat);
        }
    }

    /** What Bitwig is given: the staged bases once staged, else the targets' bases. */
    String[] basePaths() {
        String[] out = new String[bases.size()];
        for (int i = 0; i < out.length; i++) out[i] = inStaging(bases.get(i)).toString();
        return out;
    }

    private Path inStaging(Path target) {
        return staging == null ? target : staging.resolve(target.getFileName());
    }

    /** Creates the hidden, uniquely named staging folder right before dispatch. */
    void stage() {
        try {
            staging = Files.createTempDirectory(directory, STAGING_PREFIX);
        } catch (IOException error) {
            throw Errors.notApplied(
                    Reason.INVALID_TARGET,
                    "Cannot create a staging folder in " + directory + ": " + error.getMessage());
        }
    }

    /** One export's staged files after verification: a row per file describing its target, what moved, what is left. */
    static final class Settled {
        final List<JsonObject> rows = new ArrayList<>();
        /** The targets that now hold a new file; empty means no target was changed. */
        final List<String> moved = new ArrayList<>();

        boolean verified = true;
        /** Why a verified export could not be moved into place; null for a verification failure. */
        Reason reason;
        /** The staging folder when it could not be removed. */
        Path stagingLeft;
    }

    /**
     * Verifies every staged file and, only when all are valid, renames each onto its target (replacing one only with
     * {@code overwrite}); then removes the staging folder. A failure leaves every target untouched, except that targets
     * already renamed stay (each a complete file). A row describes its target as it is after this; a file that did not
     * move carries the staged file's facts under {@code staged}. Run once per export.
     */
    Settled settle(int bitDepth, int sampleRate, boolean overwrite) {
        return settle(
                bitDepth,
                sampleRate,
                overwrite,
                File.separatorChar == '\\',
                Files::createLink,
                (src, dst) -> Files.move(src, dst, StandardCopyOption.ATOMIC_MOVE),
                Files::deleteIfExists);
    }

    Settled settle(
            int bitDepth,
            int sampleRate,
            boolean overwrite,
            boolean windows,
            Linker linker,
            Mover mover,
            Deleter deleter) {
        Settled out = new Settled();
        List<JsonObject> inspected = new ArrayList<>();
        for (int i = 0; i < files.size(); i++) {
            JsonObject row = inspect(inStaging(files.get(i)), ABSENT, types.get(i), bitDepth, sampleRate);
            out.verified &= row.get("valid").getAsBoolean();
            inspected.add(row);
        }
        List<Path> staged = files.stream().map(this::inStaging).collect(java.util.stream.Collectors.toList());
        for (int i = 0; i < files.size() && out.verified; i++) {
            Path target = files.get(i);
            boolean linked = false;
            try {
                if (overwrite)
                    Files.move(
                            staged.get(i), target, StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
                else linked = publishNew(staged.get(i), target, windows, linker, mover);
                out.moved.add(target.toString());
            } catch (FileAlreadyExistsException error) {
                out.reason = overwrite ? Reason.INVALID_TARGET : Reason.TARGET_EXISTS;
                inspected
                        .get(i)
                        .addProperty("problem", overwrite ? "move_failed: " + error.getMessage() : "target_exists");
                inspected.get(i).addProperty("valid", false);
                out.verified = false;
                continue;
            } catch (IOException error) {
                out.reason = Reason.INVALID_TARGET;
                inspected.get(i).addProperty("problem", "move_failed: " + error.getMessage());
                inspected.get(i).addProperty("valid", false);
                out.verified = false;
                continue;
            }
            if (linked) {
                try {
                    deleter.delete(staged.get(i));
                } catch (IOException ignored) {
                    // Target is already published; discard() retries cleanup and reports stagingLeft if needed.
                }
            }
        }
        out.stagingLeft = discard();
        for (int i = 0; i < files.size(); i++) {
            JsonObject row = inspected.get(i);
            if (out.moved.contains(files.get(i).toString())) {
                row.addProperty("file", files.get(i).toString());
                out.rows.add(row);
            } else out.rows.add(unmoved(files.get(i), staged.get(i), row));
        }
        return out;
    }

    @FunctionalInterface
    interface Linker {
        void link(Path target, Path staged) throws IOException;
    }

    @FunctionalInterface
    interface Mover {
        void move(Path staged, Path target) throws IOException;
    }

    @FunctionalInterface
    interface Deleter {
        void delete(Path path) throws IOException;
    }

    /**
     * Publishes {@code staged} at {@code target} atomically without replacing an existing entry and without streaming
     * partial bytes into {@code target}. Returns {@code true} when published via hard link (leaving {@code staged} to
     * be unlinked) and {@code false} when published via atomic move.
     */
    static boolean publishNew(Path staged, Path target, boolean windows, Linker linker, Mover mover)
            throws IOException {
        try {
            linker.link(target, staged);
            return true;
        } catch (FileAlreadyExistsException exists) {
            throw exists;
        } catch (UnsupportedOperationException | IOException linkError) {
            if (!windows)
                throw linkError instanceof IOException
                        ? (IOException) linkError
                        : new IOException(linkError.getMessage(), linkError);
            // On Windows, ATOMIC_MOVE without REPLACE_EXISTING uses MoveFileEx without MOVEFILE_REPLACE_EXISTING,
            // refusing an existing target atomically with FileAlreadyExistsException.
            mover.move(staged, target);
            return false;
        }
    }

    /** The row of a target that was not written: the target as it is, and the staged file apart from it. */
    private static JsonObject unmoved(Path target, Path staged, JsonObject inspected) {
        JsonObject row = new JsonObject();
        ProjectSaveAsPlan.Stat now = ProjectSaveAsPlan.Stat.of(target);
        row.addProperty("file", target.toString());
        row.addProperty("exists", now.exists);
        if (now.exists) row.addProperty("bytes", now.size);
        row.addProperty("written", false);
        row.add("valid", inspected.get("valid"));
        if (inspected.has("problem")) row.add("problem", inspected.get("problem"));
        for (String key : List.of("exists", "written", "valid", "problem")) inspected.remove(key);
        inspected.addProperty("removed", !Files.exists(staged, LinkOption.NOFOLLOW_LINKS));
        row.add("staged", inspected);
        return row;
    }

    /**
     * Removes the staging folder and what Bitwig left in it; the targets are not touched. Returns the folder when it
     * could not be removed (an unwritable parent), else null.
     */
    Path discard() {
        Path folder = staging;
        staging = null;
        if (folder == null) return null;
        try (var entries = Files.list(folder)) {
            for (Path entry : (Iterable<Path>) entries::iterator)
                if (Files.isRegularFile(entry, LinkOption.NOFOLLOW_LINKS)) Files.deleteIfExists(entry);
            Files.deleteIfExists(folder);
            return null;
        } catch (IOException error) {
            return folder;
        }
    }

    /**
     * Header facts of one output; problem is null only for a new/changed, nonempty, parseable file of the expected kind.
     * mp3/ogg/opus are only identified by their container and codec signature, never decoded: no bit depth or frames.
     */
    static JsonObject inspect(Path file, ProjectSaveAsPlan.Stat before, String fileType, int bitDepth, int sampleRate) {
        JsonObject out = new JsonObject();
        out.addProperty("file", file.toString());
        ProjectSaveAsPlan.Stat now = ProjectSaveAsPlan.Stat.of(file);
        out.addProperty("exists", now.exists);
        if (now.exists) out.addProperty("bytes", now.size);
        boolean written = now.writtenSince(before);
        out.addProperty("written", written);
        String problem = !now.exists ? "missing" : !written ? "not_written_by_this_export" : null;
        if (problem == null) {
            try (RandomAccessFile in = new RandomAccessFile(file.toFile(), "r")) {
                problem = COMPRESSED.contains(fileType)
                        ? compressed(in, fileType, out)
                        : fileType.equals("wav") ? wav(in, out) : flac(in, out);
            } catch (IOException error) {
                problem = "unreadable: " + error.getMessage();
            }
        }
        boolean pcm = !COMPRESSED.contains(fileType);
        if (problem == null && pcm && out.get("bitDepth").getAsInt() != bitDepth) problem = "bit_depth_mismatch";
        if (problem == null && pcm && sampleRate != 0 && out.get("sampleRate").getAsInt() != sampleRate)
            problem = "sample_rate_mismatch";
        if (problem == null && out.has("frames") && out.get("frames").getAsLong() <= 0) problem = "no_audio_frames";
        if (problem == null && out.has("frames"))
            out.addProperty(
                    "durationSeconds",
                    out.get("frames").getAsLong()
                            / (double) out.get("sampleRate").getAsInt());
        out.addProperty("valid", problem == null);
        if (problem != null) out.addProperty("problem", problem);
        return out;
    }

    private static String wav(RandomAccessFile in, JsonObject out) throws IOException {
        if (in.length() < 12 || !tag(in).equals("RIFF")) return "not_riff_wav";
        long riff = le(in, 4);
        if (!tag(in).equals("WAVE")) return "not_riff_wav";
        if (riff + 8 > in.length()) return "truncated_riff";
        int format = -1, channels = 0, rate = 0, bits = 0, block = 0;
        while (in.getFilePointer() + 8 <= in.length()) {
            String id = tag(in);
            long size = le(in, 4), start = in.getFilePointer();
            if (id.equals("fmt ") && size >= 16) {
                format = (int) le(in, 2);
                channels = (int) le(in, 2);
                rate = (int) le(in, 4);
                le(in, 4);
                block = (int) le(in, 2);
                bits = (int) le(in, 2);
                if (format == 0xFFFE && size >= 40) {
                    le(in, 2);
                    le(in, 2);
                    le(in, 4);
                    format = (int) le(in, 2);
                }
            } else if (id.equals("data")) {
                if (format < 0 || block <= 0) return "data_before_fmt";
                if (format != 1 && format != 3) return "unsupported_wav_encoding";
                long available = Math.min(size, in.length() - start);
                out.addProperty("fileType", "wav");
                out.addProperty("encoding", format == 3 ? "float" : "pcm");
                out.addProperty("channels", channels);
                out.addProperty("sampleRate", rate);
                out.addProperty("bitDepth", bits);
                out.addProperty("frames", available / block);
                return available < size ? "truncated_data_chunk" : null;
            }
            in.seek(start + size + (size & 1));
        }
        return "no_data_chunk";
    }

    /**
     * The signature an encoder writes first: for mp3 an MPEG audio frame header (sync, version and layer not reserved),
     * at the start or right after an ID3v2 tag; for ogg/opus an Ogg page whose first packet is the Vorbis or Opus
     * identification header.
     */
    private static String compressed(RandomAccessFile in, String fileType, JsonObject out) throws IOException {
        byte[] head = new byte[(int) Math.min(64L, in.length())];
        in.readFully(head);
        String codec;
        if (fileType.equals("mp3")) {
            long frame = 0;
            if (head.length >= 10 && new String(head, 0, 3, StandardCharsets.ISO_8859_1).equals("ID3"))
                frame = 10
                        + ((head[6] & 0x7F) << 21 | (head[7] & 0x7F) << 14 | (head[8] & 0x7F) << 7 | head[9] & 0x7F)
                        + ((head[5] & 0x10) != 0 ? 10 : 0); // syncsafe tag size, plus the footer when flagged
            if (!mpegFrame(in, frame)) return "not_mp3";
            codec = "mp3";
        } else {
            if (head.length < 28 || !new String(head, 0, 4, StandardCharsets.ISO_8859_1).equals("OggS"))
                return "not_ogg";
            int packet = 27 + (head[26] & 0xFF);
            String vorbis = "\u0001vorbis", opus = "OpusHead", wanted = fileType.equals("ogg") ? vorbis : opus;
            if (!startsWith(head, packet, wanted))
                return startsWith(head, packet, vorbis) || startsWith(head, packet, opus)
                        ? "codec_mismatch"
                        : "not_ogg";
            codec = fileType.equals("ogg") ? "vorbis" : "opus";
        }
        out.addProperty("fileType", fileType);
        out.addProperty("codec", codec);
        return null;
    }

    /** An MPEG audio frame header at the offset: 11 sync bits, version not reserved (01), layer not reserved (00). */
    private static boolean mpegFrame(RandomAccessFile in, long at) throws IOException {
        if (at + 2 > in.length()) return false;
        in.seek(at);
        int first = in.readUnsignedByte(), second = in.readUnsignedByte();
        return first == 0xFF && (second & 0xE0) == 0xE0 && (second & 0x18) != 0x08 && (second & 0x06) != 0;
    }

    private static boolean startsWith(byte[] head, int at, String magic) {
        return at + magic.length() <= head.length
                && new String(head, at, magic.length(), StandardCharsets.ISO_8859_1).equals(magic);
    }

    private static String flac(RandomAccessFile in, JsonObject out) throws IOException {
        if (in.length() < 42 || !tag(in).equals("fLaC")) return "not_flac";
        int header = in.readUnsignedByte();
        if ((header & 0x7F) != 0) return "flac_streaminfo_missing";
        in.skipBytes(3 + 10);
        long packed = in.readLong();
        int rate = (int) (packed >>> 44),
                channels = (int) ((packed >>> 41) & 7) + 1,
                bits = (int) ((packed >>> 36) & 31) + 1;
        long frames = packed & 0xFFFFFFFFFL;
        out.addProperty("fileType", "flac");
        out.addProperty("channels", channels);
        out.addProperty("sampleRate", rate);
        out.addProperty("bitDepth", bits);
        if (frames > 0) out.addProperty("frames", frames); // 0 = total not recorded in STREAMINFO
        return in.length() <= 42 + 4 ? "no_audio_frames" : null;
    }

    private static String tag(RandomAccessFile in) throws IOException {
        byte[] bytes = new byte[4];
        in.readFully(bytes);
        return new String(bytes, java.nio.charset.StandardCharsets.ISO_8859_1);
    }

    private static long le(RandomAccessFile in, int bytes) throws IOException {
        long value = 0;
        for (int i = 0; i < bytes; i++) value |= (long) in.readUnsignedByte() << (8 * i);
        return value;
    }
}
