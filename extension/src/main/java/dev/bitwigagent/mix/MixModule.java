package dev.bitwigagent.mix;

import com.bitwig.extension.controller.api.ControllerHost;
import com.bitwig.extension.controller.api.Send;
import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import com.google.gson.JsonPrimitive;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.core.DisplayScale;
import dev.bitwigagent.core.DisplaySolver;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.ValueInput;
import dev.bitwigagent.core.ValueMatch;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.EnumOptions;
import dev.bitwigagent.host.RequestSnapshot;
import dev.bitwigagent.host.SelectionLease;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import java.util.ArrayList;
import java.util.Collections;
import java.util.Comparator;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.function.BiConsumer;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;
import java.util.function.Supplier;

/** Ref-addressed mix operations over the single shared, bounded track bank. */
public final class MixModule implements HostModule {
    static final Set<String> METHODS = Set.of("tracks.get", "tracks.set", "tracks.select", "tracks.sends.set");

    private static final Set<String> INPUT_TYPES = Set.of("Audio", "Instrument", "Hybrid");

    private enum SendField {
        VALUE("value", ValueMatch.NORMALIZED, (s, v) -> s.value().setImmediately(v.getAsDouble())),
        ENABLED("enabled", ValueMatch.EXACT, (s, v) -> s.isEnabled().set(v.getAsBoolean())),
        MODE("mode", ValueMatch.EXACT, (s, v) -> s.sendMode().set(v.getAsString()));

        static final Map<String, ValueMatch> RULES;

        static {
            Map<String, ValueMatch> rules = new LinkedHashMap<>();
            for (SendField field : values()) rules.put(field.key, field.expectRule);
            RULES = Collections.unmodifiableMap(rules);
        }

        final String key;
        final ValueMatch expectRule;
        private final BiConsumer<Send, JsonElement> writer;

        SendField(String key, ValueMatch expectRule, BiConsumer<Send, JsonElement> writer) {
            this.key = key;
            this.expectRule = expectRule;
            this.writer = writer;
        }

        void write(Send send, JsonElement value) {
            writer.accept(send, value);
        }
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackRefs trackRefs;
    private final SelectionLease selection;
    private final PortHandle<AutomationModule.Access> lanes;
    private final PortHandle<Selection> selected;
    private final MixState[] states = new MixState[HostLimits.TRACKS];

    /** The editor's native track selection, which tracks.select reads back. */
    public interface Selection {
        void execute(Runnable work);

        /** Whether the track behind the bank proxy (its trackId checked) is the only selected track. */
        boolean only(Object trackProxy, String trackId, Runnable check);
    }

