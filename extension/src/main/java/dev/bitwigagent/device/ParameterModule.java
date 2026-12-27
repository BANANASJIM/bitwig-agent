package dev.bitwigagent.device;

import static dev.bitwigagent.core.HostLimits.*;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.DisplayScale;
import dev.bitwigagent.core.DisplaySolver;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.StepGrid;
import dev.bitwigagent.core.ValueInput;
import dev.bitwigagent.core.ValueMatch;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.RequestSnapshot;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import java.text.Normalizer;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import java.util.function.BiConsumer;
import java.util.function.Consumer;
import java.util.function.Function;

/**
 * parameters.list and parameters.set: one parameter of a device by its ref. Direct parameters of a root device are
 * observed through its proxy and every callback is taken, also while the slot has no device: the host reports to the
 * proxy only what differs from what it reported last, so the last reported ids, names and values are the current ones
 * of whatever device is in the slot. Those of a device inside a chain are listed natively through {@link NativeChains},
 * and so are a root plug-in's values, whose new value the proxy never reports. Every device parameter is written and
 * read back natively where the host has native access; elsewhere a root built-in device's parameter is written through
 * its proxy. A Remote Control and a modulator control are written by their own modules.
 */
public final class ParameterModule implements HostModule, ParameterResolver.DirectParameters {
    static final Set<String> METHODS = Set.of("parameters.list", "parameters.set");
    private static final int DISPLAY_CHARS = 64;
    /** How long the host gets to report a parameter's display text once it is observed. */
    private static final long DISPLAY_WAIT_NANOS = java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(300);

    private final Scheduler scheduler;
    private final DeviceSources sources;
    private final TransportSafety transportSafety;
    private final RemoteModule remotes;
    private final ModulatorEditModule modulators;
    private final ParameterResolver resolver;
    private final NativeChains chains;
    private final Map<DeviceSources.Source, ParameterSource> parameterSources = new IdentityHashMap<>();
    private long valueSequence, displaySequence;

