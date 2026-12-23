package dev.bitwigagent.device;

import static org.junit.jupiter.api.Assertions.*;

import org.junit.jupiter.api.Test;

final class DeviceChainEditTest {
    private static final class StubView implements DeviceChainEdit.View {
        int count;
        final int window;
        long countSeq = 1;
        final boolean[] exists;
        final boolean[] ready;
        final String[] names;
        final String[] types;
        final long[] nameSeqs;

        StubView(int window, String... initial) {
            this.window = window;
            this.count = initial.length;
            this.exists = new boolean[window];
            this.ready = new boolean[window];
            this.names = new String[window];
            this.types = new String[window];
            this.nameSeqs = new long[window];
            for (int i = 0; i < Math.min(initial.length, window); i++) {
                exists[i] = true;
                ready[i] = true;
                names[i] = initial[i];
                types[i] = "audio-effect";
                nameSeqs[i] = 1;
            }
        }

        void set(int slot, String name, String type, long seq) {
            exists[slot] = true;
            ready[slot] = true;
            names[slot] = name;
            types[slot] = type;
            nameSeqs[slot] = seq;
        }

        @Override
        public int count() {
            return count;
        }

        @Override
        public int window() {
            return window;
        }

        @Override
        public long countSequence() {
            return countSeq;
        }

        @Override
        public boolean known(int slot) {
            return true;
        }

        @Override
        public boolean exists(int slot) {
            return exists[slot];
        }

        @Override
        public boolean ready(int slot) {
            return ready[slot];
        }

        @Override
        public String name(int slot) {
            return names[slot];
        }

        @Override
        public String type(int slot) {
            return types[slot];
        }

        @Override
        public long nameSequence(int slot) {
            return nameSeqs[slot];
        }
    }

    @Test
    void insertBeforeIdenticalDevicesWaitsForFreshSlotMetadata() {
        StubView v = new StubView(4, "EQ-5", "EQ-5");
        DeviceChainEdit.Before before = DeviceChainEdit.Before.capture(v, "stale");
        DeviceChainEdit.Plan plan = DeviceChainEdit.Plan.insert(0, before);

        v.count = 3;
        v.countSeq = 2;
        v.set(2, "EQ-5", "audio-effect", 1);
        assertSame(DeviceChainEdit.Observation.PENDING, DeviceChainEdit.observe(v, plan));

        v.set(0, "Delay-2", "audio-effect", 1);
        assertSame(DeviceChainEdit.Observation.OK, DeviceChainEdit.observe(v, plan));
    }

    @Test
    void insertIdenticalDeviceAtSlotZeroSucceedsWhenNameSequenceAdvances() {
        StubView v = new StubView(4, "EQ-5", "EQ-5");
        DeviceChainEdit.Before before = DeviceChainEdit.Before.capture(v, "stale");
        DeviceChainEdit.Plan plan = DeviceChainEdit.Plan.insert(0, before);

        v.count = 3;
        v.countSeq = 2;
        v.set(2, "EQ-5", "audio-effect", 1);
        assertSame(DeviceChainEdit.Observation.PENDING, DeviceChainEdit.observe(v, plan));

        v.nameSeqs[0] = 2;
        assertSame(DeviceChainEdit.Observation.OK, DeviceChainEdit.observe(v, plan));
    }

    @Test
    void copyBeforeIdenticalDevicesMatchesExpectedCopyNameAndType() {
        StubView v = new StubView(4, "EQ-5", "EQ-5");
        DeviceChainEdit.Before before = DeviceChainEdit.Before.capture(v, "stale");
        DeviceChainEdit.Plan plan = DeviceChainEdit.Plan.copy(0, before, "EQ-5", "audio-effect");

        v.count = 3;
        v.countSeq = 2;
        v.set(2, "EQ-5", "audio-effect", 1);
        assertSame(DeviceChainEdit.Observation.OK, DeviceChainEdit.observe(v, plan));
    }

    @Test
    void insertAtTailOrOutsideWindowStillCompletes() {
        StubView tail = new StubView(4, "EQ-5");
        DeviceChainEdit.Before tailBefore = DeviceChainEdit.Before.capture(tail, "stale");
        DeviceChainEdit.Plan tailPlan = DeviceChainEdit.Plan.insert(1, tailBefore);
        tail.count = 2;
        tail.countSeq = 2;
        tail.set(1, "EQ-5", "audio-effect", 1);
        assertSame(DeviceChainEdit.Observation.OK, DeviceChainEdit.observe(tail, tailPlan));

        StubView narrow = new StubView(1, "EQ-5", "EQ-5");
        DeviceChainEdit.Before narrowBefore = DeviceChainEdit.Before.capture(narrow, "stale");
        DeviceChainEdit.Plan narrowPlan = DeviceChainEdit.Plan.insert(1, narrowBefore);
        narrow.count = 3;
        narrow.countSeq = 2;
        assertSame(DeviceChainEdit.Observation.OK, DeviceChainEdit.observe(narrow, narrowPlan));
    }
}
