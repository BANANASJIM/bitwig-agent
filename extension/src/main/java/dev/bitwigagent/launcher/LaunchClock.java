package dev.bitwigagent.launcher;

import com.bitwig.extension.controller.api.ClipLauncherSlotOrScene;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.host.TransportSafety;
import dev.bitwigagent.transport.TransportModule;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

/**
 * Holds a launch or stop with {@code at} until half a step of the project's default launch quantization before that
 * beat and sends it then, so Bitwig's quantization makes it take effect exactly at {@code at}. A step is counted from
 * beat 0 in bars of the current time signature (time signature changes on the transport lane are not followed). Reads
 * the transport through {@link TransportModule}'s observations.
 */
public final class LaunchClock {
    private static final String NO_QUANTIZATION = "none";
    private static final double GRID_TOLERANCE = 1e-6;

    private final TransportModule transport;
    private final Scheduler scheduler;
    private final TransportSafety safety;

    public LaunchClock(TransportModule transport, Scheduler scheduler, TransportSafety safety) {
        this.transport = transport;
        this.scheduler = scheduler;
        this.safety = safety;
    }

    /**
     * A sent launch or stop, due at {@code at}; had it missed {@code at}, Bitwig would apply it a whole step later.
     * It took effect at {@code at} when it was observed pending (queued) after the send and is observed in effect, no
     * longer pending, while the play position is less than half a step past {@code at}: the half step absorbs a play
     * position reported only once per audio block, and the pending state tells a change from a state that already held
     * (a playing clip launched again, a stopped track stopped).
     */
    final class Window {
        final double at, by;
        private final double[] last;

        private Window(double at, double step, double[] last) {
            this.at = at;
            this.by = at + step / 2;
            this.last = last;
        }

        /**
         * Polls {@code pending} and {@code reached} (the module's guard included) and runs {@code finish} with true
         * once it took effect at {@code at}, or with false when it was never observed pending (nothing to tell it
         * from the state before: sent). Pending but not in effect by {@code by}, it may have landed a step late:
         * unknown.
         */
        void confirm(HostOperation op, BooleanSupplier pending, BooleanSupplier reached, Consumer<Boolean> finish) {
            boolean[] seen = {false};
            scheduler.await(
                    op,
                    () -> {
                        double now = moved(last, true);
                        boolean queued = pending.getAsBoolean();
                        seen[0] |= queued;
                        if (now < at) return false;
                        if (now < by) return !queued && reached.getAsBoolean() && seen[0];
                        if (!seen[0]) return true;
                        throw Errors.unknown(
                                Reason.READBACK_MISMATCH,
                                "It was not observed in effect between beat " + at + " and half a step later (" + by
                                        + "), so it may have landed a step late: inspect launcher.list and arranger.list.");
                    },
                    () -> finish.accept(seen[0]));
        }
    }

