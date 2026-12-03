package dev.bitwigagent.device;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.Track;
import com.google.gson.JsonObject;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.host.DeviceSources;
import java.util.HashMap;
import java.util.Map;
import java.util.UUID;
import org.junit.jupiter.api.Test;

/** The refs Track Controls targets read back as, and that a window that moves never names the wrong object. */
public final class ReachedRefsTest {
    final HostFixture host = new HostFixture();
    final FakeHost node = host.tracks[0].child("createDeviceBank").item(0);
    final DeviceSources.Source source;
    final Object device = new Object(), track = new Object(), cutoff = new Object();
    /** A mixer parameter per live track id and parameter id, as the native track behind a proxy has it. */
    final Map<String, Object> mixer = new HashMap<>();

    int mixerCalls;
    /** Renames the device while it is being matched, after the candidate's first identity check. */
    boolean renameWhileMatching;

    ReachedRefsTest() {
        FakeHost bank = host.tracks[0].child("createDeviceBank");
        node.child("exists").emit(true);
        node.child("position").emit(0);
        node.child("deviceType").emit("AudioEffect");
        node.child("name").emit("Filter");
        bank.child("itemCount").emit(1);
        source = host.services.sources.roots[0][0];
        for (String id : new String[] {HostFixture.A, HostFixture.C})
            for (String parameter : new String[] {"volume", "pan"}) mixer.put(id + "/" + parameter, new Object());
    }

    /** Resolves like the native lookup: the track behind the proxy must still carry the id asked for. */
    final TrackParameters reach = new TrackParameters() {
        @Override
        public Object owner(JsonObject deviceRef, DeviceSources.Source root, Runnable check) {
            throw new AssertionError("no device inside a chain is bound here");
        }

        @Override
        public Object[] device(JsonObject ref, DeviceSources.Source root, Runnable check) {
            throw new AssertionError();
        }

        @Override
        public Object mixer(Object trackProxy, String trackId, String id, Runnable check) {
            mixerCalls++;
            check.run();
            String live = ((Track) trackProxy).channelId().get();
            if (!live.equals(trackId)) throw Errors.notApplied(Reason.TARGET_CHANGED, "another track");
            return mixer.get(live + "/" + id);
        }

        @Override
        public double value(Object parameter) {
            return 0;
        }
    };

    final DirectParameters.Lookup direct = new DirectParameters.Lookup() {
        @Override
        public String[] parameterIds(Object owner) {
            return owner == device ? new String[] {"CONTENTS/CUTOFF"} : new String[0];
        }

        @Override
        public Object parameter(Object owner, String id) {
            return cutoff;
        }

        @Override
        public String parameterName(Object parameter) {
            return "Cutoff";
        }
    };

    final DeviceSources.Native natives = new DeviceSources.Native(new DeviceSources.Native.Access() {
        @Override
        public boolean is(DeviceSources.Native.Kind kind, Object object) {
            return kind == DeviceSources.Native.Kind.DEVICE
                    ? object == device
                    : kind == DeviceSources.Native.Kind.TRACK && object == track;
        }

        @Override
        public Object read(DeviceSources.Native.Field field, Object object) {
            switch (field) {
                case TARGET:
                    if (renameWhileMatching) {
                        renameWhileMatching = false;
                        node.child("name").emit("Other");
                    }
                    return device;
                case OWNER_TRACK:
                    return track;
                default:
                    return UUID.fromString(HostFixture.A);
            }
        }

        @Override
        public void documentThread() {}

        @Override
        public void requireModelThread(Object object) {}
    });

    JsonObject ref(ReachedRefs refs, Object parameter) {
        return refs.ref(parameter, reach, direct, natives, () -> {});
    }

    @Test
    void aWindowTracksVolumeAndPanAndARootDevicesParameterReadAsTheirRefs() {
        ReachedRefs refs = new ReachedRefs(host.services.sources);
        JsonObject a = HostFixture.track(HostFixture.A);
        assertEquals(Refs.parameter(a, "volume", null), ref(refs, mixer.get(HostFixture.A + "/volume")));
        assertEquals(Refs.parameter(a, "pan", null), ref(refs, mixer.get(HostFixture.A + "/pan")));
        assertEquals(Refs.parameter(source.ref(), "CONTENTS/CUTOFF", "Cutoff"), ref(refs, cutoff));
        assertNull(ref(refs, new Object()), "anything else has no ref here");
    }

    @Test
    void aTrackThatMovedIntoTheSlotIsNotNamedByTheRefTakenBefore() {
        ReachedRefs refs = new ReachedRefs(host.services.sources);
        host.tracks[0].child("channelId").emit(HostFixture.C);
        assertNull(ref(refs, mixer.get(HostFixture.C + "/volume")), "C's volume is never read back as A's");
    }

    @Test
    void aDeviceThatChangedAfterTheCandidatesWereTakenIsNotNamed() {
        ReachedRefs refs = new ReachedRefs(host.services.sources);
        node.child("name").emit("Other");
        assertNull(ref(refs, cutoff));
        ReachedRefs during = new ReachedRefs(host.services.sources);
        renameWhileMatching = true;
        assertNull(ref(during, cutoff), "a device renamed while it is matched is not named either");
    }

    @Test
    void aDeadRequestStopsTheCandidateLoop() {
        ReachedRefs refs = new ReachedRefs(host.services.sources);
        assertRpcError(
                "cancelled",
                () -> refs.ref(new Object(), reach, direct, natives, () -> {
                    throw Errors.notApplied(Reason.CANCELLED, "gone");
                }));
        assertEquals(0, mixerCalls, "no native call after the request is gone");
    }
}
