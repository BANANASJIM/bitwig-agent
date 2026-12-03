package dev.bitwigagent.project;

import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.host.Dialogs;
import dev.bitwigagent.host.FakeDialogs;
import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;

public final class DiscoveryModuleTest {
    private static final class Section implements HostModule {
        HostOperation seen;

        @Override
        public Set<String> methods() {
            return Set.of();
        }

        @Override
        public void validate(String method, JsonObject params) {}

        @Override
        public void dispatch(HostOperation operation, String method, JsonObject params) {}

        @Override
        public void status(HostOperation operation, JsonObject out, boolean full) {
            seen = operation;
            out.addProperty("full", full);
        }
    }

    @Test
    void statusHooksReceiveTheOperation() {
        Section section = new Section();
        HostOperation operation = new HostOperation(Long.MAX_VALUE);
        JsonObject out = new JsonObject();
        DiscoveryModule.addDomainSections(operation, out, List.of(section), true);
        assertSame(operation, section.seen);
        assertEquals(true, out.get("full").getAsBoolean());
    }

    @Test
    void anOpenDialogIsReportedAndMakesTheProjectNotReady() {
        JsonObject out = new JsonObject();
        out.addProperty("projectReady", true);
        out.addProperty("projectReadyReason", "settled");
        DiscoveryModule.dialog(out, new Dialogs.Seen(true, FakeDialogs.TEMPO));
        assertEquals(true, out.get("dialogOpen").getAsBoolean());
        assertEquals(FakeDialogs.TEMPO.json(), out.get("dialog"));
        assertEquals(false, out.get("projectReady").getAsBoolean());
        assertEquals("modal_dialog", out.get("projectReadyReason").getAsString());
    }

    @Test
    void noDialogLeavesReadinessAndAnUnobservableOneIsNull() {
        JsonObject none = new JsonObject();
        none.addProperty("projectReady", true);
        DiscoveryModule.dialog(none, new Dialogs.Seen(true, null));
        assertEquals(false, none.get("dialogOpen").getAsBoolean());
        assertEquals(true, none.get("projectReady").getAsBoolean());
        assertFalse(none.has("dialog"));
        JsonObject unknown = new JsonObject();
        DiscoveryModule.dialog(unknown, new Dialogs.Seen(false, null));
        assertTrue(unknown.get("dialogOpen").isJsonNull());
    }
}