    /**
     * {@code lanes}: the native automation lanes, whose MIDI lanes tracks.get lists; {@code selected}: the native
     * track selection.
     */
    public MixModule(
            ControllerHost host,
            Scheduler scheduler,
            TrackWindow window,
            TrackRefs trackRefs,
            SelectionLease selection,
            PortHandle<AutomationModule.Access> lanes,
            PortHandle<Selection> selected) {
        this.scheduler = scheduler;
        this.window = window;
        this.trackRefs = trackRefs;
        this.selection = selection;
        this.lanes = lanes;
        this.selected = selected;
        for (int i = 0; i < states.length; i++) states[i] = new MixState(window.at(i), host);
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void flush() {
        for (MixState state : states) state.flush();
    }

    @Override
    public void validate(String method, JsonObject p) {
        validateParams(method, p);
    }

    /** What the schema cannot say: a write changes something. */
    static void validateParams(String method, JsonObject p) {
        ValueMatch.requireNamed(p);
        if (method.equals("tracks.set") && MixField.WRITABLE.stream().noneMatch(p::has))
            throw Errors.invalid("tracks.set requires at least one changed field.");
        if (method.equals("tracks.sends.set")
                && SendField.RULES.keySet().stream().noneMatch(p::has))
            throw Errors.invalid("tracks.sends.set requires value, enabled or mode.");
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        if (method.equals("tracks.sends.set")) {
            sendSet(op, p);
            return;
        }
        boolean write = method.equals("tracks.set");
        Target target = target(p.getAsJsonObject("target"), write);
        if (method.equals("tracks.get")) {
            withMidiLanes(op, target, target.state.snapshot(ref(target), effectSlots(), trackRefs::ref));
            return;
        }
        if (method.equals("tracks.select")) {
            select(op, target);
            return;
        }
        JsonObject changes = new JsonObject();
        for (String key : MixField.WRITABLE) if (p.has(key)) changes.add(key, p.get(key));
        if (changes.has("color"))
            changes.addProperty("color", changes.get("color").getAsString().toLowerCase(Locale.ROOT));
        if (changes.has("groupExpanded")
                || (p.has("expect") && p.getAsJsonObject("expect").has("groupExpanded"))) requireGroup(target);
        if (p.has("expect")) requireExpected(target, p.getAsJsonObject("expect"));
        if (changes.has("arm") && changes.get("arm").getAsBoolean()) requireInput(target);
        for (MixField field : MixField.ENUM_FIELDS) {
            if (changes.has(field.key))
                EnumOptions.require(
                        field.key,
                        field.enumSource.apply(target.state.track),
                        changes.get(field.key).getAsString());
        }
        List<Solve> solves = new ArrayList<>();
        for (MixField field : MixField.DISPLAY_FIELDS) {
            if (!changes.has(field.key)) continue;
            ValueInput input = ValueInput.parse(field.key, changes.get(field.key));
            if (input.form == ValueInput.Form.BARE) changes.addProperty(field.key, input.normalized(field.key));
            else solves.add(new Solve(field, input.text));
        }
        for (Solve solve : solves) solve.parse();
        solveNext(op, target, changes, solves, 0);
    }

    /** One display-addressed mixer value, resolved to a normalized value by DisplaySolver before the ordinary set flow. */
    private static final class Solve {
        final String key, displayKey, text;
        final MixField field;
        final DisplayScale.Kind kind;
        double target, original;
        long restoreSeq;

        Solve(MixField field, String text) {
            this.key = field.key;
            this.displayKey = field.displayKey;
            this.text = text;
            this.field = field;
            this.kind = field.displayKind;
        }

        Solve(String key, DisplayScale.Kind kind, String text) {
            this.key = key;
            this.displayKey = null;
            this.text = text;
            this.field = null;
            this.kind = kind;
        }

        void parse() {
            target = DisplayScale.parse(kind, text);
            if (Double.isNaN(target))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_UNIT, "The display text of " + key + " is not understood: " + text);
        }
    }

    private void solveNext(HostOperation op, Target target, JsonObject changes, List<Solve> solves, int index) {
        if (index == solves.size()) {
            set(op, target, changes, null, null);
            return;
        }
        Solve solve = solves.get(index);
        MixState state = target.state;
        DisplaySolver.Port port = new DisplaySolver.Port() {
            @Override
            public long valueSeq() {
                return state.sequence(solve.field);
            }

            @Override
            public JsonElement value() {
                return state.value(solve.field);
            }

            @Override
            public JsonElement display() {
                return state.meta(solve.displayKey);
            }

            @Override
            public long displaySeq() {
                return state.metaSeq(solve.displayKey);
            }

            @Override
            public void write(double x) {
                solve.field.write(state.track, new JsonPrimitive(x));
            }

            @Override
            public void guard() {
                MixModule.this.guard(op, target);
            }
        };
        try {
            new DisplaySolver(scheduler, op, port, solve.kind, solve.target, result -> {
                        target.displayWrite.add(solve.key, result.json(solve.text, solve.target));
                        if (!result.ok) {
                            restoreEarlier(
                                    op, target, solves, index, restored -> solverFailure(op, target, result, restored));
                            return;
                        }
                        solve.original = result.original;
                        changes.addProperty(solve.key, result.normalized);
                        if (result.wrote()) target.solved.add(solve.key);
                        solveNext(op, target, changes, solves, index + 1);
                    })
                    .start();
        } catch (RpcException error) {
            if (index == 0) throw error;
            DisplaySolver.Result failed = new DisplaySolver.Result();
            failed.reason = error.reason;
            restoreEarlier(op, target, solves, index, restored -> solverFailure(op, target, failed, restored));
        }
    }

    /** Fields solved earlier in the same call stay at their probed value; put them back so a failed call changes nothing. */
    private void restoreEarlier(HostOperation op, Target target, List<Solve> solves, int upTo, Consumer<Boolean> done) {
        List<Solve> pending = new ArrayList<>();
        try {
            for (int i = 0; i < upTo; i++) {
                Solve earlier = solves.get(i);
                guard(op, target);
                JsonElement now = target.state.value(earlier.field);
                if (!now.isJsonNull() && Math.abs(now.getAsDouble() - earlier.original) <= HostLimits.TOLERANCE)
                    continue;
                earlier.restoreSeq = target.state.sequence(earlier.field);
                earlier.field.write(target.state.track, new JsonPrimitive(earlier.original));
                pending.add(earlier);
            }
        } catch (RpcException error) {
            done.accept(false);
            return;
        }
        scheduler.poll(
                op,
                scheduler.now() + DisplaySolver.PROBE_TIMEOUT_NANOS,
                () -> restored(target, pending) || !target.matches(window),
                finished -> done.accept(restored(target, pending)));
    }

