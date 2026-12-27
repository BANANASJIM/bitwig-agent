package dev.bitwigagent.nativehost;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import java.lang.reflect.Method;
import java.util.concurrent.*;
import org.junit.jupiter.api.Test;

final class NativeGridModuleAccessTest {
    interface Completion {
        void succeed(Object result);

        void fail(Exception error);

        void error(String message);
    }

    @Test
    void simultaneousCompletionsCannotBeAcceptedAsOneSuccess() throws Exception {
        Method success = Completion.class.getMethod("succeed", Object.class);
        Method failure = Completion.class.getMethod("fail", Exception.class);
        Method message = Completion.class.getMethod("error", String.class);
        ExecutorService workers = Executors.newFixedThreadPool(2);
        try {
            for (Method second : new Method[] {success, failure, message}) {
                NativeGridModuleAccess.MoveCallback[] callbacks =
                        new NativeGridModuleAccess.MoveCallback[second == success ? 1024 : 1];
                for (int i = 0; i < callbacks.length; i++)
                    callbacks[i] = new NativeGridModuleAccess.MoveCallback(success, failure, message);
                Phaser start = new Phaser(2);
                Future<?> first = workers.submit(() -> complete(callbacks, start, success, "first"));
                Future<?> other = workers.submit(
                        () -> complete(callbacks, start, second, second == failure ? new Exception() : "second"));
                first.get(15, TimeUnit.SECONDS);
                other.get(15, TimeUnit.SECONDS);
                for (NativeGridModuleAccess.MoveCallback callback : callbacks)
                    assertRpcError("native_unavailable", callback::requireSuccess);
            }
        } finally {
            workers.shutdownNow();
        }
    }

    private static Void complete(
            NativeGridModuleAccess.MoveCallback[] callbacks, Phaser start, Method method, Object value)
            throws InterruptedException, TimeoutException {
        Object[] args = {value};
        for (NativeGridModuleAccess.MoveCallback callback : callbacks) {
            start.awaitAdvanceInterruptibly(start.arrive(), 5, TimeUnit.SECONDS);
            assertNull(callback.invoke(null, method, args));
        }
        return null;
    }
}
