package dev.bitwigagent;

import com.bitwig.extension.controller.api.*;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.actions.ActionModule;
import dev.bitwigagent.actions.DialogModule;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.arranger.ArrangerSelection;
import dev.bitwigagent.arranger.ArrangerTime;
import dev.bitwigagent.arranger.MarkerModule;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.core.SchemaValidator;
import dev.bitwigagent.device.ChainModule;
import dev.bitwigagent.device.DeviceChainModule;
import dev.bitwigagent.device.DeviceListModule;
import dev.bitwigagent.device.DeviceModule;
import dev.bitwigagent.device.ModulatorEditModule;
import dev.bitwigagent.device.ModulatorModule;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.device.NativeRemoteValues;
import dev.bitwigagent.device.ParameterModule;
import dev.bitwigagent.device.ParameterResolver;
import dev.bitwigagent.device.PresetSaveModule;
import dev.bitwigagent.device.RemoteModule;
import dev.bitwigagent.device.SamplerModule;
import dev.bitwigagent.grid.GridModule;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.Dialogs;
import dev.bitwigagent.host.LauncherStructureLock;
import dev.bitwigagent.host.ProjectState;
import dev.bitwigagent.host.SelectionLease;
import dev.bitwigagent.host.TrackEpochs;
import dev.bitwigagent.host.TrackRefs;
import dev.bitwigagent.host.TrackWindow;
import dev.bitwigagent.host.TransportSafety;
import dev.bitwigagent.launcher.ClipCommands;
import dev.bitwigagent.launcher.ClipFades;
import dev.bitwigagent.launcher.ClipGain;
import dev.bitwigagent.launcher.ClipModule;
import dev.bitwigagent.launcher.ClipPitch;
import dev.bitwigagent.launcher.ClipSlicer;
import dev.bitwigagent.launcher.ClipTempo;
import dev.bitwigagent.launcher.LaunchClock;
import dev.bitwigagent.launcher.LauncherCopies;
import dev.bitwigagent.launcher.LauncherModule;
import dev.bitwigagent.launcher.LauncherSettingsModule;
import dev.bitwigagent.launcher.LauncherState;
import dev.bitwigagent.launcher.LauncherTargets;
import dev.bitwigagent.launcher.NativeNotes;
import dev.bitwigagent.launcher.NoteModule;
import dev.bitwigagent.launcher.SceneModule;
import dev.bitwigagent.launcher.SceneWindowLease;
import dev.bitwigagent.mix.MeterModule;
import dev.bitwigagent.mix.MixModule;
import dev.bitwigagent.mix.TrackLifecycleModule;
import dev.bitwigagent.mix.TrackListModule;
import dev.bitwigagent.mix.TrackParents;
import dev.bitwigagent.mix.TrackReshapeModule;
import dev.bitwigagent.nativehost.NativePorts;
import dev.bitwigagent.project.ContextModule;
import dev.bitwigagent.project.DiscoveryModule;
import dev.bitwigagent.project.KeySignatureModule;
import dev.bitwigagent.project.MidiExportModule;
import dev.bitwigagent.project.ProjectModule;
import dev.bitwigagent.project.ProjectReadModule;
import dev.bitwigagent.recovery.AckModule;
import dev.bitwigagent.recovery.JobsModule;
import dev.bitwigagent.render.RenderModule;
import dev.bitwigagent.routing.RoutingModule;
import dev.bitwigagent.rpc.RpcServer;
import dev.bitwigagent.transport.TransportModule;
import java.util.*;
import java.util.concurrent.CompletableFuture;

/** Composition and the single network-to-host boundary; domain state belongs to modules. */
public final class HostBridge implements RpcServer.Handler, AutoCloseable {
    private final MethodSpecs specs;
    private final Scheduler scheduler;
    private final TransportSafety transportSafety;
    private final ProjectState projectState;
    private final Dialogs dialogs;
    private final TrackParents trackParents;
    private final Map<String, HostModule> modules = new HashMap<>();
    private final List<HostModule> domains = new ArrayList<>();

    public HostBridge(ControllerHost host, MethodSpecs specs) {
        this(host, specs, System::nanoTime);
    }