    private boolean restored(Target target, List<Solve> pending) {
        boolean all = target.matches(window);
        if (all)
            for (Solve earlier : pending) {
                JsonElement now = target.state.value(earlier.field);
                all &= target.state.sequence(earlier.field) > earlier.restoreSeq
                        && !now.isJsonNull()
                        && Math.abs(now.getAsDouble() - earlier.original) <= HostLimits.TOLERANCE;
            }
        return all;
    }

    /** A failed display write applied nothing else; it either put the original back (not applied) or leaves the outcome unknown. */
    private void solverFailure(HostOperation op, Target target, DisplaySolver.Result result, boolean earlierRestored) {
        solverFailure(op, target, result, earlierRestored, () -> ref(target), true);
    }

    private void solverFailure(
            HostOperation op,
            Target target,
            DisplaySolver.Result result,
            boolean earlierRestored,
            Supplier<JsonObject> targetRef,
            boolean trackWrite) {
        boolean current = target.matches(window);
        JsonObject out = new JsonObject();
        if (current) out.add("ref", targetRef.get());
        boolean restored = (!result.dispatched || result.restored) && earlierRestored;
        if (restored && current) Results.notApplied(out);
        else Results.unknown(out);
        out.addProperty("reason", result.reason.wire());
        if (trackWrite) out.addProperty("otherFieldsApplied", !earlierRestored);
        out.add("displayWrite", target.displayWrite);
        op.result.complete(out);
    }

    /** Every key of expect must equal the value observed now, else nothing is written. */
    private void requireExpected(Target target, JsonObject expect) {
        guard(null, target);
        JsonObject observed = new JsonObject();
        for (String key : expect.keySet()) {
            JsonElement now = target.state.value(MixField.byKey(key));
            if (now.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, key + " is not observed yet.");
            observed.add(key, now);
        }
        JsonObject lowered = expect.deepCopy();
        if (lowered.has("color"))
            lowered.addProperty("color", lowered.get("color").getAsString().toLowerCase(Locale.ROOT));
        ValueMatch.requireExpected(lowered, observed, MixField.TRACK_RULES);
    }

    private void requireGroup(Target target) {
        guard(null, target);
        MixState state = target.state;
        JsonElement type = state.meta("type");
        JsonElement group = state.meta("isGroup");
        if (type.isJsonNull() && group.isJsonNull())
            throw Errors.notApplied(
                    Reason.NOT_READY, "The track's group state is not observed yet, so groupExpanded was not sent.");
        if (!state.isGroup())
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "groupExpanded applies to group tracks only; this track is "
                            + (type.isJsonNull() ? "not a group" : type.getAsString())
                            + ".");
    }

    private void requireInput(Target target) {
        guard(null, target);
        MixState state = target.state;
        if (state.track.arm().get()) return;
        JsonElement type = state.meta("type"), audio = state.meta("audioInput"), notes = state.meta("noteInput");
        if (type.isJsonNull() || audio.isJsonNull() || notes.isJsonNull())
            throw Errors.notApplied(
                    Reason.NOT_READY, "The track's type or input is not observed yet, so arm was not sent.");
        if (INPUT_TYPES.contains(type.getAsString()) && !audio.getAsBoolean() && !notes.getAsBoolean())
            throw Errors.notApplied(
                    Reason.NO_INPUT,
                    "The track's input is none, so Bitwig will not arm it; choose an input with tracks.routing.set"
                            + " first. Nothing was sent.",
                    "tracks.routing.get");
    }

    /** Names a track this module did not create a ref for: the same write flow, with {@code info} added to the result. */
    void rename(HostOperation op, String id, String name, JsonObject info, String infoKey) {
        Target target = new Target(id, states[window.trackSlot(id)]);
        JsonObject changes = new JsonObject();
        changes.addProperty("name", name);
        set(op, target, changes, info, infoKey);
    }

