package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.NativeTask;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.LauncherStructureLock;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import java.util.*;
import java.util.function.Consumer;

public final class LauncherSettingsModule {
    public static final List<String> NEXT_ACTION = List.of(
            "nextAction", "nextActionLinkToLoop", "nextActionLoopCount", "nextActionDelay", "nextActionEnabled");
    public static final List<String> WRITE_ORDER = List.of(
            "nextAction",
            "nextActionLinkToLoop",
            "nextActionLoopCount",
            "nextActionDelay",
            "nextActionEnabled",
            "seed");

    public interface Access {
        void execute(Runnable work);

        JsonObject apply(
                Object slot,
                String trackId,
                String expectedName,
                JsonObject changes,
                Runnable check,
                Runnable beforeWrite);
    }

    private final Scheduler scheduler;
    private final TrackWindow window;
    private final TrackEpochs epochs;
    private final TransportSafety transportSafety;
    private final PortHandle<Access> port;
    private final Holds holds;
    private static final String PENDING = LauncherStructureLock.SETTINGS_PENDING,
            QUARANTINE = LauncherStructureLock.SETTINGS;
    private static final String PENDING_HOLD = "A clips.set settings write is pending.",
            QUARANTINE_HOLD = "A clips.set settings write was dispatched and its outcome is unresolved.";

    public LauncherSettingsModule(
            Scheduler scheduler,
            TrackWindow window,
            TrackEpochs epochs,
            TransportSafety transportSafety,
            PortHandle<Access> port,
            Holds holds) {
        this.scheduler = scheduler;
        this.window = window;
        this.epochs = epochs;
        this.transportSafety = transportSafety;
        this.port = port;
        this.holds = holds;
    }

    public static boolean matches(JsonElement a, JsonElement b) {
        if (a == null || b == null) return false;
        if (a.isJsonPrimitive()
                && b.isJsonPrimitive()
                && a.getAsJsonPrimitive().isNumber()
                && b.getAsJsonPrimitive().isNumber()) return Math.abs(a.getAsDouble() - b.getAsDouble()) < 1e-8;
        return a.equals(b);
    }

    void run(
            HostOperation op,
            LauncherState.Target target,
            JsonObject changes,
            boolean write,
            Consumer<JsonObject> done) {
        scheduler.check(op);
        if (holds.held(PENDING))
            throw Errors.notApplied(Reason.BUSY, "Another native launcher settings operation is pending");
        if (write && holds.held(QUARANTINE))
            throw holds.blocked(QUARANTINE, "A launcher settings write is unresolved.", "Inspect clips.get");
        String id = target.id(), expected = target.slot.api.name().get();
        int index = target.at.track, offset = target.at.offset, scene = target.scene();
        Track track = target.track;
        ClipLauncherSlot slot = target.slot.api;
        if (!slot.hasContent().get() || slot.sceneIndex().get() != scene)
            throw Errors.notApplied(Reason.NOT_READY, "The slot proxy does not show the scene yet.");
        Runnable safety = write ? transportSafety.atLeast(op, MethodSpecs.Transport.STOPPED) : null;
        Access access = port.get(op);
        long epoch = epochs.get(index);
        Runnable check = () -> {
            scheduler.check(op);
            if (epochs.get(index) != epoch || window.observedSceneOffset() != offset)
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED,
                        "The launcher track or scene window changed while the operation was queued");
            if (write) safety.run();
        };
        NativeTask.run(
                scheduler,
                holds,
                op,
                PENDING,
                PENDING_HOLD,
                access::execute,
                () -> {
                    check.run();
                    JsonObject result = access.apply(slot, id, expected, changes, check, () -> {
                        check.run();
                        op.markDispatched();
                        holds.place(QUARANTINE, QUARANTINE_HOLD);
                    });
                    check.run();
                    return result;
                },
                result -> {
                    check.run();
                    if (!window.trackMatches(id, track)
                            || slot.sceneIndex().get() != scene
                            || !expected.equals(slot.name().get()))
                        throw Errors.notApplied(
                                Reason.TARGET_CHANGED, "Launcher public target changed after native access");
                    if (write) holds.release(QUARANTINE);
                    done.accept(result);
                });
    }
}
