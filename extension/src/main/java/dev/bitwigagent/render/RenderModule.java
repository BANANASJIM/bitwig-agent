package dev.bitwigagent.render;

import com.bitwig.extension.controller.api.Project;
import com.bitwig.extension.controller.api.Track;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.SharedData;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import dev.bitwigagent.recovery.JobsModule;
import java.nio.file.Path;
import java.util.*;
import java.util.concurrent.TimeUnit;

/**
 * export.audio and tracks.bounce: Bitwig 6.1.4's own render jobs (the Export Audio dialog's call and Bounce in
 * Place), dispatched once without a dialog. Completion is the job's native latch; success is the files' headers
 * (export) or the arranger readback (bounce). A job that outlives its request is followed with jobs.get.
 */
public final class RenderModule implements HostModule, JobsModule.Source {
    static final String EXPORT = "export.audio", BOUNCE = "tracks.bounce";
    static final Set<String> METHODS = Set.of(EXPORT, BOUNCE);
    private static final Set<String> BOUNCE_TYPES = Set.of("Audio", "Instrument", "Hybrid", "Group");
    static final String MASTER = "master";
    static final double MAX_LENGTH = 65536, EPS = 1e-6;
    /** After the latch, how long the bounce's undoable content replacement may take to show in the lane. */
    long applyGraceNanos = TimeUnit.SECONDS.toNanos(2);

    public static final class Export {
        /** The requested fileType as given (one type or a list), echoed in results. */
        final JsonElement fileType;

        public final List<String> fileTypes;
        public final String tap;
        public final int bitDepth, sampleRate;
        public final boolean dither, overwrite;
        public final double start, end;

        public Export(
                JsonElement fileType,
                int bitDepth,
                int sampleRate,
                String tap,
                boolean dither,
                boolean overwrite,
                double start,
                double end) {
            this.fileType = fileType;
            this.fileTypes = types(fileType);
            this.bitDepth = bitDepth;
            this.sampleRate = sampleRate;
            this.tap = tap;
            this.dither = dither;
            this.overwrite = overwrite;
            this.start = start;
            this.end = end;
        }

        /** One type, or the types of a list in order. */
        static List<String> types(JsonElement fileType) {
            List<String> out = new ArrayList<>();
            if (fileType.isJsonArray()) for (JsonElement type : fileType.getAsJsonArray()) out.add(type.getAsString());
            else out.add(fileType.getAsString());
            return out;
        }
    }

    public interface Handle {
        boolean done();
    }

    /** The transport's play position in quarter-note beats (null when not observed) and a way to put it back. */
    public interface Playhead {
        Double beats();

        void seek(double beats);
    }
    /** One lane read: native clip objects (compared by identity) and their arranger.list rows, same order. */
    public static final class Clips {
        final List<Object> natives;
        final JsonArray rows;

        public Clips(List<Object> natives, JsonArray rows) {
            this.natives = natives;
            this.rows = rows;
        }
    }

    /**
     * What the launcher reports for the track in a bank slot, each null when unobserved. A track renders what it is set to
     * play: the arranger only while it follows it; a launcher clip it plays (or queues) overrides the arranger, and a track
     * stopped from the launcher renders silent until playback is switched back to the arranger.
     */
    public interface LauncherContent {
        /** True when the track holds any launcher clip. */
        Boolean hasContent(int slot);

        /** True when one of its launcher clips is playing or queued, so it overrides the arranger. */
        default Boolean playing(int slot) {
            return null;
        }

        /** True when the track was stopped from the launcher (Track.isStopped), so it overrides the arranger with silence. */
        default Boolean stopped(int slot) {
            return null;
        }

        default boolean scenesComplete() {
            return true;
        }
    }

    static final String SWITCH_FIX = "launcher.returnToArrangement target=all (every track follows the arranger again)";
    static final String COPY_FIX = "clips.copy its launcher clip onto the arranger (to {track, start})";

    public interface Access {
        void execute(Runnable work);

        void provenance(JsonObject out);
        /** Document thread: refuse what the native job would refuse or ask about, then dispatch once. null source = master. */
        Handle export(
                Object projectProxy,
                List<Object> sources,
                List<String> ids,
                String[] basePaths,
                Export options,
                Runnable check,
                Runnable beforeDispatch);

        /** inPlace false bounces each track onto a new track inserted right after it, leaving the track unchanged. */
        Handle bounce(
                Object projectProxy,
                List<Object> tracks,
                List<String> ids,
                double start,
                double end,
                String tap,
                boolean inPlace,
                Runnable check,
                Runnable beforeDispatch);
        /** Document thread: the track's main clip lane. */
        Clips clips(Object trackProxy, String trackId, Runnable check);
    }

    private final class Job {
        final String id = JobsModule.id(kind(), session, ++sequence), method;
        final long started = scheduler.now();
        final List<String> ids;
        final List<JsonElement> sources;
        final List<Object> proxies;
        final double start, end;
        final String tap;
        final RenderPlan plan;
        final Export export;
        final Map<String, Clips> before = new LinkedHashMap<>();
        final List<String> warnings = new ArrayList<>();
        final Set<String> fixes = new LinkedHashSet<>();
        final Map<String, String> typesBefore = new LinkedHashMap<>();
        /** Bounce to new tracks: the track layout (flat window) before dispatch; null for in place. */
        Layout layout;

        /** Export: the play position when dispatched, the files' verified-and-moved result, the position restoration. */
        volatile Double positionBefore, positionAfter;

        volatile JsonObject exported, restoration;
        /** Why the verified files could not be moved into place; null otherwise. */
        volatile Reason exportReason;

        volatile boolean dispatched, settled, reported, returned, abandoned;
        volatile Handle handle;
        volatile long doneAt;

        Job(
                String method,
                List<String> ids,
                List<JsonElement> sources,
                List<Object> proxies,
                double start,
                double end,
                String tap,
                RenderPlan plan,
                Export export) {
            this.method = method;
            this.ids = ids;
            this.sources = sources;
            this.proxies = proxies;
            this.start = start;
            this.end = end;
            this.tap = tap;
            this.plan = plan;
            this.export = export;
        }

        boolean done() {
            Handle h = handle;
            if (h != null && h.done()) {
                if (!settled) {
                    doneAt = scheduler.now();
                    if (!bounce() && playhead != null) positionAfter = playhead.beats();
                }
                settled = true;
            }
            return settled;
        }