    private void set(HostOperation op, Target target, JsonObject changes, JsonObject info, String infoKey) {
        List<WriteEntry> entries = new ArrayList<>();
        for (MixField field : MixField.values()) {
            if (changes.has(field.key))
                entries.add(WriteEntry.track(
                        target.state, field, changes.get(field.key), target.solved.contains(field.key)));
        }
        Consumer<JsonObject> decorate = result -> {
            if (info != null) result.add(infoKey, info);
        };
        try {
            for (WriteEntry entry : entries) entry.dispatch(op, () -> guard(op, target));
        } catch (RpcException error) {
            if (!op.dispatched()) throw error;
            finishWrites(op, target, entries, () -> ref(target), decorate, error.reason);
            return;
        }
        awaitWrites(op, target, entries, () -> ref(target), decorate);
    }

    /** A send ref located in the observed send window: its track slot, send slot and Send proxy. */
    private final class SendAt implements AutomationModule.Send {
        final int trackSlot, slot, index;
        final MixState state;
        final String prefix, name;
        final Send send;

        SendAt(JsonObject ref) {
            trackSlot = trackRefs.resolve(ref.getAsJsonObject("track"), false);
            state = states[trackSlot];
            JsonElement offset = state.meta("sendOffset");
            if (offset.isJsonNull() || state.meta("sendCount").isJsonNull())
                throw Errors.notApplied(Reason.NOT_READY, "Send window is not observed yet.");
            index = ref.get("index").getAsInt();
            slot = index - offset.getAsInt();
            if (slot < 0 || slot >= HostLimits.SENDS)
                throw Errors.notApplied(Reason.OUTSIDE_WINDOW, "The send is outside the observed send window.");
            prefix = "send" + slot + ".";
            JsonElement exists = state.meta(prefix + "exists"), observed = state.meta(prefix + "name");
            if (exists.isJsonNull() || observed.isJsonNull())
                throw Errors.notApplied(Reason.NOT_READY, "Send is not observed yet.");
            if (!exists.getAsBoolean()) throw Errors.targetNotFound(ref, "No send exists at that index.");
            name = observed.getAsString();
            JsonObject current = Refs.send(trackRefs.ref(trackSlot), index, name);
            if (!Refs.matches(ref, current, true))
                throw Errors.targetChanged("Another send is at this index than the one read.", current);
            send = (Send) state.track.sendBank().getItemAt(slot);
        }

        @Override
        public int trackSlot() {
            return trackSlot;
        }

        @Override
        public Object proxy() {
            return send;
        }

        @Override
        public RequestSnapshot snapshot() {
            return new RequestSnapshot()
                    .with(() -> window.at(trackSlot).channelId().get())
                    .with(() -> state.meta("sendOffset"))
                    .with(() -> state.meta(prefix + "exists"))
                    .with(() -> state.meta(prefix + "name"))
                    .with(() -> send.name().get());
        }
    }

    /** The send a send ref names, for automation of its level. */
    public AutomationModule.Send send(JsonObject ref) {
        return new SendAt(ref);
    }

    /** The refs of the sends in the observed send window of the track a ref names, as tracks.get lists them. */
    public List<JsonObject> sendRefs(JsonObject trackRef) {
        int slot = trackRefs.resolve(trackRef, false);
        MixState state = states[slot];
        JsonElement offset = state.meta("sendOffset");
        if (offset.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, "Send window is not observed yet.");
        List<JsonObject> out = new ArrayList<>();
        for (int i = 0; i < HostLimits.SENDS; i++) {
            String prefix = "send" + i + ".";
            JsonElement exists = state.meta(prefix + "exists"), name = state.meta(prefix + "name");
            if (exists.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, "Send is not observed yet.");
            if (!exists.getAsBoolean()) continue;
            if (name.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, "Send name is not observed yet.");
            out.add(Refs.send(trackRefs.ref(slot), offset.getAsInt() + i, name.getAsString()));
        }
        return out;
    }

    /** One send, addressed by its ref; levels are verified by observed readback. */
    private void sendSet(HostOperation op, JsonObject p) {
        JsonObject ref = p.getAsJsonObject("target");
        SendAt at = new SendAt(ref);
        int trackSlot = at.trackSlot, slot = at.slot, index = at.index;
        MixState state = at.state;
        String prefix = at.prefix;
        Send send = at.send;
        Target target = new Target(window.at(trackSlot).channelId().get(), state);
        guard(op, target);
        if (p.has("expect")) {
            JsonObject expect = p.getAsJsonObject("expect");
            if (expect.has("mode"))
                expect.addProperty(
                        "mode",
                        EnumOptions.canonical(
                                send.sendMode(), expect.get("mode").getAsString()));
            requireExpectedSend(state, prefix, expect);
        }
        if (p.has("mode")) {
            p.addProperty(
                    "mode", EnumOptions.canonical(send.sendMode(), p.get("mode").getAsString()));
            JsonElement mode = state.meta(prefix + "mode");
            EnumOptions.require(
                    "mode",
                    send.sendMode(),
                    p.get("mode").getAsString(),
                    mode.isJsonNull() ? null : mode.getAsString());
        }
        Solve solve = null;
        if (p.has("value")) {
            ValueInput input = ValueInput.parse("value", p.get("value"));
            if (input.form == ValueInput.Form.DISPLAY) {
                solve = new Solve("value", DisplayScale.Kind.DB, input.text);
                solve.parse();
            }
        }
        new SendWrite(op, target, trackSlot, slot, index, at.name, send, p, solve).start();
    }

