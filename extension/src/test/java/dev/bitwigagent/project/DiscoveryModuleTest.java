package dev.bitwigagent.project;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.host.Dialogs;
import dev.bitwigagent.host.FakeDialogs;
import java.nio.file.Path;
import java.util.List;
import java.util.Set;
import java.util.function.Supplier;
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

    @Test
    void statusReportsProjectFileAndBindingAndDegradesWhenUnavailable() {
        Path saved = Path.of(TestPaths.absolute("/projects/Song/Song.bwproject"));
        JsonObject bound = status(PortHandle.of(projectFileAccess(() -> saved, null)));
        assertEquals("file", bound.get("projectBinding").getAsString());
        assertEquals(saved.toString(), bound.get("projectFile").getAsString());

        JsonObject untitled = status(PortHandle.of(projectFileAccess(() -> null, null)));
        assertEquals("untitled", untitled.get("projectBinding").getAsString());
        assertTrue(untitled.get("projectFile").isJsonNull());

        for (Reason reason : new Reason[] {Reason.HOST_MISMATCH, Reason.NATIVE_UNAVAILABLE}) {
            JsonObject unavailable = status(op -> {
                throw Errors.notApplied(reason, "unavailable");
            });
            assertEquals("unknown", unavailable.get("projectBinding").getAsString());
            assertTrue(unavailable.get("projectFile").isJsonNull());
        }

        JsonObject executeUnavailable = status(PortHandle.of(projectFileAccess(() -> saved, () -> {
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "not ready");
        })));
        assertEquals("unknown", executeUnavailable.get("projectBinding").getAsString());
        assertTrue(executeUnavailable.get("projectFile").isJsonNull());

        for (Reason reason : new Reason[] {Reason.NOT_READY, Reason.NATIVE_UNAVAILABLE, Reason.HOST_MISMATCH}) {
            JsonObject unreadable = status(PortHandle.of(projectFileAccess(
                    () -> {
                        throw Errors.notApplied(reason, "unreadable");
                    },
                    null)));
            assertEquals("unknown", unreadable.get("projectBinding").getAsString());
            assertTrue(unreadable.get("projectFile").isJsonNull());
        }
    }

    @Test
    void statusDoesNotSwallowNonDegradingErrorsFromProjectFileLookup() {
        HostFixture fixture = new HostFixture();
        DiscoveryModule deadlinePort = fixture.services.discoveryModule(HostFixture.SPECS, null, op -> {
            throw Errors.notApplied(Reason.DEADLINE, "expired");
        });
        HostOperation deadlineOp = fixture.submit(deadlinePort, "status", new JsonObject());
        fixture.drain();
        assertRpcError("deadline", deadlineOp);

        DiscoveryModule busyExecute = fixture.services.discoveryModule(
                HostFixture.SPECS, null, PortHandle.of(projectFileAccess(() -> null, () -> {
                    throw Errors.notApplied(Reason.BUSY, "busy");
                })));
        HostOperation busyExecOp = fixture.submit(busyExecute, "status", new JsonObject());
        fixture.drain();
        assertRpcError("busy", busyExecOp);

        DiscoveryModule busyRead = fixture.services.discoveryModule(
                HostFixture.SPECS,
                null,
                PortHandle.of(projectFileAccess(
                        () -> {
                            throw Errors.notApplied(Reason.BUSY, "busy");
                        },
                        null)));
        HostOperation busyReadOp = fixture.submit(busyRead, "status", new JsonObject());
        fixture.drain();
        assertRpcError("busy", busyReadOp);
    }

    private static JsonObject status(PortHandle<ProjectModule.SaveAsAccess> saveAs) {
        HostFixture fixture = new HostFixture();
        DiscoveryModule module = fixture.services.discoveryModule(HostFixture.SPECS, null, saveAs);
        return fixture.settle(module, "status", new JsonObject());
    }

    private static ProjectModule.SaveAsAccess projectFileAccess(Supplier<Path> file, Runnable onExecute) {
        return new ProjectModule.SaveAsAccess() {
            @Override
            public void execute(Runnable work) {
                if (onExecute != null) onExecute.run();
                work.run();
            }

            @Override
            public void provenance(JsonObject out) {}

            @Override
            public Path projectsRoot() {
                throw new UnsupportedOperationException();
            }

            @Override
            public Path projectFile(Object projectProxy) {
                return file.get();
            }

            @Override
            public void save(
                    Object projectProxy,
                    Path dispatchPath,
                    boolean collectExternal,
                    boolean collectPackaged,
                    Runnable beforeDispatch,
                    ProjectModule.Completion done) {
                throw new UnsupportedOperationException();
            }

            @Override
            public void open(Path path, Runnable beforeDispatch, ProjectModule.Completion done) {
                throw new UnsupportedOperationException();
            }
        };
    }
}
