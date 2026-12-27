package dev.bitwigagent.core;

import com.google.gson.JsonObject;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;

/**
 * A Bitwig job that writes one new file the caller named (export.midi, presets.save): the refusals checked right
 * before it starts, and how its unknown endings are reported.
 */
public final class FileJobs {
    private FileJobs() {}

    /**
     * Refuses an existing file and a folder that is not writable. With {@code createsFolders} the job makes missing
     * folders itself, so the nearest existing one is checked. Bitwig's writers overwrite, so a file created between
     * this check and the write (milliseconds) is replaced; nothing guards that window.
     */
    public static void refuseUnwritable(Path file, String method, boolean createsFolders) {
        if (Files.exists(file, LinkOption.NOFOLLOW_LINKS))
            throw Errors.notApplied(
                    Reason.TARGET_EXISTS,
                    file + " exists; " + method + " does not write over an existing file.",
                    "Choose a new path.");
        Path parent = file.getParent(), folder = parent;
        if (createsFolders)
            while (folder != null && !Files.exists(folder, LinkOption.NOFOLLOW_LINKS)) folder = folder.getParent();
        if (folder == null || !Files.isDirectory(folder) || !Files.isWritable(folder)) {
            Path missing = folder != null ? folder : parent != null ? parent : file;
            throw Errors.notApplied(
                    Reason.INVALID_TARGET, "The folder " + missing + " does not exist or is not writable.");
        }
    }

    /** The result when Bitwig did not report the job ended within the wait: it was started once. */
    public static JsonObject notEnded(String job, Path file) {
        return described(
                Errors.unknownResult(Errors.unknown(
                        Reason.DEADLINE,
                        "Bitwig has not reported the " + job + " complete; it was started once and not retried.",
                        "Inspect " + file + "; never retry.")),
                file);
    }

    /** The job ended without the file: Bitwig then shows its own modal error dialog. */
    public static RpcException endedWithoutFile(String job, Path file) {
        return Errors.unknown(
                Reason.JOB_FAILED,
                "Bitwig ended the " + job + " without writing " + file + ".",
                "Ask the user to press OK on Bitwig's error dialog, then inspect the folder; never retry.");
    }

    /** Adds the file and, when it exists, its size. */
    public static JsonObject described(JsonObject result, Path file) {
        result.addProperty("file", file.toString());
        if (Files.exists(file)) result.addProperty("bytes", file.toFile().length());
        return result;
    }
}
