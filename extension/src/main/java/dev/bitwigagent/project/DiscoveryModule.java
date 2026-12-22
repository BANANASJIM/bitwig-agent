package dev.bitwigagent.project;

import static dev.bitwigagent.core.HostLimits.*;
import static dev.bitwigagent.core.Results.*;

import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.core.BuildInfo;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.grid.GridTopologyQuarantine;
import dev.bitwigagent.host.Dialogs;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.host.TrackWindow;
import java.nio.file.Path;
import java.util.*;
import java.util.function.BiConsumer;
import java.util.function.Consumer;

/** status: the brief project state, and with detail full the implemented surface plus each domain's section. */
public final class DiscoveryModule implements HostModule {
    static final Set<String> METHODS = Set.of("status");
    private static final BuildInfo BUILD = BuildInfo.load();
    private static final GridTopologyQuarantine GRID_HOLDS = new GridTopologyQuarantine();

    static final class ProjectFile {
        static final ProjectFile UNKNOWN = new ProjectFile("unknown", null);
        final String binding;
        final Path path;

        private ProjectFile(String binding, Path path) {
            this.binding = binding;
            this.path = path;
        }

        static ProjectFile observed(Path path) {
            return path == null ? new ProjectFile("untitled", null) : new ProjectFile("file", path);
        }
    }

    private final ControllerHost host;
    private final Scheduler scheduler;
    private final Application application;
    private final Transport transport;
    private final Project project;
    private final TrackWindow window;
    private final ProjectState projectState;
    private final Dialogs dialogs;
    private final PortHandle<ProjectModule.SaveAsAccess> saveAs;
    private final MethodSpecs specs;
    private final Holds holds;
    private final List<HostModule> domains;
    private final BiConsumer<HostOperation, JsonObject> provenance;

