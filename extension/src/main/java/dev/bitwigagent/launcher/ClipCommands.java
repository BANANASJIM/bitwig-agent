package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.Application;
import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.TrackFactories;
import dev.bitwigagent.host.TrackRefs;
import java.util.*;
import java.util.function.Consumer;

/**
 * Bitwig's own clip commands on one launcher clip (capability expansion §5.3): the clip's kind decides whether the
 * command takes it and how its effect is verified; keyboard focus is moved to the Clip Launcher before anything is
 * selected, the clip is selected into the launcher cursor, the command is dispatched under launcher focus
 * ({@link LauncherDispatch}) and the effect is read back. Then the previous focus and launcher cursor clip are put back
 * where that can be confirmed; every result after the selection says which were ({@code focusSideEffect},
 * {@code selectionSideEffect}).
 */
public final class ClipCommands {
    /** The kind of a launcher clip, as a command row names it. */
    public enum Kind {
        NOTES,
        AUDIO;

        String wire() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    /**
     * How a command's effect is read back: the clip's notes, a new clip on the track, a new track, the audio events'
     * sample ranges swapped, their gain moved by the command's steps, their gain changed, the clip's pattern its own,
     * or not at all.
     */
    public enum Verify {
        NOTES,
        CLIPS,
        TRACKS,
        REVERSED,
        GAIN,
        NORMALIZED,
        UNIQUE,
        NONE
    }

    /** The native reads clip commands need; every method but {@link #execute} runs on the native document thread. */
    public interface Access {
        void execute(Runnable work);

        /** The kind of the slot's clip, resolved with its track UUID and clip name checked; null for any other. */
        Kind kind(Object slot, String trackId, String expectedName, Runnable check);

        /** The widget holding keyboard focus in the main window; null when there is none. */
        Object focused(Runnable check);

        /**
         * Moves keyboard focus to the main window's Clip Launcher and reads it back: false when it did not get there
         * (no Arrange panel or Clip Launcher shown, or a dialog holding focus).
         */
        boolean focusLauncher(Runnable check);

        /** Moves keyboard focus to the main window's arranger timeline and reads it back, as {@link #focusLauncher}. */
        boolean focusArranger(Runnable check);

        /** Moves keyboard focus back to {@code widget} (from {@link #focused}) and reads it back. */
        boolean refocus(Object widget, Runnable check);

        /** The ids of the top-level tracks of the project the slot's clip (track UUID and name checked) is in. */
        List<String> tracks(Object slot, String trackId, String expectedName, Runnable check);

        /** The slot's clip (track UUID and name checked) as the audio and pattern readbacks compare it. */
        Snapshot snapshot(Object slot, String trackId, String expectedName, Runnable check);

        /** How the clip of {@code copy} relates to the clip of {@code slot}, both on one track and of one name. */
        Copied copied(Object slot, Object copy, String trackId, String expectedName, Runnable check);
    }

    /** A copy's pattern against its source's: whether the two clips use one pattern, and how many clips use the copy's. */
    public static final class Copied {
        final boolean shared;
        final int clips;

        public Copied(boolean shared, int clips) {
            this.shared = shared;
            this.clips = clips;
        }
    }

    /**
     * A launcher clip as read natively: each audio event's sample range ({start, end}, swapped when reversed) and the
     * values of its gain curve, and how many clips use the clip's pattern.
     */
    public static final class Snapshot {
        final List<double[]> ranges, gains;
        final int patternClips;

        public Snapshot(List<double[]> ranges, List<double[]> gains, int patternClips) {
            this.ranges = ranges;
            this.gains = gains;
            this.patternClips = patternClips;
        }
    }

    /**
     * One command: the actions invoked in order, by each clip kind it takes how its effect is verified, and whether it
     * also runs on arranger clips.
     */
    public static final class Command {
        public final String name;
        public final List<String> actions;
        final Map<Kind, Verify> verify;
        public final boolean arranger;
        /** Whether arranger clips take it through a native call on the clip (no command, no focus). */
        public final boolean arrangerNative;
        /** Whether the clip it makes uses the source clip's pattern (Duplicate as Alias). */
        final boolean alias;

