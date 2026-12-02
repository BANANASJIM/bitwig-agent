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

    /** How a command's effect is read back: the clip's notes, a new clip on the track, a new track, or not at all. */
    public enum Verify {
        NOTES,
        CLIPS,
        TRACKS,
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

        Command(String name, List<String> actions, Map<Kind, Verify> verify, boolean arranger, boolean arrangerNative) {
            this.name = name;
            this.actions = actions;
            this.verify = verify;
            this.arranger = arranger;
            this.arrangerNative = arrangerNative;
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
    private static final long RESTORE_NANOS = java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(250);

    static Command duplicate(boolean alias) {
        return new Command(
                "duplicate", List.of(alias ? "Duplicate Reference" : "Duplicate"), CLIPS_OF_ANY, false, false);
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
        String sign = db > 0 ? "increase" : "reduce";
        int size = Math.abs(db);
        List<String> actions = new ArrayList<>();
        for (int i = 0; i < size / GAIN_STEP_DB; i++) actions.add(sign + "_gain_6db");
        for (int i = 0; i < size % GAIN_STEP_DB; i++) actions.add(sign + "_gain_1db");
        return new Command("gain", actions, Map.of(Kind.AUDIO, Verify.NONE), false, false);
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
        if (command.verify.containsValue(Verify.TRACKS)) claimFactory(op, method);
        state.scheduler.afterNative(
                op,
                access::execute,
                () -> {
                    Verify verify = admit(command, access.kind(target.slot.api, id, name, check), target, tracksFull);
                    List<Note> before =
                            verify == Verify.NOTES ? sorted(reader.read(target.slot.api, id, name, check)) : null;
                    List<String> tracks =
                            verify == Verify.TRACKS ? access.tracks(target.slot.api, id, name, check) : null;
                    if (!restore.focusRead) {
                        restore.focus = access.focused(check);
                        restore.focusRead = true;
                    }
                    if (!access.focusLauncher(check)) {
                        // A focus request that half-moved focus is undone before refusing.
                        refocus(access, restore, check);
                        throw LauncherDispatch.notFocused();
                    }
                    return new Read(verify, before, tracks);
                },
                read -> select(op, method, target, command, read, restore, access, reader, done));
    }

    /**
     * A command that makes a track is a track factory: refused while another creation is unattributed, and holding
     * {@link TrackFactories#SLICE} as in flight until {@code op} dispatches or ends.
     */
    private void claimFactory(HostOperation op, String method) {
        TrackFactories.requireAttributed(state.holds, method);
        state.holds.inFlight(TrackFactories.SLICE, "A clips.slice is making its track.");
        op.result.whenComplete((r, e) -> {
            if (!op.dispatched()) state.holds.release(TrackFactories.SLICE);
        });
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

    /** The kind's verification and, for its check, the clip's notes or the project's tracks before the command. */
    private static final class Read {
        final Verify verify;
        final List<Note> notes;
        final List<String> tracks;

        Read(Verify verify, List<Note> notes, List<String> tracks) {
            this.verify = verify;
            this.notes = notes;
            this.tracks = tracks;
        }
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
            else if (read.verify == Verify.TRACKS) {
                state.holds.place(TrackFactories.SLICE, "A prior clips.slice track remains unattributed.");
                awaitTrack(until);
            } else state.scheduler.poll(op, until, () -> created().size() > 0, this::observed, this::unobserved);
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
            if (read.verify == Verify.CLIPS) out.add("created", created());
            else out.add("track", track);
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

        /** The refs of the clips named like the source now in slots that were empty before the command. */
        private JsonArray created() {
            JsonArray out = new JsonArray();
            int offset = target.at.offset;
            LauncherState.Slot[] slots = state.slots[target.at.track];
            for (int j = 0; j < slots.length; j++)
                if (!occupied[j]
                        && slots[j].api.hasContent().get()
                        && name.equals(slots[j].api.name().get())) {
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
