package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.automation.AutomationPlan;
import dev.bitwigagent.automation.MidiLane;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.grid.GridSnapshotReader;
import dev.bitwigagent.host.NativeReadContext;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.*;
import java.util.function.DoubleFunction;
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
 * plain to normalized linearly and clamps. A MIDI lane's parameter is {@code midi.parameters.find(channel, type,
 * number)} in the channel's {@code track.channel.midiParameters()} container (a group's: its channel alias, the group's
 * own master channel), found again on every call because Undo and Redo replace it; a write that creates the lane gets
 * it with {@code midi.parameters.obtain}, Bitwig's own get-or-create, inside the same transaction as the lane (as
 * Bitwig's "Add MIDI Automation Lane" does, without its seed point), so one Undo removes both. No UI selection is read
 * or changed.
 */
public final class NativeAutomationAccess implements AutomationModule.Access {
    private final NativeHost.Access a;
    private NativeGridAdapter gridAdapter;
    private final LazyBinding<Text> text = new LazyBinding<>("Automation display bindings unavailable: ");
    private final LazyBinding<Midi> midi = new LazyBinding<>("MIDI automation lane bindings unavailable: ");
    private final NativeReadContext context;
    private final NativeTrackResolver resolver;
    private final Class<?> parameterType, rangeType, pointType, projectType;
    private final NativeTrackParameters parameters;
    private final Method lanes, reference, referenceRange, findLane, addLane;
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
    private final Object hold, linear;

    /** The exact bindings, or native_unavailable when a descriptor does not match the loaded host. */
    NativeAutomationAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        context = new NativeReadContext(new NativeReadContextAccess(a));
        resolver = new NativeTrackResolver(a);
        parameterType = a.type("parameter");
        rangeType = a.type("parameter.floatDefinition");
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
        parameters = new NativeTrackParameters(a);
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

    /** MIDI lane parameter bindings, added after both entries shipped: resolved on first use. */
    final class Midi {
        final Method container, find, obtain, list, channel, type, number;
        final Class<?> typeEnum;

        Midi() throws ReflectiveOperationException {
            Class<?> parameters = a.type("midi.parameters"), parameter = a.type("midi.parameter");
            typeEnum = a.type("midi.parameterType");
            if (!parameterType.isAssignableFrom(parameter) || !typeEnum.isEnum())
                throw new NoSuchMethodException("Inspected MIDI parameter ancestry differs.");
            container = a.exactMethod("track.channel.midiParameters", parameters, false);
            find = a.exactMethod("midi.parameters.find", parameter, false, int.class, typeEnum, int.class);
            obtain = a.exactMethod("midi.parameters.obtain", parameter, false, int.class, typeEnum, int.class);
            list = a.exactMethod("midi.parameters.list", List.class, false);
            channel = a.exactMethod("midi.parameter.channel", int.class, false);
            type = a.exactMethod("midi.parameter.type", typeEnum, false);
            number = a.exactMethod("midi.parameter.number", int.class, false);
            for (MidiLane.Type t : MidiLane.Type.values()) constant(t);
        }

        @SuppressWarnings({"unchecked", "rawtypes"})
        Object constant(MidiLane.Type t) {
            return Enum.valueOf((Class) typeEnum, t.name());
        }

        Object container(Object channelModel) {
            Object found = a.invoke(container, channelModel);
            if (found == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no MIDI parameter container.");
            return found;
        }

        /** The lane's parameter, or null while there is none; never creates it. */
        Object find(Object channelModel, MidiLane lane) {
            return a.invoke(find, container(channelModel), lane.channel, constant(lane.type), lane.number);
        }

        Object obtain(Object channelModel, MidiLane lane) {
            return a.invoke(obtain, container(channelModel), lane.channel, constant(lane.type), lane.number);
        }

        List<String> ids(Object channelModel) {
            List<String> out = new ArrayList<>();
            for (Object parameter : (List<?>) a.invoke(list, container(channelModel))) {
                String id = MidiLane.id(
                        (Integer) a.invoke(channel, parameter), ((Enum<?>) a.invoke(type, parameter)).name(), (Integer)
                                a.invoke(number, parameter));
                if (id != null) out.add(id);
            }
            return out;
        }
    }

    Midi midi() {
        return midi.get(Midi::new);
    }

