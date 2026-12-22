package dev.bitwigagent.mix;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.TrackWindow;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import org.junit.jupiter.api.Test;

/** The native read of the parents that the public proxies leave open, run before a request that needs the tree. */
public final class TrackParentsTest {
    static final String ROOT = "00000000-0000-0000-0000-0000000000ff",
            LOW = "00000000-0000-0000-0000-000000000004",
            MUSIC = "00000000-0000-0000-0000-000000000005";

    /** Records each lookup and answers {@code parents}. */
    static final class FakeAccess implements TrackParents.Access {
        final List<List<String>> asked = new ArrayList<>();
        Map<String, String> parents = Map.of(MUSIC, TrackWindow.ROOT_PARENT);

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public Map<String, String> parents(List<Object> groupProxies, List<String> groupIds) {
            assertEquals(groupProxies.size(), groupIds.size());
            asked.add(groupIds);
            return parents;
        }
    }

    private static void parent(HostFixture f, int slot, String id) {
        FakeHost parent = f.tracks[slot].child("createParentTrack");
        parent.child("exists").data = id != null;
        parent.child("channelId").data = id == null ? "" : id;
    }

    /** Low holding B, then Music (a group naming only itself) holding C: Music follows another group's child. */
    private static HostFixture layout() {
        HostFixture f = new HostFixture();
        f.tracks[0].child("channelId").emit(LOW);
        f.tracks[0].child("trackType").emit("Group");
        f.tracks[0].child("isGroup").data = true;
        parent(f, 0, "00000000-0000-0000-0000-0000000000ee");
        parent(f, 1, LOW);
        f.addTrack(2, MUSIC, "Group");
        f.tracks[2].child("isGroup").data = true;
        parent(f, 2, "00000000-0000-0000-0000-0000000000ee");
        f.addTrack(3, HostFixture.C, "Audio");
        parent(f, 3, MUSIC);
        f.addTrack(4, HostFixture.A, "Audio");
        parent(f, 4, ROOT);
        f.addTrack(5, "00000000-0000-0000-0000-000000000008", "Master");
        parent(f, 5, null);
        return f;
    }

    private static boolean refresh(HostFixture f, TrackParents parents) {
        boolean[] ran = {false};
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        parents.refresh(op, () -> ran[0] = true);
        while (!ran[0] && !op.result.isDone() && !f.tasks.isEmpty()) f.next();
        return ran[0];
    }

    @Test
    void anUnplacedGroupIsReadNativelyAndRememberedBeforeTheRequestRuns() {
        HostFixture f = layout();
        FakeAccess access = new FakeAccess();
        TrackParents parents = new TrackParents(f.services.scheduler, f.services.window, PortHandle.of(access));
        assertNull(f.services.window.groupParent(MUSIC));
        assertTrue(refresh(f, parents));
        assertEquals(List.of(List.of(MUSIC)), access.asked);
        assertEquals(TrackWindow.ROOT_PARENT, f.services.window.groupParent(MUSIC));
        assertTrue(TrackTree.capture(f.services.window).nativeOnly().stream().allMatch(n -> n.parentResolved));
        access.parents = Map.of(MUSIC, LOW);
        assertTrue(refresh(f, parents));
        assertEquals(2, access.asked.size(), "a group placed from an earlier read is read again");
        assertEquals(LOW, f.services.window.groupParent(MUSIC), "the newer answer replaces the old");
    }

    @Test
    void aWindowWithNothingUnplacedRunsTheRequestAtOnce() {
        HostFixture f = new HostFixture();
        FakeAccess access = new FakeAccess();
        TrackParents parents = new TrackParents(f.services.scheduler, f.services.window, PortHandle.of(access));
        boolean[] ran = {false};
        parents.refresh(new HostOperation(Long.MAX_VALUE), () -> ran[0] = true);
        assertTrue(ran[0] && access.asked.isEmpty());
    }

    @Test
    void aHostWithoutTheNativeBindingLeavesTheTreeToThePublicProxies() {
        for (Reason reason : new Reason[] {Reason.NATIVE_UNAVAILABLE, Reason.HOST_MISMATCH}) {
            HostFixture f = layout();
            TrackParents parents = new TrackParents(f.services.scheduler, f.services.window, op -> {
                throw Errors.notApplied(reason, "no binding");
            });
            assertTrue(refresh(f, parents));
            assertNull(f.services.window.groupParent(MUSIC));
        }
        HostFixture f = layout();
        TrackParents parents = new TrackParents(f.services.scheduler, f.services.window, op -> {
            throw Errors.notApplied(Reason.BUSY, "busy");
        });
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        RpcException error = assertThrows(RpcException.class, () -> parents.refresh(op, () -> {}));
        assertTrue(error.is(Reason.BUSY), "an unexpected port failure is not swallowed");
    }

    @Test
    void theMethodsThatReadTheTreeAreTheOnesThatRefresh() {
        for (String method : List.of("tracks.list", "tracks.insert", "tracks.group", "tracks.delete"))
            assertTrue(TrackParents.reads(method), method);
        for (String method : List.of("tracks.set", "tracks.select", "devices.list"))
            assertFalse(TrackParents.reads(method), method);
    }

    @Test
    void refreshPrunesRememberedParentsNoLongerInTheTrackWindow() {
        HostFixture f = layout();
        FakeAccess access = new FakeAccess();
        TrackParents parents = new TrackParents(f.services.scheduler, f.services.window, PortHandle.of(access));
        assertTrue(refresh(f, parents));
        assertEquals(TrackWindow.ROOT_PARENT, f.services.window.groupParent(MUSIC));
        f.services.window.rememberGroupParents(Map.of("00000000-0000-0000-0000-000000000099", TrackWindow.ROOT_PARENT));
        assertTrue(refresh(f, parents));
        assertEquals(TrackWindow.ROOT_PARENT, f.services.window.groupParent(MUSIC));
        assertNull(f.services.window.groupParent("00000000-0000-0000-0000-000000000099"));
        f.tracks[2].child("exists").emit(false);
        assertTrue(refresh(f, parents));
        assertNull(f.services.window.groupParent(MUSIC));
    }
}
