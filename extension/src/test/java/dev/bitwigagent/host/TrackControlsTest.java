package dev.bitwigagent.host;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Refs;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/** A track's Track Controls as a modulator and page owner: its ref, read tickets and native capture; no host runs. */
public final class TrackControlsTest {
    static final JsonObject REF = Refs.controls(HostFixture.track(HostFixture.A));

    static final class Device {}

    /** One native track behind the observed proxy, holding one Track Controls device. */
    static final class NativeTrack implements DeviceSources.Native.Access {
        final Object track = new Object();
        Object controls = new Device(), target = track;
        String uuid = HostFixture.A;

        @Override
        public boolean is(DeviceSources.Native.Kind kind, Object object) {
            switch (kind) {
                case TRACK:
                    return object == track;
                case DEVICE:
                    return object instanceof Device;
                default:
                    return false;
            }
        }

        @Override
        public Object read(DeviceSources.Native.Field field, Object object) {
            switch (field) {
                case TARGET:
                    return target;
                case TRACK_UUID:
                    return UUID.fromString(uuid);
                case CONTROLS:
                    return object == track ? controls : null;
                default:
                    throw new AssertionError(field);
            }
        }

        @Override
        public void documentThread() {}

        @Override
        public void requireModelThread(Object object) {}
    }

    @Test
    void aControlsRefNamesTheTrackAndItsTicketFollowsTheTrack() {
        HostFixture host = new HostFixture();
        DeviceSources sources = host.services.sources;
        DeviceSources.Owner owner = sources.owner(REF);
        assertInstanceOf(DeviceSources.Controls.class, owner);
        assertEquals(REF, owner.ref());
        assertTrue(DeviceSources.controls(REF) && !DeviceSources.controls(Refs.device(REF, 0, "EQ+")));
        DeviceSources.ReadTicket ticket = sources.read(owner);
        assertSame(owner, ticket.owner());
        sources.guard(ticket);
        owner.snapshot().require(new HostOperation(Long.MAX_VALUE));
        DeviceSources.ReadTicket replaced = sources.read(owner);
        RequestSnapshot seen = owner.snapshot();
        host.tracks[0].child("channelId").emit(HostFixture.C);
        assertRpcError("target_changed", replaced::check);
        assertRpcError("target_changed", () -> sources.guard(replaced));
        assertRpcError("target_changed", () -> seen.require(new HostOperation(Long.MAX_VALUE)));
        assertRpcError("target_not_found", () -> sources.owner(REF));
    }

    @Test
    void anUnobservedTrackIsNotReady() {
        HostFixture host = new HostFixture();
        FakeHost bank = host.tracks[0].child("createDeviceBank");
        bank.child("itemCount").emit(-1);
        assertRpcError("not_ready", () -> host.services.sources.owner(REF));
    }

    @Test
    void theNativeCaptureIsTheTracksControlsDeviceUntilEitherMoves() {
        HostFixture host = new HostFixture();
        DeviceSources.Owner owner = host.services.sources.owner(REF);
        NativeTrack model = new NativeTrack();
        DeviceSources.Native natives = new DeviceSources.Native(model);
        DeviceSources.Native.Capture captured = natives.capture(owner, () -> {});
        assertSame(model.controls, captured.device);
        assertSame(model.track, captured.owner);
        natives.guard(captured, () -> {});
        model.controls = new Device();
        assertRpcError("target_changed", () -> natives.guard(captured, () -> {}));
        model.controls = new Object();
        assertRpcError("native_unavailable", () -> natives.capture(owner, () -> {}));
        model.uuid = HostFixture.B;
        assertRpcError("target_changed", () -> natives.capture(owner, () -> {}));
        model.target = null;
        assertRpcError("target_not_found", () -> natives.capture(owner, () -> {}));
    }
}
