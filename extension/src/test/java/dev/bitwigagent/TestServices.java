package dev.bitwigagent;

import com.bitwig.extension.controller.api.*;
import com.google.gson.JsonObject;
import dev.bitwigagent.actions.DialogModule;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.arranger.ArrangerEdits;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.arranger.ArrangerSelection;
import dev.bitwigagent.arranger.ArrangerTime;
import dev.bitwigagent.arranger.MarkerModule;
import dev.bitwigagent.automation.AutomationLane;
import dev.bitwigagent.automation.AutomationModule;
import dev.bitwigagent.automation.AutomationPlan;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.MethodSpecs;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.device.ChainModule;
import dev.bitwigagent.device.DeviceChainModule;
import dev.bitwigagent.device.DeviceListModule;
import dev.bitwigagent.device.DeviceModule;
import dev.bitwigagent.device.FakeChains;
import dev.bitwigagent.device.ModulatorAdapter;
import dev.bitwigagent.device.ModulatorEditModule;
import dev.bitwigagent.device.ModulatorEditor;
import dev.bitwigagent.device.ModulatorModule;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.device.ParameterModule;
import dev.bitwigagent.device.ParameterResolver;
import dev.bitwigagent.device.PresetSaveModule;
import dev.bitwigagent.device.RemoteModule;
import dev.bitwigagent.device.SamplerModule;
import dev.bitwigagent.grid.GridAdapter;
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
import dev.bitwigagent.launcher.ClipImport;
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
import dev.bitwigagent.mix.TrackReshapeModule;
import dev.bitwigagent.nativehost.NativePorts;
import dev.bitwigagent.project.ContextModule;
import dev.bitwigagent.project.DiscoveryModule;
import dev.bitwigagent.project.KeySignatureModule;
import dev.bitwigagent.project.MidiExportModule;
import dev.bitwigagent.project.ProjectModule;
import dev.bitwigagent.recovery.AckModule;
import dev.bitwigagent.render.RenderModule;
import dev.bitwigagent.routing.RoutingModule;
import dev.bitwigagent.routing.RoutingPort;
import dev.bitwigagent.transport.TransportModule;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeSet;
import java.util.function.Function;
import java.util.function.LongSupplier;
import java.util.function.Predicate;
import java.util.function.Supplier;

/** The shared services a module test needs, wired as {@link HostBridge} wires them, with a factory per module. */
public final class TestServices {
    final ControllerHost host;
    public final Scheduler scheduler;
    final Application application;
    final Transport transport;
    final Project project;
    public final TrackWindow window;
    public final TrackEpochs epochs;
    public final ProjectState projectState;
    public final TransportSafety transportSafety;
    public final TrackRefs trackRefs;
    public final DeviceSources sources;
    final NativePorts natives;
    /** The simulated native document behind {@link #chains}, or null for a host without native access. */
    public final FakeChains nativeChains;

    public final NativeChains chains;
    public final SelectionLease selection;
    /** The simulated device selection devices.select reads back, or null for the unbound native port. */
    public DeviceModule.Selection deviceSelection;
    /** The simulated native track selection tracks.select reads back, or null for the unbound native port. */
    public MixModule.Selection trackSelection;

    public final Holds holds = new Holds();
    final LauncherStructureLock lock;
    private LauncherTargets launcherTargets;
    private LauncherState launcherState;
    private LaunchClock launchClock;

    public TestServices(ControllerHost host, LongSupplier clock) {
        this(host, clock, new FakeChains());
    }

    public TestServices(ControllerHost host, LongSupplier clock, FakeChains nativeChains) {
        this.host = host;
        this.nativeChains = nativeChains;
        scheduler = new Scheduler(host, clock);
        application = host.createApplication();
        transport = host.createTransport();
        project = host.getProject();
        window = new TrackWindow(host);
        epochs = new TrackEpochs(window);
        projectState = new ProjectState(application, project, window, scheduler);
        transportSafety = new TransportSafety(transport);
        trackRefs = new TrackRefs(window);
        sources = new DeviceSources(window, trackRefs, projectState);
        natives = new NativePorts(host, scheduler);
        chains = new NativeChains(scheduler, sources, transportSafety, port(nativeChains, natives.chains()));
        deviceSelection = nativeChains;
        selection = new SelectionLease();
        lock = new LauncherStructureLock(selection, holds);
    }