        Command(String name, List<String> actions, Map<Kind, Verify> verify, boolean arranger, boolean arrangerNative) {
            this(name, actions, verify, arranger, arrangerNative, false);
        }

        private Command(
                String name,
                List<String> actions,
                Map<Kind, Verify> verify,
                boolean arranger,
                boolean arrangerNative,
                boolean alias) {
            this.name = name;
            this.actions = actions;
            this.verify = verify;
            this.arranger = arranger;
            this.arrangerNative = arrangerNative;
            this.alias = alias;
        }

        /** The actions as a JSON array, as results list them. */
        public JsonArray actionsJson() {
            JsonArray out = new JsonArray();
            actions.forEach(out::add);
            return out;
        }
    }

    private static final Map<Kind, Verify> CLIPS_OF_ANY = Map.of(Kind.NOTES, Verify.CLIPS, Kind.AUDIO, Verify.CLIPS);
    private static final Map<String, String> STRETCH =
            Map.of("detected", "stretch_to_analyzed_tempo", "project", "stretch_to_project_tempo");
    private static final int GAIN_STEP_DB = 6;
    /** Bitwig's gain commands by the dB each adds. */
    private static final Map<Integer, String> GAIN_ACTIONS = Map.of(
            GAIN_STEP_DB,
            "increase_gain_6db",
            1,
            "increase_gain_1db",
            -GAIN_STEP_DB,
            "reduce_gain_6db",
            -1,
            "reduce_gain_1db");

    private static final long RESTORE_NANOS = java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(250);

    static Command duplicate(boolean alias) {
        return new Command(
                "duplicate", List.of(alias ? "Duplicate Reference" : "Duplicate"), CLIPS_OF_ANY, false, false, alias);
    }

    static Command slice() {
        return new Command(
                "slice", List.of("slice_to_sliced_sampler_track"), Map.of(Kind.AUDIO, Verify.TRACKS), false, false);
    }

    static Command stretch(String tempo) {
        return new Command("stretch", List.of(STRETCH.get(tempo)), Map.of(Kind.AUDIO, Verify.NONE), false, false);
    }

    /** Bitwig's whole-dB gain commands summing to {@code db}: as many 6 dB steps as fit, then 1 dB steps. */
    static Command gain(int db) {
        int sign = Integer.signum(db), size = Math.abs(db);
        List<String> actions = new ArrayList<>();
        for (int i = 0; i < size / GAIN_STEP_DB; i++) actions.add(GAIN_ACTIONS.get(sign * GAIN_STEP_DB));
        for (int i = 0; i < size % GAIN_STEP_DB; i++) actions.add(GAIN_ACTIONS.get(sign));
        return new Command("gain", actions, Map.of(Kind.AUDIO, Verify.GAIN), false, false);
    }

    private final LauncherState state;
    private final TrackRefs trackRefs;
    private final PortHandle<Access> port;
    private final PortHandle<NativeNotes.Access> notes;
    private final LauncherDispatch dispatch;
    private final Map<String, Command> ops = new HashMap<>();

    public ClipCommands(
            LauncherState state,
            TrackRefs trackRefs,
            Application application,
            PortHandle<Access> port,
            PortHandle<NativeNotes.Access> notes,
            Map<String, MethodSpecs.ClipOp> ops) {
        this.state = state;
        this.trackRefs = trackRefs;
        this.port = port;
        this.notes = notes;
        dispatch = new LauncherDispatch(state, application);
        for (Map.Entry<String, MethodSpecs.ClipOp> op : ops.entrySet()) {
            Map<Kind, Verify> verify = new EnumMap<>(Kind.class);
            for (Map.Entry<String, String> row : op.getValue().verifiedBy.entrySet())
                verify.put(
                        Kind.valueOf(row.getKey().toUpperCase(Locale.ROOT)),
                        Verify.valueOf(row.getValue().toUpperCase(Locale.ROOT)));
            this.ops.put(
                    op.getKey(),
                    new Command(
                            op.getKey(),
                            List.of(op.getValue().action),
                            verify,
                            op.getValue().arranger,
                            op.getValue().arrangerNative));
        }
    }

    /** The clips.transform op Bitwig runs as its own command; null for an op done through the API. */
    public Command op(String name) {
        return ops.get(name);
    }