    public DiscoveryModule(
            ControllerHost host,
            Scheduler scheduler,
            Application application,
            Transport transport,
            Project project,
            TrackWindow window,
            ProjectState projectState,
            Dialogs dialogs,
            PortHandle<ProjectModule.SaveAsAccess> saveAs,
            MethodSpecs specs,
            Holds holds,
            List<HostModule> domains,
            BiConsumer<HostOperation, JsonObject> provenance) {
        this.host = host;
        this.scheduler = scheduler;
        this.application = application;
        this.transport = transport;
        this.project = project;
        this.window = window;
        this.projectState = projectState;
        this.dialogs = dialogs;
        this.saveAs = saveAs;
        this.specs = specs;
        this.holds = holds;
        this.domains = domains;
        this.provenance = provenance;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {
        Params.fields(params, Set.of(), Set.of("detail"));
    }

    @Override
    public void dispatch(HostOperation operation, String method, JsonObject params) {
        dialogs.read(
                operation,
                seen -> readProjectFile(
                        operation,
                        file -> operation.result.complete(status(operation, params.has("detail"), seen, file))));
    }

    private void readProjectFile(HostOperation operation, Consumer<ProjectFile> then) {
        ProjectModule.SaveAsAccess port = saveAsPort(operation);
        if (port == null) {
            then.accept(ProjectFile.UNKNOWN);
            return;
        }
        try {
            scheduler.afterNative(operation, port::execute, () -> observeProjectFile(port), then);
        } catch (RpcException unavailable) {
            if (!bindingUnavailable(unavailable)) throw unavailable;
            then.accept(ProjectFile.UNKNOWN);
        }
    }

    private ProjectModule.SaveAsAccess saveAsPort(HostOperation operation) {
        try {
            return saveAs.get(operation);
        } catch (RpcException unavailable) {
            if (!bindingUnavailable(unavailable)) throw unavailable;
            return null;
        }
    }

    private ProjectFile observeProjectFile(ProjectModule.SaveAsAccess port) {
        try {
            return ProjectFile.observed(port.projectFile(project));
        } catch (RpcException unavailable) {
            if (!bindingUnavailable(unavailable) && !unavailable.is(Reason.NOT_READY)) throw unavailable;
            return ProjectFile.UNKNOWN;
        }
    }

    private static boolean bindingUnavailable(RpcException error) {
        return error.is(Reason.NATIVE_UNAVAILABLE) || error.is(Reason.HOST_MISMATCH);
    }

    private JsonObject status(HostOperation operation, boolean full, Dialogs.Seen seen, ProjectFile file) {
        JsonObject result = new JsonObject();
        result.addProperty("hostVersion", host.getHostVersion());
        provenance.accept(operation, result);
        result.addProperty("projectName", application.projectName().get());
        projectFile(result, file);
        result.addProperty("engineActive", application.hasActiveEngine().get());
        result.addProperty("playing", transport.isPlaying().get());
        for (Map.Entry<String, JsonElement> e :
                Results.readiness(projectState.readiness()).entrySet()) result.add(e.getKey(), e.getValue());
        dialog(result, seen);
        result.add("projectModified", Results.modified(projectState.modified()));
        result.addProperty("apiVersion", 25);
        result.add("extension", BUILD.toJson());
        result.add("instance", Results.instance());
        result.addProperty("trackWindowCapacity", TRACKS);
        result.addProperty("deviceWindowCapacity", DEVICES);
        result.add("holds", holds(holds, GRID_HOLDS));
        addDomainSections(operation, result, domains, full);
        if (full) implementation(result);
        return result;
    }

    static void projectFile(JsonObject result, ProjectFile file) {
        result.add("projectFile", file.path == null ? JsonNull.INSTANCE : new JsonPrimitive(file.path.toString()));
        result.addProperty("projectBinding", file.binding);
    }

    static void dialog(JsonObject result, Dialogs.Seen seen) {
        result.add("dialogOpen", seen.observed ? new JsonPrimitive(seen.dialog != null) : JsonNull.INSTANCE);
        if (seen.dialog == null) return;
        result.add("dialog", seen.dialog.json());
        result.addProperty("projectReady", false);
        result.addProperty("projectReadyReason", "modal_dialog");
    }

    static void addDomainSections(HostOperation operation, JsonObject out, List<HostModule> domains, boolean full) {
        for (HostModule domain : domains) domain.status(operation, out, full);
    }

    /** Every hold: the id ack takes, whether ack accepts it, what is held; Grid devices from the process marker. */
    public static JsonArray holds(Holds holds, GridTopologyQuarantine grid) {
        JsonArray out = new JsonArray();
        for (Holds.View hold : holds.list()) {
            JsonObject row = new JsonObject();
            row.addProperty("id", hold.id);
            row.addProperty("ackable", hold.ackable);
            row.addProperty("description", hold.description);
            out.add(row);
        }
        for (JsonObject device : grid.quarantinedDevices()) {
            JsonObject row = new JsonObject();
            row.addProperty(
                    "id", GridTopologyQuarantine.holdId(device.get("device").getAsString()));
            row.addProperty("ackable", true);
            row.addProperty(
                    "description",
                    "A Grid topology edit on a device of track "
                            + device.get("trackId").getAsString()
                            + " has an unknown outcome; ack re-verifies the graph first.");
            out.add(row);
        }
        return out;
    }

    /** The implemented methods, bounded windows and units; native binding availability comes from each module's section. */
    private void implementation(JsonObject result) {
        JsonArray methods = new JsonArray();
        JsonObject byDomain = new JsonObject();
        for (String method : specs.methods()) {
            methods.add(method);
            String domain = method.contains(".") ? method.substring(0, method.indexOf('.')) : "discovery";
            if (!byDomain.has(domain)) byDomain.add(domain, new JsonArray());
            byDomain.getAsJsonArray(domain).add(method);
        }
        result.add("methods", methods);
        result.add("domains", byDomain);
        JsonObject windows = new JsonObject();
        windows.add("tracks", window(window.offset(), TRACKS, window.total()));
        windows.addProperty("devicesPerTrack", DEVICES);
        windows.addProperty("launcherSlotsPerTrack", SCENES);
        windows.addProperty("sendsPerTrack", SENDS);
        windows.addProperty("trackScope", "flat_track_bank");
        windows.addProperty("deviceScope", "top_level");
        windows.addProperty("indexBase", 0);
        result.add("windows", windows);
        JsonObject units = new JsonObject();
        units.addProperty("normalizedValues", "0_to_1");
        units.addProperty("directParameterResolution", RESOLUTION);
        units.addProperty("transportTempo", "beats_per_minute");
        units.addProperty("transportPosition", "quarter_note_beats");
        units.addProperty("clipLength", "quarter_note_beats");
        units.addProperty("noteDuration", "quarter_note_beats");
        units.addProperty("noteOnset", "absolute_quarter_note_beats_on_explicit_step_grid");
        units.addProperty("noteWindowPosition", "steps_at_explicit_stepSize");
        units.addProperty("noteVelocity", "midi_1_to_127_integer_same_unit_as_notes.set");
        units.addProperty("notePitch", "midi_0_to_127");
        result.add("units", units);
        result.addProperty("parameterIdentityScope", "observed_bank_proxy_context_not_persistent_device_identity");
        result.addProperty("writeSemantics", "absolute_or_explicit_command_no_automatic_retries");
        result.addProperty(
                "evidence",
                "Runtime implementation discovery only; not per-method host verification or full interface coverage.");
    }
}
