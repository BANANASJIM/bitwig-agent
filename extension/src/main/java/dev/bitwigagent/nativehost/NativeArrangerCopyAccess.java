package dev.bitwigagent.nativehost;

import static dev.bitwigagent.arranger.ArrangerNotes.EPS;

import com.google.gson.JsonArray;
import com.google.gson.JsonObject;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.List;
import java.util.function.Consumer;

/**
 * Exact bindings for copies of arranger clips and the pattern each clip uses. Bitwig copies a timeline event by
 * asking it for a copy ({@code event.timed.copy}), setting its start and inserting it into the destination timeline
 * (its own time range copy does exactly that); a clip copy uses the source clip's pattern ({@code clip.event.pattern})
 * until it is made unique ({@code clip.event.makeUnique}), which Bitwig's copy engine calls for a plain copy and not
 * for an alias. A pattern counts the clips that use it ({@code clip.pattern.users}, {@code clip.patternUsers.count});
 * clips that use the same pattern are alias clips. A move is the copy put on the other lane and the clip deleted, in
 * one transaction: the moved clip keeps its content (its notes read back equal after the move) but not the source's
 * pattern object (PR 182 native E2E, 6.1.4 and 6.1.7), so a move is read back by the new clip and the source being gone. No selection is read or changed.
 * A scene goes onto the arranger through Bitwig's copy of launcher clips to the arranger, given all its slots.
 *
 * <p>Reverse: Bitwig's Reverse on an arranger clip selection runs, in a "Reverse" transaction, the clip event's own
 * reverse ({@code clip.event.reverse}) on each selected clip with a pattern not already reversed, passing the
 * selection's editor, or from 6.2 its context ({@link NativeEditorContext}); it mirrors the clip's pattern, notes or
 * audio events (each audio event's sample start and end swap). Here it runs on the clip a ref names, given the
 * project's arranger editor, with no selection read or changed (6.1.10 and 6.2 Beta 3 static analysis). Bound on first
 * use.
 */
public final class NativeArrangerCopyAccess implements ArrangerCopies.Access {
    static final String COPY_LABEL = "Copy Arranger Clip",
            MOVE_LABEL = "Move Arranger Clip",
            UNIQUE_LABEL = "Make Unique",
            REVERSE_LABEL = "Reverse";

    private final NativeHost.Access a;
    private final NativeArrangerAccess lanes;
    private final NativePatterns patterns;
    private final Method copy, makeUnique;
    private final LazyBinding<Reversing> reversing = new LazyBinding<>("Exact arranger reverse bindings unavailable: ");

    public NativeArrangerCopyAccess(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        lanes = new NativeArrangerAccess(a);
        copy = a.exactMethod("event.timed.copy", a.type("event"), false);
        makeUnique = a.exactMethod("clip.event.makeUnique", void.class, false);
        patterns = new NativePatterns(a);
    }

    @Override
    public void execute(Runnable work) {
        a.execute(work);
    }

