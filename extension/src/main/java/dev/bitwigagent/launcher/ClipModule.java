package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.arranger.ArrangerTime;
import dev.bitwigagent.core.Batch;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HexColor;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueMatch;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.EnumOptions;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import java.nio.file.Path;
import java.util.*;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.stream.Collectors;

/** Whole-clip methods: launcher clips by slot ref, arranger clips by start-and-name ref, every outcome read back. */
public final class ClipModule implements HostModule {
    static final Set<String> METHODS = Set.of(
            "clips.get",
            "clips.insert",
            "clips.import",
            "clips.set",
            "clips.delete",
            "clips.copy",
            "clips.move",
            "clips.launch",
            "clips.record",
            "clips.transpose",
            "clips.quantize",
            "clips.transform",
            "clips.duplicate",
            "clips.slice",
            "clips.stretch",
            "clips.fades.set",
            "clips.pitch",
            "clips.gain",
            "clips.split",
            "clips.consolidate");
    static final List<String> NEXT_ACTION = LauncherSettingsModule.NEXT_ACTION;
    static final List<String> NATIVE_SETTINGS = LauncherSettingsModule.WRITE_ORDER;
    static final List<String> LAUNCH_FIELDS =
            List.of("launchQuantization", "launchMode", "useLoopStartAsQuantizationReference");
    /** The clip's own groove settings (Inspector: Shuffle on/off, Accent amount), through the cursor clip. */
    private static final Map<String, String> ARRANGER_EDITS = arrangerEdits();

    private static final List<String> CURSOR_FIELDS = List.of("name", "color", "loop", "shuffle", "accent");

    private static final Map<String, ValueMatch> EXPECT = Map.of(
            "name", ValueMatch.EXACT,
            "length", ValueMatch.EXACT,
            "loop", ValueMatch.EXACT,
            "nextAction", ValueMatch.EXACT,
            "nextActionEnabled", ValueMatch.EXACT,
            "nextActionLinkToLoop", ValueMatch.EXACT,
            "nextActionLoopCount", ValueMatch.EXACT,
            "nextActionDelay", ValueMatch.raw(1e-8));
    private static final String SET_PROJECT_TEMPO = "setProjectTempo", REVERSE = "reverse";
    private static final Set<String> LOOP_KEYS = Set.of("loopLength", "loopStart", "fields");

    private final LauncherState state;
    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final TransportSafety transportSafety;
    private final NoteModule notes;
    private final LauncherSettingsModule settings;
    private final ArrangerModule arranger;
    private final ClipCommands commands;
    private final ArrangerEdits edits;
    private final ArrangerCopies copies;
    private final ClipSlicer slicer;
    private final ClipTempo tempo;
    private final ClipFades fades;
    private final ClipPitch pitch;
    private final ClipGain gain;
    private final PortHandle<ClipImport.Access> imports;
    private final LauncherCopies launcherCopies;

