package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.automation.AutomationPlan;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.grid.GridSnapshotReader;
import dev.bitwigagent.host.NativeReadContext;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.*;
import java.util.function.Function;

/**
 * Exact bindings for the arranger automation lane of one parameter on a player track. Paths follow Bitwig's own
 * model tests (AutomationFollowStretchTest, AutomationPropertiesAfterPointDeletionTest) and lane seeding: track
 * {@code track.channel.automationLanes()}, {@code automation.reference.of(parameter)} parameter reference,
 * {@code automation.laneSet.find(target)} find lane, {@code automation.laneSet.add(target,false,false,false)} "Add
 * Automation Lane" without the seed point or UI reveal, {@code automation.lane.content().points()} point timeline,
 * {@code value.range.newPoint(beat,value,interpolation,curve)} new point in the lane's value range (the curve is
 * clamped to [-1, 1] by the point), {@code automation.timeline.insert(point,index)} insert,
 * {@code timeline.remove(point)} delete. Values are normalized through the lane's range
 * ({@code value.scale.normalized(value)}); beats are arrangement quarter notes. A device's direct parameter is
 * {@code device.base.parameter("CONTENTS/<id>")} on the device a {@link NativeChains.Finder} walks to. Display text is
 * the controller's own: {@code parameter.text.format(definition, plain, {ADD_UNIT_LABEL, LIMITED_LENGTH})} (what
 * {@code parameter.controller.display} returns for the parameter's current value), and the host's text-entry parser
 * {@code parameter.text.parse(text, definition)}, which throws on text it cannot read; the float definition maps
 * plain to normalized linearly and clamps. No UI selection is read or changed.
 *
 * <p>Transport lanes: the controller Project proxy's target is the project, whose transport ({@code
 * project.state.transport}) has its own lane set ({@code project.transport.automationLanes}) and parameters: tempo
 * ({@code project.transport.tempo}), time signature ({@code project.transport.timeSignature}) and the key signature's
 * Root Key and Scale. Bitwig's own Issue6566Test finds the Root Key and Scale lanes this way. Tempo's value range is
 * decimal; Root Key and Scale are option ranges ({@code parameter.enumDefinition}: a normalized value maps to an
 * option's value with {@code valueAt} and back with {@code normalizedOf}); the time signature range maps a normalized
 * value to the signature's int code ({@code parameter.timeSignatureDefinition.code}, code / Integer.MAX_VALUE), which
 * Bitwig's codec formats ("7/8", "3+3+2/8") and parses (-1 for text it cannot read). Option and code points always hold
 * with curve 0 (their point classes keep no interpolation or curve).
 *
 * <p>Launcher automation clips: a lane has one launcher slot per scene ({@code automation.lane.slots}, {@code
 * automation.laneSlots.slot(scene)}, as Issue6566Test reads them); the slot's clip ({@code
 * automation.launcherSlot.clip}) holds its points ({@code automation.clip.points}), in beats from the clip start. It is
 * the automation clip under the track's launcher clip at the same scene, which is resolved and guarded as for notes.
 * Points are written into an existing automation clip only: Bitwig's "Create Automation Clip" also selects the new
 * clip.
 */
public final class NativeAutomationAccess implements AutomationModule.Access {
    private final NativeHost.Access a;
    private NativeGridAdapter gridAdapter;
    private final LazyBinding<NativeChainAccess> chains = new LazyBinding<>("Native chain binding unavailable: ");
    private final LazyBinding<Text> text = new LazyBinding<>("Automation display bindings unavailable: ");
    private final NativeReadContext context;
    private final NativeTrackResolver resolver;
    private final NativeLauncherClip launcher;
    private final Class<?> parameterType, rangeType, optionsType, codedType, pointType, projectType, projectProxyType;
    private final Method lanes, channel, volume, pan, reference, referenceRange, findLane, addLane;
    private final Method laneTimeline,
            points,
            range,
            events,
            time,
            normalized,
            interpolation,
            curve,
            newPoint,
            insert,
            delete;
    private final Method begin, end;
    private final Method projectTarget, transport, transportLanes, tempo, timeSignature, tonalSpace, keySignature;
    private final Method rootKey, scale, valueAt, normalizedOf, options, optionValue, optionLabel;
    private final Method code, codeNormalized, formatCode, parseCode, laneSlots, laneSlot, slotClip, clipPoints;
    private final Object hold, linear;

