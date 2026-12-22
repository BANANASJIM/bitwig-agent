package dev.bitwigagent.automation;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.host.DeviceSources;
import java.util.*;
import java.util.function.Consumer;
import java.util.function.DoubleFunction;
import java.util.function.Function;
import java.util.function.Predicate;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * An in-memory automation lane behind the port: it executes the domain's plan the way the native adapter does (deletes
 * by handle, then inserts at indices) and resolves displays on a -60..+6 dB scale with the host parser's measured
 * leniency (a foreign unit is ignored, text without a number reads as 0).
 */
final class AutomationFake implements AutomationModule.Access {
    /** A native point stand-in: identity is what "the same native object" means. */
    static final class Native {
        final Point point;

        Native(Point point) {
            this.point = point;
        }
    }

    static final double MIN = -60, MAX = 6;
    private static final Pattern NUMBER = Pattern.compile("^\\s*([+-]?\\d+(?:\\.\\d+)?)\\s*[a-zA-Z%]*\\s*$");

    /** The arranger lane's points, or with a launcher clip scope the launcher automation clip's. */
    List<Native> lane = new ArrayList<>();
    /** Whether the lane exists (with a clip scope: its automation clip), and whether its arranger lane does. */
    boolean exists, arrangerLane;

    private final Consumer<Runnable> executor;
    int reads, edits, writes;
    AutomationModule.Target lastTarget;
    Object lastProxy;
    String lastId;
    List<String> lastDisplays;
    /** Runs inside the write, after beforeWrite: a fault there is an unknown outcome. */
    Consumer<List<Native>> afterWrite = lane -> {};

    AutomationFake(Consumer<Runnable> executor) {
        this.executor = executor;
    }

    static List<Native> natives(List<Point> points) {
        List<Native> out = new ArrayList<>();
        for (Point point : points) out.add(new Native(point));
        return out;
    }

    static String display(double normalized) {
        return String.format(Locale.ROOT, "%.1f dB", MIN + (MAX - MIN) * normalized);
    }

    static Parsed parse(String text) {
        Matcher m = NUMBER.matcher(text);
        double plain;
        if (m.matches()) plain = Double.parseDouble(m.group(1));
        else if (text.chars().noneMatch(Character::isDigit)) plain = 0;
        else return Parsed.UNPARSEABLE;
        double n = Math.max(0, Math.min(1, (plain - MIN) / (MAX - MIN)));
        return new Parsed(plain, n, MIN + (MAX - MIN) * n, display(n));
    }

    static Observed observed(boolean exists, List<Native> lane, List<String> displays) {
        return observed(exists, lane, displays, List.of());
    }

    static Observed observed(
            boolean exists, List<Native> lane, List<String> displays, List<AutomationLane.ArrangerClip> clips) {
        return observed(exists, lane, displays, clips, AutomationFake::display);
    }

    static Observed observed(
            boolean exists,
            List<Native> lane,
            List<String> displays,
            List<AutomationLane.ArrangerClip> clips,
            DoubleFunction<String> display) {
        List<Point> points = new ArrayList<>();
        for (Native n : lane) {
            Point p = n.point;
            points.add(new Point(p.beat, p.value, p.linear, p.curve, p.spread, n));
        }
        Map<String, Parsed> parsed = new HashMap<>();
        for (String text : displays) parsed.put(text, parse(text));
        return new Observed(
                exists,
                points,
                parsed,
                display,
                new JsonObject(),
                AutomationLane.Values.CONTINUOUS,
                n -> n,
                AutomationFake::parse,
                clips);
    }

    /** The arranger automation clips on the lane, and each one's own points. */
    List<AutomationLane.ArrangerClip> clips = new ArrayList<>();

    final Map<AutomationLane.Span, List<Native>> clipPoints = new HashMap<>();

    DoubleFunction<String> display = AutomationFake::display;

    /** The points {@code target} reads: an arranger automation clip's own, else the lane's. */
    private List<Native> points(AutomationModule.Target target) {
        return target.automationClip == null ? lane : clipPoints.getOrDefault(target.automationClip, List.of());
    }

    private void points(AutomationModule.Target target, List<Native> points) {
        if (target.automationClip == null) lane = points;
        else clipPoints.put(target.automationClip, points);
    }

    /**
     * What the target reads: a launcher automation clip has no arranger clips beside it; an arranger one exists when a
     * clip is at its place.
     */
    private Observed observed(AutomationModule.Target target, List<Native> points, List<String> displays) {
        if (target.clip != null) return observed(exists, points, displays, null, display);
        boolean there = target.automationClip == null
                ? exists
                : clips.stream().anyMatch(clip -> clip.span.equals(target.automationClip));
        return observed(there, points, displays, List.copyOf(clips), display);
    }

    @Override
    public void execute(Runnable work) {
        executor.accept(work);
    }

