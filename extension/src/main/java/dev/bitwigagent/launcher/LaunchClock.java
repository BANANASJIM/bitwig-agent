package dev.bitwigagent.launcher;

import com.bitwig.extension.callback.DoubleValueChangedCallback;
import com.bitwig.extension.callback.EnumValueChangedCallback;
import com.bitwig.extension.callback.StringValueChangedCallback;
import com.bitwig.extension.controller.api.ClipLauncherSlotOrScene;
import com.bitwig.extension.controller.api.Transport;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.TransportSafety;
import java.util.concurrent.TimeUnit;
import java.util.function.Consumer;

/**
 * Holds a launch or stop with {@code at} until half a step of the project's default launch quantization before that
 * beat and sends it then, so Bitwig's quantization makes it take effect exactly at {@code at}. A step is counted from
 * beat 0 in bars of the current time signature.
 */
public final class LaunchClock {
    private static final String NO_QUANTIZATION = "none";
    private static final double GRID_TOLERANCE = 1e-6;

    private final Transport transport;
    private final Scheduler scheduler;
    private final TransportSafety safety;
    /** Set by each value's first observer call; getter defaults before it are not evidence. */
    private volatile boolean seenPosition, seenTempo, seenSignature, seenQuantization;

    public LaunchClock(Transport transport, Scheduler scheduler, TransportSafety safety) {
        this.transport = transport;
        this.scheduler = scheduler;
        this.safety = safety;
        transport.playPosition().addValueObserver((DoubleValueChangedCallback) v -> seenPosition = true);
        transport.tempo().value().addRawValueObserver((DoubleValueChangedCallback) v -> seenTempo = true);
        transport.timeSignature().addValueObserver((StringValueChangedCallback) v -> seenSignature = true);
        transport.defaultLaunchQuantization().addValueObserver((EnumValueChangedCallback) v -> seenQuantization = true);
    }

    /**
     * Without {@code at} runs {@code send} with null, then {@code observe}. With it, checks the schedule before anything
     * is sent, waits (running {@code guard} on every poll), runs {@code send} with the quantization to launch with, and
     * runs {@code observe} once the play position reaches {@code at}, so the result reports the state at the beat.
     */
    void hold(HostOperation op, JsonObject p, Runnable guard, Consumer<String> send, Runnable observe) {
        if (!p.has("at")) {
            send.accept(null);
            observe.run();
            return;
        }
        double at = p.get("at").getAsDouble();
        String with = quantization();
        double step = fraction(with) * beatsPerBar(transport.timeSignature().get());
        if (Math.abs(at / step - Math.rint(at / step)) > GRID_TOLERANCE)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "at " + at + " is not on the launch quantization grid (" + with + " bar = " + step
                            + " beats from beat 0); nothing was sent.");
        double sendAt = at - step / 2, latest = at - step / 4;
        requireAhead(at, latest);
        double wait = Math.max(0, at - position());
        long waitNanos = (long)
                (TimeUnit.MINUTES.toNanos(1) * wait / transport.tempo().value().getRaw());
        if (scheduler.now() + waitNanos + Scheduler.OBSERVE_WINDOW_NANOS > scheduler.deadlineUntil(op))
            throw Errors.notApplied(
                    Reason.DEADLINE,
                    "at " + at + " is about " + TimeUnit.NANOSECONDS.toMillis(waitNanos)
                            + " ms away, more than timeoutMs leaves; nothing was sent. Raise timeoutMs or call"
                            + " closer to at.");
        scheduler.await(
                op,
                () -> {
                    guard.run();
                    safety.observation().requirePlaying();
                    return position() >= sendAt;
                },
                () -> {
                    requireAhead(at, latest);
                    send.accept(with);
                    scheduler.await(op, () -> position() >= at, observe);
                });
    }

    private double position() {
        return transport.playPosition().get();
    }

    private void requireAhead(double at, double latest) {
        double now = position();
        if (now > latest)
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "The play position " + now + " is past " + latest + ", a quarter step before at " + at
                            + ", so the launch could land a step late; nothing was sent. Schedule a later beat.");
    }

    /** The default launch quantization, once the transport state that scheduling reads is observed and usable. */
    private String quantization() {
        safety.observation().requirePlaying();
        if (!seenPosition || !seenTempo || !seenSignature || !seenQuantization)
            throw Errors.notApplied(
                    Reason.NOT_READY, "Play position, tempo, time signature or launch quantization not observed.");
        String value = transport.defaultLaunchQuantization().get();
        if (NO_QUANTIZATION.equals(value))
            throw Errors.notApplied(
                    Reason.UNSAFE_STATE,
                    "The default launch quantization is none, so a launch cannot be placed on a beat; set"
                            + " transport.set defaultLaunchQuantization (for example \"1\"). Nothing was sent.");
        return value;
    }

    /** Launches with the scheduled quantization, or as the GUI does when unscheduled. */
    static void launch(ClipLauncherSlotOrScene target, String quantization) {
        if (quantization == null) target.launch();
        else target.launchWithOptions(quantization, "default");
    }

    static double beatsPerBar(String signature) {
        String[] parts = signature.split("/");
        double numerator = 0;
        for (String part : parts[0].split("\\+")) numerator += Integer.parseInt(part.trim());
        return numerator * 4 / Integer.parseInt(parts[1].trim());
    }

    static double fraction(String bars) {
        String[] parts = bars.split("/");
        return parts.length == 1
                ? Double.parseDouble(parts[0])
                : Double.parseDouble(parts[0]) / Double.parseDouble(parts[1]);
    }
}