    /**
     * Without {@code at} runs {@code send} with null, then {@code observe} with null. With it, checks the schedule
     * before anything is sent, waits (running {@code guard} on every poll), runs {@code send} with the quantization to
     * launch with, and runs {@code observe} with the window right after the send. The deadline must leave room to
     * confirm it, up to half a step past {@code at}.
     */
    void hold(HostOperation op, JsonObject p, Runnable guard, Consumer<String> send, Consumer<Window> observe) {
        if (!p.has("at")) {
            send.accept(null);
            observe.accept(null);
            return;
        }
        double at = p.get("at").getAsDouble();
        String with = quantization();
        double step = fraction(with) * beatsPerBar(text("timeSignature"));
        if (Math.abs(at / step - Math.rint(at / step)) > GRID_TOLERANCE)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "at " + at + " is not on the launch quantization grid (" + with + " bar = " + step
                            + " beats from beat 0); nothing was sent.");
        requireInsideLoop(at);
        double sendAt = at - step / 2, latest = at - step / 4;
        requireAhead(at, latest);
        double wait = Math.max(0, at + step / 2 - position());
        long waitNanos = (long) (TimeUnit.MINUTES.toNanos(1) * wait / number("tempo"));
        if (scheduler.remaining(scheduler.deadlineUntil(op)) - Scheduler.OBSERVE_WINDOW_NANOS < waitNanos)
            throw Errors.notApplied(
                    Reason.DEADLINE,
                    "at " + at + " is about " + TimeUnit.NANOSECONDS.toMillis(waitNanos)
                            + " ms away, more than timeoutMs leaves; nothing was sent. Raise timeoutMs or call"
                            + " closer to at.");
        double[] last = {position()};
        scheduler.await(
                op,
                () -> {
                    guard.run();
                    safety.observation().requirePlaying();
                    return moved(last, false) >= sendAt;
                },
                () -> {
                    requireAhead(at, latest);
                    send.accept(with);
                    observe.accept(new Window(at, step, last));
                });
    }

    /**
     * The play position, refused when it jumped back (a loop or a relocation) or the transport stopped: before the
     * send nothing was sent, after it ({@code sent}) the launch or stop is pending somewhere else in time: unknown.
     */
    private double moved(double[] last, boolean sent) {
        if (sent && !Boolean.TRUE.equals(safety.playing()))
            throw Errors.unknown(
                    Reason.UNSAFE_STATE,
                    "The transport stopped after the launch or stop was sent and before its beat; it may still be queued:"
                            + " inspect launcher.list.");
        double now = position();
        if (now < last[0]) {
            String message =
                    "The play position jumped back from " + last[0] + " to " + now + " (a loop or a relocation)";
            if (sent) throw Errors.unknown(Reason.OUT_OF_BOUNDS, message + " after the send: inspect launcher.list.");
            throw Errors.notApplied(Reason.OUT_OF_BOUNDS, message + "; nothing was sent.");
        }
        last[0] = now;
        return now;
    }

    private void requireInsideLoop(double at) {
        if (!flag("loopEnabled")) return;
        requireObserved("loopStart", "loopLength");
        double start = number("loopStart"), end = start + number("loopLength");
        if (at < start || at >= end)
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "The arranger loop (" + start + " to " + end + ") is on and at " + at
                            + " is outside it, so the play position never reaches it; nothing was sent.");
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
        requireObserved("position", "tempo", "timeSignature", "defaultLaunchQuantization", "loopEnabled");
        String value = text("defaultLaunchQuantization");
        if (NO_QUANTIZATION.equals(value))
            throw Errors.notApplied(
                    Reason.UNSAFE_STATE,
                    "The default launch quantization is none, so a launch cannot be placed on a beat; set"
                            + " transport.set defaultLaunchQuantization (for example \"1\"). Nothing was sent.");
        return value;
    }

    private void requireObserved(String... keys) {
        for (String key : keys)
            if (transport.observed(key) == null)
                throw Errors.notApplied(Reason.NOT_READY, "Transport field not observed: " + key + ".");
    }

    private double position() {
        return number("position");
    }

    private double number(String key) {
        return transport.observed(key).getAsDouble();
    }

    private String text(String key) {
        return transport.observed(key).getAsString();
    }

    private boolean flag(String key) {
        return transport.observed(key).getAsBoolean();
    }

    /** Launches with the scheduled quantization, or as the GUI does when unscheduled. */
    static void launch(ClipLauncherSlotOrScene target, String quantization) {
        if (quantization == null) target.launch();
        else target.launchWithOptions(quantization, "default");
    }

    static double beatsPerBar(String signature) {
        if (signature == null) throw Errors.notApplied(Reason.NOT_READY, "Time signature is not readable: null.");
        String[] withTicks = signature.split(",", -1);
        if (withTicks.length > 2)
            throw Errors.notApplied(Reason.NOT_READY, "Time signature is not readable: " + signature + ".");
        String[] parts = withTicks[0].split("/", -1);
        if (parts.length != 2)
            throw Errors.notApplied(Reason.NOT_READY, "Time signature is not readable: " + signature + ".");
        try {
            if (withTicks.length == 2 && Integer.parseInt(withTicks[1].trim()) <= 0)
                throw new NumberFormatException("non-positive ticks");
            double numerator = 0;
            for (String part : parts[0].split("\\+", -1)) {
                int group = Integer.parseInt(part.trim());
                if (group <= 0) throw new NumberFormatException("non-positive numerator");
                numerator += group;
            }
            int denominator = Integer.parseInt(parts[1].trim());
            if (denominator <= 0) throw new NumberFormatException("non-positive denominator");
            return numerator * 4 / denominator;
        } catch (NumberFormatException invalid) {
            throw Errors.notApplied(Reason.NOT_READY, "Time signature is not readable: " + signature + ".");
        }
    }

    static double fraction(String bars) {
        String[] parts = bars.split("/");
        return parts.length == 1
                ? Double.parseDouble(parts[0])
                : Double.parseDouble(parts[0]) / Double.parseDouble(parts[1]);
    }
}