    /** {@code clock} is the monotonic nanosecond clock that request deadlines are measured on. */
    HostBridge(ControllerHost host, MethodSpecs specs, java.util.function.LongSupplier clock) {
        this.specs = specs;
        scheduler = new Scheduler(host, clock);
        Application application = host.createApplication();
        Transport transport = host.createTransport();
        Project project = host.getProject();
        TrackWindow window = new TrackWindow(host);
        TrackEpochs epochs = new TrackEpochs(window);
        projectState = new ProjectState(application, project, window, scheduler);
        transportSafety = new TransportSafety(transport);
        TrackRefs trackRefs = new TrackRefs(window);
        DeviceSources sources = new DeviceSources(window, trackRefs, projectState);
        NativePorts natives = new NativePorts(host, scheduler);
        dialogs = new Dialogs(scheduler, natives.dialogs());
        trackParents = new TrackParents(scheduler, window, natives.trackParents());
        NativeChains chains = new NativeChains(scheduler, sources, transportSafety, natives.chains());
        SelectionLease selection = new SelectionLease();
        Holds holds = new Holds();
        LauncherStructureLock lock = new LauncherStructureLock(selection, holds);
        GridModule grid = new GridModule(scheduler, sources, transportSafety, natives.grid());
        RemoteModule remotes = new RemoteModule(
                host,
                scheduler,
                window,
                sources,
                transportSafety,
                new NativeRemoteValues(natives.remotePages(), chains),
                grid);
        ModulatorEditModule modulatorEdits =
                new ModulatorEditModule(scheduler, sources, transportSafety, natives.modulatorEdits());
        ParameterModule parameters = new ParameterModule(
                scheduler, sources, chains, trackRefs, window, transportSafety, remotes, modulatorEdits);
        register(parameters);
        ParameterResolver parameterResolver = new ParameterResolver(sources, trackRefs, window, parameters, remotes);
        register(remotes);
        String jobSession = JobsModule.newSession();
        ProjectModule projectModule =
                new ProjectModule(scheduler, application, project, projectState, natives.saveAs(), holds, jobSession);
        register(new DiscoveryModule(
                host,
                scheduler,
                application,
                transport,
                project,
                window,
                projectState,
                dialogs,
                natives.saveAs(),
                specs,
                holds,
                domains,
                natives::provenance));
        register(new DeviceListModule(window, trackRefs, chains));
        register(new DeviceChainModule(scheduler, window, trackRefs, sources, chains, transportSafety, remotes));
        register(new ChainModule(scheduler, chains, transportSafety));
        register(new ActionModule(scheduler, application, projectState, selection));
        register(new DialogModule(scheduler, application, dialogs, holds));
        register(projectModule);
        register(new MidiExportModule(scheduler, project, natives.midiExport()));
        register(new KeySignatureModule(scheduler, project, transportSafety, natives.keySignature(), holds));
        MixModule mix = new MixModule(
                host, scheduler, window, trackRefs, selection, natives.automation(), natives.trackSelection());
        TransportModule transportModule = new TransportModule(
                transport, host.createGroove(), application, scheduler, transportSafety, projectState, mix::armed);
        register(transportModule);
        register(mix);
        register(new TrackListModule(window, trackRefs, mix));
        register(new TrackLifecycleModule(
                scheduler,
                window,
                trackRefs,
                application,
                transportSafety,
                selection,
                natives.trackGroup(),
                holds,
                mix));
        register(new TrackReshapeModule(
                scheduler, window, trackRefs, transportSafety, selection, natives.trackReshape(), mix));
        register(new DeviceModule(scheduler, sources, chains, selection, natives.deviceSelection()));
        register(new PresetSaveModule(scheduler, chains, natives.presetSave()));
        register(new SamplerModule(scheduler, chains, natives.sampler()));
        LauncherTargets launcherTargets =
                new LauncherTargets(window, trackRefs, new SceneWindowLease(window, scheduler));
        LaunchClock launchClock = new LaunchClock(transportModule, scheduler, transportSafety);
        LauncherState launcher = new LauncherState(
                host, scheduler, window, transportSafety, selection, lock, holds, launcherTargets, launchClock);
        register(new LauncherModule(launcher, trackRefs, application, transport));
        RenderModule render = new RenderModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                project,
                transportSafety,
                natives.render(),
                holds,
                launcher,
                new RenderModule.Playhead() {
                    public Double beats() {
                        JsonElement value = transportModule.observed("position");
                        return value == null ? null : value.getAsDouble();
                    }

                    public void seek(double beats) {
                        transport.setPosition(beats);
                    }
                },
                jobSession);
        MarkerModule markers = new MarkerModule(host, transport, scheduler, transportSafety, holds);
        ArrangerModule arranger = new ArrangerModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                projectState,
                transportSafety,
                natives.arranger(),
                holds,
                markers,
                transport,
                project,
                natives.automation());
        NoteModule notes = new NoteModule(launcher, new NativeNotes(natives.noteWrites()), arranger);
        ArrangerCopies copies = new ArrangerCopies(scheduler, arranger, natives.arrangerCopies(), natives.noteWrites());
        register(notes);
        register(new ClipModule(
                launcher,
                trackRefs,
                notes,
                new LauncherSettingsModule(
                        scheduler, window, epochs, transportSafety, natives.launcherSettings(), holds),
                arranger,
                new ClipCommands(launcher, application, natives.clipCommands(), natives.noteWrites(), specs.clipOps()),
                new ArrangerEdits(
                        scheduler,
                        arranger,
                        application,
                        host.createArrangerCursorClip(1, 1),
                        natives.arrangerEdits(),
                        natives.clipCommands(),
                        natives.noteWrites(),
                        transport),
                copies,
                new LauncherCopies(launcher, trackRefs, copies, natives.launcherCopies()),
                new ClipSlicer(launcher, trackRefs, arranger, natives.clipSlices(), natives.noteWrites()),
                new ClipTempo(launcher, arranger, natives.clipTempo(), transport),
                new ClipFades(launcher, arranger, natives.clipFades()),
                new ClipPitch(launcher, arranger, natives.clipPitch()),
                new ClipGain(launcher, arranger, natives.clipGain()),
                natives.clipImports()));
        register(new SceneModule(scheduler, window, transportSafety, lock, launcherTargets, project, launchClock));
        register(markers);
        register(new MeterModule(scheduler, window, epochs, trackRefs, transportSafety));
        register(arranger);
        register(new ArrangerTime(scheduler, arranger, natives.arrangerTime(), transport));
        register(new ArrangerSelection(scheduler, arranger, natives.arrangerSelection()));
        register(new AutomationModule(
                scheduler,
                window,
                epochs,
                project,
                launcher,
                parameterResolver,
                transportSafety,
                natives.automation(),
                holds,
                mix::send,
                mix::sendRefs));
        register(new RoutingModule(
                scheduler, window, epochs, trackRefs, sources, transportSafety, natives.routing(), holds, specs));
        register(render);
        register(new ProjectReadModule(scheduler, this::read, notes::readArranger));
        register(new ContextModule(scheduler, window, projectState, transportSafety, transportModule, mix, launcher));
        register(grid);
        register(new ModulatorModule(scheduler, sources, natives.modulators(), modulatorEdits));
        register(modulatorEdits);
        register(new AckModule(holds, grid));
        register(new JobsModule(render, projectModule));
        requireHandlersMatch();
        Reason.check(specs.vocabulary());
    }

    private void register(HostModule module) {
        domains.add(module);
        for (String method : module.methods()) {
            if (modules.putIfAbsent(method, module) != null)
                throw new IllegalStateException("Duplicate host method: " + method);
        }
    }

    private void requireHandlersMatch() {
        Set<String> unhandled = new TreeSet<>(specs.methods());
        unhandled.removeAll(modules.keySet());
        Set<String> unspecified = new TreeSet<>(modules.keySet());
        unspecified.removeAll(specs.methods());
        if (!unhandled.isEmpty() || !unspecified.isEmpty())
            throw new IllegalStateException(
                    "Protocol bundle and registered handlers differ; bundle methods without a handler: " + unhandled
                            + "; handlers without a bundle method: " + unspecified);
    }

    /** Validate a request against its schema and the module's rules; returns it with schema defaults filled. */
    JsonObject validate(String method, JsonObject params) {
        JsonObject filled = checkSchema(specs, method, params);
        modules.get(method).validate(method, filled);
        return filled;
    }

    public static JsonObject checkSchema(MethodSpecs specs, String method, JsonObject params) {
        try {
            return specs.get(method).params.apply(params);
        } catch (SchemaValidator.Violation violation) {
            throw Errors.invalid(violation.getMessage());
        }
    }

    @Override
    public CompletableFuture<JsonObject> handle(String method, JsonObject params, long deadlineNanos) {
        HostOperation operation =
                new HostOperation(deadlineNanos, specs.contains(method) ? specs.get(method).inspect : null);
        try {
            JsonObject copy = validate(method, params);
            HostModule module = modules.get(method);
            MethodSpecs.Spec spec = specs.get(method);
            operation.safetyAtEnqueue = transportSafety.observation();
            if (!spec.readOnly) operation.witness = dialogs::annotate;
            scheduler.schedule(
                    operation,
                    () -> {
                        preflight(method, operation);
                        Runnable run = () -> {
                            if (spec.projectWrite)
                                dialogs.admit(operation, () -> module.dispatch(operation, method, copy));
                            else module.dispatch(operation, method, copy);
                        };
                        if (spec.trackParents) trackParents.refresh(operation, run);
                        else run.run();
                    },
                    0);
        } catch (RuntimeException | Error error) {
            operation.fail(error);
        }
        return operation.result;
    }

    /**
     * A read method answering on a child of {@code parent}, validated as a request would be and dispatched at once
     * on the controller thread; for requests that compose reads (project.read). Failures come back in the future.
     */
    CompletableFuture<JsonObject> read(HostOperation parent, String method, JsonObject params) {
        HostOperation step = parent.child();
        try {
            JsonObject copy = validate(method, params);
            step.safetyAtEnqueue = transportSafety.observation();
            preflight(method, step);
            Runnable run = () -> modules.get(method).dispatch(step, method, copy);
            if (specs.get(method).trackParents) trackParents.refresh(step, run);
            else run.run();
        } catch (RuntimeException | Error error) {
            step.fail(error);
        }
        return step.result;
    }

    /**
     * What a method declares in its requires: structure writes need a settled project, launches an active engine, and
     * the declared transport state is admitted from the enqueue observation and now. Test seam.
     */
    void preflight(String method, HostOperation operation) {
        MethodSpecs.Spec spec = specs.get(method);
        if (spec.projectWrite) projectState.requireReady();
        if (spec.engineRequired) projectState.requireEngineActive(method);
        operation.transport = spec.transport;
        transportSafety.admit(operation);
    }

    /** Forward the host's output-update boundary once per domain, not once per RPC method. */
    public void flush() {
        for (HostModule module : domains) module.flush();
    }

    @Override
    public void close() {
        scheduler.close();
    }
}
