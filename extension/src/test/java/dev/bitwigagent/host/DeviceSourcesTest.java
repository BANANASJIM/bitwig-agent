package dev.bitwigagent.host;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.HostOperation;
import java.lang.reflect.Modifier;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicReference;
import org.junit.jupiter.api.Test;

/** Cross-thread visibility of root device revision and epoch counters; no Bitwig process. */
public final class DeviceSourcesTest {
    @Test
    void sourceRevisionAndEpochAreVolatileAndObservedAcrossThreads() throws Exception {
        assertTrue(
                Modifier.isVolatile(
                        DeviceSources.Source.class.getField("revision").getModifiers()),
                "DeviceSources.Source.revision must be volatile for cross-thread RequestSnapshot reads");
        assertTrue(
                Modifier.isVolatile(DeviceSources.Source.class.getField("epoch").getModifiers()),
                "DeviceSources.Source.epoch must be volatile");

        HostFixture host = new HostFixture();
        FakeHost devices = host.tracks[0].child("createDeviceBank");
        FakeHost device = devices.item(0);
        devices.child("itemCount").emit(1);
        device.child("exists").emit(true);
        device.child("name").emit("EQ+");
        device.child("deviceType").emit("audio-effect");
        device.child("isPlugin").emit(false);
        device.child("position").emit(0);

        DeviceSources.Source source = host.services.sources.roots[0][0];
        assertTrue(source.present());
        RequestSnapshot beforeRename = RequestSnapshot.of(source);
        long epochBefore = source.epoch;
        long revisionBefore = source.revision;

        CountDownLatch renamed = new CountDownLatch(1);
        AtomicReference<Throwable> workerFailure = new AtomicReference<>();
        Thread documentThread = new Thread(
                () -> {
                    try {
                        assertTrue(renamed.await(2, TimeUnit.SECONDS));
                        assertRpcError("target_changed", () -> beforeRename.require(new HostOperation(Long.MAX_VALUE)));
                    } catch (Throwable t) {
                        workerFailure.set(t);
                    }
                },
                "device-sources-test-doc");
        documentThread.start();
        device.child("name").emit("EQ+ Renamed");
        assertEquals(epochBefore, source.epoch, "rename does not bump structural epoch");
        assertEquals(revisionBefore + 1, source.revision, "rename bumps volatile revision");
        renamed.countDown();
        documentThread.join(2000);
        assertFalse(documentThread.isAlive());
        assertNull(workerFailure.get());

        RequestSnapshot beforeRemove = RequestSnapshot.of(source);
        device.child("exists").emit(false);
        assertEquals(epochBefore + 1, source.epoch, "removal bumps volatile epoch");
        assertEquals(revisionBefore + 2, source.revision, "removal bumps volatile revision");
        assertRpcError("target_changed", () -> beforeRemove.require(new HostOperation(Long.MAX_VALUE)));
    }
}
