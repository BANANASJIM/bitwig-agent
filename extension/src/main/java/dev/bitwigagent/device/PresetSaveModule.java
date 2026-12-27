package dev.bitwigagent.device;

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
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.EnumMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.BiConsumer;

/**
 * presets.save: a device's current state to a new .bwpreset file, through the calls Bitwig's Save Preset dialog makes
 * on OK (the device's preset document, its metadata setters, then its save job), so no setting changes. The job's end
 * is sampled on the document thread from the document it writes; the file's plain header is then read back.
 */
public final class PresetSaveModule implements HostModule {
    static final String METHOD = "presets.save";
    static final String EXTENSION = ".bwpreset";
    private static final String JOB = "preset save job";

    /** The metadata fields of a preset document, as the dialog names them, and their key in the file's plain header. */
    public enum Field {
        NAME(null),
        CREATOR("creator"),
        CATEGORY("preset_category"),
        TAGS("tags"),
        COMMENT("comment");

        /** The key in the file's plain header; null for the name, which is in the body. */
        final String header;

        Field(String header) {
            this.header = header;
        }
    }

    public interface Access {
        void execute(Runnable work);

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

        /**
         * On the document thread: whether the save job has ended. It disposes the document after writing; 6.1.7's job
         * does so in a finally block, so also when writing throws (natively observed only after a successful write).
         */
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
        Path fileName = Params.absoluteFilePath(params, "path").getFileName();
        String name = fileName == null ? "" : fileName.toString();
        if (!name.toLowerCase(Locale.ROOT).endsWith(EXTENSION) || name.length() == EXTENSION.length())
            throw Errors.invalid("path must name a .bwpreset file.");
        if (params.has("tags") && tags(params.get("tags").getAsString()).isEmpty())
            throw Errors.invalid("tags must contain a word.");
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
                    FileJobs.refuseUnwritable(file, METHOD, true);
                    Object document = bridge.document(walk.owner(target));
                    Map<Field, String> written = new EnumMap<>(Field.class);
                    BiConsumer<Field, String> set = (field, value) -> {
                        bridge.set(document, field, value);
                        written.put(field, value);
                    };
                    set.accept(Field.NAME, Params.stem(file.toString()));
                    String creator = optional(params, "creator");
                    if (creator == null && bridge.creator(document).isEmpty()) creator = bridge.defaultCreator();
                    if (creator != null) set.accept(Field.CREATOR, creator);
                    if (params.has("category")) set.accept(Field.CATEGORY, optional(params, "category"));
                    if (params.has("tags")) set.accept(Field.TAGS, tags(optional(params, "tags")));
                    if (params.has("description")) set.accept(Field.COMMENT, optional(params, "description"));
                    walk.dispatch(() -> FileJobs.refuseUnwritable(file, METHOD, true));
                    bridge.save(document, file);
                    AtomicBoolean ended = new AtomicBoolean(), checking = new AtomicBoolean();
                    scheduler.schedule(
                            op,
                            () -> scheduler.poll(
                                    op,
                                    scheduler.deadlineUntil(op),
                                    () -> {
                                        if (!ended.get() && checking.compareAndSet(false, true)) {
                                            try {
                                                bridge.execute(() -> {
                                                    try {
                                                        if (bridge.ended(document)) ended.set(true);
                                                    } catch (RuntimeException | Error error) {
                                                        scheduler.fail(op, error);
                                                    } finally {
                                                        checking.set(false);
                                                    }
                                                });
                                            } catch (RuntimeException | Error error) {
                                                checking.set(false);
                                                throw error;
                                            }
                                        }
                                        return ended.get();
                                    },
                                    done -> finish(op, bridge, target, file, written, done)),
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

    private void finish(
            HostOperation op, Access bridge, JsonObject target, Path file, Map<Field, String> written, boolean ended) {
        if (ended && !Files.exists(file)) {
            op.fail(FileJobs.endedWithoutFile(JOB, file));
            return;
        }
        JsonObject result;
        if (!ended) result = FileJobs.notEnded(JOB, file);
        else {
            String mismatch = mismatch(PresetHeader.read(file), written);
            result = FileJobs.described(
                    mismatch == null
                            ? Results.outcome(Outcome.APPLIED, Verification.FILE_READBACK)
                            : Errors.unknownResult(Errors.unknown(
                                    Reason.READBACK_MISMATCH,
                                    "Bitwig wrote " + file + " but its preset header " + mismatch + ".",
                                    "Inspect the file with presets.search; never retry.")),
                    file);
        }
        result.add("ref", target);
        result.addProperty("name", written.get(Field.NAME));
        bridge.provenance(result);
        op.result.complete(result);
    }

    /** What the header gets wrong, or null when it parses to its end and holds every header field written. */
    private static String mismatch(Map<String, String> header, Map<Field, String> written) {
        if (header == null) return "does not parse to its end";
        for (Map.Entry<Field, String> field : written.entrySet())
            if (field.getKey().header != null && !field.getValue().equals(header.get(field.getKey().header)))
                return "has " + field.getKey().header + " " + header.get(field.getKey().header) + ", not "
                        + field.getValue();
        return null;
    }
}