        String describe() {
            return method + " " + id + " of " + ids + " " + start + ".." + end;
        }

        boolean bounce() {
            return method.equals(BOUNCE);
        }
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final Project project;
    private final TransportSafety transportSafety;
    private final PortHandle<Access> access;
    private final Holds holds;
    private final TrackEpochs epochs;

    private final LauncherContent launcher;
    private final Playhead playhead;
    private volatile Job job;
    private final String session;
    private int sequence;
    private static final String JOB = "render.job",
            QUARANTINE = "render.quarantine",
            FINISHED = "render.finished",
            ABANDONED = "render.abandoned";

    public RenderModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackEpochs epochs,
            TrackRefs trackRefs,
            Project project,
            TransportSafety transportSafety,
            PortHandle<Access> access,
            Holds holds,
            String session) {
        this(scheduler, window, epochs, trackRefs, project, transportSafety, access, holds, null, null, session);
    }

    public RenderModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackEpochs epochs,
            TrackRefs trackRefs,
            Project project,
            TransportSafety transportSafety,
            PortHandle<Access> access,
            Holds holds,
            LauncherContent launcher,
            Playhead playhead,
            String session) {
        this.session = session;
        this.playhead = playhead;
        this.launcher = launcher;
        this.scheduler = scheduler;
        this.window = window;
        this.trackRefs = trackRefs;
        this.project = project;
        this.transportSafety = transportSafety;
        this.holds = holds;
        holds.job(JOB, this::rendering, this::returned, this::abandon);
        holds.job(FINISHED, this::finishedUnverified, this::returned, this::abandon);
        holds.watch(
                ABANDONED,
                this::abandonedRendering,
                "Nothing to release: this hold clears when Bitwig's native render ends or the extension restarts; follow it with jobs.get.");
        this.access = access;
        this.epochs = epochs;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject p) {
        validateParams(method, p);
    }

    private static final String QUARANTINED =
            "A tracks.bounce has an unknown outcome; inspect arranger.list on its tracks.";

    private String rendering() {
        Job current = job;
        return current != null && current.dispatched && !current.done() && !current.abandoned
                ? "A " + current.describe() + " is still rendering natively; follow it with jobs.get " + current.id
                        + "."
                : null;
    }

    private String abandonedRendering() {
        Job current = job;
        return current != null && current.dispatched && current.abandoned && !current.done()
                ? "The acknowledged " + current.describe() + " is still rendering natively."
                : null;
    }

    private String finishedUnverified() {
        Job current = job;
        if (current == null) return null;
        if (!holds.held(QUARANTINE) && unverified(current))
            return "A tracks.bounce finished after its request returned and is not verified yet; call jobs.get "
                    + current.id + ".";
        if (unretrievedExport(current))
            return "An export.audio finished after its request returned and its files are not retrieved yet; call jobs.get "
                    + current.id + ".";
        return null;
    }

    private boolean returned() {
        Job current = job;
        return current != null && current.returned;
    }

    /**
     * After ack: further renders are admitted; the native job may still finish, jobs.get keeps reporting it. A bounce
     * that finishes later still has to be verified (the finished hold), so only a finished job counts as reported.
     */
    private void abandon() {
        Job current = job;
        current.abandoned = true;
        if (current.done()) current.reported = true;
    }

    private static boolean unverified(Job current) {
        return current.bounce() && current.dispatched && current.done() && !current.reported;
    }

    private static boolean unretrievedExport(Job current) {
        return !current.bounce()
                && current.dispatched
                && current.handle != null
                && current.done()
                && current.exported == null
                && !current.abandoned;
    }

    /** What the schema cannot say: distinct sources, the range, the file type's bit depths and the file names. */
    static void validateParams(String method, JsonObject p) {
        switch (method) {
            case EXPORT: {
                distinct(p.getAsJsonArray("sources"));
                Params.absoluteFilePath(p, "directory");
                RenderPlan.baseName(Params.string(p, "baseName"));
                range(p);
                List<String> types = Export.types(p.get("fileType"));
                if (new HashSet<>(types).size() != types.size())
                    throw Errors.invalid("fileType entries must be distinct.");
                if (p.has("bitDepth")
                        && types.contains("flac")
                        && p.get("bitDepth").getAsInt() == 32)
                    throw Errors.invalid("bitDepth must be 16 or 24 for flac.");
                return;
            }
            case BOUNCE:
                distinct(p.getAsJsonArray("targets"));
                range(p);
                return;
            default:
                throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown render method.");
        }
    }

    private static boolean master(JsonElement item) {
        return item.isJsonPrimitive();
    }

    private static String id(JsonElement item) {
        return master(item) ? MASTER : item.getAsJsonObject().get("id").getAsString();
    }

    private static void distinct(JsonArray items) {
        Set<String> seen = new HashSet<>();
        for (JsonElement item : items)
            if (!seen.add(id(item).toLowerCase(Locale.ROOT))) throw Errors.invalid("Entries must be distinct.");
    }

    private static void range(JsonObject p) {
        double start = p.get("start").getAsDouble(), end = p.get("end").getAsDouble();
        if (end <= start || end - start > MAX_LENGTH)
            throw Errors.invalid("end must be after start, at most " + (int) MAX_LENGTH + " beats later.");
    }

    @Override
    public void status(HostOperation op, JsonObject out, boolean full) {
        if (full) out.add("render", capability(op));
    }

    /** Binding availability for status detail full; binds on first use, never dispatches. */
    JsonObject capability(HostOperation op) {
        JsonObject result = new JsonObject();
        JsonArray methods = new JsonArray();
        for (String m : List.of(EXPORT, BOUNCE)) methods.add(m);
        result.add("methods", methods);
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
                "exact_" + SharedData.hostVersions() + "_hash_gated_export_audio_and_bounce_jobs_with_native_latch");
        return result;
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        Job previous = job;
        if (previous != null && !previous.done() && !previous.abandoned)
            throw Errors.notApplied(
                    Reason.BUSY,
                    "A " + previous.describe() + " is still rendering natively; no request was queued.",
                    "Follow it with jobs.get " + previous.id + ".");
        if (method.equals(BOUNCE) && holds.held(QUARANTINE))
            throw holds.blocked(
                    QUARANTINE,
                    "An earlier tracks.bounce has an unknown outcome; bounces are refused.",
                    "Inspect arranger.list on its tracks");
        if (previous != null && unverified(previous) && !holds.held(QUARANTINE))
            throw Errors.notApplied(
                    Reason.BUSY,
                    "The previous tracks.bounce returned before it was verified; no request was queued.",
                    "Verify it with jobs.get " + previous.id + ".");
        if (previous != null && unretrievedExport(previous))
            throw Errors.notApplied(
                    Reason.BUSY,
                    "The previous export.audio finished before its files were retrieved; no request was queued.",
                    "Retrieve them with jobs.get " + previous.id + ".");
        boolean export = method.equals(EXPORT);
        List<JsonElement> sources = new ArrayList<>();
        List<String> ids = new ArrayList<>();
        List<Object> proxies = new ArrayList<>();
        JsonArray requested = p.getAsJsonArray(export ? "sources" : "targets");
        int[] slots = new int[requested.size()];
        long[] seen = new long[slots.length];
        for (int i = 0; i < slots.length; i++) {
            JsonElement item = requested.get(i);
            boolean master = master(item);
            slots[i] = master ? -1 : trackRefs.resolve(item.getAsJsonObject(), !export);
            ids.add(id(item));
            sources.add(master ? item : trackRefs.ref(slots[i]));
            proxies.add(master ? null : window.bank().getItemAt(slots[i]));
            if (!master) seen[i] = epochs.get(slots[i]);
        }
        double start = p.get("start").getAsDouble(), end = p.get("end").getAsDouble();
        String tap = p.has("tap") ? p.get("tap").getAsString() : "post_fader";
        Job next;
        if (export) {
            Export options = new Export(
                    p.get("fileType"),
                    p.has("bitDepth") ? p.get("bitDepth").getAsInt() : 24,
                    p.has("sampleRate") ? p.get("sampleRate").getAsInt() : 0,
                    tap,
                    p.has("dither") && p.get("dither").getAsBoolean(),
                    p.has("overwrite") && p.get("overwrite").getAsBoolean(),
                    start,
                    end);
            RenderPlan plan = RenderPlan.export(
                    Path.of(p.get("directory").getAsString()),
                    p.get("baseName").getAsString(),
                    ids.size(),
                    options.fileTypes,
                    options.overwrite);
            next = new Job(EXPORT, ids, sources, proxies, start, end, tap, plan, options);
        } else {
            next = new Job(BOUNCE, ids, sources, proxies, start, end, tap, null, null);
            for (int i = 0; i < ids.size(); i++) {
                String type = ((Track) proxies.get(i)).trackType().get();
                if (type == null || type.isEmpty())
                    throw Errors.notApplied(
                            Reason.NOT_READY, "Track " + ids.get(i) + " type has not been observed yet.");
                if (!BOUNCE_TYPES.contains(type))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE,
                            "tracks.bounce supports audio, instrument, hybrid and group tracks only; "
                                    + sources.get(i)
                                            .getAsJsonObject()
                                            .get("name")
                                            .getAsString()
                                    + " is " + type + ". Use export.audio to render effect or master tracks.");
                next.typesBefore.put(ids.get(i), type);
            }
            if (p.has("inPlace") && !p.get("inPlace").getAsBoolean()) {
                if (window.total() + ids.size() > HostLimits.TRACKS)
                    throw Errors.notApplied(
                            Reason.OUTSIDE_WINDOW,
                            "Bouncing to new tracks needs the new tracks inside the " + HostLimits.TRACKS
                                    + "-track window; nothing changed.");
                Layout beforeLayout = layout();
                if (!beforeLayout.complete)
                    throw Errors.notApplied(
                            Reason.NOT_READY,
                            "Track window is not fully observed yet; retry once the track list settles.");
                for (String id : ids) {
                    int after = beforeLayout.after(id);
                    if (beforeLayout.isGroup(id)
                            && after >= 0
                            && after < beforeLayout.ids.size()
                            && beforeLayout.ambiguous.get(after))
                        throw Errors.notApplied(
                                Reason.NOT_READY,
                                "Group hierarchy under " + id
                                        + " is not observed; call tracks.list first, then retry. Nothing changed.",
                                "tracks.list");
                }
                next.layout = beforeLayout;
            }
        }
        Access bridge = access.get(op);
        Runnable check = () -> {
            scheduler.check(op);
            transportSafety.recheck(op);
            for (int i = 0; i < ids.size(); i++)
                if (slots[i] >= 0 && epochs.get(slots[i]) != seen[i])
                    throw Errors.notApplied(
                            Reason.TARGET_CHANGED,
                            "Track bank changed while the render was queued (" + ids.get(i) + ").");
        };
        Layout exportLayout = export && launcher != null ? layout() : null;
        Boolean[][] launcherState = new Boolean[ids.size()][];
        boolean scenesComplete = launcher == null || launcher.scenesComplete();
        if (export && launcher != null) {
            for (int i = 0; i < ids.size(); i++) {
                if (slots[i] >= 0) {
                    launcherState[i] = new Boolean[] {
                        launcher.playing(slots[i]), launcher.stopped(slots[i]), launcher.hasContent(slots[i])
                    };
                }
            }
        }
        Double positionBefore = export && playhead != null ? playhead.beats() : null;
        job = next;
        op.result.whenComplete((result, error) -> next.returned = true);
        try {
            bridge.execute(() -> {
                try {
                    check.run();
                    Runnable before = () -> {
                        check.run();
                        if (export) next.positionBefore = positionBefore;
                        op.markDispatched();
                        op.job = JobsModule.job(next.id, next.method, "unknown");
                        next.dispatched = true;
                        if (previous != null
                                && !previous.bounce()
                                && previous.abandoned
                                && previous.done()
                                && previous.exported == null) previous.plan.discard();
                    };
                    if (export) {
                        for (int i = 0; i < ids.size(); i++)
                            if (launcherState[i] != null)
                                warnOverride(next, bridge, check, exportLayout, i, launcherState[i], scenesComplete);
                        next.plan.refresh(next.export.overwrite);
                        next.plan.stage();
                        next.handle =
                                bridge.export(project, proxies, ids, next.plan.basePaths(), next.export, check, before);
                    } else {
                        for (int i = 0; i < ids.size(); i++)
                            next.before.put(ids.get(i), bridge.clips(proxies.get(i), ids.get(i), check));
                        next.handle = bridge.bounce(
                                project, proxies, ids, start, end, tap, next.layout == null, check, before);
                    }
                    op.pending = () -> running(next);
                    scheduler.schedule(op, () -> await(op, next, bridge, scheduler.deadlineUntil(op)), 0);
                } catch (RuntimeException | Error error) {
                    settle(next, previous);
                    scheduler.fail(op, error);
                }
            });
        } catch (RuntimeException | Error error) {
            settle(next, previous);
            throw error;
        }
    }

    private void warnOverride(
            Job job, Access bridge, Runnable check, Layout now, int i, Boolean[] state, boolean scenesComplete) {
        String id = job.ids.get(i);
        Boolean playingRaw = state[0], stoppedRaw = state[1], contentRaw = state[2];
        boolean playing = Boolean.TRUE.equals(playingRaw),
                stopped = Boolean.TRUE.equals(stoppedRaw),
                content = Boolean.TRUE.equals(contentRaw);
        if (playing || stopped || content) {
            boolean empty = !arranged(job, bridge, check, now, i);
            if (playing) {
                job.fixes.add("switch");
                if (empty) job.fixes.add("copy");
                job.warnings.add(id
                        + " is playing a launcher clip, which overrides the arranger, so it renders that clip, not the arranger"
                        + (empty
                                ? " (the arranger holds no clip in the exported range)"
                                : " clips in the exported range")
                        + ". Fix: " + SWITCH_FIX + " and export again"
                        + (empty
                                ? "; with the arranger empty there, " + COPY_FIX + " first, or it renders silent"
                                : ""));
                return;
            }
            if (stopped) {
                job.fixes.add("switch");
                if (empty && content) job.fixes.add("copy");
                job.warnings.add(id
                        + " was stopped from the launcher, which overrides the arranger, so it renders silent whatever the arranger holds. Fix: "
                        + SWITCH_FIX + " and export again"
                        + (empty && content
                                ? "; the arranger holds no clip in the range, so " + COPY_FIX + " first"
                                : ""));
                return;
            }
            if (empty) {
                job.fixes.add("copy");
                job.warnings.add(id
                        + " follows the arranger, which holds no clip in the exported range, so it renders silent (launcher clips are rendered only while it plays one). Fix: "
                        + COPY_FIX + ", then export again");
            }
        }
        if (playingRaw == null || stoppedRaw == null) {
            job.warnings.add(
                    id
                            + ": launcher playback state was not fully observed; launcher clip playback or stop state was not checked and may have overridden the arranger.");
        } else if (!scenesComplete) {
            job.warnings.add(id
                    + ": launcher clip playback outside the observed "
                    + HostLimits.SCENES
                    + "-scene window was not checked; a clip playing outside it may have overridden the arranger.");
        }
    }

    private boolean arranged(Job job, Access bridge, Runnable check, Layout now, int i) {
        int at = now.ids.indexOf(job.ids.get(i));
        if (at < 0) return false;
        for (int slot = at; slot < now.after(job.ids.get(i)); slot++) {
            String slotId = now.ids.get(slot);
            if (!slotId.isEmpty()
                    && overlaps(bridge.clips(now.proxies.get(slot), slotId, check).rows, job.start, job.end))
                return true;
        }
        return false;
    }

    /** What to do after a warned export; the files are already written. */
    private static String fixNext(Set<String> fixes) {
        List<String> steps = new ArrayList<>();
        if (fixes.contains("switch")) steps.add(SWITCH_FIX);
        if (fixes.contains("copy")) steps.add(COPY_FIX + " where the arranger is empty in range");
        return "The files are written as warned. To render what you intend: " + String.join("; ", steps)
                + ", then export again with overwrite.";
    }

    /** Whether any arranger.list row of a lane overlaps [start, end). */
    static boolean overlaps(JsonArray rows, double start, double end) {
        for (JsonElement element : rows) {
            JsonObject row = element.getAsJsonObject();
            double from = row.get("start").getAsDouble();
            if (from < end && from + row.get("length").getAsDouble() > start) return true;
        }
        return false;
    }

    /** A job that failed before dispatch gives the status slot back; after dispatch without a handle it is unknown. */
    private void settle(Job next, Job previous) {
        next.settled = true;
        if (!next.dispatched) {
            if (next.plan != null) next.plan.discard();
            if (job == next) job = previous;
        } else if (next.bounce()) {
            next.reported = true;
            holds.place(QUARANTINE, QUARANTINED);
        }
    }

    private void await(HostOperation op, Job current, Access bridge, long until) {
        scheduler.poll(
                op,
                until,
                current::done,
                () -> evaluateFinished(op, current, bridge, until),
                () -> op.result.complete(running(current)));
    }

    private void evaluateFinished(HostOperation op, Job current, Access bridge, long until) {
        Layout now = listed(current);
        bridge.execute(() -> {
            try {
                scheduler.check(op);
                JsonObject evaluation = evaluate(current, bridge, now, () -> scheduler.check(op));
                scheduler.schedule(
                        op,
                        () -> {
                            boolean waiting = waiting(current, evaluation);
                            if (waiting && !scheduler.expired(until)) {
                                scheduler.schedule(op, () -> await(op, current, bridge, until), Scheduler.POLL_MS);
                                return;
                            }
                            if (waiting) {
                                op.result.complete(running(current));
                                return;
                            }
                            restore(op, current, () -> complete(op, current, bridge, evaluation, now));
                        },
                        0);
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, error);
            }
        });
    }

    private boolean waiting(Job current, JsonObject evaluation) {
        return current.bounce()
                && !evaluation.get("verified").getAsBoolean()
                && evaluation.get("retryable").getAsBoolean()
                && scheduler.now() - current.doneAt < applyGraceNanos;
    }

    /** Document thread for bounce (arranger readback); export reads only files. */
    private JsonObject evaluate(Job current, Access bridge, Layout listed, Runnable check) {
        JsonObject out = current.exported;
        if (out != null) return out;
        out = new JsonObject();
        if (!current.bounce()) {
            // The first look after the latch moves the verified files onto their targets; later looks reuse it.
            RenderPlan.Settled settled =
                    current.plan.settle(current.export.bitDepth, current.export.sampleRate, current.export.overwrite);
            JsonArray rows = new JsonArray();
            for (int i = 0; i < settled.rows.size(); i++) {
                JsonObject row = settled.rows.get(i);
                row.add("source", current.sources.get(current.plan.sources.get(i)));
                rows.add(row);
            }
            boolean verified = settled.verified, changed = !settled.moved.isEmpty();
            current.exportReason = settled.reason;
            out.add("files", rows);
            if (changed && !verified) out.add("changedTargets", strings(settled.moved));
            if (settled.stagingLeft != null) out.addProperty("stagingLeft", settled.stagingLeft.toString());
            out.addProperty("verified", verified);
            out.addProperty("changed", changed);
            current.exported = out;
            return out;
        }
        evaluateBounce(current, bridge, listed, check, out);
        return out;
    }

    private void evaluateBounce(Job current, Access bridge, Layout listed, Runnable check, JsonObject out) {
        JsonArray rows = new JsonArray();
        boolean newTracks = current.layout != null;
        if (newTracks && !listed.complete) {
            boolean retryable = listed.total <= current.layout.ids.size() + current.ids.size();
            for (int i = 0; i < current.ids.size(); i++) {
                JsonObject row = new JsonObject();
                row.add("track", current.sources.get(i));
                row.addProperty("problem", "track_window_incomplete");
                rows.add(row);
            }
            out.addProperty("problem", retryable ? "track_window_incomplete" : "other_tracks_changed");
            out.add("tracks", rows);
            out.addProperty("verified", false);
            out.addProperty("changed", true);
            out.addProperty("retryable", retryable);
            return;
        }
        boolean verified = true, changed = false, retryable = true;
        boolean partialCount = newTracks && listed.ids.size() < current.layout.ids.size() + current.ids.size();
        boolean layoutPending = newTracks && (partialCount || parentsLagged(current.layout, listed));
        Set<String> matchedNewIds = new HashSet<>();
        boolean duplicateNewTrack = false;
        for (int i = 0; i < current.ids.size(); i++) {
            String id = current.ids.get(i);
            JsonObject row = new JsonObject();
            row.add("track", current.sources.get(i));
            Clips before = current.before.get(id);
            Diff diff;
            try {
                Clips after = bridge.clips(newTracks ? listed.proxy(id) : current.proxies.get(i), id, check);
                row.addProperty("clipsBefore", before.rows.size());
                row.addProperty("clipsAfter", after.rows.size());
                diff = newTracks
                        ? newTrack(current, listed, id, before, after, bridge, check, layoutPending)
                        : inPlace(current, before, after);
            } catch (RpcException error) {
                diff = new Diff(true, "readback_failed: " + error.getMessage(), transientReadback(error));
            }
            changed |= diff.changed;
            retryable &= diff.retryable;
            if (diff.clip != null) {
                JsonObject owner =
                        diff.track != null ? diff.track : current.sources.get(i).getAsJsonObject();
                if (diff.track != null) row.add("newTrack", diff.track);
                row.add("clip", diff.clip);
                row.add(
                        "clipRef",
                        Refs.arrangerClip(
                                owner,
                                diff.clip.get("start").getAsDouble(),
                                str(diff.clip, "name") == null ? "" : str(diff.clip, "name")));
            }
            if (diff.problem != null) {
                row.addProperty("problem", diff.problem);
                verified = false;
            }
            if (diff.trackId != null && !matchedNewIds.add(diff.trackId)) {
                duplicateNewTrack = true;
                verified = false;
                changed = true;
                if (!row.has("problem")) row.addProperty("problem", "duplicate_new_track_match");
            }
            rows.add(row);
        }
        if (newTracks && !listed.ids.equals(current.layout.ids)) {
            if (!onlyInserted(current, listed)) {
                verified = false;
                changed = true;
                out.addProperty("problem", "other_tracks_changed");
                if (!partialCount) retryable = false;
            } else {
                Set<String> insertedIds = new LinkedHashSet<>(listed.ids);
                insertedIds.removeAll(current.layout.ids);
                if (duplicateNewTrack
                        || matchedNewIds.size() != current.ids.size()
                        || !matchedNewIds.equals(insertedIds)) {
                    verified = false;
                    changed = true;
                    out.addProperty("problem", duplicateNewTrack ? "duplicate_new_track_match" : "unmatched_new_track");
                }
            }
        }
        out.add("tracks", rows);
        out.addProperty("verified", verified);
        out.addProperty("changed", changed);
        out.addProperty("retryable", retryable);
    }

    private static boolean transientReadback(RpcException error) {
        return error.is(Reason.TARGET_NOT_FOUND) || error.is(Reason.TARGET_CHANGED);
    }

    /** True when a track that existed before the bounce has not yet flushed its parent at its new slot. */
    private static boolean parentsLagged(Layout before, Layout after) {
        for (int i = 0; i < before.ids.size(); i++) {
            String expectedParent = before.parents.get(i);
            if (expectedParent == null) continue;
            int nowAt = after.ids.indexOf(before.ids.get(i));
            if (nowAt >= 0 && !expectedParent.equals(after.parents.get(nowAt))) return true;
        }
        return false;
    }

    /**
     * Export only, once: puts the play position back to where it was at dispatch (never starting playback), then
     * continues. The result says whether the position was observed back.
     */
    private void restore(HostOperation op, Job current, Runnable then) {
        if (current.bounce() || current.restoration != null) {
            then.run();
            return;
        }
        Double before = current.positionBefore;
        if (before == null || playhead == null || playhead.beats() == null) {
            restored(current, "the play position was not observed");
            then.run();
        } else if (back(before)) {
            restored(current, null);
            then.run();
        } else if (current.positionAfter != null && !back(current.positionAfter)
                || current.returned && !back(current.start) && !back(current.end)) {
            restored(current, "the play position moved after rendering; left alone");
            then.run();
        } else if (Boolean.TRUE.equals(transportSafety.playing())) {
            restored(current, "the transport is playing; the position was left alone");
            then.run();
        } else {
            playhead.seek(before);
            scheduler.poll(op, scheduler.observeUntil(op), () -> back(before), ok -> {
                restored(
                        current,
                        ok ? null : "the play position did not read back as " + before + " (" + playhead.beats() + ")");
                then.run();
            });
        }
    }

    private boolean back(double beats) {
        Double now = playhead.beats();
        return now != null && near(beats, now);
    }

    private static void restored(Job current, String reason) {
        JsonObject out = new JsonObject();
        out.addProperty("positionRestored", reason == null);
        if (reason != null) out.addProperty("positionReason", reason);
        current.restoration = out;
    }

    /** One track's readback: whether anything changed, the bounced clip (and the new track holding it), or why not. */
    private static final class Diff {
        final boolean changed;
        final String problem;
        final boolean retryable;
        String trackId;
        JsonObject clip, track;

        Diff(boolean changed, String problem, boolean retryable) {
            this.changed = changed;
            this.problem = problem;
            this.retryable = retryable;
        }
    }

    /** In place: exactly one new audio clip at [start, end] and nothing else overlapping the range. */
    private static Diff inPlace(Job current, Clips before, Clips after) {
        // Identity diff: the range is cleared natively, so clips cut at its edges may come back as new objects.
        boolean changed = !same(before, after);
        JsonObject added = null;
        int inRange = 0;
        for (int k = 0; k < after.natives.size(); k++) {
            JsonObject c = after.rows.get(k).getAsJsonObject();
            boolean overlaps = c.get("start").getAsDouble() < current.end - EPS
                    && current.start < c.get("end").getAsDouble() - EPS;
            if (!overlaps) continue;
            inRange++;
            if (indexOf(before.natives, after.natives.get(k)) < 0 && bounced(current, c)) added = c;
        }
        String problem = null;
        if (added == null) problem = changed ? "no_new_audio_clip_at_requested_range" : "lane_unchanged";
        else if (inRange != 1) problem = "range_still_overlapped_by_another_clip";
        Diff diff = new Diff(changed, problem, problem == null || !changed);
        diff.clip = added;
        return diff;
    }

    /**
     * To a new track: the source lane unchanged, and the track right after the source (after a group's own tracks,
     * where Bitwig puts it: observed on 6.1.10) new and holding exactly one audio clip at [start, end].
     */
    private static Diff newTrack(
            Job current,
            Layout now,
            String id,
            Clips before,
            Clips after,
            Access bridge,
            Runnable check,
            boolean layoutPending) {
        if (!same(before, after)) return new Diff(true, "source_lane_changed", false);
        boolean changed = !now.ids.equals(current.layout.ids);
        int at = now.after(id);
        if (at < 0 || at >= now.ids.size() || current.layout.ids.contains(now.ids.get(at)))
            return new Diff(
                    changed, changed ? "no_new_track_after_source" : "track_list_unchanged", !changed || layoutPending);
        Clips lane = bridge.clips(now.proxies.get(at), now.ids.get(at), check);
        JsonObject clip = lane.rows.size() == 1 ? lane.rows.get(0).getAsJsonObject() : null;
        boolean ok = clip != null && bounced(current, clip);
        Diff diff = new Diff(true, ok ? null : "new_track_lacks_one_audio_clip_at_range", ok || lane.rows.isEmpty());
        diff.trackId = now.ids.get(at);
        diff.track = now.refs.get(at);
        if (diff.problem == null) diff.clip = clip;
        return diff;
    }

    /** The track list is the one before with one new track per source and nothing else. */
    private static boolean onlyInserted(Job current, Layout now) {
        List<String> kept = new ArrayList<>(now.ids);
        kept.retainAll(current.layout.ids);
        return kept.equals(current.layout.ids) && now.ids.size() == current.layout.ids.size() + current.ids.size();
    }

    private static boolean bounced(Job current, JsonObject clip) {
        return "audio".equals(str(clip, "kind"))
                && near(clip.get("start").getAsDouble(), current.start)
                && near(clip.get("end").getAsDouble(), current.end);
    }

    /** The same native clips with the same spans. */
    private static boolean same(Clips before, Clips after) {
        if (after.natives.size() != before.natives.size()) return false;
        for (int k = 0; k < after.natives.size(); k++) {
            int old = indexOf(before.natives, after.natives.get(k));
            if (old < 0
                    || !sameSpan(
                            before.rows.get(old).getAsJsonObject(),
                            after.rows.get(k).getAsJsonObject())) return false;
        }
        return true;
    }

    /** The flat track window in order: ids, bank proxies, refs, track types and resolved parents, read on the controller thread. */
    private static final class Layout {
        final int total;
        final List<String> ids = new ArrayList<>();
        final List<Object> proxies = new ArrayList<>();
        final List<JsonObject> refs = new ArrayList<>();
        final List<String> types = new ArrayList<>();
        final List<Boolean> groups = new ArrayList<>();
        /** Each track's resolved enclosing group channel id, or null when top-level / unobserved. */
        final List<String> parents = new ArrayList<>();
        /** True for a group whose parent neither public proxies nor native group parents resolved unambiguously. */
        final List<Boolean> ambiguous = new ArrayList<>();
        /** True when the window is zero-offset, within limits, and every listed slot exists with a unique id and type. */
        boolean complete = true;

        Layout(int total) {
            this.total = total;
        }

        boolean isGroup(String id) {
            int at = ids.indexOf(id);
            return at >= 0 && groups.get(at) && !"Master".equals(types.get(at));
        }

        /** The slot right after a track and the tracks inside it; -1 when the track is not listed. */
        int after(String id) {
            int at = ids.indexOf(id);
            if (at < 0) return -1;
            int next = at + 1;
            while (next < ids.size() && inside(next, id)) next++;
            for (int k = ids.size() - 1; k >= next; k--) if (inside(k, id)) return k + 1;
            return next;
        }

        private boolean inside(int slot, String group) {
            int at = slot;
            for (String parent = parents.get(at); parent != null; parent = parents.get(at)) {
                if (parent.equals(group)) return true;
                int up = ids.indexOf(parent);
                // A parent is listed above its tracks; the master and a group may report themselves as parent.
                if (up < 0 || up >= at) return false;
                at = up;
            }
            return false;
        }

        private boolean canEnclose(int slot, int up, String parent, boolean requireGroup) {
            if (up < 0 || up >= slot || "Master".equals(types.get(up))) return false;
            if (requireGroup && !groups.get(up)) return false;
            return slot > 0 && (up == slot - 1 || inside(slot - 1, parent));
        }

        /** A source's proxy where it is now: the new tracks before it have moved it down the list. */
        Object proxy(String id) {
            int at = ids.indexOf(id);
            if (at < 0) throw Errors.notApplied(Reason.TARGET_NOT_FOUND, "Track " + id + " left the track list.");
            return proxies.get(at);
        }
    }

    /** The track list a bounce to new tracks is read back against, read on the controller thread; null in place. */
    private Layout listed(Job current) {
        return current.layout == null ? null : layout();
    }

    private Layout layout() {
        int total = window.total();
        Layout out = new Layout(total);
        if (!window.observed() || window.offset() != 0 || total < 0 || total > HostLimits.TRACKS) out.complete = false;
        int count = Math.max(0, Math.min(total, HostLimits.TRACKS));
        Set<String> seen = new HashSet<>();
        List<String> rawParents = new ArrayList<>(count);
        for (int slot = 0; slot < count; slot++) {
            Track track = window.at(slot);
            boolean exists = track.exists().get();
            String id = blankToNull(track.channelId().get());
            String type = blankToNull(track.trackType().get());
            boolean group = "Group".equals(type) || track.isGroup().get();
            if (!exists || id == null || !seen.add(id) || type == null) out.complete = false;
            out.ids.add(id == null ? "" : id);
            out.proxies.add(window.bank().getItemAt(slot));
            out.refs.add(trackRefs.ref(slot));
            out.types.add(type == null ? "" : type);
            out.groups.add(group);
            Track parent = window.parent(slot);
            rawParents.add(
                    parent.exists().get() ? blankToNull(parent.channelId().get()) : null);
            out.parents.add(null);
            out.ambiguous.add(false);
        }
        resolveParents(out, rawParents);
        return out;
    }

    private void resolveParents(Layout out, List<String> rawParents) {
        for (int slot = 0; slot < out.ids.size(); slot++) {
            String id = out.ids.get(slot);
            if (id.isEmpty() || "Master".equals(out.types.get(slot))) continue;
            String raw = rawParents.get(slot);
            if (!out.groups.get(slot)) {
                int up = raw == null ? -1 : out.ids.indexOf(raw);
                if (up >= 0 && up < slot && !"Master".equals(out.types.get(up))) out.parents.set(slot, raw);
                continue;
            }
            String nativeParent = window.groupParent(id);
            if (TrackWindow.ROOT_PARENT.equals(nativeParent)) continue;
            if (nativeParent != null) {
                int up = out.ids.indexOf(nativeParent);
                if (out.canEnclose(slot, up, nativeParent, true)) {
                    out.parents.set(slot, nativeParent);
                    continue;
                }
            }
            if (raw != null && !raw.equals(id)) {
                int up = out.ids.indexOf(raw);
                if (out.canEnclose(slot, up, raw, false)) {
                    out.parents.set(slot, raw);
                    continue;
                }
            }
            boolean topLevel = slot == 0 || (out.parents.get(slot - 1) == null && !out.groups.get(slot - 1));
            if (!topLevel) out.ambiguous.set(slot, true);
        }
    }

    private static String blankToNull(String value) {
        return value == null || value.isEmpty() ? null : value;
    }

    private static int indexOf(List<Object> natives, Object clip) {
        for (int i = 0; i < natives.size(); i++) if (natives.get(i) == clip) return i;
        return -1;
    }

    private static boolean sameSpan(JsonObject a, JsonObject b) {
        return near(a.get("start").getAsDouble(), b.get("start").getAsDouble())
                && near(a.get("length").getAsDouble(), b.get("length").getAsDouble());
    }

    private static String str(JsonObject o, String key) {
        return o.has(key) && !o.get(key).isJsonNull() ? o.get(key).getAsString() : null;
    }

    private static boolean near(double a, double b) {
        return Math.abs(a - b) <= EPS;
    }

    /** applied when verified; otherwise not_applied if nothing changed, else unknown. */
    private static Outcome outcome(JsonObject evaluation) {
        if (evaluation.get("verified").getAsBoolean()) return Outcome.APPLIED;
        return evaluation.get("changed").getAsBoolean() ? Outcome.UNKNOWN : Outcome.NOT_APPLIED;
    }

    private static JsonArray strings(List<String> items) {
        JsonArray out = new JsonArray();
        items.forEach(out::add);
        return out;
    }

    private static Reason failure(Job current, Outcome outcome) {
        if (current.exportReason != null) return current.exportReason;
        return current.bounce() && outcome == Outcome.UNKNOWN ? Reason.READBACK_MISMATCH : Reason.JOB_FAILED;
    }

    /** Only a job's first verification decides the bounce quarantine; later lane edits must not quarantine. */
    private void report(Job current, Outcome outcome) {
        if (!current.reported && current.bounce() && outcome == Outcome.UNKNOWN) holds.place(QUARANTINE, QUARANTINED);
        current.reported = true;
    }

    private String detail(Job current, Outcome outcome, JsonObject evaluation) {
        boolean bounce = current.bounce();
        String message = bounce
                ? outcome == Outcome.UNKNOWN
                        ? "Bitwig finished the bounce but the arranger readback differs from one new audio clip over the range; inspect arranger.list on its tracks, then ack "
                                + QUARANTINE + ". Never retry: "
                        : "Bitwig finished the bounce job without changing any lane (Bitwig reports the reason as a notification): "
                : "Bitwig finished the export job but its files were not all put in place"
                        + (outcome == Outcome.NOT_APPLIED
                                ? "; no target was changed (a render that wrote nothing: Bitwig reports the reason as a notification)"
                                : "; some targets were changed, inspect them, never retry")
                        + ": ";
        return message
                + evaluation.get(bounce ? "tracks" : "files")
                + (evaluation.has("changedTargets") ? " targets changed: " + evaluation.get("changedTargets") : "")
                + (evaluation.has("stagingLeft") ? " stagingLeft: " + evaluation.get("stagingLeft") : "")
                + (evaluation.has("problem") ? " " + evaluation.get("problem").getAsString() : "");
    }

    private void complete(HostOperation op, Job current, Access bridge, JsonObject evaluation, Layout listed) {
        Outcome outcome = outcome(evaluation);
        report(current, outcome);
        if (outcome != Outcome.APPLIED) {
            String detail = detail(current, outcome, evaluation);
            Reason reason = failure(current, outcome);
            if (outcome == Outcome.NOT_APPLIED) op.result.completeExceptionally(Errors.notApplied(reason, detail));
            else op.fail(Errors.unknown(reason, detail));
            return;
        }
        op.result.complete(applied(current, bridge, evaluation, listed));
    }

    private JsonObject applied(Job current, Access bridge, JsonObject evaluation, Layout listed) {
        boolean bounce = current.bounce();
        JsonObject result =
                Results.outcome(Outcome.APPLIED, bounce ? Verification.NATIVE_READBACK : Verification.FILE_READBACK);
        common(result, current, bridge);
        if (bounce) {
            result.add("tracks", evaluation.get("tracks"));
            trackTypes(current, evaluation.getAsJsonArray("tracks"), listed);
            result.addProperty("nativeUndo", true);
        } else {
            result.add("files", evaluation.get("files"));
            if (evaluation.has("stagingLeft")) result.add("stagingLeft", evaluation.get("stagingLeft"));
            result.addProperty("mayOpenFileManager", true);
            if (!current.warnings.isEmpty()) {
                JsonArray warnings = new JsonArray();
                for (String warning : current.warnings) warnings.add(warning);
                result.add("warnings", warnings);
                if (!current.fixes.isEmpty()) result.addProperty("next", fixNext(current.fixes));
            }
        }
        return result;
    }

    private JsonObject ended(Job current, Access bridge, JsonObject evaluation, Layout listed) {
        Outcome outcome = outcome(evaluation);
        report(current, outcome);
        if (outcome == Outcome.APPLIED)
            return ended(applied(current, bridge, evaluation, listed), current, "completed");
        JsonObject row = Results.outcome(outcome, Verification.NATIVE_READBACK);
        common(row, current, bridge);
        row.addProperty("reason", failure(current, outcome).wire());
        row.addProperty("message", detail(current, outcome, evaluation));
        if (outcome == Outcome.UNKNOWN)
            row.addProperty(
                    "next",
                    "Inspect " + (current.bounce() ? "arranger.list on its tracks" : "the files") + "; never retry.");
        row.add(current.bounce() ? "tracks" : "files", evaluation.get(current.bounce() ? "tracks" : "files"));
        for (String key : List.of("changedTargets", "stagingLeft"))
            if (evaluation.has(key)) row.add(key, evaluation.get(key));
        return ended(row, current, "completed");
    }

    /**
     * Bouncing notes to audio in place turns an instrument track into a Hybrid track (audio clips on a note track);
     * deleting the bounced clip does not turn it back, Undo does. The public type can lag the job by a flush.
     */
    private static void trackTypes(Job current, JsonArray rows, Layout listed) {
        for (int i = 0; i < rows.size(); i++) {
            JsonObject row = rows.get(i).getAsJsonObject();
            String id = current.ids.get(i),
                    before = current.typesBefore.get(id),
                    after =
                            listed == null
                                    ? ((Track) current.proxies.get(i))
                                            .trackType()
                                            .get()
                                    : listed.types.get(listed.ids.indexOf(id));
            row.addProperty("trackTypeBefore", before);
            row.addProperty("trackTypeAfter", after);
            if (before != null && !before.equals(after))
                row.addProperty(
                        "warning",
                        "track type changed from " + before + " to " + after
                                + "; Undo reverts it, deleting the bounced clip does not");
        }
    }

    private JsonObject running(Job current) {
        return running(current, current.done() ? "verifying" : "rendering");
    }

    private JsonObject running(Job current, String phase) {
        return JobsModule.running(current.id, current.method, phase, elapsedMs(current), current.abandoned);
    }

    private void common(JsonObject result, Job current, Access bridge) {
        result.addProperty("method", current.method);
        result.addProperty("start", current.start);
        result.addProperty("end", current.end);
        result.addProperty("tap", current.tap);
        if (current.export != null) {
            result.add("fileType", current.export.fileType);
            result.addProperty("bitDepth", current.export.bitDepth);
            result.addProperty(
                    "sampleRate",
                    current.export.sampleRate == 0 ? "current" : String.valueOf(current.export.sampleRate));
            result.addProperty("directory", current.plan.directory.toString());
            if (current.restoration != null)
                current.restoration.entrySet().forEach(e -> result.add(e.getKey(), e.getValue()));
        }
        result.addProperty("elapsedMs", elapsedMs(current));
        bridge.provenance(result);
    }

    private long elapsedMs(Job current) {
        current.done();
        long end = current.handle != null && current.settled ? current.doneAt : scheduler.now();
        return TimeUnit.NANOSECONDS.toMillis(end - current.started);
    }

    @Override
    public String kind() {
        return "render";
    }

    /** The current job: a running handle, or the original call's result with its verification evaluated now. */
    @Override
    public void job(HostOperation op, String id) {
        scheduler.check(op);
        Job current = job;
        if (current == null || !current.dispatched || !current.id.equals(id)) {
            JobsModule.lost(op, id);
            return;
        }
        Access bridge = access.get(op);
        if (current.handle == null) {
            if (!current.settled) {
                op.result.complete(running(current, "dispatching"));
                return;
            }
            if (current.plan != null) current.plan.discard();
            JsonObject unknown = Results.unknown();
            unknown.addProperty("reason", Reason.NOT_OBSERVED.wire());
            unknown.addProperty("message", "Dispatched but no native job was observed.");
            unknown.addProperty("next", "Inspect the files or arranger.list; never retry.");
            common(unknown, current, bridge);
            op.result.complete(ended(unknown, current, "unknown"));
            return;
        }
        if (!current.done()) {
            op.result.complete(running(current));
            return;
        }
        Layout now = listed(current);
        bridge.execute(() -> {
            try {
                scheduler.check(op);
                JsonObject evaluation = evaluate(current, bridge, now, () -> scheduler.check(op));
                scheduler.schedule(
                        op,
                        () -> {
                            if (waiting(current, evaluation)) op.result.complete(running(current));
                            else
                                restore(op, current, () -> op.result.complete(ended(current, bridge, evaluation, now)));
                        },
                        0);
            } catch (RuntimeException | Error error) {
                scheduler.fail(op, error);
            }
        });
    }

    private static JsonObject ended(JsonObject result, Job current, String state) {
        return JobsModule.ended(result, current.id, current.method, state, current.abandoned);
    }
}