    /** The places of the track's arranger clips, by start. */
    final Map<Double, AutomationLane.Span> arrangerClips = new HashMap<>();

    @Override
    public AutomationLane.Span place(Object track, String id, JsonObject clip, Runnable check) {
        check.run();
        AutomationLane.Span place = arrangerClips.get(clip.get("start").getAsDouble());
        if (place == null) throw Errors.targetNotFound(clip, "No arranger clip starts there on this track.");
        return place;
    }

    @Override
    public Observed read(
            Object track, String id, AutomationModule.Target target, List<String> displays, Runnable check) {
        check.run();
        reads++;
        lastTarget = target;
        lastProxy = track;
        lastId = id;
        return observed(target, points(target), displays);
    }

    @Override
    public AutomationModule.Edited edit(
            Object track,
            String id,
            AutomationModule.Target target,
            List<String> displays,
            Function<Observed, AutomationPlan.Write> plan,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        edits++;
        lastTarget = target;
        lastProxy = track;
        lastId = id;
        lastDisplays = displays;
        Observed before = observed(target, points(target), displays);
        AutomationPlan.Write write = plan.apply(before);
        if (write.empty) return new AutomationModule.Edited(before, write, before, false);
        beforeWrite.run();
        writes++;
        boolean created = !before.exists;
        if (target.automationClip == null) exists = true;
        points(target, execute(points(target), write));
        afterWrite.accept(points(target));
        return new AutomationModule.Edited(before, write, observed(target, points(target), List.of()), created);
    }

    int inserts;
    /** The parameter's current value, which a new automation clip starts from. */
    double current = 0.5;
    /** Whether the parameter's range is one the adapter refuses (a boolean), as its read before a write finds. */
    boolean unsupportedRange;

