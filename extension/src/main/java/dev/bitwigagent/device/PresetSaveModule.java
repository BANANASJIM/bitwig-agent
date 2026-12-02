package dev.bitwigagent.device;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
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
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.LinkOption;
import java.nio.file.Path;
import java.util.Arrays;
import java.util.Locale;
import java.util.Set;
import java.util.TreeSet;

/**
 * presets.save: a device's current state to a new .bwpreset file, through the calls Bitwig's Save Preset dialog makes
 * on OK (the device's preset document, its metadata setters, then its save job), so no setting changes. The job's end
 * is observed on the document it writes; the file is then read back by Bitwig's preset header.
 */
public final class PresetSaveModule implements HostModule {
    static final String METHOD = "presets.save";
    static final String EXTENSION = ".bwpreset";
    private static final byte[] MAGIC = "BtWg".getBytes(StandardCharsets.US_ASCII);

    /** The metadata fields of a preset document, as the dialog names them. */
    public enum Field {
        NAME,
        CREATOR,
        CATEGORY,
        TAGS,
        COMMENT
    }

    public interface Access {
        /** The preset document of a native device: a copy of its current state, as the dialog gets it. */
        Object document(Object device);

        /** The creator the document already carries; empty when it has none. */
        String creator(Object document);

        /** Bitwig's own creator name, which the dialog fills in when the document has none. */
        String defaultCreator();

        void set(Object document, Field field, String value);

        /**
         * Starts Bitwig's save job, embedding external samples as the dialog does by default; Bitwig creates missing
         * folders and overwrites an existing file.
         */
        void save(Object document, Path file);

        /** Whether the save job has ended (it disposes the document after writing, also when writing failed). */
        boolean ended(Object document);

        void provenance(JsonObject out);
    }

    private final Scheduler scheduler;
    private final NativeChains chains;
    private final PortHandle<Access> access;

    public PresetSaveModule(Scheduler scheduler, NativeChains chains, PortHandle<Access> access) {
        this.scheduler = scheduler;
        this.chains = chains;
        this.access = access;
    }

    @Override
    public Set<String> methods() {
        return Set.of(METHOD);
    }

    @Override
    public void validate(String method, JsonObject params) {
        Params.fields(params, Set.of("target", "path"), Set.of("creator", "category", "tags", "description"));
        String name = Params.absoluteFilePath(params, "path").getFileName().toString();
        if (!name.toLowerCase(Locale.ROOT).endsWith(EXTENSION) || name.length() == EXTENSION.length())
            throw Errors.invalid("path must name a .bwpreset file.");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject params) {
        scheduler.check(op);
        JsonObject target = params.getAsJsonObject("target");
        Path file = Path.of(params.get("path").getAsString());
        Access bridge = access.get(op);
        chains.async(
                op,
                target,
                walk -> {
                    Object document = bridge.document(walk.owner(target));
                    String name = Params.stem(file.toString());
                    bridge.set(document, Field.NAME, name);
                    String creator = optional(params, "creator");
                    if (creator == null && bridge.creator(document).isEmpty()) creator = bridge.defaultCreator();
                    if (creator != null) bridge.set(document, Field.CREATOR, creator);
                    if (params.has("category")) bridge.set(document, Field.CATEGORY, optional(params, "category"));
                    if (params.has("tags")) bridge.set(document, Field.TAGS, tags(optional(params, "tags")));
                    if (params.has("description")) bridge.set(document, Field.COMMENT, optional(params, "description"));
                    walk.dispatch(() -> refuseUnwritable(file));
                    bridge.save(document, file);
                    scheduler.schedule(
                            op,
                            () -> scheduler.poll(
                                    op,
                                    scheduler.deadlineUntil(op),
                                    () -> bridge.ended(document),
                                    ended -> finish(op, bridge, target, file, name, ended)),
                            0);
                },
                op::fail);
    }

    private static String optional(JsonObject params, String key) {
        return params.has(key) ? params.get(key).getAsString() : null;
    }

    /** The dialog's own form of a tag list: words, lower case, sorted, each once, separated by single spaces. */
    static String tags(String tags) {
        Set<String> words = new TreeSet<>();
        for (String word : tags.toLowerCase(Locale.ROOT).split("\\s+")) if (!word.isEmpty()) words.add(word);
        return String.join(" ", words);
    }

    /**
     * Checked on the document thread right before the job starts. Bitwig's job overwrites, so a file created between
     * this check and its write (milliseconds) is replaced; nothing guards that window.
     */
    private static void refuseUnwritable(Path file) {
        if (Files.exists(file, LinkOption.NOFOLLOW_LINKS))
            throw Errors.notApplied(
                    Reason.TARGET_EXISTS,
                    file + " exists; presets.save does not write over an existing file.",
                    "Choose a new path.");
        Path folder = file.getParent();
        while (!Files.exists(folder)) folder = folder.getParent();
        if (!Files.isDirectory(folder) || !Files.isWritable(folder))
            throw Errors.notApplied(Reason.INVALID_TARGET, "The folder " + folder + " is not a writable folder.");
    }

    private void finish(HostOperation op, Access bridge, JsonObject target, Path file, String name, boolean ended) {
        JsonObject result;
        if (!ended)
            result = Errors.unknownResult(Errors.unknown(
                    Reason.DEADLINE,
                    "Bitwig has not reported the preset save complete; it was started once and not retried.",
                    "Inspect " + file + " with presets.search; never retry."));
        else if (!isPreset(file))
            result = Errors.unknownResult(Errors.unknown(
                    Reason.JOB_FAILED,
                    "Bitwig ended the save job without writing a preset to " + file + ".",
                    "Ask the user to press OK on Bitwig's error dialog, then inspect the folder; never retry."));
        else result = Results.outcome(Outcome.APPLIED, Verification.FILE_READBACK);
        result.add("ref", target);
        result.addProperty("file", file.toString());
        result.addProperty("name", name);
        if (Files.exists(file)) result.addProperty("bytes", file.toFile().length());
        bridge.provenance(result);
        op.result.complete(result);
    }

    /** Whether the file starts as every Bitwig document does. */
    private static boolean isPreset(Path file) {
        try (InputStream in = Files.newInputStream(file)) {
            return Arrays.equals(in.readNBytes(MAGIC.length), MAGIC);
        } catch (IOException missing) {
            return false;
        }
    }
}