    private void requireExpectedSend(MixState state, String prefix, JsonObject expect) {
        JsonObject observed = new JsonObject();
        for (String key : expect.keySet()) {
            JsonElement now = state.send(prefix, key);
            if (now.isJsonNull()) throw Errors.notApplied(Reason.NOT_READY, "The send's " + key + " is not observed.");
            observed.add(key, now);
        }
        ValueMatch.requireExpected(expect, observed, SendField.RULES);
    }

    private final class SendWrite {
        final HostOperation op;
        final Target target;
        final MixState state;
        final int trackSlot, index;
        final String prefix, name;
        final Send send;
        final JsonObject p;
        final Solve solve;
        JsonElement enabledBefore = JsonNull.INSTANCE;
        WriteEntry solvedEntry;
        boolean solvedValue;

        SendWrite(
                HostOperation op,
                Target target,
                int trackSlot,
                int slot,
                int index,
                String name,
                Send send,
                JsonObject p,
                Solve solve) {
            this.op = op;
            this.target = target;
            this.state = target.state;
            this.trackSlot = trackSlot;
            this.index = index;
            this.prefix = "send" + slot + ".";
            this.name = name;
            this.send = send;
            this.p = p;
            this.solve = solve;
        }

        void guardSend() {
            guard(op, target);
            JsonElement now = state.meta(prefix + "name");
            if (!state.meta(prefix + "exists").equals(new JsonPrimitive(true))
                    || now.isJsonNull()
                    || !now.getAsString().equals(name))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Send changed during operation.");
        }

        JsonObject sendRef() {
            return Refs.send(trackRefs.ref(trackSlot), index, name);
        }

        void addAutoEnabled(JsonObject result) {
            JsonElement now = state.meta(prefix + "enabled");
            boolean auto = !p.has("enabled")
                    && !enabledBefore.isJsonNull()
                    && !now.isJsonNull()
                    && !enabledBefore.getAsBoolean()
                    && now.getAsBoolean();
            result.addProperty("autoEnabled", auto);
        }

        void start() {
            enabledBefore = state.meta(prefix + "enabled");
            if (solve == null) {
                writeFields();
                return;
            }
            DisplaySolver.Port port = new DisplaySolver.Port() {
                @Override
                public long valueSeq() {
                    return state.metaSeq(prefix + "value");
                }

                @Override
                public JsonElement value() {
                    return state.send(prefix, "value");
                }

                @Override
                public JsonElement display() {
                    return state.meta(prefix + "display");
                }

                @Override
                public long displaySeq() {
                    return state.metaSeq(prefix + "display");
                }

                @Override
                public void write(double x) {
                    send.value().setImmediately(x);
                }

                @Override
                public void guard() {
                    guardSend();
                }

                @Override
                public JsonElement enabled() {
                    return state.meta(prefix + "enabled");
                }

                @Override
                public long enabledSeq() {
                    return state.metaSeq(prefix + "enabled");
                }

                @Override
                public void writeEnabled(boolean on) {
                    send.isEnabled().set(on);
                }
            };
            new DisplaySolver(scheduler, op, port, solve.kind, solve.target, result -> {
                        target.displayWrite.add("value", result.json(solve.text, solve.target));
                        if (!result.ok) {
                            solverFailure(op, target, result, true, this::sendRef, false);
                            return;
                        }
                        solvedValue = result.wrote();
                        solvedEntry = WriteEntry.send(
                                state,
                                prefix,
                                send,
                                SendField.VALUE,
                                new JsonPrimitive(result.normalized),
                                solvedValue,
                                false,
                                -1L);
                        writeFields();
                    })
                    .start();
        }