    public ParameterModule(
            Scheduler scheduler,
            DeviceSources sources,
            NativeChains chains,
            TrackRefs trackRefs,
            TrackWindow window,
            TransportSafety transportSafety,
            RemoteModule remotes,
            ModulatorEditModule modulators) {
        this.scheduler = scheduler;
        this.sources = sources;
        this.chains = chains;
        this.transportSafety = transportSafety;
        this.remotes = remotes;
        this.modulators = modulators;
        resolver = new ParameterResolver(sources, trackRefs, window, this, remotes);
        for (DeviceSources.Source identity : sources.all) {
            ParameterSource source = new ParameterSource(identity);
            parameterSources.put(identity, source);
            identity.device.addDirectParameterIdObserver(ids -> onParameterIds(source, (String[]) ids));
            identity.device.addDirectParameterNameObserver(256, (id, name) -> {
                source.identity.directObserved();
                source.parameter(id).name = name;
            });
            identity.device.addDirectParameterNormalizedValueObserver((id, value) -> {
                source.identity.directObserved();
                ParameterState parameter = source.parameter(id);
                parameter.value = Double.isFinite(value) ? value : null;
                parameter.sequence = ++valueSequence;
            });
            // Observes no parameter until a request asks for one, so it costs nothing while idle.
            source.displays = identity.device.addDirectParameterValueDisplayObserver(DISPLAY_CHARS, (id, text) -> {
                source.identity.directObserved();
                ParameterState parameter = source.parameter(id);
                parameter.display = text;
                parameter.displaySequence = ++displaySequence;
                parameter.displayCallbacks++;
            });
        }
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    /** What the schema cannot state: a host parameter takes a normalized number or a display, never a label; true/false only reaches a boolean parameter, which the write finds out. */
    @Override
    public void validate(String method, JsonObject params) {
        if (!method.equals("parameters.set")) return;
        ValueInput input = ValueInput.parse("value", params.get("value"));
        if (ParameterRefs.MODULATOR.equals(ParameterRefs.owner(params.getAsJsonObject("target")))) return;
        if (input.form == ValueInput.Form.LABEL)
            throw Errors.invalid(
                    "{label} is only for a modulator control's options; write a device option parameter's label"
                            + " as {display}.");
        if (input.form == ValueInput.Form.BARE && !input.bare.isBoolean()) input.normalized("value");
        JsonObject expect = params.has("expect") ? params.getAsJsonObject("expect") : null;
        if (expect != null && expect.get("value").getAsJsonPrimitive().isBoolean())
            throw Errors.invalid("expect.value must be a number from 0 to 1.");
    }

    @Override
    public void dispatch(HostOperation request, String method, JsonObject params) {
        if (method.equals("parameters.list")) list(request, params.getAsJsonObject("target"));
        else set(request, params);
    }

    @Override
    public Set<String> ids(DeviceSources.Source device) {
        ParameterSource source = parameterSources.get(device);
        return source.idsObserved ? Collections.unmodifiableSet(source.parameterIds) : null;
    }

    @Override
    public String name(DeviceSources.Source device, String id) {
        ParameterSource source = parameterSources.get(device);
        ParameterState parameter = source.parameters == null ? null : source.parameters.get(id);
        return parameter == null || parameter.name.isEmpty() ? null : parameter.name;
    }

    // ---------------------------------------------------------------- list

    private void list(HostOperation op, JsonObject parentRef) {
        if (NativeChains.nested(parentRef)) {
            nestedList(op, parentRef);
            return;
        }
        DeviceSources.Source device = sources.device(parentRef, false);
        ParameterSource source = parameterSources.get(device);
        RequestSnapshot snapshot = RequestSnapshot.of(device);
        scheduler.await(op, () -> device.directReady() && source.idsObserved, () -> {
            snapshot.require(op);
            gatherDisplays(op, device, source, snapshot);
        });
    }

    /** Asks the host for the display text of every parameter while the list is built, then stops asking. */
    private void gatherDisplays(
            HostOperation op, DeviceSources.Source device, ParameterSource source, RequestSnapshot snapshot) {
        String[] ids = source.parameterIds.toArray(new String[0]);
        if (ids.length == 0) {
            finish(op, device, listing(device, source, -1));
            return;
        }
        if (source.displayOwner != null) {
            scheduler.poll(op, scheduler.observeUntil(op), () -> source.displayOwner == null, free -> {
                snapshot.require(op);
                if (free) gatherDisplays(op, device, source, snapshot);
                else {
                    JsonObject listed = listing(device, source, -1);
                    listed.addProperty("displayUnavailable", "claimed");
                    finish(op, device, listed);
                }
            });
            return;
        }
        long mark = displaySequence;
        claimDisplays(op, source);
        source.displays.setObservedParameterIds(ids);
        scheduler.poll(
                op,
                Scheduler.earlier(scheduler.observeUntil(op), scheduler.now() + DISPLAY_WAIT_NANOS),
                () -> {
                    snapshot.require(op);
                    for (String id : ids) if (source.parameter(id).displaySequence <= mark) return false;
                    return true;
                },
                complete -> {
                    JsonObject listed = listing(device, source, mark);
                    releaseDisplays(op, source);
                    finish(op, device, listed);
                });
    }

    /**
     * Completes a listing. A plug-in's values are read natively first, because the proxy never reports a plug-in
     * parameter's new value (its display it does); where the host has native access every row also gets the option
     * labels of an option parameter, which the proxy does not report. Without native access a built-in device's rows
     * have no option labels and the result says so.
     */
    private void finish(HostOperation op, DeviceSources.Source device, JsonObject listed) {
        boolean plugin = device.plugin();
        if (!plugin && !chains.bound(op)) {
            listed.addProperty("optionsNote", OPTIONS_UNAVAILABLE);
            op.result.complete(listed);
            return;
        }
        JsonObject deviceRef = listed.getAsJsonObject("target");
        chains.run(op, deviceRef, walk -> {
            Object root = walk.owner(deviceRef);
            for (JsonElement element : listed.getAsJsonArray("parameters")) {
                JsonObject row = element.getAsJsonObject();
                Object parameter = walk.a.parameter(
                        root, row.getAsJsonObject("ref").get("id").getAsString());
                if (plugin) {
                    Double value = parameter == null ? null : finite(walk.a.value(parameter));
                    row.getAsJsonObject("value")
                            .add("value", value == null ? JsonNull.INSTANCE : new JsonPrimitive(value));
                }
                if (parameter != null) addOptions(row, walk, parameter);
            }
            return listed;
        });
    }

    private static final String OPTIONS_UNAVAILABLE =
            "Option labels are read natively; this host has no native access, so none are listed.";

    /** An option parameter's labels in the host's order, as {display} takes them; none for a parameter without options. */
    private static void addOptions(JsonObject row, NativeChains.Walk walk, Object parameter) {
        List<Map.Entry<String, Double>> options = walk.a.options(parameter);
        if (options == null) return;
        JsonArray labels = new JsonArray();
        for (Map.Entry<String, Double> option : options) labels.add(option.getKey());
        row.add("options", labels);
    }

    private void claimDisplays(HostOperation op, ParameterSource source) {
        source.displayOwner = op;
        op.result.whenComplete((result, error) -> {
            if (source.displayOwner == op) scheduler.post(() -> releaseDisplays(op, source), 0);
        });
    }

    private static void releaseDisplays(HostOperation op, ParameterSource source) {
        if (source.displayOwner != op) return;
        source.displayOwner = null;
        source.displays.setObservedParameterIds(null);
    }

    /** The rows; a display is shown only when it was reported after {@code mark} (none when mark is negative). */
    private JsonObject listing(DeviceSources.Source device, ParameterSource source, long mark) {
        JsonObject deviceRef = device.ref();
        JsonArray rows = new JsonArray();
        JsonArray silent = new JsonArray();
        for (String id : source.parameterIds) {
            ParameterState parameter = source.parameter(id);
            JsonObject item = new JsonObject();
            item.add("ref", Refs.parameter(deviceRef, id, parameter.name.isEmpty() ? null : parameter.name));
            item.addProperty("name", parameter.name);
            boolean shown = mark >= 0 && parameter.displaySequence > mark;
            if (mark >= 0 && !shown) silent.add(id);
            item.add("value", unit(parameter.value, shown ? parameter.display : null));
            rows.add(item);
        }
        JsonObject result = new JsonObject();
        result.add("target", deviceRef);
        result.add("parameters", rows);
        result.addProperty("scope", "host_exposed_direct_parameters");
        if (silent.size() > 0) {
            result.addProperty("displayUnavailable", "not_reported");
            result.add("displayUnavailableRows", silent);
        }
        return result;
    }

    private static JsonObject unit(Double value, String display) {
        return Results.unit(value == null ? null : new JsonPrimitive(value), display, null);
    }

    // ---------------------------------------------------------------- set

    private void set(HostOperation op, JsonObject params) {
        JsonObject target = params.getAsJsonObject("target");
        ValueInput input = ValueInput.parse("value", params.get("value"));
        JsonObject expect = params.has("expect") ? params.getAsJsonObject("expect") : null;
        String owner = ParameterRefs.owner(target);
        if (!List.of(ParameterRefs.DEVICE, ParameterRefs.REMOTE_PAGE, ParameterRefs.MODULATOR)
                .contains(owner))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "parameters.set does not take a parameter owned by a " + owner + ".",
                    owner.equals(ParameterRefs.TRACK) ? "tracks.set" : "grid.apply");
        ParameterResolver.Resolved resolved = resolver.resolve(target);
        if (resolved instanceof ParameterResolver.Remote)
            remotes.setControl(op, (ParameterResolver.Remote) resolved, target, input, expect);
        else if (resolved instanceof ParameterResolver.ModuleParameter)
            modulators.setParameter(op, (ParameterResolver.ModuleParameter) resolved, target, input, expect);
        else if (resolved instanceof ParameterResolver.Direct && ((ParameterResolver.Direct) resolved).device.plugin())
            pluginSet(op, parameterSources.get(((ParameterResolver.Direct) resolved).device), target, input, expect);
        else if (resolved instanceof ParameterResolver.Direct && !chains.bound(op))
            publicSet(op, (ParameterResolver.Direct) resolved, target, input, expect);
        else nativeSet(op, target, input, expect);
    }

