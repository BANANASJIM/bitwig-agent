package dev.bitwigagent.nativehost;

import static org.junit.jupiter.api.Assertions.*;

import dev.bitwigagent.core.RpcException;
import java.util.ArrayList;
import java.util.List;
import java.util.function.IntConsumer;
import org.junit.jupiter.api.Test;

/** A command id through the selection's descriptor or the selection itself, on a stand-in host jar. */
public final class NativeSelectionCommandsTest {
    @Test
    void theDescriptorTakesTheSelectionAndTheId() throws Exception {
        host().member("selection.objects.descriptor", "selection.channels", "descriptor")
                .member("selection.descriptor.invoke", "selection.descriptor", "dispatch")
                .run(access -> assertEquals(List.of("descriptor 6918 []"), dispatched(access)));
    }

    @Test
    void anExplicitNullSendsTheIdToTheSelection() throws Exception {
        host().absent("selection.objects.descriptor")
                .member("selection.objects.invoke", "selection.channels", "invoke")
                .run(access -> assertEquals(List.of("selection 6918 []"), dispatched(access)));
    }

    @Test
    void aMissingKeyIsNotAnAbsence() throws Exception {
        host().member("selection.objects.invoke", "selection.channels", "invoke")
                .run(access -> {
                    RpcException error = assertThrows(RpcException.class, () -> new NativeSelectionCommands(access));
                    assertEquals("native_unavailable", error.reason.wire());
                });
    }

    private static StandInHost host() {
        return new StandInHost()
                .type("selection.channels", Selection.class)
                .type("selection.descriptor", Descriptor.class);
    }

    private static Object dispatched(NativeHost.Access access) throws Exception {
        Object selection = access.exactConstructor("selection.channels").newInstance();
        List<?> got = (List<?>) selection.getClass().getField("got").get(selection);
        IntConsumer commands = new NativeSelectionCommands(access).of(selection);
        assertEquals(List.of(), got, "nothing is dispatched before an id is given");
        commands.accept(6918);
        return got;
    }

    public static final class Selection {
        public final List<String> got = new ArrayList<>();

        public Descriptor descriptor() {
            return new Descriptor();
        }

        public Object invoke(int id, List<?> args) {
            got.add("selection " + id + " " + args);
            return null;
        }
    }

    public static final class Descriptor {
        public Object dispatch(Selection selection, int id, List<?> args) {
            selection.got.add("descriptor " + id + " " + args);
            return null;
        }
    }
}
