package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.automation.AutomationPlan;
import dev.bitwigagent.automation.MidiLane;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.grid.GridSnapshotReader;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.NativeReadContext;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.*;
import java.util.function.DoubleUnaryOperator;
import java.util.function.Function;
import java.util.function.Predicate;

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
 *
 * <p>Transport lanes: the controller Project proxy's target is the project, whose transport ({@code
 * project.state.transport}) has its own lane set ({@code project.transport.automationLanes}) and parameters: tempo
 * ({@code project.transport.tempo}), time signature ({@code project.transport.timeSignature}) and the key signature's
 * Root Key and Scale. Bitwig's own Issue6566Test finds the Root Key and Scale lanes this way. Tempo's value range is
 * decimal; Root Key and Scale are option ranges ({@code parameter.enumDefinition}: a normalized value maps to an
 * option's value with {@code valueAt} and back with {@code normalizedOf}); the time signature range maps a normalized
 * value to the signature's int code ({@code parameter.timeSignatureDefinition.code}, code / Integer.MAX_VALUE), which
 * Bitwig's codec formats ("7/8", "3+3+2/8") and parses (-1 for text it cannot read). Option and code points always hold
 * with curve 0 (their point classes keep no interpolation or curve); a code point's value comes from its raw value
 * ({@code automation.value.raw}, the code), since the range cannot normalize a point.
 *
 * <p>Launcher automation clips: a lane has one launcher slot per scene ({@code automation.lane.slots}, {@code
 * automation.laneSlots.slot(scene)}, as Issue6566Test reads them); the slot's clip ({@code
 * automation.launcherSlot.clip}) holds its points ({@code automation.clip.points}), in beats from the clip start. It is
 * the automation clip under the track's launcher clip at the same scene, which is resolved and guarded as for notes
 * and must be the track's slot at that scene ({@code track.player.slot}). A point write needs the automation clip;
 * {@link #insert} creates it with the lane's own "Create Automation Clip" ({@code automation.lane.createClip(scene,
 * length)}, here the launcher clip's length), which does nothing when the slot holds a clip, takes the loop and play
 * range of the track's clip at that scene and seeds one point at beat 0 with the parameter's current value; it changes
 * no launcher selection or cursor clip (observed on 6.1.7 and 6.1.4).
 *
 * <p>Arranger automation clips: the lane content holds them as its events, each with its own points; {@link #insert}
 * places one with the lane content's Insert Clip and no selection. Bitwig moves the lane's points inside the new clip
 * into it and adds lane points at its edges, so the lane outside plays as before (observed on 6.1.7 and 6.1.4). An
 * arranger clip's own automation clip is the one at exactly its place: Bitwig 6 keeps no automation inside note and
 * audio clips (their clip automation writers are empty), it pairs an automation clip with the note or audio clip
 * around it on the track's main lane, and its own model test (AutomationFollowPreviewTest) inserts a following one at
 * the note clip's place. The clip is located and guarded as for arranger clip edits.
 */
public final class NativeAutomationAccess implements AutomationModule.Access {
    private final NativeHost.Access a;
    private NativeGridAdapter gridAdapter;
    private final LazyBinding<Text> text = new LazyBinding<>("Automation display bindings unavailable: ");
    private final LazyBinding<Midi> midi = new LazyBinding<>("MIDI automation lane bindings unavailable: ");
    private final NativeReadContext context;
    private final NativeTrackResolver resolver;
    private final LazyBinding<Transport> transport = new LazyBinding<>("Transport lane bindings unavailable: ");
    private final LazyBinding<Steps> steps = new LazyBinding<>("Option and time signature lane bindings unavailable: ");
    private final LazyBinding<Clips> clips = new LazyBinding<>("Launcher automation clip bindings unavailable: ");
    private final LazyBinding<Creation> creation =
            new LazyBinding<>("Launcher automation clip creation bindings unavailable: ");
    private final LazyBinding<Spread> spread = new LazyBinding<>("Automation point spread bindings unavailable: ");
    private final LazyBinding<NativeClipTiming> timing = new LazyBinding<>("Clip timing bindings unavailable: ");
    private final LazyBinding<Arranged> arranged = new LazyBinding<>("Arranger automation clip bindings unavailable: ");
    private final LazyBinding<Placing> placing =
            new LazyBinding<>("Arranger automation clip creation bindings unavailable: ");
    private final LazyBinding<NativeArrangerAccess> arranger =
            new LazyBinding<>("Arranger clip bindings unavailable: ");
    private final LazyBinding<Sends> sends = new LazyBinding<>("Send level bindings unavailable: ");
    private final LazyBinding<Listing> listing = new LazyBinding<>("Automation lane listing bindings unavailable: ");
    private final Class<?> parameterType, rangeType, pointType, projectType, deviceType;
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
        deviceType = a.type("device");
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

    /** The transport's lanes and parameters (X11), bound on first use so a failure leaves track lanes working. */
    private final class Transport {
        final Class<?> proxyType;
        final Method target, transport, lanes, tempo, timeSignature, tonalSpace, keySignature, rootKey, scale;

        Transport() throws ReflectiveOperationException {
            proxyType = a.type("proxy.project");
            target = a.exactMethod("proxy.controlSurface.target", Object.class, false);
            transport = a.exactMethod("project.state.transport", a.type("project.transport"), false);
            lanes = a.exactMethod("project.transport.automationLanes", a.type("automation.laneSet"), false);
            tempo = a.exactMethod("project.transport.tempo", a.type("transport.tempo"), false);
            timeSignature = a.exactMethod("project.transport.timeSignature", a.type("transport.timeSignature"), false);
            tonalSpace = a.exactMethod("project.transport.tonalSpace", a.type("project.tonalSpace"), false);
            keySignature = a.exactMethod("project.tonalSpaceBase.keySignature", a.type("project.keySignature"), false);
            rootKey = a.exactMethod("project.keySignatureBase.rootKey", a.type("project.rootKeyParam"), false);
            scale = a.exactMethod("project.keySignatureBase.scale", a.type("project.scaleParam"), false);
        }
    }

    /** Option and time signature value ranges (X11), bound on first use so a failure leaves decimal lanes working. */
    private final class Steps {
        final Class<?> options, coded;
        final Method valueAt,
                normalizedOf,
                list,
                optionValue,
                optionLabel,
                code,
                codeNormalized,
                format,
                parse,
                valid,
                raw;

        Steps() throws ReflectiveOperationException {
            options = a.type("parameter.enumDefinition");
            coded = a.type("parameter.timeSignatureDefinition");
            Class<?> valueRange = a.type("parameter.range");
            if (!valueRange.isAssignableFrom(options) || !valueRange.isAssignableFrom(coded))
                throw new NoSuchMethodException("Inspected automation value range ancestry differs.");
            valueAt = a.exactMethod("parameter.enumDefinition.valueAt", int.class, false, double.class);
            normalizedOf = a.exactMethod("parameter.enumDefinition.normalizedOf", double.class, false, int.class);
            list = a.exactMethod("parameter.enumDefinition.options", List.class, false);
            optionValue = a.exactMethod("parameter.option.value", int.class, false);
            optionLabel = a.exactMethod("parameter.option.label", String.class, false);
            code = a.exactMethod("parameter.timeSignatureDefinition.code", int.class, false, double.class);
            codeNormalized =
                    a.exactMethod("parameter.timeSignatureDefinition.normalized", double.class, false, int.class);
            format = a.exactMethod("transport.timeSignatureCodec.format", String.class, true, int.class);
            parse = a.exactMethod("transport.timeSignatureCodec.parse", int.class, true, String.class);
            valid = a.exactMethod("transport.timeSignatureCodec.valid", boolean.class, true, int.class);
            raw = a.exactMethod("automation.value.raw", double.class, false);
        }
    }

    /** Launcher automation clips (X11), bound on first use so a failure leaves arranger lanes working. */
    private final class Clips {
        final NativeLauncherClip launcher;
        final Method laneSlots, laneSlot, slotClip, clipPoints, playerSlot;

        Clips() throws ReflectiveOperationException {
            launcher = new NativeLauncherClip(a);
            laneSlots = a.exactMethod("automation.lane.slots", a.type("automation.laneSlots"), false);
            laneSlot = a.exactMethod("automation.laneSlots.slot", a.type("automation.launcherSlot"), false, int.class);
            slotClip = a.exactMethod("automation.launcherSlot.clip", a.type("automation.clip"), false);
            clipPoints = a.exactMethod("automation.clip.points", a.type("automation.timeline"), false);
            playerSlot = a.exactMethod("track.player.slot", a.type("launcher.slotBase"), false, int.class);
        }
    }

    /**
     * Creating a launcher automation clip, bound on first use apart from {@link Clips}, so a failure leaves scoped
     * reads and point writes working.
     */
    private final class Creation {
        final Method create;

        Creation() throws ReflectiveOperationException {
            create = a.exactMethod("automation.lane.createClip", void.class, false, int.class, double.class);
        }
    }

    Creation creation() {
        return creation.get(Creation::new);
    }

    /** Clip play and loop timing, shared by launcher and arranger automation clips; bound on first use. */
    NativeClipTiming timing() {
        return timing.get(() -> new NativeClipTiming(a));
    }

    /**
     * A decimal point's spread: {@code automation.decimalPoint.spread} reads what Bitwig's own {@code
     * decimal_value_event/spread} property reads (observed on 6.1.7 and 6.1.4). Bitwig keeps it in the decimal range's
     * plain units, 0 to max - min (its Adjust Spread clamps it there), so it is normalized by that span: observed natively
     * on track volume and EQ-5 frequency, gain and Q; other decimal ranges map linearly (offline, 6.1.7 bytecode). Only decimal (continuous)
     * lanes have it. Bound on first use, so a failure leaves option and time signature lanes working.
     */
    private final class Spread {
        final Method get, set, min, max;

        Spread() throws ReflectiveOperationException {
            get = a.exactMethod("automation.decimalPoint.spread", double.class, false);
            set = a.exactMethod("automation.decimalPoint.setSpread", void.class, false, double.class);
            min = a.exactMethod("parameter.floatDefinition.min", double.class, false);
            max = a.exactMethod("parameter.floatDefinition.max", double.class, false);
        }

        /** The decimal range's span, max - min, which a normalized spread of 1 is. */
        double span(Object range) {
            return (Double) a.invoke(max, range) - (Double) a.invoke(min, range);
        }
    }

    Spread spread() {
        return spread.get(Spread::new);
    }

    /**
     * Arranger automation clips (A3), bound on first use: the lane content is itself the timeline of the lane's
     * automation clips ({@code event.list.events}), each at its start for its length, holding its own points ({@code
     * automation.clip.points}) in content beats; its timing, read as for an arranger clip, gives the content beat at its
     * start (play start) and its loop.
     */
    private final class Arranged {
        final Method length, points;

        Arranged() throws ReflectiveOperationException {
            length = a.exactMethod("event.enduring.length", double.class, false);
            points = a.exactMethod("automation.clip.points", a.type("automation.timeline"), false);
        }

        /** The automation clips on {@code content}, in lane order. */
        List<?> clips(Object content) {
            return (List<?>) a.invoke(events, content);
        }

        AutomationLane.Span span(Object clip) {
            return new AutomationLane.Span((Double) a.invoke(time, clip), (Double) a.invoke(length, clip));
        }

        /** The clip with its timing, read as arranger.list reads a clip's. */
        AutomationLane.ArrangerClip read(Object clip) {
            NativeClipTiming.Read t = timing().read(clip);
            return new AutomationLane.ArrangerClip(span(clip), t.playStart, t.loopEnabled, t.loopStart, t.loopLength);
        }
    }

    Arranged arranged() {
        return arranged.get(Arranged::new);
    }

    /**
     * Creating an arranger automation clip, bound on first use apart from {@link Arranged}: Bitwig's own model test
     * (AutomationClipStretchTest) inserts one with the lane content's Insert Clip ({@code
     * automation.laneContent.insertClip(start, length, selection)}), which adds the clip to the selection only when it
     * is given one; none is passed.
     */
    private final class Placing {
        final Method insert;

        Placing() throws ReflectiveOperationException {
            insert = a.exactMethod(
                    "automation.laneContent.insertClip",
                    void.class,
                    false,
                    double.class,
                    double.class,
                    a.type("note.selection"));
        }
    }

    Placing placing() {
        return placing.get(Placing::new);
    }

    /**
     * A send's level, bound on first use: the controller Send proxy's target is the native send, whose level is the
     * parameter the proxy writes ({@code mixer.send.level}). The native send must be one of the target track's.
     */
    final class Sends {
        final Method target, level;
        final Class<?> send;

        Sends() throws ReflectiveOperationException {
            target = a.exactMethod("proxy.controlSurface.target", Object.class, false);
            send = a.type("mixer.send");
            level = a.exactMethod("mixer.send.level", a.type("mixer.sendLevel"), false);
        }

        Object level(Object sendProxy, Object channel) {
            Object found = a.invoke(target, sendProxy);
            if (!send.isInstance(found) || resolver.owner(found, resolver.channelType()) != channel)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "The send is not a native send of the target track.");
            return a.invoke(level, found);
        }
    }

    Sends sends() {
        return sends.get(Sends::new);
    }

    /**
     * The track's lanes in Bitwig's order ({@code automation.laneSet.lanes}) and each lane's target parameter
     * ({@code automation.lane.parameter}, declared by the lane's base class), bound on first use.
     */
    private final class Listing {
        final Method list, parameter, parameterName;

        Listing() throws ReflectiveOperationException {
            list = a.exactMethod("automation.laneSet.lanes", List.class, false);
            parameter = a.exactMethod("automation.lane.parameter", parameterType, false);
            parameterName = a.exactMethod("parameter.target.name", String.class, false);
        }

        String parameterName(Object target) {
            return target == null ? null : (String) a.invoke(parameterName, target);
        }
    }

    Listing listing() {
        return listing.get(Listing::new);
    }

    NativeArrangerAccess arranger() {
        return arranger.get(() -> new NativeArrangerAccess(a));
    }

    @Override
    public AutomationLane.Span place(Object trackProxy, String trackId, JsonObject clip, Runnable check) {
        return placeOf(arranger().locate(trackProxy, clip, check));
    }

    private AutomationLane.Span placeOf(NativeArrangerAccess.Located clip) {
        return new AutomationLane.Span(arranger().start(clip.clip), arranger().length(clip.clip));
    }

    Transport transport() {
        return transport.get(Transport::new);
    }

    Steps steps() {
        return steps.get(Steps::new);
    }

    Clips clips() {
        return clips.get(Clips::new);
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

    /** The channel that carries the lane: the track itself, or a group's own channel (its channel alias). */
    private Object channel(Object proxy, String trackId) {
        return resolver.channel(
                resolver.resolve(proxy, trackId, NativeTrackResolver.Kind.CHANNEL, NativeTrackResolver.Kind.GROUP));
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    /**
     * One resolved parameter lane, on a track or on the transport ({@code owner}), and its arranger timeline or the
     * launcher automation clip's; every native call re-checks it against the proxy and the parameter source. A MIDI
     * lane's parameter (and so its reference) is null while the track has none.
     */
    private final class Lane {
        final Object proxy, owner, laneSet, project;
        final AutomationModule.Target spec;
        final GridSnapshotReader.ParameterBinding grid;
        /** The launcher clip the automation clip sits under; null on the arranger. */
        final NativeLauncherClip.Bound clip;
        /** The arranger clip whose own automation clip is meant; null otherwise. */
        final NativeArrangerAccess.Located parent;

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
            if (spec.kind == AutomationModule.Target.Kind.TRANSPORT) {
                Transport t = transport();
                project = project(t, proxy);
                owner = a.invoke(t.transport, project);
                laneSet = a.invoke(t.lanes, owner);
                grid = null;
                clip = null;
                parent = null;
                reference(initialParameter());
                models = new Object[] {parameter, laneSet, owner};
                labels = new String[] {"parameterDeleted", "lanesDeleted", "transportDeleted", "projectDeleted"};
            } else {
                owner = channel(proxy, trackId);
                laneSet = a.invoke(lanes, owner);
                if (laneSet == null)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no automation lane set.");
                grid = spec.kind == AutomationModule.Target.Kind.GRID
                        ? gridAdapter().automationParameter(spec.device, spec.moduleId(), spec.parameterId(), check)
                        : null;
                project = resolver.owner(owner, projectType);
                clip = spec.clip == null ? null : clips().launcher.clip(spec.clip.slot, trackId, spec.clip.name, check);
                if (clip != null) requireClipAtScene();
                parent = spec.arrangerClip == null ? null : arranger().locate(proxy, spec.arrangerClip, check);
                if (parent != null) requireParentAtPlace();
                Object found = initialParameter();
                if (found == null) {
                    models = new Object[] {laneSet, owner};
                    labels = new String[] {"lanesDeleted", "trackDeleted", "projectDeleted"};
                } else {
                    bind(found);
                    models = new Object[] {parameter, laneSet, owner};
                    labels = new String[] {"parameterDeleted", "lanesDeleted", "trackDeleted", "projectDeleted"};
                }
            }
            capture = context.capture(project, models, labels, check, false);
            attach(ref == null ? null : a.invoke(findLane, laneSet, ref));
        }

        /** Takes {@code found} as the lane's parameter once it is one of this track's, with its reference. */
        void bind(Object found) {
            if (!parameterType.isInstance(found))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Target is not an automatable native parameter.");
            if (resolver.owner(found, resolver.channelType()) != owner)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Parameter does not belong to the target track.");
            reference(found);
        }

        /** Takes {@code found} as the lane's parameter, with its automation reference. */
        private void reference(Object found) {
            Object target = a.invoke(reference, null, found);
            if (target == null)
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "Native automation reference is unavailable for this parameter.");
            parameter = found;
            ref = target;
        }

        private Object initialParameter() {
            Object found = resolve();
            if (found == null && spec.kind != AutomationModule.Target.Kind.MIDI)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native automation parameter is unavailable.");
            return found;
        }

        private Object resolve() {
            switch (spec.kind) {
                case TRANSPORT:
                    return transportParameter();
                case GRID:
                    return grid.parameter;
                default:
                    return parameterOf(spec, owner, check);
            }
        }

        private Object transportParameter() {
            Transport t = transport();
            switch (spec.parameterId()) {
                case "tempo":
                    return a.invoke(t.tempo, owner);
                case "timeSignature":
                    return a.invoke(t.timeSignature, owner);
                default:
                    Object signature = a.invoke(t.keySignature, a.invoke(t.tonalSpace, owner));
                    return a.invoke(spec.parameterId().equals("rootKey") ? t.rootKey : t.scale, signature);
            }
        }

        /**
         * The guarded launcher clip sits in its track's slot at the scene whose lane slot is read: the track's slot at
         * that index, as Bitwig's own "Create Automation Clip" pairs an automation slot with its track's slot.
         */
        private void requireClipAtScene() {
            if (clip.track != owner || a.invoke(clips().playerSlot, owner, spec.clip.scene) != clip.slot)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED, "The launcher clip is not at that scene of the target track.");
        }

        /** The arranger clip still has the place its automation clip is looked up at. */
        private void requireParentAtPlace() {
            if (!placeOf(parent).equals(spec.automationClip))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "The arranger clip moved during the native operation.");
        }

        /**
         * The arranger timeline of a lane, or the points of its launcher or arranger automation clip (null without
         * one).
         */
        private Object timelineOf(Object found) {
            if (found == null) return null;
            if (spec.automationClip != null) {
                for (Object clip : arranged().clips(a.invoke(laneTimeline, found)))
                    if (arranged().span(clip).equals(spec.automationClip)) return a.invoke(arranged().points, clip);
                return null;
            }
            if (spec.clip == null) return arrangerPoints(found);
            Clips c = clips();
            Object automationClip =
                    a.invoke(c.slotClip, a.invoke(c.laneSlot, a.invoke(c.laneSlots, found), spec.clip.scene));
            return automationClip == null ? null : a.invoke(c.clipPoints, automationClip);
        }

        void attach(Object found) {
            lane = found;
            timeline = timelineOf(found);
            if (found != null && spec.clip == null && spec.automationClip == null && timeline == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Automation lane has no point timeline.");
            if (timeline != null) a.requireModelThread(timeline);
        }

        void guard() {
            check.run();
            a.requireModelThread(owner);
            context.guard(capture, models, labels, check);
            if (grid != null) gridAdapter().guardAutomationParameter(grid);
            if (clip != null) {
                clip.guard();
                requireClipAtScene();
            }
            if (parent != null) {
                parent.guard();
                requireParentAtPlace();
            }
            boolean same = spec.kind == AutomationModule.Target.Kind.TRANSPORT
                    ? a.invoke(transport().target, proxy) == project
                            && a.invoke(transport().transport, project) == owner
                            && a.invoke(transport().lanes, owner) == laneSet
                    : resolver.channel(resolver.target(proxy)) == owner && a.invoke(lanes, owner) == laneSet;
            if (!same
                    || resolve() != parameter
                    || (ref == null ? lane != null : a.invoke(findLane, laneSet, ref) != lane)
                    || timelineOf(lane) != timeline)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Automation lane changed during the native operation.");
        }

        /** The arranger automation clips on the lane, in lane order; null for a launcher automation clip. */
        List<AutomationLane.ArrangerClip> automationClips() {
            if (spec.clip != null) return null;
            if (lane == null) return List.of();
            List<AutomationLane.ArrangerClip> out = new ArrayList<>();
            for (Object clip : arranged().clips(a.invoke(laneTimeline, lane)))
                out.add(arranged().read(clip));
            return out;
        }

        List<Object> natives() {
            return timeline == null ? List.of() : nativePoints(timeline);
        }

        /**
         * The lane's value range, or the parameter's own while it has no lane. A MIDI lane without its parameter has
         * none yet.
         */
        Object valueRange() {
            if (ref == null)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_UNIT,
                        "This MIDI lane does not exist yet, so it has no display scale: create it with normalized values first.");
            return timeline == null ? a.invoke(referenceRange, ref) : timelineRange(timeline);
        }

        /**
         * The lane now. Its value range is resolved only when there are points, displays or a write ({@code write}) to
         * a lane whose parameter exists, so a missing lane of a parameter with an unsupported range still reads as
         * empty and a MIDI lane can be created from normalized values.
         */
        AutomationLane.Observed observe(List<String> displays, boolean write) {
            List<Object> natives = natives();
            JsonObject provenance = new JsonObject();
            a.provenance(provenance);
            if (natives.isEmpty() && displays.isEmpty() && !(write && ref != null))
                return new AutomationLane.Observed(
                        timeline != null,
                        List.of(),
                        Map.of(),
                        n -> new Values(valueRange()).display(n),
                        provenance,
                        AutomationLane.Values.CONTINUOUS,
                        DoubleUnaryOperator.identity(),
                        shown -> AutomationLane.Parsed.UNPARSEABLE,
                        automationClips());
            Object r = valueRange();
            Values values = new Values(r);
            List<AutomationLane.Point> out = pointsOf(natives, values);
            Map<String, AutomationLane.Parsed> parsed = new HashMap<>();
            for (String shown : displays) parsed.computeIfAbsent(shown, values::parse);
            return new AutomationLane.Observed(
                    timeline != null,
                    out,
                    parsed,
                    values::display,
                    provenance,
                    values.kind,
                    values::snap,
                    values::parse,
                    automationClips());
        }

        /**
         * Inside the open transaction: the lane's MIDI parameter when it has none yet (Bitwig's get-or-create), and the
         * arranger lane when it is missing. True when the lane was created.
         */
        boolean ensure() {
            if (ref == null) bind(midi().obtain(owner, spec.midi()));
            if (lane != null) return false;
            attach(a.invoke(addLane, laneSet, ref, false, false, false));
            if (lane == null)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Bitwig did not create the automation lane.");
            return true;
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

    /** The lane content: its arranger automation clips are its events and its points the lane's own timeline. */
    private Object arrangerPoints(Object lane) {
        Object timeline = a.invoke(points, a.invoke(laneTimeline, lane));
        if (timeline == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Automation lane has no point timeline.");
        return timeline;
    }

    /** The native points of a timeline, refused when the lane holds more than the bound. */
    private List<Object> nativePoints(Object timeline) {
        List<Object> out = new ArrayList<>((List<?>) a.invoke(events, timeline));
        if (out.size() > AutomationLane.MAX_LANE)
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS, "Automation lane holds more than " + AutomationLane.MAX_LANE + " points.");
        return out;
    }

    /** The points of a lane's native points, read through its value range as automation.points.get reads them. */
    private List<AutomationLane.Point> pointsOf(List<Object> natives, Values values) {
        List<AutomationLane.Point> out = new ArrayList<>();
        for (Object point : natives) {
            if (!pointType.isInstance(point))
                throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Automation lane holds a non-point event.");
            double beat = (Double) a.invoke(time, point);
            if (values.kind == AutomationLane.Values.CODED) {
                out.add(AutomationLane.Point.coded(beat, values.codeValue(point), point));
                continue;
            }
            Object mode = a.invoke(interpolation, point);
            if (mode != hold && mode != linear)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown automation interpolation.");
            out.add(new AutomationLane.Point(
                    beat,
                    (Double) a.invoke(normalized, values.range, point),
                    mode == linear,
                    (Double) a.invoke(curve, point),
                    values.normalizedSpread(point),
                    point));
        }
        return out;
    }

    /** The native parameter of a track's volume, pan, send level, MIDI lane or device parameter target. */
    private Object parameterOf(AutomationModule.Target spec, Object channel, Runnable check) {
        switch (spec.kind) {
            case MIDI:
                return midi().find(channel, spec.midi());
            case DEVICE:
                return parameters.device(spec.ref, spec.device, check)[1];
            case SEND:
                return sends().level(spec.send, channel);
            default:
                return parameters.mixer(channel, spec.parameterId());
        }
    }

    /** The project behind the controller Project proxy. */
    private Object project(Transport t, Object projectProxy) {
        if (!t.proxyType.isInstance(projectProxy))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Controller Project is not the native project proxy.");
        Object project = a.invoke(t.target, projectProxy);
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
        /** The option and time signature bindings; null for a decimal range, which needs none. */
        final Steps steps;

        Values(Object range) {
            this(range, kindOf(range));
        }

        private Values(Object range, AutomationLane.Values kind) {
            if (kind == null)
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE,
                        "Only decimal, option and time signature automation lanes are supported.");
            this.range = range;
            this.kind = kind;
            steps = kind == AutomationLane.Values.CONTINUOUS ? null : steps();
        }

        String display(double normalized) {
            switch (kind) {
                case CONTINUOUS:
                    return text().display(range, normalized);
                case OPTIONS:
                    int value = (Integer) a.invoke(steps.valueAt, range, normalized);
                    return ((List<?>) a.invoke(steps.list, range))
                            .stream()
                                    .filter(option -> (Integer) a.invoke(steps.optionValue, option) == value)
                                    .map(option -> (String) a.invoke(steps.optionLabel, option))
                                    .findFirst()
                                    .orElseThrow();
                default:
                    return format(code(normalized));
            }
        }

        AutomationLane.Parsed parse(String shown) {
            switch (kind) {
                case CONTINUOUS:
                    return text().parse(range, shown);
                case OPTIONS:
                    for (Object option : (List<?>) a.invoke(steps.list, range)) {
                        String label = (String) a.invoke(steps.optionLabel, option);
                        if (!label.equalsIgnoreCase(shown.trim())) continue;
                        int value = (Integer) a.invoke(steps.optionValue, option);
                        return new AutomationLane.Parsed(
                                value, (Double) a.invoke(steps.normalizedOf, range, value), value, label);
                    }
                    return AutomationLane.Parsed.UNPARSEABLE;
                default:
                    int c = (Integer) a.invoke(steps.parse, null, shown.trim());
                    if (c < 0) return AutomationLane.Parsed.UNPARSEABLE;
                    return new AutomationLane.Parsed(c, normalized(c), c, format(c));
            }
        }

        /**
         * The normalized value the lane stores for a requested one: an option range keeps only its options', a time
         * signature range its code's (code / Integer.MAX_VALUE exactly, which the range truncates back to the code).
         */
        double snap(double normalized) {
            switch (kind) {
                case OPTIONS:
                    return (Double)
                            a.invoke(steps.normalizedOf, range, (Integer) a.invoke(steps.valueAt, range, normalized));
                case CODED:
                    return normalized(signature(normalized));
                default:
                    return normalized;
            }
        }

        /** A point's spread normalized by the decimal range's span; an option point has none. */
        double normalizedSpread(Object point) {
            if (kind != AutomationLane.Values.CONTINUOUS) return 0;
            Spread s = spread();
            return normalizeSpread((Double) a.invoke(s.get, point), s.span(range));
        }

        /**
         * A time signature point's value, from its own code: the range cannot normalize a point ({@code
         * value.scale.normalized} throws for it), and the point's raw value is its code.
         */
        double codeValue(Object point) {
            return normalized((int) (double) (Double) a.invoke(steps.raw, point));
        }

        /**
         * The code a normalized time signature value names, accepted only when it is one a read could return: Bitwig's
         * own validity check passes (numerator 1..99 in at most four groups of 0..63, denominator 2, 4, 8 or 16, ticks
         * 8, 12, 16, 24, 32 or 48 and a multiple of the denominator) and its display parses back to the same code.
         * Anything else is refused before the write: an arbitrary code stores a nonsense signature, and on 6.1.4 one
         * wedged Bitwig's main thread.
         */
        private int signature(double normalized) {
            int c = code(normalized);
            if (!(Boolean) a.invoke(steps.valid, null, c) || (Integer) a.invoke(steps.parse, null, format(c)) != c)
                throw Errors.invalid("A time signature value must be one a read returned; " + normalized
                        + " names no time signature. Write {display: \"7/8\"} instead.");
            return c;
        }

        private int code(double normalized) {
            return (Integer) a.invoke(steps.code, range, normalized);
        }

        private double normalized(int code) {
            return (Double) a.invoke(steps.codeNormalized, range, code);
        }

        private String format(int code) {
            return (String) a.invoke(steps.format, null, code);
        }
    }

    /** The kind of a value range, or null for one automation.points.get does not read (a boolean parameter's). */
    private AutomationLane.Values kindOf(Object range) {
        if (rangeType.isInstance(range)) return AutomationLane.Values.CONTINUOUS;
        Steps s = steps();
        if (s.options.isInstance(range)) return AutomationLane.Values.OPTIONS;
        return s.coded.isInstance(range) ? AutomationLane.Values.CODED : null;
    }

    private NativeGridAdapter gridAdapter() {
        if (gridAdapter == null) gridAdapter = new NativeGridAdapter(a);
        return gridAdapter;
    }

    @Override
    public AutomationLane.Observed read(
            Object proxy, String trackId, AutomationModule.Target target, List<String> displays, Runnable check) {
        Lane lane = new Lane(proxy, trackId, target, check);
        AutomationLane.Observed observed = lane.observe(displays, false);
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
        AutomationLane.Observed before = lane.observe(displays, true);
        AutomationPlan.Write write = plan.apply(before);
        lane.guard();
        if (write.empty) return new AutomationModule.Edited(before, write, before, false);
        boolean created = lane.lane == null;
        beforeWrite.run();
        lane.transaction("Set Automation Points", () -> {
            lane.ensure();
            Object valueRange = lane.valueRange();
            for (Object point : write.delete) a.invoke(delete, lane.timeline, point);
            for (int i = 0; i < write.insert.size(); i++) {
                AutomationLane.Point p = write.insert.get(i);
                Object point = a.invoke(newPoint, valueRange, p.beat, p.value, p.linear ? linear : hold, p.curve);
                if (point == null)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Bitwig did not create an automation point.");
                if (p.spread != 0) a.invoke(spread().set, point, p.spread * spread().span(valueRange));
                a.invoke(insert, lane.timeline, point, write.at.get(i));
            }
        });
        lane.guard();
        return new AutomationModule.Edited(before, write, lane.observe(List.of(), false), created);
    }

    @Override
    public AutomationModule.Inserted insert(
            Object proxy,
            String trackId,
            AutomationModule.Target target,
            Predicate<AutomationLane.Observed> create,
            Runnable check,
            Runnable beforeWrite) {
        Lane lane = new Lane(proxy, trackId, target, check);
        AutomationLane.Observed before = lane.observe(List.of(), true);
        lane.guard();
        if (!create.test(before)) return new AutomationModule.Inserted(before, before, false);
        boolean[] created = new boolean[1];
        Runnable place = target.clip != null ? launcherClip(lane, target) : arrangerClip(lane, target.automationClip);
        beforeWrite.run();
        lane.transaction("Create Automation Clip", () -> {
            created[0] = lane.ensure();
            place.run();
            lane.attach(lane.lane);
        });
        lane.guard();
        return new AutomationModule.Inserted(before, lane.observe(List.of(), false), created[0]);
    }

    /** Bitwig's Create Automation Clip under the launcher clip, for the launcher clip's length. */
    private Runnable launcherClip(Lane lane, AutomationModule.Target target) {
        double length = clipLength(lane.clip.clip);
        Method create = creation().create;
        return () -> a.invoke(create, lane.lane, target.clip.scene, length);
    }

    /** The lane content's Insert Clip at the clip's place, with no selection to add it to. */
    private Runnable arrangerClip(Lane lane, AutomationLane.Span clip) {
        Method insert = placing().insert;
        return () -> a.invoke(insert, a.invoke(laneTimeline, lane.lane), clip.start, clip.length, null);
    }

    /** A launcher clip's length: where its playback stops. */
    private double clipLength(Object clip) {
        return timing().read(clip).playStop;
    }

    @Override
    public AutomationModule.Lanes lanes(
            Object trackProxy,
            String trackId,
            List<AutomationModule.Target> candidates,
            List<DeviceSources.Source> devices,
            Runnable check) {
        a.documentThread();
        check.run();
        Object owner = channel(trackProxy, trackId), laneSet = a.invoke(lanes, owner);
        if (laneSet == null) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Track has no automation lane set.");
        Object[] models = {laneSet, owner};
        String[] labels = {"lanesDeleted", "trackDeleted", "projectDeleted"};
        NativeReadContext.Capture capture =
                context.capture(resolver.owner(owner, projectType), models, labels, check, false);
        Map<Object, Integer> known = new IdentityHashMap<>();
        for (int i = 0; i < candidates.size(); i++) {
            Object parameter = parameterOf(candidates.get(i), owner, check);
            if (parameter != null) known.putIfAbsent(parameter, i);
        }
        Listing l = listing();
        List<?> laneList = (List<?>) a.invoke(l.list, laneSet);
        Object[] laneParams = new Object[laneList.size()];
        Set<Object> neededDevices = Collections.newSetFromMap(new IdentityHashMap<>());
        for (int i = 0; i < laneList.size(); i++) {
            Object parameter = a.invoke(l.parameter, laneList.get(i));
            laneParams[i] = parameter;
            if (parameter != null && !known.containsKey(parameter)) {
                Object deviceOwner = resolver.owner(parameter, deviceType);
                if (deviceOwner != null) neededDevices.add(deviceOwner);
            }
        }
        Map<Object, Object[]> direct =
                neededDevices.isEmpty() ? Collections.emptyMap() : directParameters(devices, neededDevices, check);
        List<AutomationModule.Listed> out = new ArrayList<>(laneList.size());
        for (int i = 0; i < laneList.size(); i++) {
            Object parameter = laneParams[i];
            Integer candidate = known.get(parameter);
            Object[] device = candidate == null && parameter != null ? direct.get(parameter) : null;
            out.add(listed(l, laneList.get(i), parameter, candidate == null ? -1 : candidate, device));
        }
        check.run();
        a.requireModelThread(owner);
        context.guard(capture, models, labels, check);
        if (resolver.channel(resolver.target(trackProxy)) != owner || a.invoke(lanes, owner) != laneSet)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "Automation lanes changed during the native operation.");
        JsonObject provenance = new JsonObject();
        a.provenance(provenance);
        return new AutomationModule.Lanes(out, provenance);
    }

    private Map<Object, Object[]> directParameters(
            List<DeviceSources.Source> devices, Set<Object> neededDevices, Runnable check) {
        NativeChainAccess chains = parameters.chains();
        Map<Object, Object[]> out = new IdentityHashMap<>();
        Set<Object> visited = Collections.newSetFromMap(new IdentityHashMap<>());
        for (DeviceSources.Source device : devices) {
            if (neededDevices.isEmpty()) break;
            Object root = chains.root(device, check);
            collectDirect(chains, root, device.ref(), neededDevices, visited, out);
        }
        return out;
    }

    static void collectDirect(
            NativeChains.Access chains,
            Object device,
            JsonObject deviceRef,
            Set<Object> neededDevices,
            Set<Object> visited,
            Map<Object, Object[]> out) {
        if (device == null || neededDevices.isEmpty() || !visited.add(device)) return;
        if (neededDevices.remove(device)) {
            for (String id : chains.parameterIds(device)) {
                Object parameter = chains.parameter(device, id);
                if (parameter != null) out.putIfAbsent(parameter, new Object[] {deviceRef, id});
            }
            if (neededDevices.isEmpty()) return;
        }
        List<Object> inner = chains.chains(device);
        if (inner == null) return;
        for (Object chain : inner) {
            UUID chainId = chains.chainId(chain);
            if (chainId == null) continue;
            JsonObject chainRef = Refs.chain(deviceRef, chainId.toString(), chains.chainName(chain));
            List<Object> children = chains.devices(chain);
            if (children == null) continue;
            int limit = Math.min(children.size(), HostLimits.DEVICES);
            for (int idx = 0; idx < limit; idx++) {
                if (neededDevices.isEmpty()) return;
                Object child = children.get(idx);
                JsonObject childRef = Refs.device(chainRef, idx, chains.deviceName(child));
                collectDirect(chains, child, childRef, neededDevices, visited, out);
            }
        }
    }

    static double normalizeSpread(double spread, double span) {
        return span <= 0.0 || !Double.isFinite(span) ? 0.0 : spread / span;
    }

    private Object timelineRange(Object timeline) {
        Object scale = a.invoke(range, timeline);
        if (scale == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Automation timeline has no value range.");
        return scale;
    }

    private AutomationModule.Listed listed(Listing l, Object lane, Object parameter, int candidate, Object[] device) {
        String name = l.parameterName(parameter);
        Object timeline = arrangerPoints(lane);
        List<?> natives = (List<?>) a.invoke(events, timeline);
        boolean empty = natives.isEmpty();
        Object scale = empty ? null : timelineRange(timeline);
        boolean readable = empty || kindOf(scale) != null;
        List<AutomationLane.Point> points = null;
        if (AutomationModule.Listed.readsPoints(natives.size(), readable))
            points = empty ? List.of() : pointsOf(new ArrayList<>(natives), new Values(scale));
        return new AutomationModule.Listed(
                candidate,
                device == null ? null : (JsonObject) device[0],
                device == null ? null : (String) device[1],
                name == null || name.isEmpty() ? null : name,
                natives.size(),
                points,
                readable,
                arranged().clips(a.invoke(laneTimeline, lane)).size());
    }

    @Override
    public List<String> midiLanes(Object trackProxy, String trackId, Runnable check) {
        a.documentThread();
        check.run();
        List<String> ids = midi().ids(channel(trackProxy, trackId));
        check.run();
        return ids;
    }
}