    /**
     * A built-in device's parameter, at the root or inside a chain: written and read back natively in one
     * document-thread pass, where the value and the display text follow the write at once.
     */
    private void nativeSet(HostOperation op, JsonObject ref, ValueInput input, JsonObject expect) {
        JsonObject owner = ref.getAsJsonObject("owner");
        if (input.form == ValueInput.Form.DISPLAY) {
            nativeDisplaySet(op, ref, owner, input.text, expect);
            return;
        }
        chains.run(op, owner, walk -> write(walk, ref, bare(walk, ref, input), input.bare, expect, true));
    }

    /**
     * A display write on a native built-in parameter: checks option labels first on the document thread so numeric
     * option labels ("2x", "12 dB", "1:2", "4") write directly in one pass (even from "Off" or while playing), falling
     * back to {@link DisplaySolver} against the already-bound parameter and root ticket only when no option matches and
     * the text parses as a quantity.
     */
    private void nativeDisplaySet(HostOperation op, JsonObject ref, JsonObject owner, String text, JsonObject expect) {
        DeviceSources.RootReadTicket ticket = sources.rootRead(sources.device(NativeChains.rootDevice(owner), false));
        chains.async(
                op,
                owner,
                walk -> {
                    Object parameter = walk.parameter(ref);
                    List<Map.Entry<String, Double>> options = walk.a.options(parameter);
                    DisplayScale.Quantity wanted = DisplayScale.quantity(text);
                    if (options != null) {
                        Double value = option(options, text, wanted != null);
                        if (value != null) {
                            JsonObject result = write(walk, ref, value, display(text), expect, true);
                            scheduler.schedule(
                                    op,
                                    () -> {
                                        if (!op.dispatched()) sources.guardRootRead(ticket);
                                        op.result.complete(result);
                                    },
                                    0);
                            return;
                        }
                    } else if (wanted == null) {
                        throw DisplaySolver.unsupportedUnit(
                                unparsed(text),
                                new JsonPrimitive(walk.a.value(parameter)),
                                walk.a.display(parameter) == null
                                        ? null
                                        : new JsonPrimitive(walk.a.display(parameter)));
                    }
                    StepGrid grid = walk.a.steps(parameter);
                    double initialValue = walk.a.value(parameter);
                    AtomicReference<Runnable> guard = new AtomicReference<>(() -> {});
                    NativeParameterPort port = new NativeParameterPort(
                            chains,
                            scheduler,
                            op,
                            owner,
                            w -> w.parameter(ref),
                            () -> guard.get().run());
                    port.bind(walk);
                    scheduler.schedule(
                            op,
                            () -> {
                                sources.guardRootRead(ticket);
                                Runnable safety = transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED);
                                guard.set(() -> {
                                    safety.run();
                                    sources.guardRootRead(ticket);
                                });
                                requireExpected(
                                        expect,
                                        initialValue,
                                        grid == null ? ValueMatch.NORMALIZED : ValueMatch.raw(StepGrid.EPSILON));
                                startSolve(op, ref, text, wanted, port, () -> {});
                            },
                            0);
                },
                op::fail);
    }

    /**
     * A plug-in's parameter: its value is written and read back natively, since Bitwig's API never reports a plug-in
     * parameter's new value; its display text is the one the API reports when asked afresh after the write, since the
     * native one follows only later and the API pushes no new text for a native write while the parameter is observed
     * (6.1.10: it kept "0.00 dB" after a write that a fresh listing showed as "-24.03 dB").
     */
    private void pluginSet(
            HostOperation op, ParameterSource source, JsonObject ref, ValueInput input, JsonObject expect) {
        JsonObject owner = ref.getAsJsonObject("owner");
        ParameterState shown = source.parameter(ref.get("id").getAsString());
        observeDisplay(op, source, shown, reported -> {
            if (input.form == ValueInput.Form.DISPLAY) {
                if (!reported) {
                    releaseDisplays(op, source);
                    throw Errors.notApplied(Reason.NOT_READY, "The host did not report this parameter's display.");
                }
                long[] sent = {shown.displayCallbacks};
                solve(
                        op,
                        ref,
                        input.text,
                        expect,
                        false,
                        () -> releaseDisplays(op, source),
                        safety ->
                                new NativeParameterPort(
                                        chains, scheduler, op, owner, walk -> walk.parameter(ref), safety) {
                                    @Override
                                    public JsonElement display() {
                                        return new JsonPrimitive(shown.display);
                                    }

                                    private volatile long followed, settled, writes;

                                    @Override
                                    public long displaySeq() {
                                        return followed;
                                    }

                                    @Override
                                    public long displaySettledSeq() {
                                        return settled;
                                    }

                                    @Override
                                    public boolean asyncDisplay() {
                                        return true;
                                    }

                                    @Override
                                    void written() {
                                        long write = ++writes;
                                        scheduler.schedule(
                                                op,
                                                () -> awaitPluginDisplay(
                                                        op, source, shown, sent, (changed, unchanged) -> {
                                                            if (write != writes) return;
                                                            if (changed) followed++;
                                                            else if (unchanged) settled++;
                                                        }),
                                                0);
                                    }
                                });
                return;
            }
            chains.async(
                    op,
                    owner,
                    walk -> {
                        JsonObject result = write(walk, ref, bare(walk, ref, input), input.bare, expect, false);
                        scheduler.schedule(op, () -> withDisplay(op, source, shown, reported, result), 0);
                    },
                    op::fail);
        });
    }

    /** Has the host report one parameter's display text while the request runs; {@code then} learns whether it did. */
    private void observeDisplay(
            HostOperation op, ParameterSource source, ParameterState parameter, Consumer<Boolean> then) {
        if (source.displayOwner != null)
            throw Errors.notApplied(Reason.BUSY, "Another request is reading this device's display texts.");
        long mark = displaySequence;
        claimDisplays(op, source);
        source.displays.setObservedParameterIds(new String[] {parameter.id});
        scheduler.poll(
                op,
                Scheduler.earlier(scheduler.observeUntil(op), scheduler.now() + DISPLAY_WAIT_NANOS),
                () -> parameter.displaySequence > mark,
                then::accept);
    }

    private void withDisplay(
            HostOperation op, ParameterSource source, ParameterState shown, boolean reported, JsonObject result) {
        if (result.get("outcome").getAsString().equals(Outcome.ALREADY_MATCHED.wire())) {
            if (reported) observed(result).addProperty("display", shown.display);
            releaseDisplays(op, source);
            op.result.complete(result);
            return;
        }
        awaitPluginDisplay(op, source, shown, null, (changed, unchanged) -> {
            JsonObject observed = observed(result);
            if (reported) observed.addProperty("display", shown.display);
            if (reported && !changed) observed.addProperty("displayStale", true);
            releaseDisplays(op, source);
            op.result.complete(result);
        });
    }

    /**
     * Waits for the display text that follows a native write to a plug-in. The API pushes none while the parameter is
     * observed, and a fresh observation right after the write may still report the text before it (6.1.10), so the
     * parameter is observed afresh on each poll, and a text counts as the write's once two reports in a row show the
     * same text other than the one before (a late report of an earlier value is followed by a different one).
     * {@code then} receives {@code (changed, settledUnchanged)}: {@code changed} is true when the text changed and
     * held; {@code settledUnchanged} is true only when the wait expired after receiving at least two fresh post-write
     * callbacks (beyond any re-observations already in flight from preceding probes, with one near the end of the wait)
     * that stayed equal to {@code before}.
     */
    private void awaitPluginDisplay(
            HostOperation op,
            ParameterSource source,
            ParameterState shown,
            long[] sent,
            BiConsumer<Boolean, Boolean> then) {
        String before = shown.display;
        long[] seen = {shown.displayCallbacks};
        long preWrite = sent == null ? shown.displayCallbacks : Math.max(shown.displayCallbacks, sent[0]);
        long[] postWrite = {0};
        long[] lastFreshAt = {Long.MIN_VALUE};
        String[] last = {before};
        long until = Scheduler.earlier(scheduler.observeUntil(op), scheduler.now() + DISPLAY_WAIT_NANOS);
        scheduler.poll(
                op,
                until,
                () -> {
                    if (shown.displayCallbacks > seen[0]) {
                        long received = shown.displayCallbacks;
                        seen[0] = received;
                        if (!shown.display.equals(before) && shown.display.equals(last[0])) return true;
                        last[0] = shown.display;
                        if (received > preWrite) {
                            postWrite[0] = received - preWrite;
                            lastFreshAt[0] = scheduler.now();
                        }
                    }
                    source.displays.setObservedParameterIds(null);
                    if (sent != null) sent[0]++;
                    source.displays.setObservedParameterIds(new String[] {shown.id});
                    return false;
                },
                changed -> {
                    boolean settledUnchanged = !changed
                            && postWrite[0] >= 2
                            && lastFreshAt[0] != Long.MIN_VALUE
                            && scheduler.now() - lastFreshAt[0] <= 2 * TimeUnit.MILLISECONDS.toNanos(Scheduler.POLL_MS)
                            && Objects.equals(shown.display, before);
                    then.accept(changed, settledUnchanged);
                });
    }

    private static final String BOOLEAN_NEEDS_NATIVE =
            "true/false is only written natively, where the host says the parameter is on/off; write 0 or 1.";

    /**
     * The normalized value to write: the number given, or for true/false the 1 or 0 of an on/off parameter (the host
     * reports which parameters are); any other parameter takes a number, as one it reads.
     */
    private static double bare(NativeChains.Walk walk, JsonObject ref, ValueInput input) {
        if (!input.bare.isBoolean()) return input.normalized("value");
        if (!walk.a.isBoolean(walk.parameter(ref)))
            throw Errors.invalid(
                    "This parameter is not an on/off parameter: write the number it reads (0 to 1), not true/false.");
        return input.bare.getAsBoolean() ? 1 : 0;
    }

    /** Compare, write and read back in one document-thread pass, with the display text when it follows the write. */
    private static JsonObject write(
            NativeChains.Walk walk,
            JsonObject ref,
            double requested,
            JsonElement asked,
            JsonObject expect,
            boolean display) {
        Object parameter = walk.parameter(ref);
        StepGrid grid = walk.a.steps(parameter);
        double applied = grid == null ? step(requested) : grid.nearest(requested);
        Double snapped = grid != null && Math.abs(applied - requested) > StepGrid.EPSILON ? applied : null;
        double before = walk.a.value(parameter);
        requireExpected(expect, before, grid == null ? ValueMatch.NORMALIZED : ValueMatch.raw(StepGrid.EPSILON));
        if (holds(grid, before, applied))
            return result(
                    ref,
                    asked,
                    before,
                    display ? walk.a.display(parameter) : null,
                    Outcome.ALREADY_MATCHED,
                    null,
                    Verification.NATIVE_READBACK,
                    snapped);
        if (!walk.a.writable(parameter))
            throw Errors.notApplied(Reason.INVALID_TARGET, "The host does not let this parameter be written now.");
        walk.dispatch();
        walk.a.write(parameter, applied);
        double seen = walk.a.value(parameter);
        boolean ok = holds(grid, seen, applied);
        JsonObject result = result(
                ref,
                asked,
                seen,
                display ? walk.a.display(parameter) : null,
                ok ? Outcome.APPLIED : Outcome.UNKNOWN,
                ok ? null : Reason.READBACK_MISMATCH,
                Verification.NATIVE_READBACK,
                snapped);
        if (ok) walk.a.provenance(result);
        return result;
    }

    /**
     * {display: "Low-cut 4ᴾ"} on an option parameter: the value of the option with that label, as the host lists it, or
     * else of the one option it matches ignoring case, spacing and compatibility forms (NFKC: "Low-cut 4P"). Returns
     * null only when {@code fallback} is true and no option matches; otherwise a missing or ambiguous match is
     * {@code unsupported_unit}.
     */
    private static Double option(List<Map.Entry<String, Double>> options, String text, boolean fallback) {
        List<Double> hits = matches(options, text, false);
        if (hits.isEmpty()) hits = matches(options, text, true);
        if (hits.size() == 1) return hits.get(0);
        if (hits.isEmpty() && fallback) return null;
        List<String> labels = new ArrayList<>();
        for (Map.Entry<String, Double> entry : options) labels.add(entry.getKey());
        throw Errors.notApplied(
                Reason.UNSUPPORTED_UNIT,
                (hits.isEmpty() ? "No option is labelled \"" : "Several options match \"") + text
                        + "\"; the options are " + labels + ".");
    }

    /** The values of the options whose label is the text, exactly or folded. */
    private static List<Double> matches(List<Map.Entry<String, Double>> options, String text, boolean folded) {
        List<Double> hits = new ArrayList<>();
        for (Map.Entry<String, Double> entry : options)
            if (folded
                    ? fold(entry.getKey()).equals(fold(text))
                    : entry.getKey().equals(text)) hits.add(entry.getValue());
        return hits;
    }

    private static String fold(String text) {
        return Normalizer.normalize(text, Normalizer.Form.NFKC)
                .trim()
                .replaceAll("\\s+", " ")
                .toLowerCase(Locale.ROOT);
    }

    private static JsonObject display(String text) {
        JsonObject asked = new JsonObject();
        asked.addProperty("display", text);
        return asked;
    }

    /** The value as the host stores it: the nearest of its fixed steps. */
    private static double step(double requested) {
        return Math.round(requested * (RESOLUTION - 1)) / (double) (RESOLUTION - 1);
    }

    private static void requireExpected(JsonObject expect, double value) {
        requireExpected(expect, value, ValueMatch.NORMALIZED);
    }

    private static void requireExpected(JsonObject expect, double value, ValueMatch rule) {
        if (expect == null) return;
        JsonObject observed = new JsonObject();
        observed.addProperty("value", value);
        ValueMatch.requireExpected(expect, observed, Map.of("value", rule));
    }

    /** Whether {@code value} is the written one: the same step where the steps are known, else within one host step. */
    private static boolean holds(StepGrid grid, double value, double applied) {
        if (grid == null) return Math.abs(value - applied) <= TOLERANCE;
        return Double.isFinite(value) && grid.nearest(value) == applied;
    }

    // ---------------------------------------------------------------- display writes

    /**
     * {display: "800 Hz"}: the host has no display-to-value setter, so the value is found by bisection against the
     * display text the host reports, each probe a native write and read-back. Only a numeric display in the unit the
     * parameter shows (or a plain number where it shows one) is solved, and only while the transport is stopped,
     * because every probe is a real write that may be heard.
     */
    private void solve(
            HostOperation op,
            JsonObject ref,
            String text,
            JsonObject expect,
            boolean stepped,
            Runnable release,
            Function<Runnable, NativeParameterPort> ports) {
        DisplayScale.Quantity wanted = DisplayScale.quantity(text);
        Runnable safety;
        try {
            safety = transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED);
        } catch (RuntimeException error) {
            release.run();
            throw error;
        }
        NativeParameterPort port = ports.apply(safety);
        chains.async(
                op,
                ref.getAsJsonObject("owner"),
                walk -> {
                    StepGrid grid = stepped ? walk.a.steps(walk.parameter(ref)) : null;
                    requireExpected(
                            expect,
                            walk.a.value(port.bind(walk)),
                            grid == null ? ValueMatch.NORMALIZED : ValueMatch.raw(StepGrid.EPSILON));
                    if (wanted == null)
                        throw DisplaySolver.unsupportedUnit(unparsed(text), port.value(), port.display());
                    scheduler.schedule(op, () -> startSolve(op, ref, text, wanted, port, release), 0);
                },
                error -> {
                    release.run();
                    op.fail(error);
                });
    }

    private void startSolve(
            HostOperation op,
            JsonObject ref,
            String text,
            DisplayScale.Quantity wanted,
            NativeParameterPort port,
            Runnable release) {
        new DisplaySolver(scheduler, op, port, wanted, outcome -> {
                    String observedDisplay = observedDisplay(port, outcome);
                    release.run();
                    finishSolve(
                            op,
                            ref,
                            text,
                            wanted,
                            port.observed(),
                            observedDisplay,
                            outcome,
                            Verification.NATIVE_READBACK,
                            port::provenance);
                })
                .start();
    }

    private static String unparsed(String text) {
        return "A display write takes a number and its unit (\"800 Hz\", \"-6 dB\"), a plain number where the parameter"
                + " shows one (\"-4.00\") or a ratio (\"1:4\"), not \"" + text + "\"";
    }

    /**
     * The display text matching the parameter's current value after a solve: {@code solved.observedDisplay} on success,
     * the port's actual current display on a synchronous or non-dispatched failure, and null when an async display has
     * not followed the restore (leaving {@code solved.observedDisplay} on {@code displayWrite} only).
     */
    private static String observedDisplay(DisplaySolver.Port port, DisplaySolver.Result solved) {
        if (solved.ok) return solved.observedDisplay;
        if (solved.dispatched && port.asyncDisplay()) return null;
        JsonElement display = port.display();
        return display == null || display.isJsonNull() ? null : display.getAsString();
    }

    private static void finishSolve(
            HostOperation op,
            JsonObject ref,
            String text,
            DisplayScale.Quantity wanted,
            Double value,
            String observedDisplay,
            DisplaySolver.Result solved,
            Verification how,
            Consumer<JsonObject> provenance) {
        JsonObject asked = display(text);
        Outcome outcome = solved.ok
                ? solved.dispatched ? Outcome.APPLIED : Outcome.ALREADY_MATCHED
                : !solved.dispatched || solved.restored ? Outcome.NOT_APPLIED : Outcome.UNKNOWN;
        JsonObject result = result(ref, asked, value, observedDisplay, outcome, solved.ok ? null : solved.reason, how);
        if (outcome == Outcome.APPLIED) provenance.accept(result);
        if (solved.failure != null) result.addProperty("failure", solved.failure);
        if (solved.approximate) {
            result.addProperty("approximate", true);
            result.addProperty("displayPrecision", solved.precision);
        }
        result.add("displayWrite", solved.json(text, wanted.value));
        op.result.complete(result);
    }

    // ---------------------------------------------------------------- public API writes

    /**
     * A root built-in device's parameter on a host without native access: written through the device proxy and
     * verified by its own later value callback, then given the display text the API reports for the value.
     */
    private void publicSet(
            HostOperation op, ParameterResolver.Direct target, JsonObject ref, ValueInput input, JsonObject expect) {
        ParameterSource source = parameterSources.get(target.device);
        ParameterState parameter = source.parameters == null ? null : source.parameters.get(target.id);
        if (parameter == null || parameter.value == null)
            throw Errors.notApplied(Reason.NOT_READY, "Parameter has no readable value.");
        RequestSnapshot snapshot = target.snapshot();
        requireExpected(expect, parameter.value);
        if (input.form == ValueInput.Form.DISPLAY) {
            publicSolve(op, target, ref, input.text, snapshot, source, parameter);
            return;
        }
        if (input.bare.isBoolean()) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, BOOLEAN_NEEDS_NATIVE);
        double applied = step(input.normalized("value"));
        if (Math.abs(parameter.value - applied) <= TOLERANCE) {
            withPublicDisplay(
                    op,
                    source,
                    parameter,
                    result(
                            ref,
                            input.bare,
                            parameter.value,
                            null,
                            Outcome.ALREADY_MATCHED,
                            null,
                            Verification.API_READBACK));
            return;
        }
        long before = parameter.sequence;
        scheduler.check(op);
        snapshot.require(op);
        op.markDispatched();
        write(target, applied);
        scheduler.poll(
                op,
                scheduler.observeUntil(op),
                () -> {
                    snapshot.require(op);
                    Double seen = observedAfter(parameter, before);
                    return seen != null && Math.abs(seen - applied) <= TOLERANCE;
                },
                observed -> {
                    snapshot.require(op);
                    Double seen = observedAfter(parameter, before);
                    JsonObject result = result(
                            ref,
                            input.bare,
                            seen,
                            null,
                            observed ? Outcome.APPLIED : Outcome.UNKNOWN,
                            observed ? null : seen != null ? Reason.READBACK_MISMATCH : Reason.NOT_OBSERVED,
                            Verification.API_READBACK);
                    if (seen == null) op.result.complete(result);
                    else withPublicDisplay(op, source, parameter, result);
                });
    }

    /**
     * Completes a proxy write with the display text the host reports for the value it now holds, asked for once the
     * value is observed; without it (another request reads this device's texts, or none came) the result has none.
     */
    private void withPublicDisplay(
            HostOperation op, ParameterSource source, ParameterState parameter, JsonObject result) {
        if (source.displayOwner != null) {
            op.result.complete(result);
            return;
        }
        long mark = displaySequence;
        claimDisplays(op, source);
        source.displays.setObservedParameterIds(new String[] {parameter.id});
        scheduler.poll(
                op,
                Scheduler.earlier(scheduler.observeUntil(op), scheduler.now() + DISPLAY_WAIT_NANOS),
                () -> parameter.displaySequence > mark,
                reported -> {
                    if (reported) observed(result).addProperty("display", parameter.display);
                    releaseDisplays(op, source);
                    op.result.complete(result);
                });
    }

    private static void write(ParameterResolver.Direct target, double normalized) {
        target.device.device.setDirectParameterValueNormalized(
                target.id, Math.round(normalized * (RESOLUTION - 1)), RESOLUTION);
    }

    /** The parameter's value if its observer fired after {@code before}; null while that has not happened. */
    private static Double observedAfter(ParameterState parameter, long before) {
        return parameter.sequence > before && parameter.value != null ? parameter.value : null;
    }

    /** The same display solve on the proxy's value and display callbacks, each probe a proxy write. */
    private void publicSolve(
            HostOperation op,
            ParameterResolver.Direct target,
            JsonObject ref,
            String text,
            RequestSnapshot snapshot,
            ParameterSource source,
            ParameterState parameter) {
        DisplayScale.Quantity wanted = DisplayScale.quantity(text);
        if (wanted == null)
            throw DisplaySolver.unsupportedUnit(
                    unparsed(text),
                    new JsonPrimitive(parameter.value),
                    parameter.display == null ? null : new JsonPrimitive(parameter.display));
        Runnable safety = transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED);
        observeDisplay(op, source, parameter, shown -> {
            if (!shown) {
                releaseDisplays(op, source);
                throw Errors.notApplied(Reason.NOT_READY, "The host did not report this parameter's display.");
            }
            DisplaySolver.Port port = new DisplaySolver.Port() {
                @Override
                public long valueSeq() {
                    return parameter.sequence;
                }

                @Override
                public JsonElement value() {
                    return parameter.value == null ? JsonNull.INSTANCE : new JsonPrimitive(parameter.value);
                }

                @Override
                public JsonElement display() {
                    return new JsonPrimitive(parameter.display);
                }

                @Override
                public long displaySeq() {
                    return parameter.displaySequence;
                }

                @Override
                public boolean asyncDisplay() {
                    return true;
                }

                @Override
                public void write(double x) {
                    ParameterModule.write(target, x);
                }

                @Override
                public void guard() {
                    safety.run();
                    scheduler.check(op);
                    snapshot.require(op);
                }
            };
            new DisplaySolver(scheduler, op, port, wanted, outcome -> {
                        String observedDisplay = observedDisplay(port, outcome);
                        releaseDisplays(op, source);
                        finishSolve(
                                op,
                                ref,
                                text,
                                wanted,
                                parameter.value,
                                observedDisplay,
                                outcome,
                                Verification.API_READBACK,
                                r -> {});
                    })
                    .start();
        });
    }

    // ---------------------------------------------------------------- devices inside chains

    /** Every direct parameter of a device inside a chain, with value and display, read natively in one pass. */
    private void nestedList(HostOperation op, JsonObject parentRef) {
        chains.run(op, parentRef, walk -> {
            NativeChains.Device device = walk.device(parentRef, false);
            JsonArray rows = new JsonArray();
            for (String id : walk.a.parameterIds(device.device)) {
                Object parameter = walk.a.parameter(device.device, id);
                if (parameter == null) continue;
                String name = walk.a.parameterName(parameter);
                JsonObject item = new JsonObject();
                item.add("ref", Refs.parameter(device.ref, id, name == null || name.isEmpty() ? null : name));
                item.addProperty("name", name == null ? "" : name);
                item.add("value", unit(finite(walk.a.value(parameter)), walk.a.display(parameter)));
                addOptions(item, walk, parameter);
                rows.add(item);
            }
            JsonObject result = new JsonObject();
            result.add("target", device.ref);
            result.add("parameters", rows);
            result.addProperty("scope", "host_exposed_direct_parameters");
            return result;
        });
    }

    private static Double finite(double value) {
        return Double.isFinite(value) ? value : null;
    }

    // ---------------------------------------------------------------- results

    private static JsonObject observed(JsonObject result) {
        return result.getAsJsonObject("fields").getAsJsonObject("value").getAsJsonObject("observed");
    }

    /** {outcome, ref, fields:{value}}: what was asked, and what the host shows when that differs. */
    private static JsonObject result(
            JsonObject ref,
            JsonElement requested,
            Double observed,
            String display,
            Outcome outcome,
            Reason reason,
            Verification how) {
        return result(ref, requested, observed, display, outcome, reason, how, null);
    }

    /** {@code snapped}: the step the requested value was moved to before it was written, when the host gives the steps. */
    private static JsonObject result(
            JsonObject ref,
            JsonElement requested,
            Double observed,
            String display,
            Outcome outcome,
            Reason reason,
            Verification how,
            Double snapped) {
        JsonObject result = Results.outcome(outcome, how);
        if (reason != null) result.addProperty("reason", reason.wire());
        result.add("ref", ref);
        JsonObject fields = new JsonObject();
        JsonObject value =
                Results.field(requested, observed == null ? null : unit(observed, display), outcome, reason, how);
        if (snapped != null) value.addProperty("snapped", snapped);
        fields.add("value", value);
        result.add("fields", fields);
        return result;
    }

    // ---------------------------------------------------------------- observations

    private void onParameterIds(ParameterSource source, String[] ids) {
        source.identity.directObserved();
        Set<String> next = ids.length == 0 ? Collections.emptySet() : new LinkedHashSet<>(Arrays.asList(ids));
        source.parameterIds = next;
        if (source.parameters != null) source.parameters.keySet().retainAll(next);
        for (String id : next) source.parameter(id);
        source.idsObserved = true;
    }

    private static final class ParameterSource {
        final DeviceSources.Source identity;
        Map<String, ParameterState> parameters;
        Set<String> parameterIds = Collections.emptySet();
        boolean idsObserved;
        DirectParameterValueDisplayObserver displays;
        volatile HostOperation displayOwner;

        ParameterSource(DeviceSources.Source identity) {
            this.identity = identity;
        }

        ParameterState parameter(String id) {
            if (parameters == null) parameters = new LinkedHashMap<>();
            return parameters.computeIfAbsent(id, ParameterState::new);
        }
    }

    private static final class ParameterState {
        final String id;
        String name = "", display;
        Double value;
        long sequence, displaySequence, displayCallbacks;

        ParameterState(String id) {
            this.id = id;
        }
    }
}