    @Override
    public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
        return lanes.locate(trackProxy, ref, check).row();
    }

    @Override
    public JsonObject copy(
            Object fromProxy,
            JsonObject ref,
            Object toProxy,
            String toId,
            double start,
            ArrangerCopies.Mode mode,
            Runnable check,
            Runnable beforeWrite) {
        NativeArrangerAccess.Located source = lanes.locate(fromProxy, ref, check);
        NativeArrangerAccess.Lane to = lanes.lane(toProxy, toId, check);
        double length = lanes.length(source.clip);
        String name = lanes.name(source.clip);
        Object shared = patterns.of(source.clip);
        List<Object> before = to.clips();
        lanes.requireFree(to, before, null, start, start + length);
        NativeAutomationFollow carry = lanes.follow();
        double from = lanes.start(source.clip), shift = start - from;
        NativeAutomationFollow.Found related = carry.related(source.lane.track, from, from + length);
        boolean ownTrack = to.track == source.lane.track && mode != ArrangerCopies.Mode.MOVE;
        if (mode == ArrangerCopies.Mode.MOVE && !related.inside.isEmpty())
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "This clip has automation clips that follow it, and they cannot move to another track's lanes;"
                            + " nothing was written. Move it on its own track, or move the clip after its automation"
                            + " is cleared.");
        if (ownTrack) carry.requireFree(related.inside, shift);
        source.guard();
        to.guard(check);
        beforeWrite.run();
        Object[] made = new Object[1];
        to.transaction(mode == ArrangerCopies.Mode.MOVE ? MOVE_LABEL : COPY_LABEL, () -> {
            made[0] = a.invoke(copy, source.clip);
            lanes.place(to, made[0], start);
            if (mode == ArrangerCopies.Mode.MOVE) lanes.remove(source.lane, source.clip);
            else if (mode == ArrangerCopies.Mode.COPY) a.invoke(makeUnique, made[0]);
            if (ownTrack) carry.copy(related.inside, shift, mode == ArrangerCopies.Mode.ALIAS);
        });
        to.guard(check);
        source.lane.guard(check);
        List<Object> after = to.clips();
        Object clip = lanes.added(before, after);
        if (clip != made[0]) throw NativeArrangerAccess.mismatch("the new clip is not the copy that was inserted");
        if (Math.abs(lanes.start(clip) - start) > EPS) throw NativeArrangerAccess.mismatch("start");
        if (Math.abs(lanes.length(clip) - length) > EPS) throw NativeArrangerAccess.mismatch("length");
        if (!name.equals(lanes.name(clip))) throw NativeArrangerAccess.mismatch("name");
        Object now = patterns.of(clip);
        if (mode == ArrangerCopies.Mode.MOVE && source.lane.clips().contains(source.clip))
            throw NativeArrangerAccess.mismatch("the clip is still on its own track");
        if (mode == ArrangerCopies.Mode.COPY && (now == shared || patterns.of(source.clip) != shared))
            throw NativeArrangerAccess.mismatch("the copy did not get a pattern of its own");
        if (mode == ArrangerCopies.Mode.ALIAS && now != shared)
            throw NativeArrangerAccess.mismatch("the clip does not use the source clip's pattern");
        JsonObject out = new JsonObject();
        out.add("clip", lanes.describe(clip, after.indexOf(clip)));
        out.addProperty("patternClips", patterns.clips(now));
        out.add(
                "automationClips",
                ownTrack ? carry.readBack(related, shift, false, true) : NativeAutomationFollow.notCopied(related));
        a.provenance(out);
        return out;
    }

    @Override
    public JsonObject makeUnique(Object trackProxy, JsonObject ref, Runnable check, Runnable beforeWrite) {
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        Object before = patterns.of(clip.clip);
        JsonObject out = new JsonObject();
        boolean wasShared = patterns.clips(before) > 1;
        if (wasShared) {
            beforeWrite.run();
            clip.lane.transaction(UNIQUE_LABEL, () -> a.invoke(makeUnique, clip.clip));
            clip.guard();
        }
        Object now = patterns.of(clip.clip);
        if (wasShared && (now == before || patterns.clips(now) != 1))
            throw NativeArrangerAccess.mismatch("the clip still shares its pattern");
        out.addProperty("changed", now != before);
        out.add("clip", clip.row());
        out.addProperty("patternClips", patterns.clips(now));
        a.provenance(out);
        return out;
    }

    /** The clip reverse, and an audio clip's events with their sample start and end. */
    final class Reversing {
        final NativeAudioClip audio = new NativeAudioClip(a);
        final NativeEditorContext context = new NativeEditorContext(a);
        final Class<?> audioClip = a.type("clip.audio");
        final Method reverse, start, end;

        Reversing() throws ReflectiveOperationException {
            audio.model();
            reverse = a.exactMethod("clip.event.reverse", void.class, false, context.type);
            start = a.exactMethod("audio.event.sampleStart", double.class, false);
            end = a.exactMethod("audio.event.sampleEnd", double.class, false);
        }

        List<double[]> ranges(Object clip) {
            List<double[]> out = new ArrayList<>();
            if (audioClip.isInstance(clip))
                for (Object event : audio.events(clip))
                    out.add(new double[] {(Double) a.invoke(start, event), (Double) a.invoke(end, event)});
            return out;
        }
    }

    Reversing reversing() {
        return reversing.get(Reversing::new);
    }

    @Override
    public ArrangerCopies.Reversed reverse(
            Object trackProxy, JsonObject ref, Runnable check, Consumer<JsonObject> admit) {
        Reversing b = reversing();
        NativeArrangerAccess.Located clip = lanes.locate(trackProxy, ref, check);
        List<double[]> before = b.ranges(clip.clip);
        Object context = b.context.of(b.audio.arrangerEditor(clip.lane.project));
        clip.guard();
        admit.accept(clip.row());
        clip.lane.transaction(REVERSE_LABEL, () -> a.invoke(b.reverse, clip.clip, context));
        clip.guard();
        return new ArrangerCopies.Reversed(before, b.ranges(clip.clip));
    }

    @Override
    public JsonObject fromScene(
            List<? extends Object> trackProxies,
            List<String> trackIds,
            List<? extends Object> slotProxies,
            double start,
            Runnable check,
            Runnable beforeWrite) {
        List<NativeArrangerAccess.Lane> on = new ArrayList<>();
        for (int i = 0; i < trackProxies.size(); i++) on.add(lanes.lane(trackProxies.get(i), trackIds.get(i), check));
        List<Object> made = lanes.copyLaunchers(on, slotProxies, null, start, check, beforeWrite);
        JsonArray rows = new JsonArray();
        for (int i = 0; i < made.size(); i++)
            rows.add(lanes.describe(made.get(i), on.get(i).clips().indexOf(made.get(i))));
        JsonObject out = new JsonObject();
        out.add("clips", rows);
        a.provenance(out);
        return out;
    }
}
