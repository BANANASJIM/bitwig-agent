package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import java.lang.reflect.Method;
import java.util.Set;
import org.junit.jupiter.api.Test;

/** Which method maps a modulation source, on a stand-in host jar. */
public final class NativeModulationMapTest {
    private static final String WRAPPER = "modulation.sourceBase.map", WRITE = "modulation.source.map";

    @Test
    void theFinalWrapperIsUsedWhereTheHostHasOne() throws Exception {
        host(Plain.class).member(WRAPPER, "modulation.sourceBase", "wrapper").run(access -> {
            assertEquals("wrapper", bind(access).getName());
        });
        host(Plain.class).member(WRAPPER, "modulation.sourceBase", "open").run(access -> {
            assertThrows(NoSuchMethodException.class, () -> bind(access), "a wrapper that is not final has changed");
        });
    }

    @Test
    void anExplicitNullSelectsTheSourcesOwnWrite() throws Exception {
        host(Plain.class)
                .absent(WRAPPER)
                .member(WRITE, "modulation.source", "write")
                .run(access -> assertSame(
                        access.type("modulation.source"), bind(access).getDeclaringClass()));
    }

    @Test
    void anOverriddenWriteOrAMissingKeyFailsTheBinding() throws Exception {
        host(Overriding.class)
                .absent(WRAPPER)
                .member(WRITE, "modulation.source", "write")
                .run(access -> assertThrows(NoSuchMethodException.class, () -> bind(access)));
        host(Plain.class).member(WRITE, "modulation.source", "write").run(access -> {
            RpcException error = assertThrows(RpcException.class, () -> bind(access));
            assertEquals("native_unavailable", error.reason.wire());
        });
    }

    private static Method bind(NativeHost.Access access) throws Exception {
        return NativeModulationMap.bind(
                access, Set.of(access.type("modulation.source"), access.type("modulation.labelledSource")));
    }

    private static StandInHost host(Class<?> labelled) {
        return new StandInHost()
                .type("parameter", Target.class)
                .type("modulation.transfer", Transfer.class)
                .type("modulation.sourceBase", Base.class)
                .type("modulation.source", Source.class)
                .type("modulation.labelledSource", labelled);
    }

    public static final class Target {}

    public enum Transfer {
        LINEAR
    }

    public static class Base {
        public final void wrapper(Target target, double amount, boolean on, Transfer transfer, Source scale) {}

        public void open(Target target, double amount, boolean on, Transfer transfer, Source scale) {}
    }

    public static class Source extends Base {
        public void write(Target target, double amount, boolean on, Transfer transfer, Source scale) {}
    }

    public static final class Plain extends Source {}

    public static final class Overriding extends Source {
        @Override
        public void write(Target target, double amount, boolean on, Transfer transfer, Source scale) {}
    }
}
