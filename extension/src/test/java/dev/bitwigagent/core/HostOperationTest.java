package dev.bitwigagent.core;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;

public final class HostOperationTest {
    private static JsonObject result(Outcome outcome) {
        JsonObject out = new JsonObject();
        out.addProperty("outcome", outcome.wire());
        return out;
    }

    @Test
    void theWitnessSeesAnUnknownResultBeforeItIsDelivered() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        List<Runnable> deliveries = new ArrayList<>();
        op.witness = (seen, unknown, deliver) -> {
            assertSame(op, seen);
            unknown.addProperty("seen", true);
            deliveries.add(deliver);
        };
        assertTrue(op.result.complete(result(Outcome.UNKNOWN)));
        assertFalse(op.result.isDone(), "held until the witness delivers it");
        deliveries.get(0).run();
        assertTrue(op.result.join().get("seen").getAsBoolean());
        assertEquals(1, deliveries.size());
    }

    @Test
    void otherResultsAreDeliveredAtOnce() {
        for (JsonObject value : List.of(result(Outcome.NOT_APPLIED), new JsonObject())) {
            HostOperation op = new HostOperation(Long.MAX_VALUE);
            op.witness = (seen, unknown, deliver) -> fail("only an unknown result is witnessed");
            assertTrue(op.result.complete(value));
            assertSame(value, op.result.join());
        }
    }

    @Test
    void aSecondUnknownCompletionIsNotWitnessedAgain() {
        HostOperation op = new HostOperation(Long.MAX_VALUE);
        int[] seen = {0};
        op.witness = (operation, unknown, deliver) -> {
            seen[0]++;
            deliver.run();
        };
        op.result.complete(result(Outcome.UNKNOWN));
        assertFalse(op.result.complete(result(Outcome.UNKNOWN)));
        assertEquals(1, seen[0]);
    }
}
