package dev.bitwigagent.automation;

import com.google.gson.JsonObject;
import dev.bitwigagent.automation.AutomationLane.Observed;
import dev.bitwigagent.automation.AutomationLane.Parsed;
import dev.bitwigagent.automation.AutomationLane.Point;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.util.*;
import java.util.function.Consumer;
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
                AutomationFake::display,
                new JsonObject(),
                AutomationLane.Values.CONTINUOUS,
                n -> n,
                clips);
    }

    /** The arranger automation clips on the lane. */
    List<AutomationLane.ArrangerClip> clips = new ArrayList<>();

    /**
     * What the target reads: a launcher automation clip has no arranger clips beside it; an arranger one exists when a
     * clip is at its place.
     */
    private Observed observed(AutomationModule.Target target, List<Native> points, List<String> displays) {
        if (target.clip != null) return observed(exists, points, displays, null);
        boolean there = target.automationClip == null
                ? exists
                : clips.stream().anyMatch(clip -> clip.span.equals(target.automationClip));
        return observed(there, points, displays, List.copyOf(clips));
    }

    @Override
    public void execute(Runnable work) {
        executor.accept(work);
    }

    @Override
    public Observed read(
            Object track, String id, AutomationModule.Target target, List<String> displays, Runnable check) {
        check.run();
        reads++;
        lastTarget = target;
        lastProxy = track;
        lastId = id;
        return observed(target, lane, displays);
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
        Observed before = observed(target, lane, displays);
        AutomationPlan.Write write = plan.apply(before);
        if (write.empty) return new AutomationModule.Edited(before, write, before, false);
        beforeWrite.run();
        writes++;
        boolean created = !exists;
        exists = true;
        lane = execute(lane, write);
        afterWrite.accept(lane);
        return new AutomationModule.Edited(before, write, observed(target, lane, List.of()), created);
    }

    int inserts;
    /** The parameter's current value, which a new automation clip starts from. */
    double current = 0.5;
    /** Whether the parameter's range is one the adapter refuses (a boolean), as its read before a write finds. */
    boolean unsupportedRange;

    /**
     * Bitwig's Create Automation Clip, as observed on 6.1.7 and 6.1.4: a clip holding one linear point at beat 0 with
     * the parameter's current value, nothing when one is there; the arranger lane is created first. An arranger
     * automation clip on an empty lane, as observed on 6.1.7: its content starts at the bar line (4/4) at or before its
     * start, so its play start is the rest, its loop is off over its play range, and it holds one hold point at its play start with the
     * parameter's current value.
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
        Observed before = observed(target, lane, List.of());
        if (!create.test(before)) return new AutomationModule.Inserted(before, before, false);
        beforeWrite.run();
        inserts++;
        boolean created = !arrangerLane;
        arrangerLane = true;
        exists = true;
        AutomationLane.Span span = target.automationClip;
        if (span == null) lane = natives(List.of(new Point(0, current, true, 0)));
        else {
            double playStart = span.start % 4;
            clips.add(new AutomationLane.ArrangerClip(span, playStart, false, playStart, span.length));
            clips.sort(Comparator.comparingDouble(clip -> clip.span.start));
            lane = natives(List.of(new Point(playStart, current, false, 0)));
        }
        afterWrite.accept(lane);
        return new AutomationModule.Inserted(before, observed(target, lane, List.of()), created);
    }

    /** The MIDI lane ids the track holds. */
    List<String> midiLanes = new ArrayList<>();

    @Override
    public List<String> midiLanes(Object track, String id, Runnable check) {
        check.run();
        return midiLanes;
    }

    static List<Native> execute(List<Native> lane, AutomationPlan.Write write) {
        List<Native> out = new ArrayList<>(lane);
        for (Object gone : write.delete) out.remove(gone);
        for (int i = 0; i < write.insert.size(); i++) out.add(write.at.get(i), new Native(write.insert.get(i)));
        return out;
    }
}