        void writeFields() {
            List<WriteEntry> entries = new ArrayList<>();
            if (solvedEntry != null) entries.add(solvedEntry);
            try {
                boolean level = p.has("value")
                        && solve == null
                        && dispatchSend(entries, SendField.VALUE, p.get("value"), false);
                if (p.has("enabled")) {
                    boolean on = p.get("enabled").getAsBoolean();
                    dispatchSend(entries, SendField.ENABLED, p.get("enabled"), !on && (level || solvedValue));
                }
                if (p.has("mode")) dispatchSend(entries, SendField.MODE, p.get("mode"), false);
            } catch (RpcException error) {
                if (!op.dispatched()) throw error;
                finishWrites(op, target, entries, this::sendRef, this::addAutoEnabled, error.reason);
                return;
            }
            awaitWrites(op, target, entries, this::sendRef, this::addAutoEnabled);
        }

        boolean dispatchSend(List<WriteEntry> entries, SendField field, JsonElement value, boolean force) {
            guardSend();
            WriteEntry entry = WriteEntry.send(state, prefix, send, field, value, false, force, null);
            entries.add(entry);
            return entry.dispatch(op, this::guardSend);
        }
    }

    public JsonArray armed() {
        JsonArray out = new JsonArray();
        if (!window.observed()) return out;
        for (int slot = 0; slot < states.length; slot++) {
            if (states[slot].readable() && states[slot].track.arm().get()) out.add(trackRefs.ref(slot));
        }
        return out;
    }

    private List<Integer> effectSlots() {
        List<Integer> slots = new ArrayList<>();
        for (int slot = 0; slot < states.length; slot++) {
            if (states[slot].readable()
                    && "Effect".equals(states[slot].track.trackType().get())) slots.add(slot);
        }
        slots.sort(Comparator.comparingInt(slot -> states[slot].track.position().get()));
        return slots;
    }

    /** The target's current guard: the same UUID on the same observed proxy, ready and not rebinding. */
    void guard(HostOperation op, Target target) {
        if (!target.matches(window))
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The track changed during the operation.");
        if (target.state.rebindPending())
            throw Errors.notApplied(Reason.NOT_READY, "Track proxy rebind awaits a host flush.");
        if (op != null) scheduler.check(op);
    }

    /** The track a ref names, refused as stale when it is gone, or renamed and {@code write} says it is the target. */
    Target target(JsonObject ref, boolean write) {
        int slot = trackRefs.resolve(ref, write);
        return new Target(ref.get("id").getAsString(), states[slot]);
    }

    /** The observed metadata of a bank slot (type, index), or JSON null while unobserved. */
    JsonElement meta(int slot, String key) {
        return states[slot].meta(key);
    }

    /**
     * Selects the track in the editor through its proxy and reads the native track selection back until it holds only
     * that track: already_matched with nothing dispatched when it already does.
     */
    private void select(HostOperation op, Target target) {
        guard(op, target);
        selection.requireFree();
        Selection access = nativeSelection(op);
        if (access == null) {
            selectPublicly(op, target);
            return;
        }
        BooleanSupplier only = () -> access.only(target.state.track, target.id, () -> scheduler.check(op));
        scheduler.afterNative(op, access::execute, only::getAsBoolean, already -> {
            guard(op, target);
            if (already) {
                selected(op, target, Outcome.ALREADY_MATCHED);
                return;
            }
            selection.requireFree();
            op.markDispatched();
            target.state.track.selectInEditor();
            awaitSelected(op, target, access, only, scheduler.observeUntil(op));
        });
    }

    /** The native track selection, or null when this host has no binding for it (the API path is used then). */
    private Selection nativeSelection(HostOperation op) {
        try {
            return selected.get(op);
        } catch (RpcException error) {
            if (!error.isBindingUnavailable()) throw error;
            return null;
        }
    }

    /** Selects through the API where the native selection is not bound: sent, not read back. */
    private void selectPublicly(HostOperation op, Target target) {
        op.markDispatched();
        target.state.track.selectInEditor();
        guard(op, target);
        JsonObject result = Results.sent();
        result.add("ref", ref(target));
        op.result.complete(result);
    }

    private void awaitSelected(HostOperation op, Target target, Selection access, BooleanSupplier only, long until) {
        scheduler.afterNative(op, access::execute, only::getAsBoolean, now -> {
            guard(op, target);
            if (now) selected(op, target, Outcome.APPLIED);
            else if (!scheduler.expired(until))
                scheduler.schedule(op, () -> awaitSelected(op, target, access, only, until), Scheduler.POLL_MS);
            else {
                JsonObject result = Results.unknown();
                result.addProperty("reason", Reason.NOT_OBSERVED.wire());
                result.add("ref", ref(target));
                op.result.complete(result);
            }
        });
    }