    /**
     * Bitwig's Create Automation Clip, as observed on 6.1.7 and 6.1.4: a clip holding one linear point at beat 0 with
     * the parameter's current value, nothing when one is there; the arranger lane is created first. An arranger
     * automation clip, as {@link #arranged} observed it.
     */
    @Override
    public AutomationModule.Inserted insert(
            Object track,
            String id,
            AutomationModule.Target target,
            Predicate<Observed> create,
            Runnable check,
            Runnable beforeWrite) {
        check.run();
        lastTarget = target;
        lastProxy = track;
        lastId = id;
        if (unsupportedRange)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "Only decimal, option and time signature automation lanes are supported.");
        Observed before = observed(target, points(target), List.of());
        if (!create.test(before)) return new AutomationModule.Inserted(before, before, false);
        beforeWrite.run();
        inserts++;
        boolean created = !arrangerLane;
        arrangerLane = true;
        exists = true;
        if (target.automationClip == null) lane = natives(List.of(new Point(0, current, true, 0)));
        else arranged(target.automationClip);
        afterWrite.accept(points(target));
        return new AutomationModule.Inserted(before, observed(target, points(target), List.of()), created);
    }

    /**
     * Bitwig's Insert Clip on the arranger lane, as observed on 6.1.7 and 6.1.4 with lane points inside or after the
     * clip, a ramp across it, or an empty lane. (Not encoded: with no lane point after the clip, 6.1.7 also turned the
     * last point before it and the added end point to hold; between touching clips Bitwig keeps no lane point.) The clip's content starts at the bar line (4/4) at or before its start, so its play start is the rest, and
     * its loop is off over its play range. It gets the lane's automation over its range in content beats: the value at
     * its start (or the lane points there), the lane points inside it, and the value at its end (or the lane points
     * there) unless that equals the point before; a single point holds. The lane loses the points strictly inside the
     * clip and keeps the others; a point at the clip's start turns hold, or a hold point with the value there is added;
     * a linear point with the value at the clip's end is added unless the lane has one there. On an empty lane the clip
     * holds the parameter's current value and the lane stays empty.
     */
    private void arranged(AutomationLane.Span span) {
        double playStart = span.start % 4, origin = span.start - playStart, end = span.start + span.length;
        clips.add(new AutomationLane.ArrangerClip(span, playStart, false, playStart, span.length));
        clips.sort(Comparator.comparingDouble(clip -> clip.span.start));
        List<Point> content = new ArrayList<>(), kept = new ArrayList<>();
        if (lane.isEmpty()) content.add(new Point(playStart, current, false, 0));
        else {
            edge(content, span.start, origin, true);
            for (Native n : lane)
                if (n.point.beat > span.start && n.point.beat < end) content.add(moved(n.point, n.point.beat - origin));
            edge(content, end, origin, false);
            if (content.size() == 1) content.set(0, moved(content.get(0), content.get(0).beat, false));
            for (Native n : lane) {
                Point p = n.point;
                if (p.beat == span.start) kept.add(moved(p, p.beat, false));
                else if (p.beat < span.start || p.beat >= end) kept.add(p);
            }
            if (lane.stream().noneMatch(n -> n.point.beat == span.start))
                kept.add(new Point(span.start, value(span.start), false, 0));
            if (lane.stream().noneMatch(n -> n.point.beat == end)) kept.add(new Point(end, value(end), true, 0));
            kept.sort(Comparator.comparingDouble(p -> p.beat));
            lane = natives(kept);
        }
        clipPoints.put(span, natives(content));
    }

    /** The clip's points at one of its edges: the lane's there, or the lane's value there. */
    private void edge(List<Point> content, double beat, double origin, boolean start) {
        List<Point> there = new ArrayList<>();
        for (Native n : lane) if (n.point.beat == beat) there.add(moved(n.point, beat - origin));
        if (!there.isEmpty()) content.addAll(there);
        else if (start || content.isEmpty() || content.get(content.size() - 1).value != value(beat))
            content.add(new Point(beat - origin, value(beat), true, 0));
    }

    private static Point moved(Point p, double beat) {
        return moved(p, beat, p.linear);
    }

    private static Point moved(Point p, double beat, boolean linear) {
        return new Point(beat, p.value, linear, p.curve, p.spread, null);
    }

    /** The lane's value at {@code beat}: held after a hold point or the last one, interpolated after a linear one. */
    private double value(double beat) {
        Point before = null, after = null;
        for (Native n : lane)
            if (n.point.beat <= beat) before = n.point;
            else if (after == null) after = n.point;
        if (before == null) return lane.get(0).point.value;
        if (after == null || !before.linear) return before.value;
        return before.value + (after.value - before.value) * (beat - before.beat) / (after.beat - before.beat);
    }

    /** The MIDI lane ids the track holds. */
    List<String> midiLanes = new ArrayList<>();

    @Override
    public List<String> midiLanes(Object track, String id, Runnable check) {
        check.run();
        return midiLanes;
    }

    /**
     * A lane of the track as the native lane set holds it: the parameter object it is the lane of (identity), that
     * parameter's own name (null: unreadable), its points and its arranger automation clips.
     */
    static final class TrackLane {
        final Object parameter;
        final String name;
        final List<Native> points;
        final int clips;
        /** Whether automation.points.get reads the lane's values (a boolean parameter's are not). */
        final boolean readable;

        /** The native event count; more than the points listed for a lane over the read bound. */
        int events = -1;

        TrackLane(Object parameter, String name, List<Native> points, int clips, boolean readable) {
            this.parameter = parameter;
            this.name = name;
            this.points = points;
            this.clips = clips;
            this.readable = readable;
        }

        int count() {
            return events < 0 ? points.size() : events;
        }
    }

    final List<TrackLane> trackLanes = new ArrayList<>();

    final Map<JsonObject, Object> candidateParameters = new HashMap<>();
    final Map<Object, String> deviceParameters = new IdentityHashMap<>();
    final Map<Object, JsonObject> deviceOwners = new IdentityHashMap<>();
    List<AutomationModule.Target> lastCandidates;
    List<DeviceSources.Source> lastDevices;
    RuntimeException lanesFault;
    Runnable duringLanes = () -> {};

    @Override
    public AutomationModule.Lanes lanes(
            Object track,
            String id,
            List<AutomationModule.Target> candidates,
            List<DeviceSources.Source> devices,
            Runnable check) {
        check.run();
        if (lanesFault != null) throw lanesFault;
        duringLanes.run();
        lastCandidates = candidates;
        lastDevices = devices;
        List<AutomationModule.Listed> out = new ArrayList<>();
        for (TrackLane lane : trackLanes) {
            int candidate = -1;
            for (int i = 0; i < candidates.size() && candidate < 0; i++)
                if (candidateParameters.get(candidates.get(i).ref) == lane.parameter) candidate = i;
            String deviceId = deviceParameters.get(lane.parameter);
            JsonObject owner = deviceId == null
                    ? null
                    : deviceOwners.getOrDefault(
                            lane.parameter,
                            devices.isEmpty() ? null : devices.get(0).ref());
            out.add(new AutomationModule.Listed(
                    candidate,
                    owner,
                    deviceId,
                    lane.name,
                    lane.count(),
                    AutomationModule.Listed.readsPoints(lane.count(), lane.readable)
                            ? observed(true, lane.points, List.of()).points
                            : null,
                    lane.readable,
                    lane.clips));
        }
        return new AutomationModule.Lanes(out, nativeVersion());
    }

    private static JsonObject nativeVersion() {
        JsonObject provenance = new JsonObject();
        provenance.addProperty("nativeVersion", "6.1.10");
        return provenance;
    }

    static List<Native> execute(List<Native> lane, AutomationPlan.Write write) {
        List<Native> out = new ArrayList<>(lane);
        for (Object gone : write.delete) out.remove(gone);
        for (int i = 0; i < write.insert.size(); i++) out.add(write.at.get(i), new Native(write.insert.get(i)));
        return out;
    }
}