    /** The channel that carries the lane; only a MIDI lane lives on a group (on its own channel). */
    private Object channel(Object proxy, String trackId, AutomationModule.Target.Kind kind) {
        NativeTrackResolver.Kind[] allowed = kind == AutomationModule.Target.Kind.MIDI
                ? new NativeTrackResolver.Kind[] {NativeTrackResolver.Kind.CHANNEL, NativeTrackResolver.Kind.GROUP}
                : new NativeTrackResolver.Kind[] {NativeTrackResolver.Kind.CHANNEL};
        return resolver.channel(resolver.resolve(proxy, trackId, allowed));
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /**
     * One resolved parameter lane; every native call re-checks it against the proxy and the parameter source. A MIDI
     * lane's parameter (and so its reference) is null while the track has none.
     */
    private final class Lane {
        final Object proxy, track, laneSet, project;
        final AutomationModule.Target spec;
        final GridSnapshotReader.ParameterBinding grid;
        final Object[] models;
        final String[] labels;
        final NativeReadContext.Capture capture;
        final Runnable check;
        Object parameter, ref, lane, timeline;

        Lane(Object proxy, String trackId, AutomationModule.Target spec, Runnable check) {
            a.documentThread();
            check.run();
            this.proxy = proxy;
            this.spec = spec;
            this.check = check;
            track = channel(proxy, trackId, spec.kind);
            laneSet = a.invoke(lanes, track);
            if (laneSet == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no automation lane set.");
            grid = spec.kind == AutomationModule.Target.Kind.GRID
                    ? gridAdapter().automationParameter(spec.device, spec.moduleId(), spec.parameterId(), check)
                    : null;
            project = resolver.owner(track, projectType);
            Object found = resolve();
            if (found == null) {
                models = new Object[] {laneSet, track};
                labels = new String[] {"lanesDeleted", "trackDeleted", "projectDeleted"};
            } else {
                bind(found);
                models = new Object[] {parameter, laneSet, track};
                labels = new String[] {"parameterDeleted", "lanesDeleted", "trackDeleted", "projectDeleted"};
            }
            capture = context.capture(project, models, labels, check, false);
            attach(ref == null ? null : a.invoke(findLane, laneSet, ref));
        }

        /** Takes {@code found} as the lane's parameter once it is one of this track's, with its reference. */
        void bind(Object found) {
            if (!parameterType.isInstance(found))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Target is not an automatable native parameter.");
            if (resolver.owner(found, resolver.channelType()) != track)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Parameter does not belong to the target track.");
            Object target = a.invoke(reference, null, found);
            if (target == null)
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "Native automation reference is unavailable for this parameter.");
            parameter = found;
            ref = target;
        }

        private Object resolve() {
            switch (spec.kind) {
                case MIDI:
                    return midi().find(track, spec.midi());
                case GRID:
                    return grid.parameter;
                case DEVICE:
                    return parameters.device(spec.ref, spec.device, check)[1];
                default:
                    return parameters.mixer(track, spec.parameterId());
            }
        }

        void attach(Object found) {
            lane = found;
            timeline = found == null ? null : a.invoke(points, a.invoke(laneTimeline, found));
            if (found != null && timeline == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Automation lane has no point timeline.");
            if (timeline != null) a.requireModelThread(timeline);
        }

        void guard() {
            check.run();
            a.requireModelThread(track);
            context.guard(capture, models, labels, check);
            if (grid != null) gridAdapter().guardAutomationParameter(grid);
            if (resolver.channel(resolver.target(proxy)) != track
                    || a.invoke(lanes, track) != laneSet
                    || resolve() != parameter
                    || (ref == null ? lane != null : a.invoke(findLane, laneSet, ref) != lane)
                    || (lane != null && a.invoke(points, a.invoke(laneTimeline, lane)) != timeline))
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

        /**
         * The lane's value range, or the parameter's own while it has no lane; only decimal ones are supported. A MIDI
         * lane without its parameter has none yet.
         */
        Object valueRange() {
            if (ref == null)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_UNIT,
                        "This MIDI lane does not exist yet, so it has no display scale: create it with normalized values first.");
            Object r = timeline == null ? a.invoke(referenceRange, ref) : a.invoke(range, timeline);
            if (!rangeType.isInstance(r))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE, "Only continuous (decimal) automation lanes are supported.");
            return r;
        }

        AutomationLane.Observed observe(List<String> displays) {
            List<Object> natives = natives();
            List<AutomationLane.Point> out = new ArrayList<>();
            Object r = natives.isEmpty() ? null : valueRange();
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
            for (String shown : displays) parsed.computeIfAbsent(shown, t -> text().parse(valueRange(), t));
            DoubleFunction<String> display = n -> text().display(valueRange(), n);
            JsonObject provenance = new JsonObject();
            a.provenance(provenance);
            return new AutomationLane.Observed(lane != null, out, parsed, display, provenance);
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

    private NativeGridAdapter gridAdapter() {
        if (gridAdapter == null) gridAdapter = new NativeGridAdapter(a);
        return gridAdapter;
    }

    @Override
    public AutomationLane.Observed read(
            Object trackProxy, String trackId, AutomationModule.Target target, List<String> displays, Runnable check) {
        Lane lane = new Lane(trackProxy, trackId, target, check);
        AutomationLane.Observed observed = lane.observe(displays);
        lane.guard();
        return observed;
    }

    @Override
    public AutomationModule.Edited edit(
            Object trackProxy,
            String trackId,
            AutomationModule.Target target,
            List<String> displays,
            Function<AutomationLane.Observed, AutomationPlan.Write> plan,
            Runnable check,
            Runnable beforeWrite) {
        Lane lane = new Lane(trackProxy, trackId, target, check);
        if (lane.ref != null) lane.valueRange();
        AutomationLane.Observed before = lane.observe(displays);
        AutomationPlan.Write write = plan.apply(before);
        lane.guard();
        if (write.empty) return new AutomationModule.Edited(before, write, before, false);
        boolean created = lane.lane == null;
        beforeWrite.run();
        lane.transaction("Set Automation Points", () -> {
            if (lane.ref == null) lane.bind(midi().obtain(lane.track, target.midi()));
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

    @Override
    public List<String> midiLanes(Object trackProxy, String trackId, Runnable check) {
        a.documentThread();
        check.run();
        List<String> ids = midi().ids(channel(trackProxy, trackId, AutomationModule.Target.Kind.MIDI));
        check.run();
        return ids;
    }
}