    private void selected(HostOperation op, Target target, Outcome outcome) {
        JsonObject result = Results.outcome(outcome, Verification.NATIVE_READBACK);
        result.add("ref", ref(target));
        op.result.complete(result);
    }

    private JsonObject ref(Target target) {
        return trackRefs.ref(window.trackSlot(target.id));
    }

    private void awaitWrites(
            HostOperation op,
            Target target,
            List<WriteEntry> entries,
            Supplier<JsonObject> targetRef,
            Consumer<JsonObject> decorate) {
        scheduler.poll(
                op,
                scheduler.observeUntil(op),
                () -> {
                    if (!target.matches(window)) return true;
                    boolean all = true;
                    for (WriteEntry entry : entries) all &= entry.verified();
                    return all;
                },
                done -> finishWrites(
                        op,
                        target,
                        entries,
                        targetRef,
                        decorate,
                        target.matches(window) ? null : Reason.TARGET_CHANGED));
    }

    private void finishWrites(
            HostOperation op,
            Target target,
            List<WriteEntry> entries,
            Supplier<JsonObject> targetRef,
            Consumer<JsonObject> decorate,
            Reason reason) {
        boolean current = target.matches(window);
        JsonObject result = new JsonObject();
        if (current) result.add("ref", targetRef.get());
        JsonObject fields = new JsonObject();
        for (WriteEntry entry : entries) fields.add(entry.key, entry.toResultField(current));
        stamp(result, fields, current ? reason : null);
        result.add("fields", fields);
        decorate.accept(result);
        if (target.displayWrite.size() > 0) result.add("displayWrite", target.displayWrite);
        op.result.complete(result);
    }

    /** One written field: its outcome and, when it is not a success, why. */
    private static JsonObject writeField(
            JsonElement requested,
            JsonElement observed,
            boolean current,
            Long before,
            long sequence,
            boolean matched,
            boolean solved) {
        if (!current) return Results.unknownField(requested, observed, Reason.TARGET_CHANGED);
        if (before == null) return Results.notAppliedField(requested, observed, Reason.NOT_REACHED);
        if (!matched)
            return Results.unknownField(
                    requested,
                    observed,
                    before != -1 && sequence <= before ? Reason.NOT_OBSERVED : Reason.READBACK_MISMATCH);
        return Results.field(
                requested,
                observed,
                before == -1 && !solved ? Outcome.ALREADY_MATCHED : Outcome.APPLIED,
                null,
                Verification.API_READBACK);
    }

    /** The result's outcome is its worst field's; {@code reason} (a failure that stopped the writes) outranks the fields'. */
    private static void stamp(JsonObject result, JsonObject fields, Reason reason) {
        Outcome worst = Outcome.ALREADY_MATCHED;
        String why = null;
        for (Map.Entry<String, JsonElement> entry : fields.entrySet()) {
            JsonObject field = entry.getValue().getAsJsonObject();
            Outcome outcome = Results.outcomeOf(field);
            if (outcome.compareTo(worst) > 0 && field.has("reason"))
                why = field.get("reason").getAsString();
            worst = worst.worst(outcome);
        }
        Results.stamp(result, worst, fields.asMap().values());
        if (!worst.succeeded()) result.addProperty("reason", reason != null ? reason.wire() : why);
    }

    /** Compact identity row for context.get (null fields when unobserved); never selects. */
    public JsonObject brief(int i) {
        return states[i].brief(trackRefs.ref(i));
    }

    void columns(int slot, JsonObject row) {
        states[slot].columns(trackRefs.ref(slot), row);
    }

    /**
     * Completes a tracks.get result with the refs of the track's MIDI automation lanes, read natively; when the host
     * cannot read them (no binding, no container, an unusable group channel) they are null with why, and the rest of
     * the read stands.
     */
    private void withMidiLanes(HostOperation op, Target target, JsonObject result) {
        AutomationModule.Access access;
        try {
            access = lanes.get(op);
        } catch (RpcException error) {
            if (!error.isBindingUnavailable()) throw error;
            withoutMidiLanes(result, error);
            op.result.complete(result);
            return;
        }
        Track track = target.state.track;
        JsonObject ref = result.getAsJsonObject("ref");
        scheduler.<Runnable>afterNative(
                op,
                access::execute,
                () -> {
                    try {
                        JsonArray refs = new JsonArray();
                        for (String id : access.midiLanes(track, target.id, () -> scheduler.check(op)))
                            refs.add(Refs.parameter(ref, id, null));
                        return () -> result.add("midiLanes", refs);
                    } catch (RpcException error) {
                        if (!error.isBindingUnavailable()) throw error;
                        return () -> withoutMidiLanes(result, error);
                    }
                },
                apply -> {
                    guard(op, target);
                    apply.run();
                    op.result.complete(result);
                });
    }