    public ClipModule(
            LauncherState state,
            TrackRefs trackRefs,
            NoteModule notes,
            LauncherSettingsModule settings,
            ArrangerModule arranger,
            ClipCommands commands,
            ArrangerEdits edits,
            ArrangerCopies copies,
            LauncherCopies launcherCopies,
            ClipSlicer slicer,
            ClipTempo tempo,
            ClipFades fades,
            ClipPitch pitch,
            ClipGain gain,
            PortHandle<ClipImport.Access> imports) {
        this.state = state;
        this.scheduler = state.scheduler;
        this.window = state.window;
        this.trackRefs = trackRefs;
        this.transportSafety = state.transportSafety;
        this.notes = notes;
        this.settings = settings;
        this.arranger = arranger;
        this.commands = commands;
        this.edits = edits;
        this.copies = copies;
        this.slicer = slicer;
        this.tempo = tempo;
        this.fades = fades;
        this.pitch = pitch;
        this.gain = gain;
        this.imports = imports;
        this.launcherCopies = launcherCopies;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    // ---- request rules the schema cannot say ----

    @Override
    public void validate(String method, JsonObject p) {
        switch (method) {
            case "clips.insert":
                validateInsert(p);
                break;
            case "clips.set":
                validateSet(p);
                break;
            case "clips.copy":
                validateCopy(p);
                break;
            case "clips.move":
                if (!isArranger(p.getAsJsonObject("target")))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE, "clips.move takes an arranger clip in this version");
                break;
            case "clips.transpose":
                if (p.get("semitones").getAsInt() == 0) throw Errors.invalid("semitones must be nonzero");
                break;
            case "clips.gain":
                if (p.get("deltaDb").getAsInt() == 0) throw Errors.invalid("deltaDb must be nonzero");
                break;
            case "clips.transform":
                validateTransform(p);
                break;
            case "clips.slice":
                validateSlice(p);
                break;
            case "clips.stretch":
                validateStretch(p);
                break;
            case "clips.fades.set":
                ClipFades.validate(p);
                break;
            case "clips.pitch":
                ClipPitch.validate(p);
                break;
            case "clips.quantize":
                if (!isArranger(p.getAsJsonObject("target")) && (p.has("grid") || p.has("sensitivity")))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE, "grid and sensitivity take an arranger audio clip");
                break;
            case "clips.consolidate":
                validateConsolidate(p.getAsJsonArray("targets"));
                break;
            case "clips.split":
                JsonArray at = p.getAsJsonArray("at");
                for (int i = 1; i < at.size(); i++)
                    if (at.get(i).getAsDouble() <= at.get(i - 1).getAsDouble())
                        throw Errors.invalid("at must be strictly increasing");
                break;
            default:
        }
    }

    /** Consolidate takes distinct clips of one track (the schema says arranger clip refs, two or more). */
    private static void validateConsolidate(JsonArray targets) {
        Set<String> tracks = new HashSet<>();
        Set<JsonElement> clips = new HashSet<>();
        for (JsonElement t : targets) {
            tracks.add(t.getAsJsonObject().getAsJsonObject("track").get("id").getAsString());
            clips.add(t);
        }
        if (tracks.size() > 1)
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "consolidate clips of one track per call");
        if (clips.size() < targets.size()) throw Errors.invalid("targets must be distinct");
    }

    /**
     * A sliced Sampler takes no slice limit and alone takes divisions (without by), a slice in place an arranger clip
     * and no slice limit; sensitivity goes with onset slicing.
     */
    private static void validateSlice(JsonObject p) {
        String to = p.get("to").getAsString();
        if (to.equals("slicedSampler") && p.has("maxSlices"))
            throw Errors.invalid(
                    "slicedSampler takes no maxSlices: the Sampler has no slice limit (use divisions or by)");
        if (p.has("divisions") && !to.equals("slicedSampler"))
            throw Errors.invalid("divisions goes with slicedSampler");
        if (p.has("divisions") && p.has("by")) throw Errors.invalid("divisions goes without by");
        if (to.equals("inPlace")) {
            if (!isArranger(p.getAsJsonObject("target")))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "inPlace takes an arranger clip");
            if (p.has("maxSlices")) throw Errors.invalid("inPlace takes no maxSlices");
        }
        if (p.has("sensitivity") && !(p.has("by") && p.get("by").getAsString().equals("onset")))
            throw Errors.invalid("sensitivity goes with by onset");
    }

    /** clips.slice: a slice in place, or a slice to a new instrument track. */
    private void slice(HostOperation op, JsonObject p) {
        if (p.get("to").getAsString().equals("inPlace"))
            edits.sliceInPlace(
                    op, p.getAsJsonObject("target"), ClipSlicer.by(p), ClipSlicer.sensitivity(p), op.result::complete);
        else slicer.run(op, p, op.result::complete);
    }

    /** detected and project are launcher clip commands; keepEnd goes with a tempo in BPM. */
    private static void validateStretch(JsonObject p) {
        boolean bpm = p.get("tempo").getAsJsonPrimitive().isNumber();
        if (!bpm && isArranger(p.getAsJsonObject("target")))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "tempo detected or project takes a launcher clip");
        if (!bpm && p.has("keepEnd")) throw Errors.invalid("keepEnd goes with a tempo in BPM");
    }

    /**
     * Targets are all launcher clips or all arranger clips; arranger clips take the ops Bitwig runs on them;
     * setProjectTempo takes one clip.
     */
    private void validateTransform(JsonObject p) {
        JsonArray targets = p.getAsJsonArray("targets");
        if (p.get("op").getAsString().equals(SET_PROJECT_TEMPO)) {
            if (targets.size() != 1) throw Errors.invalid("setProjectTempo takes one target");
            return;
        }
        boolean arrangerTargets = isArranger(targets.get(0).getAsJsonObject());
        for (JsonElement target : targets)
            if (isArranger(target.getAsJsonObject()) != arrangerTargets)
                throw Errors.invalid("targets are all launcher clips or all arranger clips");
        ClipCommands.Command command = commands.op(p.get("op").getAsString());
        if (arrangerTargets && (command == null || !command.arranger && !command.arrangerNative))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, p.get("op").getAsString() + " takes launcher clips only.");
    }

    /**
     * A clip copies to a slot or a timeline, a scene onto the arranger ({start}), a range into a scene; an arranger
     * clip copies into a slot of its own track; alias takes an arranger clip copied onto its own track's timeline.
     */
    private static void validateCopy(JsonObject p) {
        JsonObject from = p.getAsJsonObject("from"), to = p.getAsJsonObject("to");
        boolean clip = "clip".equals(Refs.kind(from));
        boolean toClipPlace = isSlot(to) || to.has("track");
        if (clip != toClipPlace || !clip && isScene(from) == isScene(to))
            throw Errors.invalid(
                    "a clip copies to a slot or {track, start}, a scene to {start}, a range to a scene ref");
        if (from.has("range")) ArrangerTime.validateRange(from.getAsJsonObject("range"));
        if (isArranger(from) && isSlot(to)) LauncherCopies.requireSameTrack(from, to);
        if (p.has("alias") && (isSlot(to) || !isArranger(from)))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "alias takes an arranger clip (from: lane ref) copied onto a timeline (to {track, start})");
        if (p.has("alias") && p.get("alias").getAsBoolean() && !trackId(from).equals(trackId(to)))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "alias:true copies onto the source clip's own track only; Bitwig does not share a pattern across"
                            + " tracks. Copy without alias onto the other track.");
    }

    private static String trackId(JsonObject ref) {
        return ref.getAsJsonObject("track").get("id").getAsString();
    }

    private static boolean isSlot(JsonObject destination) {
        return "slot".equals(Refs.kind(destination));
    }

    private static boolean isScene(JsonObject ref) {
        return "scene".equals(Refs.kind(ref));
    }

    private static boolean isArranger(JsonObject clip) {
        return ArrangerEdits.isArranger(clip);
    }

    private static void validateInsert(JsonObject p) {
        boolean slot = isSlot(p.getAsJsonObject("to"));
        if (slot ? !p.has("loop") || p.has("length") : !p.has("length") || p.has("loop"))
            throw Errors.invalid(
                    slot
                            ? "a launcher slot takes loop:{length}, not length"
                            : "an arranger position takes length, not loop");
        insertNotes(p);
    }

    /** The notes an insert writes, launcher or arranger; every rule they break is refused together. */
    private static List<Note> insertNotes(JsonObject p) {
        return p.has("notes")
                ? NoteModule.insertNotes(
                        p.getAsJsonArray("notes"),
                        (isSlot(p.getAsJsonObject("to"))
                                        ? p.getAsJsonObject("loop").get("length")
                                        : p.get("length"))
                                .getAsBigDecimal())
                : List.of();
    }

    private static Map<String, String> arrangerEdits() {
        Map<String, String> edits = new LinkedHashMap<>();
        edits.put("length", "resize");
        edits.put("name", "rename");
        edits.put("muted", "mute");
        edits.put("seed", "seed");
        return Collections.unmodifiableMap(edits);
    }

    private static void validateSet(JsonObject p) {
        boolean arranger = isArranger(p.getAsJsonObject("target"));
        List<String> launcherOnly = new ArrayList<>(List.of("color"));
        launcherOnly.addAll(NEXT_ACTION);
        launcherOnly.addAll(LAUNCH_FIELDS);
        List<String> arrangerOnly = new ArrayList<>(List.of("length", "muted", "loopEnabled"));
        for (String key : arranger ? launcherOnly : arrangerOnly)
            if (p.has(key))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        key + " cannot be set on " + (arranger ? "an arranger" : "a launcher") + " clip");
        List<String> uncompared = arranger ? new ArrayList<>(launcherOnly) : List.of("length");
        if (arranger) uncompared.add("loop");
        for (String key : uncompared)
            if (p.has("expect") && p.getAsJsonObject("expect").has(key))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "expect." + key + " cannot be compared on " + (arranger ? "an arranger" : "a launcher")
                                + " clip");
        if (!arranger && p.has("loop") && !p.getAsJsonObject("loop").keySet().equals(Set.of("length")))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "a launcher clip takes loop:{length}");
        if (p.has("seed") && !p.get("seed").isJsonNull() && p.get("seed").getAsInt() == 0)
            throw Errors.invalid(
                    "seed 0 is Bitwig's Random (unset) sentinel; pass null for Random or a nonzero 32-bit integer for a fixed seed");
        if (p.keySet().stream()
                .allMatch(key -> Set.of("target", "expect", "timeoutMs").contains(key)))
            throw Errors.invalid("supply at least one clip setting");
        if (p.has("expect") && p.getAsJsonObject("expect").size() == 0)
            throw Errors.invalid("expect names at least one field");
    }

    // ---- dispatch ----

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        switch (method) {
            case "clips.get":
                get(op, p.getAsJsonObject("target"));
                break;
            case "clips.insert":
                if (isSlot(p.getAsJsonObject("to"))) insertLauncher(op, p);
                else insertArranger(op, p);
                break;
            case "clips.import":
                importFile(op, p);
                break;
            case "clips.set":
                if (isArranger(p.getAsJsonObject("target"))) setArranger(op, p);
                else setLauncher(op, p);
                break;
            case "clips.delete":
                if (isArranger(p.getAsJsonObject("target")))
                    arranger.edit(op, p.getAsJsonObject("target"), "delete", new JsonObject(), op.result::complete);
                else deleteLauncher(op, p.getAsJsonObject("target"));
                break;
            case "clips.copy":
                copy(op, p);
                break;
            case "clips.move":
                if (ArrangerCopies.crossTrack(p)) copies.move(op, p, op.result::complete);
                else move(op, p);
                break;
            case "clips.launch":
                launch(op, p);
                break;
            case "clips.record":
                record(op, p.getAsJsonObject("target"));
                break;
            case "clips.transform":
                if (p.get("op").getAsString().equals(SET_PROJECT_TEMPO))
                    tempo.project(op, p.getAsJsonArray("targets").get(0).getAsJsonObject(), op.result::complete);
                else if (!isArranger(p.getAsJsonArray("targets").get(0).getAsJsonObject()))
                    transform(
                            op,
                            p.getAsJsonArray("targets"),
                            commands.op(p.get("op").getAsString()));
                else if (p.get("op").getAsString().equals(REVERSE))
                    copies.reverse(op, p.getAsJsonArray("targets"), op.result::complete);
                else if (commands.op(p.get("op").getAsString()).arrangerNative)
                    copies.makeUnique(op, p.getAsJsonArray("targets"), op.result::complete);
                else
                    edits.transform(
                            op,
                            p.getAsJsonArray("targets"),
                            commands.op(p.get("op").getAsString()),
                            op.result::complete);
                break;
            case "clips.duplicate":
                command(
                        op,
                        method,
                        p,
                        ClipCommands.duplicate(p.has("alias") && p.get("alias").getAsBoolean()));
                break;
            case "clips.slice":
                slice(op, p);
                break;
            case "clips.stretch":
                if (p.get("tempo").getAsJsonPrimitive().isNumber()) tempo.stretch(op, p, op.result::complete);
                else command(op, method, p, ClipCommands.stretch(p.get("tempo").getAsString()));
                break;
            case "clips.fades.set":
                fades.set(op, p, op.result::complete);
                break;
            case "clips.pitch":
                pitch.shift(op, p, op.result::complete);
                break;
            case "clips.gain":
                if (isArranger(p.getAsJsonObject("target"))) gain.change(op, p, op.result::complete);
                else command(op, method, p, ClipCommands.gain(p.get("deltaDb").getAsInt()));
                break;
            case "clips.split":
                edits.split(op, p, op.result::complete);
                break;
            case "clips.consolidate":
                edits.consolidate(op, p, op.result::complete);
                break;
            case "clips.transpose":
                if (isArranger(p.getAsJsonObject("target"))) edits.transpose(op, p, op.result::complete);
                else gridOp(op, "transpose", p);
                break;
            default:
                if (isArranger(p.getAsJsonObject("target"))) edits.quantize(op, p, op.result::complete);
                else gridOp(op, "quantize", p);
        }
    }

    // ---- get ----

    private void get(HostOperation op, JsonObject ref) {
        state.targets.enterClip(op, ref, true, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            settings.run(op, target, new JsonObject(), false, result -> {
                JsonObject out = new JsonObject();
                out.add("ref", state.clipRef(target));
                JsonObject loop = new JsonObject();
                loop.add("length", result.get("loopLength"));
                loop.add("start", result.get("loopStart"));
                out.add("loop", loop);
                for (Map.Entry<String, JsonElement> e : result.entrySet())
                    if (!LOOP_KEYS.contains(e.getKey()) && !e.getKey().equals("name"))
                        out.add(e.getKey(), e.getValue());
                op.result.complete(out);
            });
        });
    }

    // ---- insert and import ----

    private void insertArranger(HostOperation op, JsonObject p) {
        JsonObject to = p.getAsJsonObject("to");
        if (p.has("notes")) {
            List<NotePlan.Listed> listed = NotePlan.listed(p.getAsJsonArray("notes"));
            // Operators and expressions are written with the note bindings, as arranger notes.set writes them.
            if (listed.stream().anyMatch(l -> l.features != NoteFeatures.Patch.NONE))
                NoteModule.refuseUnread(listed, null, notes.natives.port.get(op).unread(), true);
        }
        arranger.create(
                op,
                to.getAsJsonObject("track"),
                to.get("start").getAsDouble(),
                p.get("length").getAsDouble(),
                p.get("name").getAsString(),
                insertNotes(p),
                op.result::complete);
    }

    private void insertLauncher(HostOperation op, JsonObject p) {
        state.targets.enterSlot(op, p.getAsJsonObject("to"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.acquire(op);
            state.requireResolved(target.id(), target.scene());
            if (target.slot.api.hasContent().get())
                throw Errors.notApplied(Reason.TARGET_EXISTS, "Insert only accepts an observed empty slot");
            state.guard(op, target);
            transportSafety.recheck(op);
            NativeNotes.Access access = notes.natives.access(op);
            if (p.has("notes"))
                NoteModule.refuseUnread(
                        NotePlan.listed(p.getAsJsonArray("notes")), null, NoteModule.unread(access), access != null);
            if (access != null) {
                insertNative(op, target, p, access);
                return;
            }
            op.markDispatched();
            state.beginMutation(target, "clips.insert");
            int length = p.getAsJsonObject("loop").get("length").getAsInt();
            target.slot.api.createEmptyClip(length);
            awaitNewClip(
                    op, target, p, "not_attempted", null, (o, t, e, same) -> nameCreated(o, t, e, p, length, same));
        });
    }

    /**
     * One native task creates the named clip with its loop length and playback stop and writes the notes, as one Undo
     * step and without selecting anything, and reads the notes back natively; the clip is then bound to read its name
     * and length back like a public insert.
     */
    private void insertNative(HostOperation op, LauncherState.Target target, JsonObject p, NativeNotes.Access access) {
        int length = p.getAsJsonObject("loop").get("length").getAsInt();
        String id = target.id(), name = p.get("name").getAsString();
        List<Note> requested = insertNotes(p);
        Runnable check = state.nativeCheck(op, target);
        scheduler.afterNative(
                op,
                access::execute,
                () -> access.create(target.slot.api, id, name, length, requested, check, () -> {
                    check.run();
                    transportSafety.recheck(op);
                    op.markDispatched();
                    state.beginMutation(target, "clips.insert");
                }),
                created -> awaitNativeCreate(op, target, p, length, requested, created));
    }

    private void awaitNativeCreate(
            HostOperation op,
            LauncherState.Target target,
            JsonObject p,
            int length,
            List<Note> requested,
            NativeNotes.Observed created) {
        Consumer<HostOperation> readNotes =
                child -> child.result.complete(notes.insertedNative(target, requested, created));
        awaitNewClip(
                op,
                target,
                p,
                "not_read_back",
                NativeNotes.ONE_STEP,
                (o, t, e, same) -> awaitCreated(o, t, e, p, length, NativeNotes.ONE_STEP, same, readNotes));
    }

    private interface CreatedStep {
        void run(HostOperation op, LauncherState.Target target, long end, Runnable sameCreated);
    }

    /** Waits for the newly created clip's slot transition, binds the cursor with continuity checks, then runs {@code then}. */
    private void awaitNewClip(
            HostOperation op,
            LauncherState.Target target,
            JsonObject p,
            String noteWrite,
            String undo,
            CreatedStep then) {
        long end = scheduler.deadlineUntil(op);
        state.awaitGuarded(
                op,
                () -> state.guard(op, target),
                end,
                () -> target.slot.contentVersion > state.contentBefore()
                        && target.slot.observedContent
                        && target.slot.api.hasContent().get(),
                () -> {
                    long createdVersion = target.slot.contentVersion;
                    Runnable sameCreated = () -> requireCreatedClip(target, createdVersion);
                    state.bind(
                            op, target, true, sameCreated, null, end, (o, t, e, w) -> then.run(o, t, e, sameCreated));
                },
                () -> {
                    JsonObject out = new JsonObject();
                    if (p.has("notes")) out.addProperty("noteWrite", noteWrite);
                    out.add("slot", state.slotJson(target));
                    if (undo != null) out.addProperty("undo", undo);
                    op.result.complete(state.unresolved(
                            out, Reason.NOT_OBSERVED, "The new clip's content was not observed in the slot."));
                });
    }

    private void requireCreatedClip(LauncherState.Target target, long createdVersion) {
        if (target.slot.contentVersion != createdVersion
                || !target.slot.observedContent
                || !target.slot.api.hasContent().get())
            throw state.unobserved(Reason.TARGET_CHANGED, "Clip insert (the created clip was removed or replaced)");
    }

    private void nameCreated(
            HostOperation op, LauncherState.Target target, long end, JsonObject p, int length, Runnable sameCreated) {
        state.cursorGuard(op, target);
        sameCreated.run();
        String name = p.get("name").getAsString();
        state.clip.setName(name);
        // Native createEmptyClip can leave playback stop at its four-beat default.
        state.clip.getPlayStop().set(length);
        awaitCreated(
                op,
                target,
                end,
                p,
                length,
                NativeNotes.PER_STEP,
                sameCreated,
                child -> notes.insertPublic(child, target, p.getAsJsonArray("notes")));
    }

    /** Waits for the new clip's name, loop length and playback stop, then has {@code writeNotes} handle the notes. */
    private void awaitCreated(
            HostOperation op,
            LauncherState.Target target,
            long end,
            JsonObject p,
            int length,
            String undo,
            Runnable sameCreated,
            Consumer<HostOperation> writeNotes) {
        state.cursorGuard(op, target);
        sameCreated.run();
        String name = p.get("name").getAsString();
        BooleanSupplier named = () -> target.slot.api.name().get().equals(name)
                && state.clip.getLoopLength().get() == length
                && state.clip.getPlayStop().get() == length;
        scheduler.schedule(
                op,
                () -> scheduler.poll(
                        op,
                        end,
                        () -> {
                            state.cursorGuard(op, target);
                            sameCreated.run();
                            return named.getAsBoolean();
                        },
                        matches -> finishInsert(op, target, p, matches, undo, writeNotes)),
                Scheduler.POLL_MS);
    }

    private void finishInsert(
            HostOperation op,
            LauncherState.Target target,
            JsonObject p,
            boolean matches,
            String undo,
            Consumer<HostOperation> writeNotes) {
        JsonObject out = new JsonObject();
        out.add("ref", state.clipRef(target));
        out.add("slot", state.slotJson(target));
        state.addClipMetadata(out);
        out.addProperty("undo", undo);
        if (matches) {
            state.finishMutation();
        }
        if (matches && p.has("notes")) {
            // Clip creation is complete and released. The note write is an ordinary notes.set child sharing the
            // deadline; its failure is reported inside noteWrite and never discards the observed create.
            HostOperation child = new HostOperation(op.deadline);
            state.selection.handOff(child);
            child.result.whenComplete((written, error) -> {
                if (error == null) {
                    Results.stamp(out, Outcome.APPLIED.worst(Results.outcomeOf(written)), Verification.API_READBACK);
                    out.add("noteWrite", written);
                } else {
                    JsonObject failure = Errors.entryResult(error);
                    Results.stamp(out, Outcome.APPLIED.worst(Results.outcomeOf(failure)), Verification.API_READBACK);
                    out.add("noteWrite", failure);
                }
                op.result.complete(out);
            });
            try {
                writeNotes.accept(child);
            } catch (RuntimeException failure) {
                child.fail(failure);
            }
            return;
        }
        if (matches) {
            Results.stamp(out, Outcome.APPLIED, Verification.API_READBACK);
            op.result.complete(out);
            return;
        }
        if (p.has("notes"))
            out.addProperty("noteWrite", undo.equals(NativeNotes.ONE_STEP) ? "not_read_back" : "not_attempted");
        op.result.complete(state.unresolved(
                out, Reason.READBACK_MISMATCH, "The new clip's name or length differs from the request."));
    }

    private void importFile(HostOperation op, JsonObject p) {
        Path path = Params.readableFile(Params.absoluteFilePath(p, "path"), "Import");
        String file = path.getFileName().toString().toLowerCase(Locale.ROOT);
        if (file.endsWith(".mid") || file.endsWith(".midi"))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Bitwig's own MIDI file import adds a track per MIDI track and asks about tempo in a modal dialog; the client's clips.import reads MIDI files and writes their notes instead.");
        ClipImport.Stretch stretch =
                p.has("stretch") ? ClipImport.Stretch.of(p.get("stretch").getAsString()) : null;
        state.targets.enterSlot(op, p.getAsJsonObject("to"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.acquire(op);
            state.requireResolved(target.id(), target.scene());
            if (target.slot.api.hasContent().get())
                throw Errors.notApplied(Reason.TARGET_EXISTS, "Import only accepts an observed empty slot.");
            // A stretch asked needs the native drop; without one the native readback is reported where it binds.
            ClipImport.Access access = stretch != null ? imports.get(op) : readback(op);
            InsertionPoint insertion = target.slot.api.replaceInsertionPoint();
            // Resolve everything first, then recheck the target, safety and deadline at the mutation boundary.
            state.guard(op, target);
            transportSafety.recheck(op);
            if (target.slot.api.hasContent().get())
                throw Errors.notApplied(Reason.TARGET_EXISTS, "Import only accepts an observed empty slot.");
            long before = target.slot.contentVersion;
            Runnable observe = () -> observeImport(op, target, before, access, stretch != null);
            if (stretch == null) {
                op.markDispatched();
                state.beginMutation(target, "clips.import");
                insertion.insertFile(path.toString());
                observe.run();
            } else {
                Runnable check = state.nativeCheck(op, target);
                state.scheduler.afterNative(
                        op,
                        access::execute,
                        () -> {
                            access.insert(target.slot.api, target.id(), path.toString(), stretch, check, () -> {
                                check.run();
                                transportSafety.recheck(op);
                                op.markDispatched();
                                state.beginMutation(target, "clips.import");
                            });
                            return null;
                        },
                        ignored -> observe.run());
            }
        });
    }

    /** The native import port when it binds on this host, else null: the import then reports no audio readback. */
    private ClipImport.Access readback(HostOperation op) {
        try {
            return imports.get(op);
        } catch (RpcException unavailable) {
            if (unavailable.isBindingUnavailable()) return null;
            throw unavailable;
        }
    }

    /**
     * Awaits the slot's content transition until the request deadline (Bitwig reads the whole file before the slot
     * shows it, longer for a longer file: a 10 s wav took longer than 750 ms, native 6.1.7), then reads the new clip's
     * audio events natively when {@code access} is bound. The slot fill is the import's outcome: a readback that fails
     * leaves audio out, unless a stretch was asked, which only the readback confirms (then unknown, the slot held).
     */
    private void observeImport(
            HostOperation op, LauncherState.Target target, long before, ClipImport.Access access, boolean stretched) {
        state.awaitGuarded(
                op,
                () -> state.guard(op, target),
                state.scheduler.deadlineUntil(op),
                () -> target.slot.contentVersion > before
                        && target.slot.observedContent
                        && target.slot.api.hasContent().get(),
                () -> {
                    JsonObject out = LauncherState.written(Outcome.APPLIED, Verification.API_READBACK);
                    out.add("ref", state.clipRef(target));
                    out.addProperty("requestedFileVerified", false);
                    out.add("slot", state.slotJson(target));
                    if (access == null) {
                        state.finishMutation();
                        op.result.complete(out);
                        return;
                    }
                    String name = target.slot.api.name().get();
                    Runnable check = state.nativeCheck(op, target);
                    state.scheduler.afterNative(
                            op,
                            access::execute,
                            () -> {
                                try {
                                    return access.events(target.slot.api, target.id(), name, check);
                                } catch (RuntimeException failure) {
                                    if (stretched) throw failure;
                                    return null;
                                }
                            },
                            events -> {
                                if (events != null) out.add("audio", ClipImport.audio(events));
                                state.finishMutation();
                                op.result.complete(out);
                            });
                },
                () -> {
                    throw Errors.unknown(
                            Reason.NOT_OBSERVED,
                            "File insertion was dispatched, but a fresh slot content transition was not observed; writes on this slot are held until acked after inspection.");
                });
    }

    // ---- launch ----

    private void launch(HostOperation op, JsonObject p) {
        state.targets.enterClip(op, p.getAsJsonObject("target"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.clock.hold(
                    op,
                    p,
                    () -> state.guard(op, target),
                    quantization -> {
                        LauncherState.requireContent(target.slot);
                        state.guard(op, target);
                        op.markDispatched();
                        LaunchClock.launch(target.slot.api, quantization);
                    },
                    scheduled -> state.awaitPlayback(op, target, target.slot, state.clipRef(target), scheduled));
        });
    }

    /** Slot record on an armed track; recording itself is the user's explicit request, never implied. */
    private void record(HostOperation op, JsonObject ref) {
        state.targets.enterSlot(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.requireResolved(target.id(), target.scene());
            state.guard(op, target);
            transportSafety.requireObserved();
            if (!target.track.arm().get())
                throw Errors.notApplied(
                        Reason.UNSAFE_STATE,
                        "The track is not observed armed, so the slot would not record; arm it with tracks.set arm=true. Nothing was sent.");
            op.markDispatched();
            target.slot.api.record();
            state.awaitRecording(op, target, state.targets.slotRef(at));
        });
    }

    // ---- delete and copy ----

    private void deleteLauncher(HostOperation op, JsonObject ref) {
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.acquire(op);
            state.requireResolved(target.id(), target.scene());
            ClipLauncherSlot api = target.slot.api;
            if (api.isPlaying().get()
                    || api.isPlaybackQueued().get()
                    || api.isRecording().get())
                throw Errors.notApplied(
                        Reason.UNSAFE_STATE, "Delete requires the clip to be neither playing, queued nor recording.");
            state.guard(op, target);
            transportSafety.recheck(op);
            op.markDispatched();
            state.beginMutation(target, "clips.delete");
            long before = state.contentBefore();
            api.deleteObject();
            state.awaitGuarded(
                    op,
                    () -> state.guard(op, target),
                    scheduler.deadlineUntil(op),
                    () -> target.slot.contentVersion > before
                            && !target.slot.observedContent
                            && !api.hasContent().get(),
                    () -> {
                        JsonObject out = LauncherState.written(Outcome.APPLIED, Verification.API_READBACK);
                        out.add("slot", state.slotJson(target));
                        state.finishMutation();
                        op.result.complete(out);
                    },
                    () -> {
                        throw state.unobserved(Reason.NOT_OBSERVED, "Clip delete");
                    });
        });
    }

    private void copy(HostOperation op, JsonObject p) {
        JsonObject from = p.getAsJsonObject("from"), to = p.getAsJsonObject("to");
        if (isScene(from)) launcherCopies.toArranger(op, from, to.get("start").getAsDouble());
        else if (from.has("range")) launcherCopies.fromRange(op, from.getAsJsonObject("range"), to);
        else if (!isArranger(from)) copy(op, from, to);
        else if (isSlot(to)) launcherCopies.fromArranger(op, from, to);
        else copies.copy(op, p, op.result::complete);
    }

    private void copy(HostOperation op, JsonObject from, JsonObject to) {
        int track = trackRefs.resolve(from.getAsJsonObject("track"), false);
        String id = from.getAsJsonObject("track").get("id").getAsString();
        if (isSlot(to)) {
            if (!to.getAsJsonObject("track").get("id").getAsString().equals(id))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "clips.copy to a slot of another track is not supported in this version");
            int source = state.targets.requireScene(from), target = state.targets.requireScene(to);
            if (Math.abs(source - target) >= HostLimits.SCENES)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "The source and target slot must be within " + HostLimits.SCENES
                                + " scenes of each other: copy via an empty slot within " + HostLimits.SCENES
                                + " scenes, or notes.get + clips.insert {notes} for a MIDI clip.");
            int offset = Math.min(Math.min(source, target), Math.max(0, window.sceneCount() - HostLimits.SCENES));
            state.targets.lease.enter(op, offset, false, false, () -> {
                LauncherTargets.Loc from1 = state.targets.clip(from, offset), to1 = state.targets.slot(to, offset);
                copyClip(op, state.target(from1), state.target(to1));
            });
            return;
        }
        if (trackRefs.resolve(to.getAsJsonObject("track"), false) != track)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "clips.copy onto another track's timeline is not supported in this version");
        state.targets.enterClip(op, from, false, at -> {
            LauncherState.Target source = state.target(at);
            LauncherState.ready(source.slot);
            LauncherState.requireContent(source.slot);
            state.requireResolved(source.id(), source.scene());
            arranger.copyFromLauncher(op, source, to.get("start").getAsDouble(), op.result::complete);
        });
    }

    private void copyClip(HostOperation op, LauncherState.Target source, LauncherState.Target to) {
        LauncherState.ready(source.slot);
        LauncherState.ready(to.slot);
        state.acquire(op);
        state.requireResolved(source.id(), source.scene());
        LauncherState.requireContent(source.slot);
        if (to.scene() == source.scene())
            throw Errors.notApplied(Reason.TARGET_EXISTS, "The target slot is the source slot");
        state.requireResolved(to.id(), to.scene());
        if (to.slot.api.hasContent().get())
            throw Errors.notApplied(Reason.TARGET_EXISTS, "clips.copy only accepts an observed empty target slot");
        String name = source.slot.api.name().get();
        state.guard(op, source);
        transportSafety.recheck(op);
        op.markDispatched();
        state.beginMutation(to, "clips.copy");
        long before = state.contentBefore();
        // copySlotsOrScenes copies the supplied slots to this insertion point; copyFrom's direction is ambiguous in the
        // javadoc.
        to.slot.api.replaceInsertionPoint().copySlotsOrScenes(source.slot.api);
        BooleanSupplier present = () -> to.slot.contentVersion > before
                && to.slot.observedContent
                && to.slot.api.hasContent().get();
        Runnable ok = () -> {
            String copied = to.slot.api.name().get();
            JsonObject out = LauncherState.written(Outcome.APPLIED, Verification.API_READBACK);
            out.add("ref", state.clipRef(to));
            if (!copied.equals(name)) {
                JsonObject changed = new JsonObject();
                changed.addProperty("from", name);
                changed.addProperty("to", copied);
                out.add("nameChanged", changed);
            }
            out.add("slot", state.slotJson(to));
            state.finishMutation();
            op.result.complete(out);
        };
        // Bitwig may rename the copy: wait up to the deadline for the content transition, then up to one observe
        // window for the equal name before accepting a renamed copy.
        long deadline = scheduler.deadlineUntil(op);
        boolean[] seen = {false};
        long[] seenVersion = {0L}, nameUntil = {0L};
        state.awaitGuarded(
                op,
                () -> state.guard(op, source),
                deadline,
                () -> {
                    boolean nowPresent = present.getAsBoolean();
                    if (seen[0] && (!nowPresent || to.slot.contentVersion != seenVersion[0]))
                        throw state.unobserved(
                                Reason.TARGET_CHANGED, "Clip copy (the copied clip was removed or replaced)");
                    if (!nowPresent) return false;
                    if (to.slot.api.name().get().equals(name)) return true;
                    if (!seen[0]) {
                        seen[0] = true;
                        seenVersion[0] = to.slot.contentVersion;
                        nameUntil[0] = Scheduler.earlier(deadline, scheduler.now() + Scheduler.OBSERVE_WINDOW_NANOS);
                    }
                    return scheduler.expired(nameUntil[0]);
                },
                ok,
                () -> {
                    throw state.unobserved(Reason.NOT_OBSERVED, "Clip copy");
                });
    }

    private void move(HostOperation op, JsonObject p) {
        JsonObject args = new JsonObject();
        args.add("start", p.getAsJsonObject("to").get("start"));
        arranger.edit(op, p.getAsJsonObject("target"), "move", args, op.result::complete);
    }

    // ---- set ----

    private void setArranger(HostOperation op, JsonObject p) {
        JsonObject ref = p.getAsJsonObject("target");
        JsonObject expect = p.has("expect") ? p.getAsJsonObject("expect") : null;
        JsonObject fields = new JsonObject();
        Deque<String> keys = new ArrayDeque<>();
        for (String key : ARRANGER_EDITS.keySet()) if (p.has(key)) keys.add(key);
        List<String> order = new ArrayList<>(keys);
        for (String key : ArrangerEdits.TIMING) if (p.has(key)) order.add(key);
        JsonObject[] last = new JsonObject[1];
        Runnable[] next = new Runnable[1];
        next[0] = () -> {
            String key = keys.poll();
            JsonObject current = last[0] == null ? ref : last[0].getAsJsonObject("ref");
            if (key == null) {
                if (order.size() == fields.size()) finishSet(op, fields, order, current, null, nativeEvidence(last[0]));
                else timing(op, current, p, expect, fields, order);
                return;
            }
            JsonObject args = new JsonObject();
            args.add(key, p.get(key));
            if (expect != null && fields.size() == 0) args.add("expect", expect);
            boolean first = fields.size() == 0;
            HostOperation step = op.child();
            step.safetyAtEnqueue = op.safetyAtEnqueue;
            step.transport = op.transport;
            step.result.whenComplete((result, error) -> {
                if (error != null && first) {
                    op.fail(error);
                    return;
                }
                if (error != null) {
                    fields.add(key, Errors.entryResult(error));
                    finishSet(op, fields, order, current, null, nativeEvidence(last[0]));
                    return;
                }
                last[0] = result;
                JsonObject clip = result.getAsJsonObject("clip");
                fields.add(
                        key,
                        Results.field(
                                p.get(key),
                                clip == null ? null : clip.get(key),
                                Results.outcomeOf(result),
                                null,
                                Verification.NATIVE_READBACK));
                if (Results.outcomeOf(result).succeeded()) next[0].run();
                else finishSet(op, fields, order, result.get("ref"), null, nativeEvidence(result));
            });
            try {
                arranger.edit(step, current, ARRANGER_EDITS.get(key), args, step.result::complete);
            } catch (RuntimeException error) {
                step.fail(error);
            }
        };
        next[0].run();
    }

    /**
     * The loop and play fields of an arranger clips.set, after its name and length: as the first step a refusal is
     * the call's error, after an earlier field it is these fields' result.
     */
    private void timing(
            HostOperation op, JsonObject ref, JsonObject p, JsonObject expect, JsonObject fields, List<String> order) {
        boolean first = fields.size() == 0;
        HostOperation timed = op.child();
        timed.result.whenComplete((result, error) -> {
            if (error != null && first) {
                op.fail(error);
                return;
            }
            JsonObject out = error == null ? result : Errors.entryResult(error);
            for (String key : ArrangerEdits.TIMING)
                if (p.has(key))
                    fields.add(
                            key,
                            out.has("fields") ? out.getAsJsonObject("fields").get(key) : out.deepCopy());
            JsonObject effect = new JsonObject();
            for (String side : List.of("selectionSideEffect", "positionSideEffect"))
                if (out.has(side)) effect.add(side, out.get(side));
            finishSet(op, fields, order, ref, null, effect);
        });
        try {
            edits.timing(timed, ref, p, first ? expect : null, timed.result::complete);
        } catch (RuntimeException failure) {
            timed.fail(failure);
        }
    }

    private void setLauncher(HostOperation op, JsonObject p) {
        state.targets.enterClip(op, p.getAsJsonObject("target"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            LauncherState.requireContent(target.slot);
            boolean nativeSettings = NATIVE_SETTINGS.stream().anyMatch(p::has),
                    launch = LAUNCH_FIELDS.stream().anyMatch(p::has);
            boolean cursor = launch || CURSOR_FIELDS.stream().anyMatch(p::has);
            state.requireResolved(target.id(), target.scene());
            if (nativeSettings) state.lock.requireNoCursorOperation();
            if (cursor) state.acquire(op);
            for (String key : List.of("launchQuantization", "launchMode"))
                if (p.has(key))
                    EnumOptions.require(
                            key,
                            key.equals("launchMode") ? state.clip.launchMode() : state.clip.launchQuantization(),
                            p.get(key).getAsString());
            Runnable safety =
                    nativeSettings || launch ? transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED) : null;
            checkExpect(op, target, p.has("expect") ? p.getAsJsonObject("expect") : null, () -> {
                JsonObject fields = new JsonObject(), changes = new JsonObject();
                JsonObject[] settingsEvidence = new JsonObject[1];
                for (String key : NATIVE_SETTINGS) if (p.has(key)) changes.add(key, p.get(key));
                List<String> order = setOrder(p);
                Runnable finish = () -> finishSet(
                        op,
                        fields,
                        order,
                        state.clipRef(target),
                        launch ? launchOptions() : null,
                        cursor ? new JsonObject() : settingsEvidence[0]);
                Runnable runCursor = () -> {
                    if (!cursor) finish.run();
                    else
                        state.bind(
                                op,
                                target,
                                false,
                                null,
                                state.until(op),
                                (o, t, end, w) -> cursorSteps(o, t, p, safety, fields, finish));
                };
                if (!nativeSettings) {
                    runCursor.run();
                    return;
                }
                settings.run(op, target, changes, true, result -> {
                    JsonObject done = result.getAsJsonObject("fields");
                    settingsEvidence[0] = nativeEvidence(result);
                    merge(fields, done);
                    if (succeeded(done)) runCursor.run();
                    else finish.run();
                });
            });
        });
    }

    private static List<String> setOrder(JsonObject p) {
        List<String> order = new ArrayList<>();
        for (String key : NATIVE_SETTINGS) if (p.has(key)) order.add(key);
        for (String key : LAUNCH_FIELDS) if (p.has(key)) order.add(key);
        for (String key : CURSOR_FIELDS) if (p.has(key)) order.add(key);
        return order;
    }

    /** The comparison every requested expect field must pass before anything is written. */
    private void checkExpect(HostOperation op, LauncherState.Target target, JsonObject expect, Runnable proceed) {
        if (expect == null) {
            proceed.run();
            return;
        }
        JsonObject observed = new JsonObject();
        observed.addProperty("name", target.slot.api.name().get());
        if (expect.keySet().stream().allMatch(key -> key.equals("name"))) {
            ValueMatch.requireExpected(expect, observed, EXPECT);
            proceed.run();
            return;
        }
        settings.run(op, target, new JsonObject(), false, result -> {
            JsonObject loop = new JsonObject();
            loop.add("length", result.get("loopLength"));
            observed.add("loop", loop);
            for (String key : NEXT_ACTION) observed.add(key, result.get(key));
            ValueMatch.requireExpected(expect, observed, EXPECT);
            proceed.run();
        });
    }

    private static void merge(JsonObject into, JsonObject group) {
        for (Map.Entry<String, JsonElement> e : group.entrySet()) into.add(e.getKey(), e.getValue());
    }

    private static JsonObject nativeEvidence(JsonObject nativeResult) {
        JsonObject evidence = new JsonObject();
        evidence.add("nativeVersion", nativeResult.get("nativeVersion"));
        evidence.add("nativeJarSha256", nativeResult.get("nativeJarSha256"));
        return evidence;
    }

    private static boolean succeeded(JsonObject group) {
        return Results.worst(group.asMap().values()).succeeded();
    }

    private JsonObject launchOptions() {
        JsonObject options = new JsonObject();
        options.add("launchQuantization", EnumOptions.json(state.clip.launchQuantization()));
        options.add("launchMode", EnumOptions.json(state.clip.launchMode()));
        return options;
    }

    /** The result of a set: the worst outcome of every field, the fields the run never reached, the clip's new ref. */
    private void finishSet(
            HostOperation op,
            JsonObject fields,
            List<String> order,
            JsonElement ref,
            JsonObject options,
            JsonObject evidence) {
        for (String key : order)
            if (!fields.has(key)) {
                JsonObject skipped = Results.notApplied();
                skipped.addProperty("reason", Reason.NOT_REACHED.wire());
                fields.add(key, skipped);
            }
        Outcome outcome = Results.worst(fields.asMap().values());
        JsonObject out = new JsonObject();
        Results.stamp(out, outcome, fields.asMap().values());
        if (!outcome.succeeded())
            for (Map.Entry<String, JsonElement> field : fields.entrySet()) {
                JsonElement reason = field.getValue().getAsJsonObject().get("reason");
                if (reason != null && !Reason.NOT_REACHED.wire().equals(reason.getAsString())) {
                    out.add("reason", reason);
                    break;
                }
            }
        if (outcome == Outcome.APPLIED) merge(out, evidence);
        else if (evidence.has("selectionSideEffect"))
            out.add("selectionSideEffect", evidence.get("selectionSideEffect"));
        out.add("ref", ref);
        out.add("fields", fields);
        if (options != null) out.add("options", options);
        op.result.complete(out);
    }

    /** Launch fields, then name, color and loop on the bound cursor clip; the first that does not succeed stops the rest. */
    private void cursorSteps(
            HostOperation op,
            LauncherState.Target target,
            JsonObject p,
            Runnable safety,
            JsonObject fields,
            Runnable finish) {
        state.cursorGuard(op, target);
        Deque<Consumer<Consumer<JsonObject>>> queue = new ArrayDeque<>();
        if (LAUNCH_FIELDS.stream().anyMatch(p::has)) queue.add(done -> launchFields(op, target, p, safety, done));
        if (p.has("name"))
            queue.add(done -> cursorField(
                    op,
                    target,
                    "name",
                    p.get("name"),
                    () -> target.slot.api.name().get().equals(p.get("name").getAsString()),
                    () -> state.clip.setName(p.get("name").getAsString()),
                    () -> new JsonPrimitive(target.slot.api.name().get()),
                    done));
        if (p.has("color")) {
            String want = p.get("color").getAsString();
            queue.add(done -> cursorField(
                    op,
                    target,
                    "color",
                    p.get("color"),
                    () -> HexColor.withinOneStep(HexColor.of(state.clip.color()), want),
                    () -> HexColor.set(state.clip.color(), want),
                    () -> new JsonPrimitive(HexColor.of(state.clip.color())),
                    done));
        }
        if (p.has("loop"))
            queue.add(done ->
                    resize(op, target, p.getAsJsonObject("loop").get("length").getAsDouble(), done));
        if (p.has("shuffle")) {
            boolean want = p.get("shuffle").getAsBoolean();
            queue.add(done -> cursorField(
                    op,
                    target,
                    "shuffle",
                    p.get("shuffle"),
                    () -> state.clip.getShuffle().get() == want,
                    () -> state.clip.getShuffle().set(want),
                    () -> new JsonPrimitive(state.clip.getShuffle().get()),
                    done));
        }
        if (p.has("accent")) {
            JsonElement want = p.get("accent");
            queue.add(done -> cursorField(
                    op,
                    target,
                    "accent",
                    want,
                    () -> ValueMatch.NORMALIZED.matches(want, accent()),
                    () -> state.clip.getAccent().setImmediately(want.getAsDouble()),
                    this::accent,
                    done));
        }
        drain(queue, fields, finish);
    }

    private JsonElement accent() {
        return new JsonPrimitive(state.clip.getAccent().get());
    }

    private void drain(Deque<Consumer<Consumer<JsonObject>>> queue, JsonObject fields, Runnable finish) {
        Consumer<Consumer<JsonObject>> next = queue.poll();
        if (next == null) {
            finish.run();
            return;
        }
        next.accept(group -> {
            merge(fields, group);
            if (succeeded(group)) drain(queue, fields, finish);
            else finish.run();
        });
    }

    private JsonElement launchValue(String key) {
        switch (key) {
            case "launchQuantization":
                return new JsonPrimitive(state.clip.launchQuantization().get());
            case "launchMode":
                return new JsonPrimitive(state.clip.launchMode().get());
            default:
                return new JsonPrimitive(
                        state.clip.useLoopStartAsQuantizationReference().get());
        }
    }

    private void launchFields(
            HostOperation op, LauncherState.Target target, JsonObject p, Runnable safety, Consumer<JsonObject> done) {
        state.cursorGuard(op, target);
        safety.run();
        // Only differing fields are written; a written field counts only once its own observer fires after the write.
        long[] before = state.launchSequence.clone();
        Set<String> written = new HashSet<>();
        for (String key : LAUNCH_FIELDS) {
            if (!p.has(key) || launchValue(key).equals(p.get(key))) continue;
            op.markDispatched();
            written.add(key);
            JsonElement value = p.get(key);
            if (key.equals("launchQuantization"))
                state.clip.launchQuantization().set(value.getAsString());
            else if (key.equals("launchMode")) state.clip.launchMode().set(value.getAsString());
            else state.clip.useLoopStartAsQuantizationReference().set(value.getAsBoolean());
        }
        BooleanSupplier matches = () -> {
            for (int i = 0; i < LAUNCH_FIELDS.size(); i++) {
                String key = LAUNCH_FIELDS.get(i);
                if (!p.has(key)) continue;
                if (!launchValue(key).equals(p.get(key))
                        || written.contains(key) && state.launchSequence[i] <= before[i]) return false;
            }
            return true;
        };
        Runnable report = () -> {
            JsonObject fields = new JsonObject();
            for (int i = 0; i < LAUNCH_FIELDS.size(); i++) {
                String key = LAUNCH_FIELDS.get(i);
                if (!p.has(key)) continue;
                boolean match = launchValue(key).equals(p.get(key)), fresh = state.launchSequence[i] > before[i];
                Outcome outcome = !match
                        ? Outcome.UNKNOWN
                        : !written.contains(key) ? Outcome.ALREADY_MATCHED : fresh ? Outcome.APPLIED : Outcome.UNKNOWN;
                Reason reason =
                        outcome != Outcome.UNKNOWN ? null : match ? Reason.NOT_OBSERVED : Reason.READBACK_MISMATCH;
                fields.add(
                        key, Results.field(p.get(key), launchValue(key), outcome, reason, Verification.API_READBACK));
            }
            done.accept(fields);
        };
        state.awaitGuarded(op, () -> state.cursorGuard(op, target), state.until(op), matches, report, report);
    }

    /** Dispatch an idempotent write unless the readback already matches; unobserved after the window is unknown, no hold. */
    private void cursorField(
            HostOperation op,
            LauncherState.Target target,
            String key,
            JsonElement requested,
            BooleanSupplier matches,
            Runnable write,
            java.util.function.Supplier<JsonElement> observed,
            Consumer<JsonObject> done) {
        state.cursorGuard(op, target);
        if (matches.getAsBoolean()) {
            done.accept(single(
                    key,
                    Results.field(
                            requested, observed.get(), Outcome.ALREADY_MATCHED, null, Verification.API_READBACK)));
            return;
        }
        op.markDispatched();
        write.run();
        state.awaitGuarded(
                op,
                () -> state.cursorGuard(op, target),
                state.until(op),
                matches,
                () -> done.accept(single(
                        key,
                        Results.field(requested, observed.get(), Outcome.APPLIED, null, Verification.API_READBACK))),
                () -> done.accept(
                        single(key, Results.unknownField(requested, observed.get(), Reason.READBACK_MISMATCH))));
    }

    private static JsonObject single(String key, JsonObject field) {
        JsonObject out = new JsonObject();
        out.add(key, field);
        return out;
    }

    private void resize(HostOperation op, LauncherState.Target target, double length, Consumer<JsonObject> done) {
        state.cursorGuard(op, target);
        JsonObject requested = new JsonObject();
        requested.addProperty("length", length);
        java.util.function.Supplier<JsonElement> observed = () -> {
            JsonObject loop = new JsonObject();
            loop.addProperty("length", state.clip.getLoopLength().get());
            return loop;
        };
        double start = state.clip.getLoopStart().get();
        BooleanSupplier matches = () -> state.clip.getLoopLength().get() == length
                && state.clip.getPlayStop().get() == start + length;
        if (matches.getAsBoolean()) {
            done.accept(single(
                    "loop",
                    Results.field(
                            requested, observed.get(), Outcome.ALREADY_MATCHED, null, Verification.API_READBACK)));
            return;
        }
        Runnable unread = () ->
                done.accept(single("loop", Results.unknownField(requested, observed.get(), Reason.READBACK_MISMATCH)));
        op.markDispatched();
        state.clip.getLoopLength().set(length);
        // Playback stop follows the loop end once the loop change is observed; setting both blindly can be clamped by
        // the host.
        state.awaitGuarded(
                op,
                () -> state.cursorGuard(op, target),
                state.until(op),
                () -> state.clip.getLoopLength().get() == length,
                () -> {
                    state.clip.getPlayStop().set(start + length);
                    state.awaitGuarded(
                            op,
                            () -> state.cursorGuard(op, target),
                            state.until(op),
                            matches,
                            () -> done.accept(single(
                                    "loop",
                                    Results.field(
                                            requested,
                                            observed.get(),
                                            Outcome.APPLIED,
                                            null,
                                            Verification.API_READBACK))),
                            unread);
                },
                unread);
    }

    // ---- note-content edits: transpose, quantize, transform ----

    private void requireUnchangedClip(LauncherState.Target target, JsonObject ref, long contentVersion) {
        if (!target.slot.api.hasContent().get())
            throw Errors.notApplied(
                    Reason.TARGET_CHANGED, "The clip in the slot was removed while binding the cursor.");
        if (target.slot.contentVersion != contentVersion) {
            JsonObject current = Refs.launcherClip(
                    target.at.trackRef,
                    state.targets.sceneRef(target.scene(), target.at.offset),
                    target.slot.api.name().get());
            throw Errors.targetChanged("The clip in the slot was replaced while binding the cursor.", current);
        }
        state.targets.clip(ref, target.at.offset);
    }

    private void gridOp(HostOperation op, String kind, JsonObject p) {
        JsonObject ref = p.getAsJsonObject("target");
        state.targets.enterClip(op, ref, false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.acquire(op);
            state.requireResolved(target.id(), target.scene());
            LauncherState.requireContent(target.slot);
            long contentVersion = target.slot.contentVersion;
            state.bind(
                    op,
                    target,
                    false,
                    () -> requireUnchangedClip(target, ref, contentVersion),
                    () -> NoteGrid.loopWindow(state.clip),
                    scheduler.deadlineUntil(op),
                    (o, t, end, w) -> gridEdit(o, t, kind, p, scheduler.deadlineUntil(o), w, o.result::complete));
        });
    }

    /** One Bitwig clip command on one launcher clip. */
    private void command(HostOperation op, String method, JsonObject p, ClipCommands.Command command) {
        state.targets.enterClip(op, p.getAsJsonObject("target"), false, at -> {
            LauncherState.Target target = state.target(at);
            LauncherState.ready(target.slot);
            state.acquire(op);
            state.requireResolved(target.id(), target.scene());
            commands.run(op, method, target, command, commands.restore(), op.result::complete);
        });
    }

    /** {@code command} is the Bitwig command of a native op; null for doubleContent. */
    private void transform(HostOperation op, JsonArray refs, ClipCommands.Command command) {
        JsonArray refused = new JsonArray();
        Reason[] first = new Reason[1];
        ClipCommands.Restore restore = command == null ? null : commands.restore();
        checkAll(op, refs, 0, refused, first, command, () -> {
            state.acquire(op);
            Batch batch = new Batch(refs.size());
            transformNext(op, refs, 0, batch, command, restore);
        });
    }

    /**
     * Resolves every target before any is written, and reads its clip kind when {@code command} is a Bitwig command;
     * a target that fails its check refuses the whole batch.
     */
    private void checkAll(
            HostOperation op,
            JsonArray refs,
            int i,
            JsonArray refused,
            Reason[] first,
            ClipCommands.Command command,
            Runnable proceed) {
        if (i == refs.size()) {
            Batch.requireChecked(refused, first, refs.size());
            proceed.run();
            return;
        }
        JsonObject ref = refs.get(i).getAsJsonObject();
        Consumer<RpcException> next = failure -> {
            if (failure != null) Batch.refuse(refused, first, i, failure);
            checkAll(op, refs, i + 1, refused, first, command, proceed);
        };
        int offset;
        try {
            trackRefs.resolve(ref.getAsJsonObject("track"), false);
            offset = state.targets.offsetOf(ref);
        } catch (RpcException failure) {
            next.accept(failure);
            return;
        }
        Runnable resolve = () -> {
            LauncherTargets.Loc at;
            try {
                at = state.targets.clip(ref, offset);
                state.requireResolved(at.trackId(), at.scene);
            } catch (RpcException error) {
                next.accept(error);
                return;
            }
            if (command != null) commands.checkKind(op, state.target(at), command, next);
            else next.accept(null);
        };
        if (i == 0) state.targets.lease.enter(op, offset, true, false, resolve);
        else state.targets.lease.move(op, offset, resolve);
    }

    private void transformNext(
            HostOperation op,
            JsonArray refs,
            int i,
            Batch batch,
            ClipCommands.Command command,
            ClipCommands.Restore restore) {
        // Past the deadline the entries written so far are the answer; the rest are not_reached.
        if (i == refs.size() || i > 0 && scheduler.expired(scheduler.deadlineUntil(op))) {
            op.result.complete(batch.result());
            return;
        }
        JsonObject ref = refs.get(i).getAsJsonObject();
        HostOperation child = op.child();
        child.result.whenComplete((result, error) -> {
            state.selection.handOff(op);
            if (op.isTerminal()) return;
            JsonObject entry = error == null ? result : Errors.entryResult(error);
            if (batch.record(entry)) transformNext(op, refs, i + 1, batch, command, restore);
            else op.result.complete(batch.result());
        });
        // The entry's window settles as the entry, so a window that never settles is that entry's result.
        scheduler.schedule(
                op,
                () -> {
                    int offset = state.targets.offsetOf(ref);
                    state.targets.lease.move(
                            op, child, offset, () -> transformEntry(op, child, ref, offset, command, restore));
                },
                0);
    }

    private void transformEntry(
            HostOperation op,
            HostOperation child,
            JsonObject ref,
            int offset,
            ClipCommands.Command command,
            ClipCommands.Restore restore) {
        try {
            LauncherState.Target target = state.target(state.targets.clip(ref, offset));
            state.requireResolved(target.id(), target.scene());
            state.selection.handOff(child);
            if (command != null) {
                commands.run(child, "clips.transform", target, command, restore, child.result::complete);
                return;
            }
            long contentVersion = target.slot.contentVersion;
            state.bind(
                    child,
                    target,
                    false,
                    () -> requireUnchangedClip(target, ref, contentVersion),
                    () -> NoteGrid.loopWindow(state.clip),
                    scheduler.deadlineUntil(child),
                    (o, t, end, w) ->
                            gridEdit(o, t, "transform", null, scheduler.deadlineUntil(o), w, o.result::complete));
        } catch (RuntimeException failure) {
            child.fail(failure);
        }
    }

    /**
     * Onset cells of the window, every channel, as (channel*steps+x)*128+pitch -> {velocity, duration}; the same
     * bounded read as notes.get. Bitwig's transpose, quantize and duplicate content act on every channel.
     */
    private Map<Integer, double[]> onsets(NoteGrid.Window w, int steps) {
        Map<Integer, double[]> cells = new TreeMap<>();
        for (int c = 0; c < 16; c++)
            for (int x = 0; x < steps; x++)
                for (int pitch = w.pitch; pitch < w.pitch + w.pitches; pitch++) {
                    NoteStep note = state.clip.getStep(c, x, pitch);
                    if (note == null || note.state() == null)
                        throw Errors.notApplied(Reason.NOT_READY, "Note grid is not readable");
                    if (NoteGrid.hasState(note, "NoteOn"))
                        cells.put(
                                (c * w.steps + x) * 128 + pitch,
                                new double[] {Note.midi(note.velocity()), note.duration()});
                }
        return cells;
    }

    private static int insideLoopSteps(NoteGrid.Window w, double loopEnd) {
        int full = (int) Math.floor(loopEnd / w.size + 1e-9) - w.start;
        return Math.max(0, Math.min(w.steps, full));
    }

    private static List<Integer> pitches(Map<Integer, double[]> cells) {
        return cells.keySet().stream().map(key -> key % 128).sorted().collect(Collectors.toList());
    }

    private static boolean sameCells(Map<Integer, double[]> a, Map<Integer, double[]> b) {
        if (!a.keySet().equals(b.keySet())) return false;
        for (Map.Entry<Integer, double[]> e : a.entrySet())
            if (e.getValue()[0] != b.get(e.getKey())[0] || Math.abs(e.getValue()[1] - b.get(e.getKey())[1]) > 1e-9)
                return false;
        return true;
    }

    private static Map<Integer, double[]> shifted(Map<Integer, double[]> cells, int semitones) {
        Map<Integer, double[]> out = new TreeMap<>();
        for (Map.Entry<Integer, double[]> e : cells.entrySet()) out.put(e.getKey() + semitones, e.getValue());
        return out;
    }

    private JsonObject clipResult(LauncherState.Target target, String kind, Outcome outcome) {
        JsonObject out = LauncherState.written(outcome, Verification.API_READBACK);
        out.addProperty("op", kind);
        out.add("ref", state.clipRef(target));
        return out;
    }

    /** {@code kind} is transpose, quantize or transform (doubleContent); {@code p} carries semitones or amount. */
    private void gridEdit(
            HostOperation op,
            LauncherState.Target target,
            String kind,
            JsonObject p,
            long end,
            NoteGrid.Window w,
            Consumer<JsonObject> done) {
        double loopStart = state.clip.getLoopStart().get(),
                loop = state.clip.getLoopLength().get();
        boolean covers = (w.start + w.steps) * w.size >= loopStart + loop - 1e-9;
        boolean doubling = kind.equals("transform");
        int steps = doubling ? insideLoopSteps(w, loopStart + loop) : w.steps;
        Map<Integer, double[]> before = onsets(w, steps);
        List<Integer> beforePitches = pitches(before);
        if (!doubling) {
            if (!covers)
                throw Errors.notApplied(
                        Reason.UNVERIFIABLE_CLIP,
                        kind + " is verified by reading the whole loop in one window (at most 32 beats); this loop is "
                                + loop + " beats, so the result could not be observed and nothing was changed");
            if (before.isEmpty())
                throw Errors.notApplied(
                        Reason.NO_NOTES,
                        "No onsets observed in the clip, so " + kind + " could not be verified; nothing was changed");
        }
        int semitones = kind.equals("transpose") ? p.get("semitones").getAsInt() : 0;
        if (kind.equals("transpose")
                && (beforePitches.get(0) + semitones < 0
                        || beforePitches.get(beforePitches.size() - 1) + semitones > 127))
            throw Errors.invalid("transpose would move a note outside MIDI 0..127 (observed pitch range "
                    + beforePitches.get(0) + ".." + beforePitches.get(beforePitches.size() - 1) + ")");
        if (scheduler.expired(end))
            throw Errors.notApplied(
                    Reason.DEADLINE,
                    "Too little time left before deadline to verify " + kind + "; nothing was changed.");
        op.markDispatched();
        state.beginMutation(target, "clips." + kind);
        JsonObject summary = new JsonObject();
        summary.addProperty("notesBefore", before.size());
        summary.addProperty("loopLengthBeatsBefore", loop);
        if (!before.isEmpty()) {
            summary.addProperty("pitchMinBefore", beforePitches.get(0));
            summary.addProperty("pitchMaxBefore", beforePitches.get(beforePitches.size() - 1));
        }
        Runnable complete = () -> {
            Map<Integer, double[]> after = onsets(w, steps);
            List<Integer> afterPitches = pitches(after);
            JsonObject out = clipResult(target, kind, Outcome.APPLIED);
            summary.addProperty("notesAfter", after.size());
            summary.addProperty(
                    "loopLengthBeatsAfter", state.clip.getLoopLength().get());
            if (!after.isEmpty()) {
                summary.addProperty("pitchMinAfter", afterPitches.get(0));
                summary.addProperty("pitchMaxAfter", afterPitches.get(afterPitches.size() - 1));
            }
            out.add("compared", summary);
            out.addProperty(
                    "comparison",
                    kind.equals("transpose")
                            ? "onset cells of every channel each moved by semitones with velocity and duration kept; loop length unchanged"
                            : kind.equals("quantize")
                                    ? "onset count, pitch multiset and loop length unchanged over every channel and at least one onset cell moved; positions inside a grid cell are not observable"
                                    : "loop length doubled and the original first half of the onset cells of every channel unchanged; the copied second half is not read");
            out.add("slot", state.slotJson(target));
            state.addClipMetadata(out);
            state.finishMutation();
            done.accept(out);
        };
        Runnable timeout = () -> {
            throw state.unobserved(Reason.NOT_OBSERVED, "Clip " + kind);
        };
        if (kind.equals("transpose")) {
            Map<Integer, double[]> expect = shifted(before, semitones);
            state.clip.transpose(semitones);
            state.awaitGuarded(
                    op,
                    () -> state.cursorGuard(op, target),
                    end,
                    () -> state.clip.getLoopLength().get() == loop && sameCells(expect, onsets(w, steps)),
                    complete,
                    timeout);
        } else if (doubling) {
            state.clip.duplicateContent();
            state.awaitGuarded(
                    op,
                    () -> state.cursorGuard(op, target),
                    end,
                    () -> state.clip.getLoopLength().get() == loop * 2 && sameCells(before, onsets(w, steps)),
                    complete,
                    timeout);
        } else {
            double amount = p.get("amount").getAsDouble();
            List<Map<Integer, double[]>> last = new ArrayList<>(List.of(before));
            BooleanSupplier settled = () -> {
                Map<Integer, double[]> now = onsets(w, steps);
                boolean stable = sameCells(now, last.get(0)), moved = !sameCells(now, before);
                last.set(0, now);
                boolean invariants = now.size() == before.size()
                        && pitches(now).equals(beforePitches)
                        && state.clip.getLoopLength().get() == loop;
                if (moved && stable && !invariants)
                    throw state.unobserved(
                            Reason.READBACK_MISMATCH, "Clip quantize (note count, pitches or loop length changed)");
                return moved && stable && invariants;
            };
            // amount 1 snaps to the host grid and is idempotent: no visible movement is reported, not latched.
            Runnable unmoved = () -> {
                if (amount == 1
                        && sameCells(onsets(w, steps), before)
                        && state.clip.getLoopLength().get() == loop) {
                    JsonObject out = clipResult(target, kind, Outcome.UNKNOWN);
                    out.addProperty("reason", Reason.NOT_OBSERVED.wire());
                    out.addProperty(
                            "note",
                            "No onset cell moved. Notes may already be on the grid or may have moved within a cell. "
                                    + "Compare beats with a prior notes.get if both reads have exact=true. "
                                    + "A single read cannot prove movement. Do not repeat the edit.");
                    Results.inspectTarget(out, "notes.get", out.getAsJsonObject("ref"));
                    out.add("slot", state.slotJson(target));
                    state.addClipMetadata(out);
                    state.finishMutation();
                    done.accept(out);
                } else timeout.run();
            };
            state.clip.quantize(amount);
            state.awaitGuarded(op, () -> state.cursorGuard(op, target), end, settled, complete, unmoved);
        }
    }
}