    /** The exact bindings, or native_unavailable when a descriptor does not match the loaded host. */
    NativeAutomationAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        context = new NativeReadContext(new NativeReadContextAccess(a));
        resolver = new NativeTrackResolver(a);
        launcher = new NativeLauncherClip(a);
        parameterType = a.type("parameter");
        rangeType = a.type("parameter.floatDefinition");
        optionsType = a.type("parameter.enumDefinition");
        codedType = a.type("parameter.timeSignatureDefinition");
        projectProxyType = a.type("proxy.project");
        pointType = a.type("automation.point");
        projectType = a.type("project");
        Class<?> referenceType = a.type("automation.reference"), referenceIface = a.type("automation.target");
        Class<?> laneType = a.type("automation.lane"),
                laneSet = a.type("automation.laneSet"),
                timelineType = a.type("automation.timeline"),
                valueRange = a.type("parameter.range");
        Class<?> event = a.type("event"),
                value = a.type("automation.value"),
                interpolationType = a.type("automation.interpolation");
        if (!referenceIface.isAssignableFrom(referenceType)
                || !laneSet.isAssignableFrom(a.type("automation.lanes"))
                || !valueRange.isAssignableFrom(rangeType)
                || !event.isAssignableFrom(pointType)
                || !value.isAssignableFrom(pointType))
            throw new NoSuchMethodException("Inspected automation lane model ancestry differs.");
        lanes = a.exactMethod("track.channel.automationLanes", a.type("automation.lanes"), false);
        channel = a.exactMethod("track.channel.mixer", a.type("mixer.channel"), false);
        volume = a.exactMethod("mixer.channel.volume", a.type("mixer.volume"), false);
        pan = a.exactMethod("mixer.channel.pan", a.type("mixer.pan"), false);
        reference = a.exactMethod("automation.reference.of", referenceType, true, parameterType);
        referenceRange = a.exactMethod("automation.reference.range", valueRange, false);
        findLane = a.exactMethod("automation.laneSet.find", laneType, false, referenceIface);
        addLane = a.exactMethod(
                "automation.laneSet.add", laneType, false, referenceIface, boolean.class, boolean.class, boolean.class);
        laneTimeline = a.exactMethod("automation.lane.content", a.type("automation.laneContent"), false);
        points = a.exactMethod("automation.laneContent.points", timelineType, false);
        range = a.exactMethod("automation.timeline.range", valueRange, false);
        events = a.exactMethod("event.list.events", List.class, false);
        time = a.exactMethod("event.timed.start", double.class, false);
        normalized = a.exactMethod("value.scale.normalized", double.class, false, value);
        interpolation = a.exactMethod("automation.value.interpolation", interpolationType, false);
        curve = a.exactMethod("automation.point.curve", double.class, false);
        newPoint = a.exactMethod(
                "parameter.range.newPoint",
                pointType,
                false,
                double.class,
                double.class,
                interpolationType,
                double.class);
        insert = a.exactMethod("automation.timeline.insert", void.class, false, event, int.class);
        delete = a.exactMethod("timeline.remove", void.class, false, event);
        begin = a.exactMethod("project.begin", void.class, false, String.class, boolean.class);
        end = a.exactMethod("project.end", void.class, false, boolean.class);
        projectTarget = a.exactMethod("proxy.controlSurface.target", Object.class, false);
        Class<?> transportType = a.type("project.transport");
        transport = a.exactMethod("project.state.transport", transportType, false);
        transportLanes = a.exactMethod("project.transport.automationLanes", laneSet, false);
        tempo = a.exactMethod("project.transport.tempo", a.type("transport.tempo"), false);
        timeSignature = a.exactMethod("project.transport.timeSignature", a.type("transport.timeSignature"), false);
        tonalSpace = a.exactMethod("project.transport.tonalSpace", a.type("project.tonalSpace"), false);
        keySignature = a.exactMethod("project.tonalSpaceBase.keySignature", a.type("project.keySignature"), false);
        rootKey = a.exactMethod("project.keySignatureBase.rootKey", a.type("project.rootKeyParam"), false);
        scale = a.exactMethod("project.keySignatureBase.scale", a.type("project.scaleParam"), false);
        valueAt = a.exactMethod("parameter.enumDefinition.valueAt", int.class, false, double.class);
        normalizedOf = a.exactMethod("parameter.enumDefinition.normalizedOf", double.class, false, int.class);
        options = a.exactMethod("parameter.enumDefinition.options", List.class, false);
        optionValue = a.exactMethod("parameter.option.value", int.class, false);
        optionLabel = a.exactMethod("parameter.option.label", String.class, false);
        code = a.exactMethod("parameter.timeSignatureDefinition.code", int.class, false, double.class);
        codeNormalized = a.exactMethod("parameter.timeSignatureDefinition.normalized", double.class, false, int.class);
        formatCode = a.exactMethod("transport.timeSignatureCodec.format", String.class, true, int.class);
        parseCode = a.exactMethod("transport.timeSignatureCodec.parse", int.class, true, String.class);
        Class<?> slots = a.type("automation.laneSlots"), slot = a.type("automation.launcherSlot");
        Class<?> clip = a.type("automation.clip");
        laneSlots = a.exactMethod("automation.lane.slots", slots, false);
        laneSlot = a.exactMethod("automation.laneSlots.slot", slot, false, int.class);
        slotClip = a.exactMethod("automation.launcherSlot.clip", clip, false);
        clipPoints = a.exactMethod("automation.clip.points", timelineType, false);
        if (!valueRange.isAssignableFrom(optionsType) || !valueRange.isAssignableFrom(codedType))
            throw new NoSuchMethodException("Inspected automation value range ancestry differs.");
        Object h = null, l = null;
        for (Object constant : interpolationType.getEnumConstants()) {
            String name = ((Enum<?>) constant).name();
            if (name.equals("HOLD")) h = constant;
            else if (name.equals("LINEAR")) l = constant;
        }
        if (h == null || l == null || interpolationType.getEnumConstants().length != 2)
            throw new NoSuchFieldException("automation.interpolation is not exactly {HOLD, LINEAR}");
        hold = h;
        linear = l;
    }

    /**
     * Display text bindings, added after the 6.1.4 entry shipped: resolved on first use, so a host without them fails
     * only the reads and writes that need them.
     */
    private final class Text {
        final Method format, parse, normalize, denormalize;
        final EnumSet<?> options;

        Text() throws ReflectiveOperationException {
            Class<?> definition = a.type("parameter.valueDefinition"), option = a.type("parameter.textOption");
            if (!definition.isAssignableFrom(rangeType) || !option.isEnum())
                throw new NoSuchMethodException("Inspected parameter text formatting ancestry differs.");
            format =
                    a.exactMethod("parameter.text.format", String.class, true, definition, double.class, EnumSet.class);
            parse = a.exactMethod("parameter.text.parse", double.class, true, String.class, definition);
            normalize = a.exactMethod("parameter.floatDefinition.normalize", double.class, false, double.class);
            denormalize = a.exactMethod("parameter.floatDefinition.denormalize", double.class, false, double.class);
            options = options(option, "ADD_UNIT_LABEL", "LIMITED_LENGTH");
        }

        String display(Object definition, double normalized) {
            return (String)
                    a.invoke(format, null, definition, (Double) a.invoke(denormalize, definition, normalized), options);
        }

        AutomationLane.Parsed parse(Object definition, String shown) {
            double plain;
            try {
                plain = (Double) a.invoke(parse, null, shown, definition);
            } catch (RpcException error) {
                if (error.getCause() instanceof InvocationTargetException) return AutomationLane.Parsed.UNPARSEABLE;
                throw error;
            }
            double n = (Double) a.invoke(normalize, definition, plain);
            return new AutomationLane.Parsed(
                    plain, n, (Double) a.invoke(denormalize, definition, n), display(definition, n));
        }
    }

    /** The host's own option names; the enum class is only known at runtime. */
    @SuppressWarnings({"unchecked", "rawtypes"})
    private static EnumSet<?> options(Class<?> type, String... names) {
        EnumSet set = EnumSet.noneOf((Class) type);
        for (String name : names) set.add(Enum.valueOf((Class) type, name));
        return set;
    }

    Text text() {
        return text.get(Text::new);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /**
     * One resolved parameter lane, on a track or on the transport ({@code owner}), and its arranger timeline or the
     * launcher automation clip's; every native call re-checks it against the proxy and the parameter source.
     */
    private final class Lane {
        final Object proxy, owner, laneSet, parameter, ref, project;
        final AutomationModule.Target spec;
        final GridSnapshotReader.ParameterBinding grid;
        /** The launcher clip the automation clip sits under; null on the arranger. */
        final NativeLauncherClip.Bound clip;

        final Object[] models;
        final String[] labels;
        final NativeReadContext.Capture capture;
        final Runnable check;
        Object lane, timeline;

        Lane(Object proxy, String trackId, AutomationModule.Target spec, Runnable check) {
            a.documentThread();
            check.run();
            this.proxy = proxy;
            this.spec = spec;
            this.check = check;
            if (spec.kind == AutomationModule.Target.Kind.TRANSPORT) {
                project = project(proxy);
                owner = a.invoke(transport, project);
                laneSet = a.invoke(transportLanes, owner);
                grid = null;
                clip = null;
                parameter = resolve();
                labels = new String[] {"parameterDeleted", "lanesDeleted", "transportDeleted", "projectDeleted"};
            } else {
                owner = resolver.resolve(proxy, trackId, NativeTrackResolver.Kind.CHANNEL);
                laneSet = a.invoke(lanes, owner);
                if (laneSet == null)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no automation lane set.");
                grid = spec.kind == AutomationModule.Target.Kind.GRID
                        ? gridAdapter().automationParameter(spec.device, spec.moduleId(), spec.parameterId(), check)
                        : null;
                parameter = resolve();
                if (!parameterType.isInstance(parameter))
                    throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Target is not an automatable native parameter.");
                if (resolver.owner(parameter, resolver.channelType()) != owner)
                    throw Errors.notApplied(Reason.TARGET_CHANGED, "Parameter does not belong to the target track.");
                project = resolver.owner(owner, projectType);
                clip = spec.clip == null ? null : launcher.clip(spec.clip.slot, trackId, spec.clip.name, check);
                if (clip != null && clip.track != owner)
                    throw Errors.notApplied(Reason.TARGET_CHANGED, "The launcher clip is not on the target track.");
                labels = new String[] {"parameterDeleted", "lanesDeleted", "trackDeleted", "projectDeleted"};
            }
            ref = a.invoke(reference, null, parameter);
            if (ref == null)
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "Native automation reference is unavailable for this parameter.");
            models = new Object[] {parameter, laneSet, owner};
            capture = context.capture(project, models, labels, check, false);
            attach(a.invoke(findLane, laneSet, ref));
        }

        private Object resolve() {
            switch (spec.kind) {
                case TRANSPORT:
                    return transportParameter();
                case GRID:
                    return grid.parameter;
                case DEVICE:
                    NativeChains.Access chains = chains();
                    return new NativeChains.Finder(chains, chains.root(spec.device, check), spec.device.ref())
                            .parameter(spec.ref);
                default:
                    Object mixer = a.invoke(channel, owner);
                    if (mixer == null)
                        throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no native mixer channel.");
                    return a.invoke(spec.kind == AutomationModule.Target.Kind.VOLUME ? volume : pan, mixer);
            }
        }

        private Object transportParameter() {
            switch (spec.parameterId()) {
                case "tempo":
                    return a.invoke(tempo, owner);
                case "timeSignature":
                    return a.invoke(timeSignature, owner);
                default:
                    Object signature = a.invoke(keySignature, a.invoke(tonalSpace, owner));
                    return a.invoke(spec.parameterId().equals("rootKey") ? rootKey : scale, signature);
            }
        }

        /** The arranger timeline of a lane, or the points of its launcher automation clip (null without one). */
        private Object timelineOf(Object found) {
            if (found == null) return null;
            if (spec.clip == null) return a.invoke(points, a.invoke(laneTimeline, found));
            Object automationClip = a.invoke(slotClip, a.invoke(laneSlot, a.invoke(laneSlots, found), spec.clip.scene));
            return automationClip == null ? null : a.invoke(clipPoints, automationClip);
        }

        void attach(Object found) {
            lane = found;
            timeline = timelineOf(found);
            if (found != null && spec.clip == null && timeline == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Automation lane has no point timeline.");
            if (timeline != null) a.requireModelThread(timeline);
        }

        void guard() {
            check.run();
            a.requireModelThread(owner);
            context.guard(capture, models, labels, check);
            if (grid != null) gridAdapter().guardAutomationParameter(grid);
            if (clip != null) clip.guard();
            boolean same = spec.kind == AutomationModule.Target.Kind.TRANSPORT
                    ? a.invoke(projectTarget, proxy) == project
                            && a.invoke(transport, project) == owner
                            && a.invoke(transportLanes, owner) == laneSet
                    : resolver.same(proxy, owner) && a.invoke(lanes, owner) == laneSet;
            if (!same
                    || resolve() != parameter
                    || a.invoke(findLane, laneSet, ref) != lane
                    || timelineOf(lane) != timeline)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Automation lane changed during the native operation.");
        }

        List<Object> natives() {
            if (timeline == null) return List.of();
            List<Object> out = new ArrayList<>((List<?>) a.invoke(events, timeline));
            if (out.size() > AutomationLane.MAX_LANE)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS,
                        "Automation lane holds more than " + AutomationLane.MAX_LANE + " points.");
            return out;
        }

        /** The lane's value range, or the parameter's own while it has no lane. */
        Object valueRange() {
            return timeline == null ? a.invoke(referenceRange, ref) : a.invoke(range, timeline);
        }

        AutomationLane.Observed observe(List<String> displays) {
            Object r = valueRange();
            Values values = new Values(r);
            List<Object> natives = natives();
            List<AutomationLane.Point> out = new ArrayList<>();
            for (Object point : natives) {
                if (!pointType.isInstance(point))
                    throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Automation lane holds a non-point event.");
                Object mode = a.invoke(interpolation, point);
                if (mode != hold && mode != linear)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown automation interpolation.");
                out.add(new AutomationLane.Point(
                        (Double) a.invoke(time, point),
                        (Double) a.invoke(normalized, r, point),
                        mode == linear,
                        (Double) a.invoke(curve, point),
                        point));
            }
            Map<String, AutomationLane.Parsed> parsed = new HashMap<>();
            for (String shown : displays) parsed.computeIfAbsent(shown, values::parse);
            JsonObject provenance = new JsonObject();
            a.provenance(provenance);
            return new AutomationLane.Observed(
                    timeline != null, out, parsed, values::display, provenance, values.kind, values::snap);
        }

        void transaction(String label, Runnable work) {
            a.invoke(begin, project, label, false);
            try {
                work.run();
            } finally {
                a.invoke(end, project, false);
            }
        }
    }

    /** The project behind the controller Project proxy. */
    private Object project(Object projectProxy) {
        if (!projectProxyType.isInstance(projectProxy))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Controller Project is not the native project proxy.");
        Object project = a.invoke(projectTarget, projectProxy);
        if (!projectType.isInstance(project))
            throw Errors.notApplied(Reason.NOT_READY, "Controller Project proxy is not bound to an open project.");
        return project;
    }

    /**
     * How one value range reads and writes: a decimal range through the host's text format and parser, an option range
     * through its option labels, a time signature range through Bitwig's codec. Other ranges are unsupported.
     */
    private final class Values {
        final Object range;
        final AutomationLane.Values kind;

        Values(Object range) {
            this.range = range;
            if (rangeType.isInstance(range)) kind = AutomationLane.Values.CONTINUOUS;
            else if (optionsType.isInstance(range)) kind = AutomationLane.Values.OPTIONS;
            else if (codedType.isInstance(range)) kind = AutomationLane.Values.CODED;
            else
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Only decimal, option and time signature automation lanes are supported.");
        }

        String display(double normalized) {
            switch (kind) {
                case CONTINUOUS:
                    return text().display(range, normalized);
                case OPTIONS:
                    int value = (Integer) a.invoke(valueAt, range, normalized);
                    for (Object option : (List<?>) a.invoke(options, range))
                        if ((Integer) a.invoke(optionValue, option) == value)
                            return (String) a.invoke(optionLabel, option);
                    return Integer.toString(value);
                default:
                    return (String) a.invoke(formatCode, null, (Integer) a.invoke(code, range, normalized));
            }
        }

        AutomationLane.Parsed parse(String shown) {
            switch (kind) {
                case CONTINUOUS:
                    return text().parse(range, shown);
                case OPTIONS:
                    for (Object option : (List<?>) a.invoke(options, range)) {
                        String label = (String) a.invoke(optionLabel, option);
                        if (!label.equalsIgnoreCase(shown.trim())) continue;
                        int value = (Integer) a.invoke(optionValue, option);
                        return new AutomationLane.Parsed(
                                value, (Double) a.invoke(normalizedOf, range, value), value, label);
                    }
                    return AutomationLane.Parsed.UNPARSEABLE;
                default:
                    int c = (Integer) a.invoke(parseCode, null, shown.trim());
                    if (c < 0) return AutomationLane.Parsed.UNPARSEABLE;
                    return new AutomationLane.Parsed(
                            c, (Double) a.invoke(codeNormalized, range, c), c, (String) a.invoke(formatCode, null, c));
            }
        }

        /** The normalized value the lane stores for a requested one: an option range keeps only its options'. */
        double snap(double normalized) {
            if (kind != AutomationLane.Values.OPTIONS) return normalized;
            return (Double) a.invoke(normalizedOf, range, (Integer) a.invoke(valueAt, range, normalized));
        }
    }

    private NativeGridAdapter gridAdapter() {
        if (gridAdapter == null) gridAdapter = new NativeGridAdapter(a);
        return gridAdapter;
    }

    private NativeChainAccess chains() {
        return chains.get(() -> new NativeChainAccess(a));
    }

    @Override
    public AutomationLane.Observed read(
            Object proxy, String trackId, AutomationModule.Target target, List<String> displays, Runnable check) {
        Lane lane = new Lane(proxy, trackId, target, check);
        AutomationLane.Observed observed = lane.observe(displays);
        lane.guard();
        return observed;
    }

    @Override
    public AutomationModule.Edited edit(
            Object proxy,
            String trackId,
            AutomationModule.Target target,
            List<String> displays,
            Function<AutomationLane.Observed, AutomationPlan.Write> plan,
            Runnable check,
            Runnable beforeWrite) {
        Lane lane = new Lane(proxy, trackId, target, check);
        AutomationLane.Observed before = lane.observe(displays);
        AutomationPlan.Write write = plan.apply(before);
        lane.guard();
        if (write.empty) return new AutomationModule.Edited(before, write, before, false);
        if (target.clip != null && lane.timeline == null)
            throw Errors.notApplied(
                    Reason.TARGET_NOT_FOUND,
                    "No launcher automation clip for this parameter under that clip; nothing was written. Record one"
                            + " with launcher automation write, or draw it in Bitwig.");
        boolean created = lane.lane == null;
        beforeWrite.run();
        lane.transaction("Set Automation Points", () -> {
            if (created) {
                lane.attach(a.invoke(addLane, lane.laneSet, lane.ref, false, false, false));
                if (lane.lane == null)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Bitwig did not create the automation lane.");
            }
            Object valueRange = lane.valueRange();
            for (Object point : write.delete) a.invoke(delete, lane.timeline, point);
            for (int i = 0; i < write.insert.size(); i++) {
                AutomationLane.Point p = write.insert.get(i);
                Object point = a.invoke(newPoint, valueRange, p.beat, p.value, p.linear ? linear : hold, p.curve);
                if (point == null)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Bitwig did not create an automation point.");
                a.invoke(insert, lane.timeline, point, write.at.get(i));
            }
        });
        lane.guard();
        return new AutomationModule.Edited(before, write, lane.observe(List.of()), created);
    }
}