    /** What HostBridge does for a request: capture the safety state, then queue the dispatch. */
    public void enqueue(HostOperation operation, Runnable dispatch) {
        operation.safetyAtEnqueue = transportSafety.observation();
        scheduler.schedule(operation, dispatch, 0);
    }

    /** Queue a validated request as the bridge does: the method's declared transport state is admitted first. */
    public void enqueue(HostOperation operation, HostModule module, String method, JsonObject params) {
        operation.transport = HostFixture.SPECS.get(method).transport;
        enqueue(operation, () -> {
            transportSafety.admit(operation);
            module.dispatch(operation, method, params);
        });
    }

    public ArrangerModule arranger(ArrangerModule.Access access) {
        return arranger(access, signatures(Map.of()));
    }

    public ArrangerModule arranger(ArrangerModule.Access access, AutomationModule.Access lanes) {
        return new ArrangerModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                projectState,
                transportSafety,
                port(access, natives.arranger()),
                holds,
                marker(),
                transport,
                project,
                port(lanes, natives.automation()));
    }

    /** A time signature lane holding these changes (beat to display), each point valued by its beat. */
    public static AutomationModule.Access signatures(Map<Double, String> changes) {
        return lane(() -> {
            List<AutomationLane.Point> points = new ArrayList<>();
            for (double beat : new TreeSet<>(changes.keySet()))
                points.add(new AutomationLane.Point(beat, beat / 1000, false, 0));
            return new AutomationLane.Observed(
                    true,
                    points,
                    Map.of(),
                    n -> changes.get(n * 1000),
                    new JsonObject(),
                    AutomationLane.Values.CONTINUOUS,
                    n -> n,
                    shown -> AutomationLane.Parsed.UNPARSEABLE,
                    List.of());
        });
    }

    /** A transport lane whose read fails with {@code error}. */
    public static AutomationModule.Access failing(RuntimeException error) {
        return lane(() -> {
            throw error;
        });
    }

    private static AutomationModule.Access lane(Supplier<AutomationLane.Observed> read) {
        return new AutomationModule.Access() {
            @Override
            public void execute(Runnable work) {
                work.run();
            }

            @Override
            public AutomationLane.Span place(Object proxy, String trackId, JsonObject clip, Runnable check) {
                throw new UnsupportedOperationException("a listing reads no clip");
            }

            @Override
            public AutomationLane.Observed read(
                    Object proxy,
                    String trackId,
                    AutomationModule.Target target,
                    List<String> displays,
                    Runnable check) {
                check.run();
                return read.get();
            }

            @Override
            public AutomationModule.Edited edit(
                    Object proxy,
                    String trackId,
                    AutomationModule.Target target,
                    List<String> displays,
                    Function<AutomationLane.Observed, AutomationPlan.Write> plan,
                    Runnable check,
                    Runnable beforeWrite) {
                throw new UnsupportedOperationException("a listing only reads");
            }

            @Override
            public AutomationModule.Inserted insert(
                    Object proxy,
                    String trackId,
                    AutomationModule.Target target,
                    Predicate<AutomationLane.Observed> create,
                    Runnable check,
                    Runnable beforeWrite) {
                throw new UnsupportedOperationException("a listing only reads");
            }

            @Override
            public List<String> midiLanes(Object trackProxy, String trackId, Runnable check) {
                throw new UnsupportedOperationException("a listing reads only the time signature lane");
            }

            @Override
            public AutomationModule.Lanes lanes(
                    Object trackProxy,
                    String trackId,
                    List<AutomationModule.Target> candidates,
                    List<DeviceSources.Source> devices,
                    Runnable check) {
                throw new UnsupportedOperationException("a listing reads only the time signature lane");
            }
        };
    }

    public AutomationModule automation(AutomationModule.Access access) {
        RemoteModule remotes = remote();
        return new AutomationModule(
                scheduler,
                window,
                epochs,
                project,
                launcherState(),
                parameterResolver(parameters(remotes), remotes),
                transportSafety,
                port(access, natives.automation()),
                holds,
                sends,
                sendRefs);
    }

    /** The sends an automation module locates by send ref. */
    public java.util.function.Function<JsonObject, AutomationModule.Send> sends = ref -> {
        throw dev.bitwigagent.core.Errors.targetNotFound(ref, "No send exists at that index.");
    };

    /** The refs of the sends in a track's observed send window, for the automation lanes of a track. */
    public java.util.function.Function<JsonObject, List<JsonObject>> sendRefs = ref -> List.of();

    public DeviceModule device() {
        return new DeviceModule(
                scheduler, sources, chains, selection, port(deviceSelection, natives.deviceSelection()));
    }

    public DeviceListModule deviceList() {
        return new DeviceListModule(window, trackRefs, chains);
    }

    public ChainModule chainEdits() {
        return new ChainModule(scheduler, chains, transportSafety);
    }

    public DeviceChainModule deviceChain() {
        return deviceChain(null);
    }

    public DeviceChainModule deviceChain(RemoteModule remotes) {
        return new DeviceChainModule(scheduler, window, trackRefs, sources, chains, transportSafety, remotes);
    }

    public RemoteModule remote() {
        return new RemoteModule(host, scheduler, window, sources, transportSafety);
    }

    public RemoteModule remote(RemoteModule.NativeValues nativeValues, HostModule nativePages) {
        return new RemoteModule(host, scheduler, window, sources, transportSafety, nativeValues, nativePages);
    }

    public AckModule ack(GridModule grid) {
        return new AckModule(holds, grid);
    }

    public GridModule grid(GridAdapter adapter) {
        return new GridModule(scheduler, sources, transportSafety, port(adapter, natives.grid()));
    }

    /** The scene window lease and the refs resolved through it, shared by every launcher module of one test. */
    public LauncherTargets launcherTargets() {
        if (launcherTargets == null)
            launcherTargets = new LauncherTargets(window, trackRefs, new SceneWindowLease(window, scheduler));
        return launcherTargets;
    }

    public LaunchClock launchClock() {
        if (launchClock == null) launchClock = new LaunchClock(transportModule(), scheduler, transportSafety);
        return launchClock;
    }

    public LauncherState launcherState() {
        if (launcherState == null)
            launcherState = new LauncherState(
                    host, scheduler, window, transportSafety, selection, lock, holds, launcherTargets(), launchClock());
        return launcherState;
    }

    public LauncherModule launcher() {
        return new LauncherModule(launcherState(), trackRefs, application, transport);
    }

    /** {@code access} null: the bindings are tried on the test host, which fails closed to the public setters. */
    public NoteModule notes(NativeNotes.Access access) {
        return new NoteModule(launcherState(), new NativeNotes(port(access, natives.noteWrites())), arranger(null));
    }

    public ClipModule clips(LauncherSettingsModule.Access settings, ArrangerModule.Access arranger) {
        return clips(settings, arranger, null);
    }

    public ClipModule clips(
            LauncherSettingsModule.Access settings, ArrangerModule.Access arranger, NativeNotes.Access notes) {
        return clips(settings, arranger, notes, null);
    }

    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands) {
        return clips(settings, arranger, notes, commands, null);
    }

    /**
     * {@code commands}, {@code notes} and {@code edits} null: their bindings are tried on the test host, which fails
     * closed; the host must then still make the arranger cursor clip.
     */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits) {
        return clips(settings, arranger, notes, commands, edits, null);
    }

    /** {@code copies} null: the arranger copy bindings are tried on the test host, which fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies) {
        return clips(settings, arranger, notes, commands, edits, copies, null);
    }

    /** {@code launcherCopies} null: the arranger to launcher copy bindings are tried on the test host, which fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies,
            LauncherCopies.Access launcherCopies) {
        return clips(settings, arranger, notes, commands, edits, copies, launcherCopies, null);
    }

    /** {@code slices} null: the clip slice bindings are tried on the test host, which fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies,
            LauncherCopies.Access launcherCopies,
            ClipSlicer.Access slices) {
        return clips(settings, arranger, notes, commands, edits, copies, launcherCopies, slices, null);
    }

    /** {@code tempo} null: the clip tempo bindings are tried on the test host, which fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies,
            LauncherCopies.Access launcherCopies,
            ClipSlicer.Access slices,
            ClipTempo.Access tempo) {
        return clips(settings, arranger, notes, commands, edits, copies, launcherCopies, slices, tempo, null, null);
    }

    /** {@code fades} or {@code pitch} null: those bindings, and gain's, are tried on the test host, which fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies,
            LauncherCopies.Access launcherCopies,
            ClipSlicer.Access slices,
            ClipTempo.Access tempo,
            ClipFades.Access fades,
            ClipPitch.Access pitch) {
        return clips(
                settings,
                arranger,
                notes,
                commands,
                edits,
                copies,
                launcherCopies,
                slices,
                tempo,
                fades,
                pitch,
                null,
                null);
    }

    /** {@code gain} or {@code imports} null: those bindings are the production ports, which the test host fails closed. */
    public ClipModule clips(
            LauncherSettingsModule.Access settings,
            ArrangerModule.Access arranger,
            NativeNotes.Access notes,
            ClipCommands.Access commands,
            ArrangerEdits.Access edits,
            ArrangerCopies.Access copies,
            LauncherCopies.Access launcherCopies,
            ClipSlicer.Access slices,
            ClipTempo.Access tempo,
            ClipFades.Access fades,
            ClipPitch.Access pitch,
            ClipGain.Access gain,
            PortHandle<ClipImport.Access> imports) {
        ArrangerModule lanes = arranger(arranger);
        ArrangerCopies arrangerCopies = new ArrangerCopies(
                scheduler, lanes, port(copies, natives.arrangerCopies()), port(notes, natives.noteWrites()));
        return new ClipModule(
                launcherState(),
                trackRefs,
                notes(notes),
                launcherSettings(settings),
                lanes,
                new ClipCommands(
                        launcherState(),
                        application,
                        port(commands, natives.clipCommands()),
                        port(notes, natives.noteWrites()),
                        HostFixture.SPECS.clipOps()),
                new ArrangerEdits(
                        scheduler,
                        lanes,
                        application,
                        host.createArrangerCursorClip(1, 1),
                        port(edits, natives.arrangerEdits()),
                        port(commands, natives.clipCommands()),
                        port(notes, natives.noteWrites()),
                        transport),
                arrangerCopies,
                new LauncherCopies(
                        launcherState(), trackRefs, arrangerCopies, port(launcherCopies, natives.launcherCopies())),
                new ClipSlicer(
                        launcherState(),
                        trackRefs,
                        lanes,
                        port(slices, natives.clipSlices()),
                        port(notes, natives.noteWrites())),
                new ClipTempo(launcherState(), lanes, port(tempo, natives.clipTempo()), transport),
                new ClipFades(launcherState(), lanes, port(fades, natives.clipFades())),
                new ClipPitch(launcherState(), lanes, port(pitch, natives.clipPitch())),
                new ClipGain(launcherState(), lanes, port(gain, natives.clipGain())),
                imports != null ? imports : natives.clipImports());
    }

    /** arranger.selection.get and .set over {@code access}. */
    public ArrangerSelection arrangerSelection(ArrangerSelection.Access access) {
        return new ArrangerSelection(scheduler, arranger(null), port(access, natives.arrangerSelection()));
    }

    /** arranger.time over {@code access}, on the arranger module of {@code lanes}. */
    public ArrangerTime arrangerTime(ArrangerModule.Access lanes, ArrangerTime.Access access) {
        return new ArrangerTime(scheduler, arranger(lanes), port(access, natives.arrangerTime()), transport);
    }

    public ContextModule context(MixModule mix, TransportModule transport) {
        return new ContextModule(scheduler, window, projectState, transportSafety, transport, mix, launcherState());
    }

    public LauncherSettingsModule launcherSettings(LauncherSettingsModule.Access access) {
        return new LauncherSettingsModule(
                scheduler, window, epochs, transportSafety, port(access, natives.launcherSettings()), holds);
    }

    public MarkerModule marker() {
        return new MarkerModule(host, transport, scheduler, transportSafety, holds);
    }

    public MeterModule meter() {
        return new MeterModule(scheduler, window, epochs, trackRefs, transportSafety);
    }

    private MixModule shared;

    /** The one mix module of this fixture, for tests that read through the module the lifecycle module names tracks with. */
    public MixModule sharedMix() {
        if (shared == null) shared = mix();
        return shared;
    }

    public MixModule mix() {
        return mix(null);
    }

    public MixModule mix(AutomationModule.Access lanes) {
        return new MixModule(
                host,
                scheduler,
                window,
                trackRefs,
                selection,
                port(lanes, natives.automation()),
                port(trackSelection, natives.trackSelection()));
    }

    public TrackLifecycleModule trackLifecycle(MixModule mix, TrackLifecycleModule.GroupAccess access) {
        return new TrackLifecycleModule(
                scheduler,
                window,
                trackRefs,
                application,
                transportSafety,
                selection,
                port(access, natives.trackGroup()),
                holds,
                mix);
    }

    public TrackReshapeModule trackReshape(MixModule mix, TrackReshapeModule.Access access) {
        return new TrackReshapeModule(
                scheduler, window, trackRefs, transportSafety, selection, port(access, natives.trackReshape()), mix);
    }

    public ModulatorEditModule modulatorEdits(ModulatorEditor.Access access) {
        return new ModulatorEditModule(scheduler, sources, transportSafety, port(access, natives.modulatorEdits()));
    }

    public ModulatorModule modulator(ModulatorAdapter adapter, ModulatorEditModule edits) {
        return new ModulatorModule(scheduler, sources, port(adapter, natives.modulators()), edits);
    }

    public ParameterModule parameters(RemoteModule remotes, ModulatorEditModule edits) {
        return new ParameterModule(scheduler, sources, chains, trackRefs, window, transportSafety, remotes, edits);
    }

    /** Direct parameters and Remote Controls alone; a modulator control would need native edit bindings. */
    public ParameterModule parameters(RemoteModule remotes) {
        return parameters(remotes, modulatorEdits(null));
    }

    public ParameterResolver parameterResolver(ParameterModule parameters, RemoteModule remotes) {
        return new ParameterResolver(sources, trackRefs, window, parameters, remotes);
    }

    public ProjectModule projectModule(ProjectModule.SaveAsAccess access) {
        return projectModulePort(port(access, natives.saveAs()));
    }

    public ProjectModule projectModulePort(PortHandle<ProjectModule.SaveAsAccess> access) {
        return new ProjectModule(scheduler, application, project, projectState, access, holds, "t");
    }

    public DiscoveryModule discoveryModule(
            MethodSpecs specs, Dialogs.Access dialogs, PortHandle<ProjectModule.SaveAsAccess> saveAs) {
        return new DiscoveryModule(
                host,
                scheduler,
                application,
                transport,
                project,
                window,
                projectState,
                dialogs(dialogs),
                saveAs == null ? natives.saveAs() : saveAs,
                specs,
                holds,
                List.of(),
                (op, out) -> {});
    }

    public PresetSaveModule presetSave(PresetSaveModule.Access access) {
        return new PresetSaveModule(scheduler, chains, port(access, natives.presetSave()));
    }

    public SamplerModule sampler(SamplerModule.Access access) {
        return new SamplerModule(scheduler, chains, port(access, natives.sampler()));
    }

    public MidiExportModule midiExport(MidiExportModule.Access access) {
        return new MidiExportModule(scheduler, project, port(access, natives.midiExport()));
    }

    public KeySignatureModule keySignature(KeySignatureModule.Access access) {
        return new KeySignatureModule(scheduler, project, transportSafety, port(access, natives.keySignature()), holds);
    }

    public RenderModule render(RenderModule.Access access) {
        return new RenderModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                project,
                transportSafety,
                port(access, natives.render()),
                holds,
                "t");
    }

    public RenderModule render(
            RenderModule.Access access, RenderModule.LauncherContent launcher, RenderModule.Playhead playhead) {
        return new RenderModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                project,
                transportSafety,
                port(access, natives.render()),
                holds,
                launcher,
                playhead,
                "t");
    }

    public RoutingModule routing(MethodSpecs specs, RoutingPort access) {
        return new RoutingModule(
                scheduler,
                window,
                epochs,
                trackRefs,
                sources,
                transportSafety,
                port(access, natives.routing()),
                holds,
                specs);
    }

    public SceneModule scene() {
        return new SceneModule(scheduler, window, transportSafety, lock, launcherTargets(), project, launchClock());
    }

    /** A test's fake port, or with none the production handle, which fails closed on the simulated host. */
    private static <P> PortHandle<P> port(P fake, PortHandle<P> handle) {
        return fake == null ? handle : PortHandle.of(fake);
    }

    /** {@code access} null: the production port, which a simulated host cannot bind. */
    public Dialogs dialogs(Dialogs.Access access) {
        return new Dialogs(scheduler, port(access, natives.dialogs()));
    }

    public DialogModule dialogModule(Dialogs.Access access) {
        return new DialogModule(scheduler, application, dialogs(access), holds);
    }

    public TransportModule transportModule() {
        return new TransportModule(
                transport,
                host.createGroove(),
                application,
                scheduler,
                transportSafety,
                projectState,
                mix(null)::armed);
    }
}
