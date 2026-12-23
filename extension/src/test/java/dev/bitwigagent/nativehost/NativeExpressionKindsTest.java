package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import java.util.List;
import org.junit.jupiter.api.Test;

/** Expression kinds as enum constants or made from the type enum, on a stand-in host jar. */
public final class NativeExpressionKindsTest {
    private static final List<String> NAMES = List.of("GAIN", "PAN");

    @Test
    void anEnumKindIsItsConstant() throws Exception {
        new StandInHost().type("note.expression", Type.class).run(access -> {
            NativeExpressionKinds kinds = new NativeExpressionKinds(access, NAMES);
            assertSame(access.type("note.expression"), kinds.type);
            assertSame(NativeHost.constant(kinds.type, "PAN"), kinds.of("PAN"));
        });
    }

    @Test
    void anInterfaceKindIsMadeFromTheTypeOfThatName() throws Exception {
        split().member("note.expression.ofType", "note.expressionBase", "make").run(access -> {
            NativeExpressionKinds kinds = new NativeExpressionKinds(access, NAMES);
            assertSame(access.type("note.expression"), kinds.type);
            for (String name : NAMES) {
                Object kind = kinds.of(name);
                assertTrue(kinds.type.isInstance(kind));
                assertSame(
                        NativeHost.constant(access.type("note.expressionType"), name),
                        kind.getClass().getField("of").get(kind));
            }
        });
    }

    @Test
    void aMissingNameOrFactoryFailsTheBinding() throws Exception {
        new StandInHost()
                .type("note.expression", Type.class)
                .run(access -> assertThrows(
                        NoSuchFieldException.class, () -> new NativeExpressionKinds(access, List.of("TIMBRE"))));
        split().run(access -> {
            RpcException error = assertThrows(RpcException.class, () -> new NativeExpressionKinds(access, NAMES));
            assertEquals("native_unavailable", error.reason.wire());
            assertTrue(error.getMessage().contains("note.expression.ofType"), error.getMessage());
        });
        split().type("note.expressionBase", Other.class)
                .run(access ->
                        assertThrows(NoSuchMethodException.class, () -> new NativeExpressionKinds(access, NAMES)));
    }

    private static StandInHost split() {
        return new StandInHost()
                .type("note.expression", Kind.class)
                .type("note.expressionType", Type.class)
                .type("note.expressionBase", Base.class);
    }

    public enum Type {
        GAIN,
        PAN
    }

    public interface Kind {}

    public static class Base implements Kind {
        public Type of;

        public static Base make(Type type) {
            Base out = new Base();
            out.of = type;
            return out;
        }
    }

    public static final class Other {}
}