    private static void withoutMidiLanes(JsonObject result, RpcException error) {
        result.add("midiLanes", JsonNull.INSTANCE);
        result.addProperty("midiLanesUnavailable", error.getMessage());
    }

    private interface FieldAccess {
        long sequence();

        boolean fresh();

        JsonElement value();

        JsonElement raw();

        boolean matches(JsonElement observed, JsonElement expected);

        void write(JsonElement value);
    }

    private static final class WriteEntry {
        final String key;
        final JsonElement requested;
        final FieldAccess access;
        final boolean solved;
        final boolean force;
        Long before;
        boolean quietUnchanged;

        WriteEntry(String key, JsonElement requested, FieldAccess access, boolean solved, boolean force, Long before) {
            this.key = key;
            this.requested = requested;
            this.access = access;
            this.solved = solved;
            this.force = force;
            this.before = before;
        }

        static WriteEntry track(MixState state, MixField field, JsonElement requested, boolean solved) {
            FieldAccess access = new FieldAccess() {
                @Override
                public long sequence() {
                    return state.sequence(field);
                }

                @Override
                public boolean fresh() {
                    return state.fresh(field);
                }

                @Override
                public JsonElement value() {
                    return state.value(field);
                }

                @Override
                public JsonElement raw() {
                    return state.raw(field);
                }

                @Override
                public boolean matches(JsonElement observed, JsonElement expected) {
                    return field.matches(observed, expected);
                }

                @Override
                public void write(JsonElement value) {
                    field.write(state.track, value);
                }
            };
            return new WriteEntry(field.key, requested, access, solved, false, null);
        }

        static WriteEntry send(
                MixState state,
                String prefix,
                Send send,
                SendField field,
                JsonElement requested,
                boolean solved,
                boolean force,
                Long before) {
            FieldAccess access = new FieldAccess() {
                @Override
                public long sequence() {
                    return state.metaSeq(prefix + field.key);
                }

                @Override
                public boolean fresh() {
                    return true;
                }

                @Override
                public JsonElement value() {
                    return state.send(prefix, field.key);
                }

                @Override
                public JsonElement raw() {
                    return state.send(prefix, field.key);
                }

                @Override
                public boolean matches(JsonElement observed, JsonElement expected) {
                    return MixField.matchesValue(observed, expected);
                }

                @Override
                public void write(JsonElement value) {
                    field.write(send, value);
                }
            };
            return new WriteEntry(field.key, requested, access, solved, force, before);
        }

        boolean dispatch(HostOperation op, Runnable guard) {
            guard.run();
            if (!force && access.fresh() && access.matches(access.value(), requested)) {
                before = -1L;
                return false;
            }
            long seq = access.sequence();
            guard.run();
            if (!force && !access.fresh() && access.matches(access.raw(), requested)) quietUnchanged = true;
            before = seq;
            op.markDispatched();
            access.write(requested);
            return true;
        }

        Long effectiveBefore() {
            return before != null && before != -1L && quietUnchanged && access.sequence() <= before
                    ? Long.valueOf(-1L)
                    : before;
        }

        JsonElement observed(Long effective) {
            return effective != null && effective == -1L ? access.raw() : access.value();
        }

        boolean verified() {
            Long effective = effectiveBefore();
            return effective != null
                    && (effective == -1L || access.sequence() > effective)
                    && access.matches(observed(effective), requested);
        }

        JsonObject toResultField(boolean current) {
            Long effective = effectiveBefore();
            return writeField(
                    requested,
                    current ? observed(effective) : JsonNull.INSTANCE,
                    current,
                    effective,
                    access.sequence(),
                    current && verified(),
                    solved);
        }
    }

    /** A resolved track: its UUID on one observed bank proxy generation, and what a request wrote while solving. */
    static final class Target {
        final String id;
        private final MixState state;
        private final long generation;
        final JsonObject displayWrite = new JsonObject();
        final Set<String> solved = new HashSet<>();

        Target(String id, MixState state) {
            this.id = id;
            this.state = state;
            generation = state.generation();
        }

        boolean matches(TrackWindow window) {
            return generation == state.generation() && state.sourceMatches() && window.trackMatches(id, state.track);
        }
    }
}