    /** How {@code command} verifies a clip of {@code kind}; a kind it does not take is refused. */
    public static Verify verify(Command command, Kind kind) {
        Verify verify = kind == null ? null : command.verify.get(kind);
        if (verify == null)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    command.name + " does not take " + (kind == null ? "this kind of" : kind.wire()) + " clip.");
        return verify;
    }

    /**
     * How {@code command} verifies the target's clip of {@code kind}; refused when the command does not take the kind
     * or its effect would land outside the window it is read back in (a new clip below the last row of the scene
     * window, a new track in a full track window).
     */
    static Verify admit(Command command, Kind kind, LauncherState.Target target, boolean tracksFull) {
        Verify verify = verify(command, kind);
        if (verify == Verify.CLIPS && target.at.position() == HostLimits.SCENES - 1
                || verify == Verify.TRACKS && tracksFull)
            throw Errors.notApplied(
                    Reason.OUTSIDE_WINDOW,
                    command.name + " would put its result outside the window it is read back in (the clip is in the "
                            + "last row of its scene window, or the track window is full); nothing was sent.");
        return verify;
    }

    /** Reads the target's clip kind natively; {@code next} gets the refusal, or null when the command takes it. */
    void checkKind(HostOperation op, LauncherState.Target target, Command command, Consumer<RpcException> next) {
        Access access = port.get(op);
        String id = target.id(), name = target.slot.api.name().get();
        Runnable check = state.nativeCheck(op, target);
        state.scheduler.afterNative(
                op,
                access::execute,
                () -> {
                    try {
                        admit(command, access.kind(target.slot.api, id, name, check), target, state.window.full());
                        return null;
                    } catch (RpcException refused) {
                        return refused;
                    }
                },
                next);
    }

    /**
     * What a call puts back after each command: the launcher cursor clip and the keyboard focus from before its first
     * selection. One per call; a batch's entries share it, so each entry puts back the user's own state.
     */
    static final class Restore {
        final String track, name;
        final int scene;
        boolean focusRead;
        Object focus;

        private Restore(String track, int scene, String name) {
            this.track = track;
            this.scene = scene;
            this.name = name;
        }
    }

    /** Records the launcher cursor clip now, before the call selects anything (a batch: before its first window move). */
    Restore restore() {
        boolean any = state.clip.exists().get();
        return new Restore(
                any ? state.clipTrack.channelId().get() : null,
                state.cursorScene(),
                any ? state.clip.clipLauncherSlot().name().get() : null);
    }

    /**
     * Runs {@code command} on the target's clip under {@code op}, which owns the launcher selection; {@code method}
     * names the hold an unobserved effect places on the slot.
     */
    void run(
            HostOperation op,
            String method,
            LauncherState.Target target,
            Command command,
            Restore restore,
            Consumer<JsonObject> done) {
        state.guard(op, target);
        int below = target.at.position() + 1;
        // Bitwig's Duplicate does nothing when the slot below is occupied (6.1.7).
        if (command.verify.containsValue(Verify.CLIPS)
                && below < HostLimits.SCENES
                && state.slots[target.at.track][below].api.hasContent().get())
            throw Errors.notApplied(
                    Reason.TARGET_EXISTS,
                    command.name + " needs the slot below the clip empty; Bitwig does nothing when it is occupied. "
                            + "Nothing was sent.");
        Access access = port.get(op);
        NativeNotes.Access reader = command.verify.containsValue(Verify.NOTES) ? notes.get(op) : null;
        String id = target.id(), name = target.slot.api.name().get();
        Runnable check = state.nativeCheck(op, target);
        boolean tracksFull = state.window.full();
        if (command.verify.containsValue(Verify.TRACKS)) TrackFactories.claim(state.holds, op, method);
        state.scheduler.afterNative(
                op,
                access::execute,
                () -> {
                    Verify verify = admit(command, access.kind(target.slot.api, id, name, check), target, tracksFull);
                    List<Note> before =
                            verify == Verify.NOTES ? sorted(reader.read(target.slot.api, id, name, check)) : null;
                    List<String> tracks =
                            verify == Verify.TRACKS ? access.tracks(target.slot.api, id, name, check) : null;
                    Snapshot clip =
                            SNAPSHOTS.contains(verify) ? access.snapshot(target.slot.api, id, name, check) : null;
                    if (EVENTS.contains(verify) && clip.ranges.isEmpty())
                        throw Errors.notApplied(
                                Reason.UNSUPPORTED_SCOPE,
                                command.name
                                        + " has nothing to change on a clip without audio events; nothing was sent.");
                    // A clip already in the state the command makes is left alone: nothing to select or send.
                    if (matched(command, verify, clip)) return new Read(verify, null, null, clip);
                    if (!restore.focusRead) {
                        restore.focus = access.focused(check);
                        restore.focusRead = true;
                    }
                    if (!access.focusLauncher(check)) {
                        // A focus request that half-moved focus is undone before refusing.
                        refocus(access, restore, check);
                        throw LauncherDispatch.notFocused();
                    }
                    return new Read(verify, before, tracks, clip);
                },
                read -> {
                    if (matched(command, read.verify, read.clip)) done.accept(alreadyMatched(command, read, target));
                    else select(op, method, target, command, read, restore, access, reader, done);
                });
    }

    /**
     * Whether the clip is already what the command would make of it: a pattern of its own (makeUnique), or a gain the
     * command's steps leave as it is (Bitwig's clamp at +18.06 dB, or silence).
     */
    private static boolean matched(Command command, Verify verify, Snapshot clip) {
        if (verify == Verify.UNIQUE) return clip.patternClips == 1;
        return verify == Verify.GAIN
                && AudioReadback.close(AudioReadback.gained(clip.gains, steps(command)), clip.gains);
    }

    /** The already_matched result of a command {@link #matched} leaves out, read back natively. */
    private JsonObject alreadyMatched(Command command, Read read, LauncherState.Target target) {
        if (read.verify == Verify.UNIQUE)
            return unique(command, Outcome.ALREADY_MATCHED, state.clipRef(target), read.clip.patternClips);
        JsonObject out = Results.outcome(Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
        out.addProperty("op", command.name);
        out.add("ref", state.clipRef(target));
        out.add("gainDb", gainDb(read.clip, read.clip));
        return out;
    }

    /** The dB each of the command's gain actions adds, in order. */
    private static int[] steps(Command command) {
        int[] out = new int[command.actions.size()];
        for (Map.Entry<Integer, String> step : GAIN_ACTIONS.entrySet())
            for (int i = 0; i < out.length; i++)
                if (step.getValue().equals(command.actions.get(i))) out[i] = step.getKey();
        return out;
    }

    /** The gain before and after, in dB: every curve point of every audio event. */
    private static JsonObject gainDb(Snapshot before, Snapshot after) {
        JsonObject gain = new JsonObject();
        gain.add("before", AudioReadback.decibels(before.gains));
        gain.add("after", AudioReadback.decibels(after.gains));
        return gain;
    }

    /**
     * Selects the target into the launcher cursor and runs the command as one step of {@code op}; whatever the step
     * ends with, focus and the previous cursor clip are put back before {@code done} gets the result.
     */
    private void select(
            HostOperation op,
            String method,
            LauncherState.Target target,
            Command command,
            Read read,
            Restore restore,
            Access access,
            NativeNotes.Access reader,
            Consumer<JsonObject> done) {
        JsonObject ref = state.clipRef(target);
        HostOperation step = op.child();
        step.result.whenComplete((result, error) -> {
            JsonObject out = error == null ? result : Errors.entryResult(error);
            // Putting back runs under its own operation and deadline, so it never replaces the command's result: what
            // it could not confirm stays launcher / replaced.
            HostOperation back = new HostOperation(state.scheduler.now() + RESTORE_NANOS);
            back.result.whenComplete((r, e) -> {
                state.selection.handOff(op);
                if (!out.has("focusSideEffect")) out.addProperty("focusSideEffect", "launcher");
                if (!out.has("selectionSideEffect")) out.addProperty("selectionSideEffect", "replaced");
                out.addProperty("op", command.name);
                out.add("ref", ref);
                out.add("actions", command.actionsJson());
                done.accept(out);
            });
            state.scheduler.schedule(back, () -> putBack(back, access, restore, out), 0);
        });
        state.selection.handOff(step);
        state.bind(step, target, false, null, state.until(step), (o, t, end, w) -> {
            Effect effect = new Effect(o, method, t, command, read, access, reader, step.result::complete);
            dispatch.dispatch(o, t, access, command.actions, effect::await);
        });
    }

    /** Puts focus and the cursor clip back under {@code back}, recording each in {@code out}; completes {@code back}. */
    private void putBack(HostOperation back, Access access, Restore restore, JsonObject out) {
        state.selection.handOff(back);
        state.scheduler.afterNative(
                back, access::execute, () -> refocus(access, restore, () -> state.scheduler.check(back)), refocused -> {
                    out.addProperty("focusSideEffect", refocused ? "restored" : "launcher");
                    reselect(back, restore, out);
                });
    }

    /** Selects the recorded cursor clip again when its slot is in the current windows; never scrolls. */
    private void reselect(HostOperation back, Restore restore, JsonObject out) {
        LauncherState.Slot prior = restore.track == null ? null : slotOf(restore.track, restore.scene);
        if (prior == null) {
            reselected(back, out, false);
            return;
        }
        prior.api.select();
        state.scheduler.poll(
                back,
                state.scheduler.deadlineUntil(back),
                () -> state.bound(restore.track, prior)
                        && restore.name.equals(prior.api.name().get()),
                restored -> reselected(back, out, restored));
    }

    private static void reselected(HostOperation back, JsonObject out, boolean restored) {
        out.addProperty("selectionSideEffect", restored ? "restored" : "replaced");
        back.result.complete(out);
    }

    /** Moves focus back to what it was before the call; false when that is not confirmed or the binding throws. */
    private static boolean refocus(Access access, Restore restore, Runnable check) {
        try {
            return access.refocus(restore.focus, check);
        } catch (RuntimeException failure) {
            return false;
        }
    }

    /** The slot proxy of a track and absolute scene inside the current windows; null when either is outside. */
    private LauncherState.Slot slotOf(String trackId, int scene) {
        int position = scene - state.window.sceneOffset();
        if (position < 0 || position >= HostLimits.SCENES) return null;
        for (int i = 0; i < HostLimits.TRACKS; i++)
            if (state.window.trackMatches(trackId, state.window.at(i))) return state.slots[i][position];
        return null;
    }

    /** The verifications that compare the clip's audio events. */
    private static final Set<Verify> EVENTS = EnumSet.of(Verify.REVERSED, Verify.GAIN, Verify.NORMALIZED);

    /**
     * The verifications that read a {@link Snapshot} of the clip before the command: to compare it after, or (a
     * duplicate's pattern readback) so its bindings are bound before anything is sent.
     */
    private static final Set<Verify> SNAPSHOTS =
            EnumSet.of(Verify.REVERSED, Verify.GAIN, Verify.NORMALIZED, Verify.UNIQUE, Verify.CLIPS);

    /**
     * The kind's verification and, for its check, the clip's notes, the project's tracks or the clip's snapshot before
     * the command.
     */
    private static final class Read {
        final Verify verify;
        final List<Note> notes;
        final List<String> tracks;
        final Snapshot clip;

        Read(Verify verify, List<Note> notes, List<String> tracks, Snapshot clip) {
            this.verify = verify;
            this.notes = notes;
            this.tracks = tracks;
            this.clip = clip;
        }
    }

    /** The result of makeUnique on a launcher clip: its pattern read back as used by {@code clips} clips. */
    private static JsonObject unique(Command command, Outcome outcome, JsonObject ref, int clips) {
        JsonObject out = Results.outcome(outcome, Verification.NATIVE_READBACK);
        out.addProperty("op", command.name);
        out.add("ref", ref);
        out.add("pattern", pattern(clips));
        return out;
    }

    private static JsonObject pattern(int clips) {
        JsonObject out = new JsonObject();
        out.addProperty("clips", clips);
        return out;
    }

    /** One dispatched command: what was observed before it, and how its effect is awaited and reported. */
    private final class Effect {
        final HostOperation op;
        final String method;
        final LauncherState.Target target;
        final Command command;
        final Read read;
        final Access access;
        final NativeNotes.Access reader;
        final Consumer<JsonObject> finish;
        final String name;
        final boolean[] occupied;
        Object hold;
        JsonObject track;

        Effect(
                HostOperation op,
                String method,
                LauncherState.Target target,
                Command command,
                Read read,
                Access access,
                NativeNotes.Access reader,
                Consumer<JsonObject> finish) {
            this.op = op;
            this.method = method;
            this.target = target;
            this.command = command;
            this.read = read;
            this.access = access;
            this.reader = reader;
            this.finish = finish;
            name = target.slot.api.name().get();
            occupied = occupied();
        }

        /** Runs right after the actions were invoked, on the controller thread. */
        void await() {
            if (read.verify == Verify.NONE) {
                finish.accept(Results.sent());
                return;
            }
            hold = state.hold(target, method);
            // The put-back has its own deadline but must end inside op's, or a batch could not go on.
            long until = state.scheduler.deadlineUntil(op) - RESTORE_NANOS;
            if (read.verify == Verify.NOTES) awaitNotes(until);
            else if (read.verify == Verify.TRACKS) awaitTrack(until);
            else if (read.verify == Verify.CLIPS)
                state.scheduler.poll(op, until, () -> !createdRows().isEmpty(), this::awaitPattern, this::unobserved);
            else awaitSnapshot(until);
        }

        /**
         * Reads the clip natively until the command's effect shows: every audio event's sample range swapped, its gain
         * curve moved by the command's steps, its gain changed, or the clip's pattern its own. A normalize that leaves
         * the gain as it was is sent: the clip was already normalized, or Bitwig did not run it.
         */
        private void awaitSnapshot(long until) {
            String id = target.id();
            Runnable check = state.nativeCheck(op, target);
            state.scheduler.afterNative(
                    op, access::execute, () -> access.snapshot(target.slot.api, id, name, check), now -> {
                        JsonObject done = concluded(now);
                        if (done != null) finish.accept(done);
                        else if (state.scheduler.now() < until)
                            state.scheduler.schedule(op, () -> awaitSnapshot(until), Scheduler.POLL_MS);
                        else if (read.verify == Verify.NORMALIZED) {
                            state.release(hold);
                            finish.accept(Results.sent());
                        } else if (read.verify == Verify.GAIN && !AudioReadback.close(read.clip.gains, now.gains))
                            finish.accept(
                                    state.unresolved(
                                            gains(new JsonObject(), now),
                                            Reason.READBACK_MISMATCH,
                                            "Bitwig's gain was sent but the gain did not read back as planned; the slot is held."));
                        else unobserved();
                    });
        }

        /** The applied result when {@code now} shows the effect, else null. */
        private JsonObject concluded(Snapshot now) {
            Snapshot before = read.clip;
            switch (read.verify) {
                case REVERSED:
                    if (!AudioReadback.reversed(before.ranges, now.ranges)) return null;
                    JsonObject compared = new JsonObject();
                    compared.addProperty("events", now.ranges.size());
                    JsonObject out = applied(Verification.NATIVE_READBACK);
                    out.add("compared", compared);
                    return out;
                case GAIN:
                    return AudioReadback.close(AudioReadback.gained(before.gains, steps(command)), now.gains)
                            ? gains(applied(Verification.NATIVE_READBACK), now)
                            : null;
                case NORMALIZED:
                    return AudioReadback.close(before.gains, now.gains)
                            ? null
                            : gains(applied(Verification.NATIVE_READBACK), now);
                default:
                    if (now.patternClips != 1) return null;
                    state.release(hold);
                    return unique(command, Outcome.APPLIED, state.clipRef(target), 1);
            }
        }

        /** {@code out} with the clip's gain before and after, in dB, every curve point of every audio event. */
        private JsonObject gains(JsonObject out, Snapshot now) {
            out.add("gainDb", gainDb(read.clip, now));
            return out;
        }

        /**
         * Reads natively whether the new clip uses the source clip's pattern: an alias must, a plain duplicate must
         * not.
         */
        private void awaitPattern() {
            Object copy = state.slots[target.at.track][createdRows().get(0)].api;
            String id = target.id();
            Runnable check = state.nativeCheck(op, target);
            state.scheduler.afterNative(
                    op, access::execute, () -> access.copied(target.slot.api, copy, id, name, check), copied -> {
                        if (copied.shared != command.alias) {
                            finish.accept(state.unresolved(
                                    new JsonObject(),
                                    Reason.READBACK_MISMATCH,
                                    "Bitwig's " + command.name + " made a clip that "
                                            + (command.alias ? "does not use" : "uses")
                                            + " the source clip's pattern; the slot is held."));
                            return;
                        }
                        JsonObject out = applied(Verification.NATIVE_READBACK);
                        out.add("created", created());
                        if (command.alias) out.add("aliasOf", state.clipRef(target));
                        out.add("pattern", pattern(copied.clips));
                        finish.accept(out);
                    });
        }

        /**
         * Reads the project's top-level tracks natively until exactly one is new since the command and the window
         * shows it; Bitwig appends the slice's track after the last main track.
         */
        private void awaitTrack(long until) {
            String id = target.id();
            Runnable check = state.nativeCheck(op, target);
            state.scheduler.afterNative(
                    op, access::execute, () -> access.tracks(target.slot.api, id, name, check), now -> {
                        String made = TrackFactories.added(read.tracks, now);
                        int slot = made == null ? -1 : state.window.find(made);
                        if (slot >= 0) {
                            track = trackRefs.ref(slot);
                            state.holds.release(TrackFactories.SLICE);
                            observed();
                        } else if (state.scheduler.now() >= until) unobserved();
                        else state.scheduler.schedule(op, () -> awaitTrack(until), Scheduler.POLL_MS);
                    });
        }

        private void awaitNotes(long until) {
            String id = target.id();
            Runnable check = state.nativeCheck(op, target);
            state.scheduler.afterNative(
                    op, access::execute, () -> sorted(reader.read(target.slot.api, id, name, check)), now -> {
                        if (!now.equals(read.notes)) {
                            JsonObject compared = new JsonObject();
                            compared.addProperty("notesBefore", read.notes.size());
                            compared.addProperty("notesAfter", now.size());
                            JsonObject out = applied(Verification.NATIVE_READBACK);
                            out.add("compared", compared);
                            finish.accept(out);
                        } else if (state.scheduler.now() >= until) unobserved();
                        else state.scheduler.schedule(op, () -> awaitNotes(until), Scheduler.POLL_MS);
                    });
        }

        private void observed() {
            JsonObject out = applied(Verification.API_READBACK);
            out.add("track", track);
            finish.accept(out);
        }

        private JsonObject applied(Verification how) {
            state.release(hold);
            return Results.outcome(Outcome.APPLIED, how);
        }

        private void unobserved() {
            finish.accept(state.unresolved(
                    new JsonObject(),
                    Reason.NOT_OBSERVED,
                    "Bitwig's " + command.name + " was sent but its effect was not observed; the slot is held."));
        }

        /** Which slots of the target's track in the scene window hold a clip. */
        private boolean[] occupied() {
            LauncherState.Slot[] slots = state.slots[target.at.track];
            boolean[] out = new boolean[slots.length];
            for (int j = 0; j < slots.length; j++)
                out[j] = slots[j].api.hasContent().get();
            return out;
        }

        /** The scene window rows of the clips named like the source now in slots that were empty before the command. */
        private List<Integer> createdRows() {
            List<Integer> out = new ArrayList<>();
            LauncherState.Slot[] slots = state.slots[target.at.track];
            for (int j = 0; j < slots.length; j++)
                if (!occupied[j]
                        && slots[j].api.hasContent().get()
                        && name.equals(slots[j].api.name().get())) out.add(j);
            return out;
        }

        /** The refs of the clips {@link #createdRows} finds. */
        private JsonArray created() {
            JsonArray out = new JsonArray();
            int offset = target.at.offset;
            for (int j : createdRows()) {
                LauncherTargets.Loc at = new LauncherTargets.Loc(
                        target.at.track,
                        offset + j,
                        offset,
                        target.at.trackRef,
                        state.targets.sceneRef(offset + j, offset));
                out.add(state.targets.clipRef(at, name));
            }
            return out;
        }
    }

    private static List<Note> sorted(NativeNotes.Observed clip) {
        List<Note> out = new ArrayList<>(clip.notes);
        out.sort(Note.ORDER);
        return out;
    }
}
