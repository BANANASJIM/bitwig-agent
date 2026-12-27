package dev.bitwigagent.launcher;

import com.bitwig.extension.callback.*;
import com.bitwig.extension.controller.api.*;
import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostBridge;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.ScheduledTasks;
import dev.bitwigagent.TestServices;
import dev.bitwigagent.arranger.ArrangerCopies;
import dev.bitwigagent.arranger.ArrangerModule;
import dev.bitwigagent.arranger.ArrangerTimeline;
import dev.bitwigagent.arranger.TimeEdit;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.device.SlicingSettings;
import dev.bitwigagent.host.ProjectState;
import java.util.*;
import java.util.function.Consumer;
import java.util.function.Function;
import java.util.function.Supplier;
import java.util.function.UnaryOperator;

/**
 * One launcher world for the clip, note, launcher and scene module tests: a single track over a scrollable scene
 * window, a cursor clip with a note grid, and the native settings and arranger accesses as in-memory stand-ins.
 * Scenes and slots are addressed by absolute scene; the 16-position window shows {@link #bankOffset}.. onwards. API
 * shaped consumer fixture, never native-host evidence.
 */
public final class LauncherFake {
    static final String ID = "11111111-1111-1111-1111-111111111111";
    static final int SCENES = 64;

    public final HostFixture base = HostFixture.withoutServices();
    public final ScheduledTasks tasks = base.tasks;
    /** Stored notes by "scene:channel:pitch" row, each row by onset in note ticks. */
    final Map<String, TreeMap<Long, Stored>> rows = new HashMap<>();
    /** The slot of the track, by absolute scene. */
    public final SlotData[] slots = new SlotData[SCENES];

    public final String[] sceneNames = new String[SCENES];
    final Track[] tracks = new Track[HostLimits.TRACKS];
    public final TestServices services;
    final LauncherModule launcher;
    final NoteModule noteModule;
    public final ClipModule clipModule;
    final SceneModule sceneModule;
    public final Map<String, HostModule> modules = new HashMap<>();
    public final SettingsAccess settings = new SettingsAccess();
    final NotesAccess nativeNotes = new NotesAccess();
    public final CommandsAccess commands = new CommandsAccess();
    public final SlicesAccess slices = new SlicesAccess();
    public final TempoAccess tempo = new TempoAccess();
    public final FadeAccess fades = new FadeAccess();
    public final PitchAccess pitch = new PitchAccess();
    public final GainAccess gain = new GainAccess();
    public final ImportAccess importAccess = new ImportAccess();
    /** Whether the native import port binds; false is a host without the name table entries. */
    public boolean importsBound;
    /** The Bitwig action ids invoked, in order; {@link #onAction} runs each one's effect. */
    public final List<String> actions = new ArrayList<>();

    public Consumer<String> onAction = id -> {};
    final LaneAccess lane = new LaneAccess();
    public final LauncherCopyAccess launcherCopies = new LauncherCopyAccess();
    public final SceneCopyAccess sceneCopies = new SceneCopyAccess();
    /** The track's arranger timeline, its selection and the arranger cursor clip. */
    public final ArrangerTimeline arranger = new ArrangerTimeline(() -> this.trackId, tasks);

    NoteStepChangedCallback observer;
    public int scenes = 16;
    /** Tracks that exist; the ones past the first only report content from {@link #extraContent}. */
    public int trackCount = 1;
    /** The track bank's reported size. */
    public int trackItems = 1;

    final boolean[] extraContent = new boolean[SCENES];
    boolean transportPlaying;
    /** The window position the scene bank scrolled to, and how often it was scrolled. */
    public int bankOffset, scrolls;
    /** When above 0 the scene bank echoes a scroll only after this many milliseconds of host time. */
    public long scrollEchoMs;

    public int records;
    public boolean armed;
    public int selected, start, writes, creates, failWriteAt, nameWrites, playbackDispatches, stopWrites;
    double size = .25, loopStart;
    public String trackId = ID;
    /** The second track's id when {@link #trackCount} shows it; it has no arranger clips. */
    public String secondTrackId = "track-1";

    String trackName = "Track";
    boolean emitNotes = true, launchPlaying, stopped = true;
    boolean emitPlaybackState = true, queueStop, stopQueued;
    boolean deferGridChanges, dropPublicWrites;
    /**
     * A public write also leaves an unlisted onset in the next cell, as Bitwig left 52@2.25 when a write cut a note
     * the public read had missed (X2a native E2E, D1/D2).
     */
    boolean strayOnWrite;

    boolean applyStop = true;
    /** Whether Track/Transport.returnToArrangement un-stops the track and stops its launcher clips. */
    boolean applyReturn = true;

    boolean deferCreate, failCreate, failImport, emitCreateContent = true, applyName = true;
    Double pendingSize;
    Integer pendingStart;
    /** When set, setStep stores durations rounded to this step, as the host does. */
    double durationStep;

    long gridRefreshDelayMillis, gridReadyAt;
    /** Optional virtual-clock delays in ms before host observations reflect mutations (0: immediate). */
    long selectDelayMs, createDelayMs, deleteDelayMs, copyDelayMs, clipOpDelayMs, nameDelayMs, sceneDelayMs;

    int imports, importedSlot = -1, sceneAppends;
    int deletes, copies, transposes, quantizes, duplicates, colorSets, loopSets;
    int sceneRenames, sceneDuplicates, sceneDeletes, sceneLaunches;
    String copyName;
    boolean applyDelete = true, applyCopy = true, applyClipOp = true, quantizeMoves = true, applyColor = true;
    boolean applyLoop = true;
    float[] color = {0f, 0f, 0f};
    /** What the host stores instead of the requested color, when set: natively #ff8800 is stored as #fe8800. */
    float[] storedColor;

    String launchQuant = "default", launchMode = "from_group";
    boolean useLoopStart, applyLaunch = true, emitLaunch = true;
    int launchSets;
    boolean applyScene = true, initialised;
    String importedPath;
    Runnable beforeInsertion = () -> {}, onContentRead = () -> {};
    Runnable afterPlayStopRead = () -> {}, onSetName = () -> {}, onSelect = () -> {};
    int unreadableFromStep = -1;
    FakeHost recordNode;
    FakeHost trackIdentity;
    /** The cursor clip's Shuffle switch and Accent amount. */
    FakeHost shuffle, accent;

    private final FakeHost[] contentNodes = new FakeHost[HostLimits.SCENES];
    private final FakeHost[] nameNodes = new FakeHost[HostLimits.SCENES];
    private final FakeHost[] sceneNodes = new FakeHost[HostLimits.SCENES];

    public LauncherFake() {
        this(true, false, false);
    }

    LauncherFake(boolean safetyObserved, boolean record, boolean arrangerAutomation) {
        this(safetyObserved, record, arrangerAutomation, true);
    }

    public LauncherFake(
            boolean safetyObserved, boolean record, boolean arrangerAutomation, boolean sceneCountObserved) {
        this(safetyObserved, record, arrangerAutomation, sceneCountObserved, false);
    }

    /** A fixture whose note writes go through {@link #nativeNotes} instead of the public per-note setters. */
    public static LauncherFake withNativeNotes() {
        return new LauncherFake(true, false, false, true, true);
    }

    private LauncherFake(
            boolean safetyObserved,
            boolean record,
            boolean arrangerAutomation,
            boolean sceneCountObserved,
            boolean nativeWrites) {
        for (int i = 0; i < SCENES; i++) {
            slots[i] = new SlotData();
            sceneNames[i] = "";
        }
        for (int t = 0; t < HostFixture.DETAILED_TRACKS; t++) {
            final int trackIndex = t;
            FakeHost track = base.tracks[t];
            track.live("exists", () -> trackIndex < trackCount);
            FakeHost identity = track.attach("channelId", FakeHost.of(StringValue.class, "channelId"))
                    .reading(() -> idAt(trackIndex));
            if (trackIndex == 0) trackIdentity = identity;
            track.live("name", () -> trackName);
            track.live("position", () -> trackIndex);
            track.live("isStopped", () -> stopped);
            track.live("isQueuedForStop", () -> stopQueued);
            track.live("arm", () -> armed);
            FakeHost bank = FakeHost.of(ClipLauncherSlotBank.class, "bank");
            bank.live("scrollPosition", () -> bankOffset);
            bank.live("itemCount", () -> scenes);
            ClipLauncherSlot[] slotApis = new ClipLauncherSlot[HostLimits.SCENES];
            for (int j = 0; j < HostLimits.SCENES; j++) {
                final int position = j;
                FakeHost slot = FakeHost.of(ClipLauncherSlot.class, "slot");
                FakeHost content = slot.attach("hasContent", FakeHost.of(BooleanValue.class, "hasContent"))
                        .reading(() -> {
                            onContentRead.run();
                            return trackIndex == 0
                                    ? data(position).content
                                    : trackIndex < trackCount && extraContent[bankOffset + position];
                        });
                if (trackIndex == 0) contentNodes[j] = content;
                slot.live("sceneIndex", () -> bankOffset + position);
                slot.live("name", () -> data(position).name);
                slot.live("isPlaying", () -> data(position).playing);
                slot.live("isPlaybackQueued", () -> data(position).queued);
                slot.live("isRecording", () -> data(position).recording);
                slot.live("isRecordingQueued", () -> false);
                slot.on("record", a -> {
                    records++;
                    data(position).recording = true;
                    return null;
                });
                slot.on("select", a -> {
                    int target = bankOffset + position;
                    afterDelay(selectDelayMs, () -> {
                        selected = target;
                        onSelect.run();
                    });
                    return null;
                });
                slot.on("createEmptyClip", a -> {
                    creates++;
                    if (failCreate) throw Errors.notApplied(Reason.HOST_REFUSED, "Fixture native creation failure");
                    int target = bankOffset + position, length = (Integer) a[0];
                    afterDelay(createDelayMs, () -> {
                        slots[target].length = length;
                        if (!deferCreate) {
                            if (emitCreateContent) observeContent(target, true);
                            else slots[target].content = true;
                        }
                    });
                    return null;
                });
                slot.on("deleteObject", a -> {
                    deletes++;
                    int target = bankOffset + position;
                    if (applyDelete && trackIndex == 0) afterDelay(deleteDelayMs, () -> observeContent(target, false));
                    return null;
                });
                Function<Object[], Object> launch = a -> {
                    playbackDispatches++;
                    launchedWith(a);
                    if (emitPlaybackState) {
                        data(position).playing = launchPlaying;
                        data(position).queued = !launchPlaying;
                        stopped = false;
                    }
                    return null;
                };
                slot.on("launch", launch);
                slot.on("launchWithOptions", launch);
                FakeHost insertion = FakeHost.of(InsertionPoint.class, "insertion");
                insertion.on("copySlotsOrScenes", a -> {
                    copies++;
                    if (applyCopy && trackIndex == 0) {
                        ClipLauncherSlotOrScene[] sources = (ClipLauncherSlotOrScene[]) a[0];
                        int target = bankOffset + position;
                        int source = -1;
                        for (int src = 0; src < HostLimits.SCENES; src++)
                            if (slotApis[src] == sources[0]) source = bankOffset + src;
                        int from = source;
                        afterDelay(copyDelayMs, () -> {
                            if (from >= 0) {
                                slots[target].name = copyName != null ? copyName : slots[from].name;
                                slots[target].length = slots[from].length;
                            }
                            observeContent(target, true);
                        });
                    }
                    return null;
                });
                insertion.on("insertFile", a -> {
                    imports++;
                    importedPath = (String) a[0];
                    importedSlot = bankOffset + position;
                    if (failImport) throw Errors.notApplied(Reason.HOST_REFUSED, "Fixture native insertion failure");
                    return null;
                });
                slot.on("replaceInsertionPoint", a -> {
                    beforeInsertion.run();
                    return insertion.proxy();
                });
                slotApis[j] = slot.proxy(ClipLauncherSlot.class);
            }
            bank.on("getItemAt", a -> slotApis[(Integer) a[0]]);
            bank.on("stop", a -> {
                playbackDispatches++;
                if (emitPlaybackState) stop();
                return null;
            });
            track.attach("clipLauncherSlotBank", bank);
            track.on("returnToArrangement", a -> returnToArrangement());
            FakeHost devices = FakeHost.of(DeviceBank.class, "devices");
            devices.live("exists", () -> true);
            devices.live("scrollPosition", () -> 0);
            devices.live("itemCount", () -> 0);
            FakeHost[] roots = new FakeHost[16];
            for (int d = 0; d < roots.length; d++) roots[d] = emptyDevice(d);
            devices.on("getItemAt", a -> roots[(Integer) a[0]].proxy());
            track.attach("createDeviceBank", devices);
            tracks[t] = track.proxy(Track.class);
        }
        for (int t = HostFixture.DETAILED_TRACKS; t < tracks.length; t++)
            tracks[t] = tracks[HostFixture.DETAILED_TRACKS - 1];
        FakeHost clip = FakeHost.of(Clip.class, "clip");
        clip.on("getTrack", a -> tracks[0]);
        clip.live("exists", () -> selected >= 0 && slots[selected].content);
        FakeHost loopLength = FakeHost.of(SettableBeatTimeValue.class, "loopLength");
        loopLength.on("get", a -> slots[selected].length);
        loopLength.on("addValueObserver", a -> {
            ((DoubleValueChangedCallback) a[a.length - 1]).valueChanged(slots[selected].length);
            return null;
        });
        loopLength.on("set", a -> {
            loopSets++;
            if (applyLoop) slots[selected].length = (Double) a[0];
            return null;
        });
        clip.on("getLoopLength", a -> loopLength.proxy());
        FakeHost colorNode = FakeHost.of(SettableColorValue.class, "colorNode");
        colorNode.on("red", a -> color[0]);
        colorNode.on("green", a -> color[1]);
        colorNode.on("blue", a -> color[2]);
        colorNode.on("set", a -> {
            colorSets++;
            if (applyColor)
                color = storedColor != null ? storedColor : new float[] {(Float) a[0], (Float) a[1], (Float) a[2]};
            return null;
        });
        clip.on("color", a -> colorNode.proxy());
        Object quantNode = enumValue(() -> launchQuant, v -> launchQuant = v, new String[] {"default", "1", "1/4"});
        Object modeNode =
                enumValue(() -> launchMode, v -> launchMode = v, new String[] {"from_group", "trigger", "gate"});
        clip.on("launchQuantization", a -> quantNode);
        clip.on("launchMode", a -> modeNode);
        FakeHost useLoop = FakeHost.of(SettableBooleanValue.class, "useLoop");
        final List<BooleanValueChangedCallback> useLoopObservers = new ArrayList<>();
        useLoop.on("get", a -> useLoopStart);
        useLoop.on("addValueObserver", a -> {
            useLoopObservers.add((BooleanValueChangedCallback) a[a.length - 1]);
            return null;
        });
        useLoop.on("set", a -> {
            launchSets++;
            if (applyLaunch) {
                useLoopStart = (Boolean) a[0];
                if (emitLaunch) for (BooleanValueChangedCallback o : useLoopObservers) o.valueChanged(useLoopStart);
            }
            return null;
        });
        clip.on("useLoopStartAsQuantizationReference", a -> useLoop.proxy());
        shuffle = clip.put("getShuffle", true);
        accent = clip.put("getAccent", 0.5);
        clip.on("transpose", a -> {
            transposes++;
            int semitones = (Integer) a[0];
            if (applyClipOp) afterDelay(clipOpDelayMs, () -> remap(k -> new int[] {k[0], k[1], k[2] + semitones}));
            return null;
        });
        clip.on("quantize", a -> {
            quantizes++;
            if (applyClipOp && quantizeMoves)
                afterDelay(clipOpDelayMs, () -> remap(k -> new int[] {k[0], k[1] % 2 == 0 ? k[1] : k[1] + 1, k[2]}));
            return null;
        });
        clip.on("duplicateContent", a -> {
            duplicates++;
            if (applyClipOp) {
                afterDelay(clipOpDelayMs, () -> {
                    double length = slots[selected].length;
                    long from = Note.ticks(loopStart), to = Note.ticks(loopStart + length), shift = Note.ticks(length);
                    for (Map.Entry<String, TreeMap<Long, Stored>> row : rows.entrySet()) {
                        if (!row.getKey().startsWith(selected + ":")) continue;
                        Map<Long, Stored> copied = new TreeMap<>();
                        for (Map.Entry<Long, Stored> e :
                                row.getValue().subMap(from, to).entrySet())
                            copied.put(e.getKey() + shift, e.getValue());
                        row.getValue().putAll(copied);
                    }
                    slots[selected].length = length * 2;
                });
            }
            return null;
        });
        clip.live("getLoopStart", () -> loopStart);
        clip.live("getPlayStart", () -> 0.0);
        FakeHost playStop = FakeHost.of(SettableBeatTimeValue.class, "playStop");
        playStop.on("get", a -> {
            double value = slots[selected].playStop;
            afterPlayStopRead.run();
            return value;
        });
        playStop.on("set", a -> {
            stopWrites++;
            if (applyStop) slots[selected].playStop = (Double) a[0];
            return null;
        });
        clip.on("getPlayStop", a -> playStop.proxy());
        clip.live("isLoopEnabled", () -> true);
        FakeHost cursorSlot = FakeHost.of(ClipLauncherSlot.class, "cursorSlot");
        cursorSlot.on("createEqualsValue", a -> {
            Object target = a[0];
            return value(
                    BooleanValue.class,
                    () -> selected >= bankOffset
                            && selected < bankOffset + HostLimits.SCENES
                            && tracks[0].clipLauncherSlotBank().getItemAt(selected - bankOffset) == target);
        });
        cursorSlot.live("sceneIndex", () -> cursorSceneUnknown ? -1 : selected);
        cursorSlot.live("name", () -> selected >= 0 ? slots[selected].name : "");
        clip.on("clipLauncherSlot", a -> cursorSlot.proxy());
        clip.on("setName", a -> {
            nameWrites++;
            int target = selected;
            String next = (String) a[0];
            afterDelay(nameDelayMs, () -> {
                if (applyName) slots[target].name = next;
                onSetName.run();
            });
            return null;
        });
        clip.on("setStepSize", a -> {
            if (deferGridChanges || gridRefreshDelayMillis > 0) {
                pendingSize = (Double) a[0];
                gridReadyAt = tasks.after(gridRefreshDelayMillis);
            } else size = (Double) a[0];
            return null;
        });
        clip.on("scrollToStep", a -> {
            if (deferGridChanges || gridRefreshDelayMillis > 0) pendingStart = (Integer) a[0];
            else start = (Integer) a[0];
            return null;
        });
        clip.on("scrollToKey", a -> null);
        clip.on("addNoteStepObserver", a -> {
            observer = (NoteStepChangedCallback) a[0];
            return null;
        });
        clip.on(
                "getStep",
                a -> unreadableFromStep >= 0 && (Integer) a[1] >= unreadableFromStep
                        ? null
                        : note((Integer) a[0], (Integer) a[1], (Integer) a[2]));
        clip.on("setStep", a -> {
            writes++;
            if (writes == failWriteAt) throw Errors.notApplied(Reason.HOST_REFUSED, "fixture interrupted batch");
            int c = (Integer) a[0], x = (Integer) a[1], y = (Integer) a[2];
            double duration = (Double) a[4];
            if (durationStep > 0) duration = Math.round(duration / durationStep) * durationStep;
            if (!dropPublicWrites) {
                clearCell(c, x, y);
                put(selected, c, (start + x) * size, y, (Integer) a[3], duration);
                if (strayOnWrite) put(selected, c, (start + x + 1) * size, y, 50, size);
            }
            if (emitNotes) observer.noteStepChanged(note(c, x, y));
            return null;
        });
        clip.on("clearStep", a -> {
            writes++;
            int c = (Integer) a[0], x = (Integer) a[1], y = (Integer) a[2];
            if (!dropPublicWrites) clearCell(c, x, y);
            if (emitNotes) observer.noteStepChanged(note(c, x, y));
            return null;
        });
        FakeHost trackBank = base.bank;
        trackBank.live("scrollPosition", () -> 0);
        trackBank.live("itemCount", () -> trackItems);
        FakeHost application = base.application;
        application.on("getAction", a -> {
            String id = (String) a[0];
            return FakeHost.of(Action.class, "action")
                    .on("invoke", b -> {
                        actions.add(id);
                        commands.effect(id);
                        onAction.accept(id);
                        return null;
                    })
                    .proxy(Action.class);
        });
        application.live("projectName", () -> "Fixture");
        application.live("hasActiveEngine", () -> true);
        FakeHost transport = base.transport;
        transport.live("isPlaying", () -> transportPlaying);
        transport.on("returnToArrangement", a -> returnToArrangement());
        transport.on("setPosition", a -> {
            transport.child("playPosition").emit(a[0]);
            return null;
        });
        recordNode = transport.put("isArrangerRecordEnabled", record);
        transport.live("isArrangerAutomationWriteEnabled", () -> arrangerAutomation);
        transport.live("isClipLauncherAutomationWriteEnabled", () -> false);
        for (String key : List.of("isArrangerRecordEnabled", "isArrangerAutomationWriteEnabled"))
            transport.child(key).notifyInitial = safetyObserved;
        trackBank.child("sceneBank").child("itemCount").notifyInitial = sceneCountObserved;
        scenesBank(trackBank.child("sceneBank"));
        FakeHost host = base.host;
        FakeHost project = base.project;
        project.on("createScene", a -> {
            sceneAppends++;
            if (applyScene) {
                afterDelay(sceneDelayMs, () -> {
                    scenes++;
                    publishScenes();
                });
            }
            return null;
        });
        host.on("getProject", a -> {
            // Mirrors Bitwig: the Project is only available while the extension initialises.
            if (initialised) throw new IllegalStateException("getProject can only be called during init");
            return project.proxy(Project.class);
        });
        host.on("createLauncherCursorClip", a -> clip.proxy());
        host.on("createArrangerCursorClip", a -> arranger.cursor());
        host.on("scheduleTask", a -> {
            Runnable action = (Runnable) a[0];
            long delay = ((Number) a[1]).longValue();
            tasks.schedule(
                    () -> {
                        if (gridRefreshDelayMillis > 0 && tasks.now() >= gridReadyAt) applyPendingGrid();
                        action.run();
                    },
                    delay);
            return null;
        });
        services = new TestServices(host.proxy(ControllerHost.class), tasks::now);
        launcher = services.launcher();
        noteModule = services.notes(nativeWrites ? nativeNotes : null);
        clipModule = services.clips(
                settings,
                lane,
                nativeWrites ? nativeNotes : null,
                commands,
                arranger,
                sceneCopies,
                launcherCopies,
                slices,
                tempo,
                fades,
                pitch,
                gain,
                op -> {
                    if (!importsBound)
                        throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Fixture: no native import binding.");
                    return importAccess;
                });
        sceneModule = services.scene();
        for (HostModule module : List.of(launcher, noteModule, clipModule, sceneModule))
            for (String method : module.methods()) modules.put(method, module);
        tasks.advance(ProjectState.SETTLE_NANOS);
        initialised = true;
    }

    // ---- the scene bank ----

    private void scenesBank(FakeHost bank) {
        bank.items(Scene.class);
        bank.live("itemCount", () -> scenes);
        FakeHost scroll = bank.child("scrollPosition").reading(() -> bankOffset);
        scroll.on("set", a -> {
            int offset = (Integer) a[0];
            if (scrollStuck) return null;
            if (scrollEchoMs > 0) tasks.schedule(() -> scroll(offset), scrollEchoMs);
            else scroll(offset);
            return null;
        });
        for (int j = 0; j < HostLimits.SCENES; j++) {
            final int position = j;
            FakeHost scene = sceneNodes[j] = bank.item(j);
            scene.live("exists", () -> bankOffset + position < scenes);
            scene.live("sceneIndex", () -> bankOffset + position < scenes ? bankOffset + position : -1);
            FakeHost name = nameNodes[j] = scene.child("name").reading(() -> sceneNames[bankOffset + position]);
            name.on("set", a -> {
                sceneRenames++;
                if (applyRename) {
                    sceneNames[bankOffset + position] = (String) a[0];
                    publishScenes();
                }
                return null;
            });
            Function<Object[], Object> launch = a -> {
                sceneLaunches++;
                launchedWith(a);
                SlotData data = data(position);
                if (data.content && applySceneLaunch) {
                    data.playing = launchPlaying;
                    data.queued = !launchPlaying;
                }
                return null;
            };
            scene.on("launch", launch);
            scene.on("launchWithOptions", launch);
            scene.on("duplicateObject", a -> {
                sceneDuplicates++;
                if (applyDuplicate) {
                    int abs = bankOffset + position;
                    afterDelay(sceneDelayMs, () -> {
                        for (int s = scenes; s > abs + 1; s--) {
                            sceneNames[s] = sceneNames[s - 1];
                            slots[s] = slots[s - 1];
                        }
                        sceneNames[abs + 1] = sceneNames[abs];
                        slots[abs + 1] = slots[abs].copy();
                        scenes++;
                        relabel();
                        publishScenes();
                    });
                }
                return null;
            });
            scene.on("deleteObject", a -> {
                sceneDeletes++;
                if (applyDelete) {
                    int abs = bankOffset + position;
                    afterDelay(sceneDelayMs, () -> {
                        for (int s = abs; s < scenes - 1; s++) {
                            sceneNames[s] = sceneNames[s + 1];
                            slots[s] = slots[s + 1];
                        }
                        sceneNames[scenes - 1] = "";
                        slots[scenes - 1] = new SlotData();
                        scenes--;
                        if (resetScrollOnDelete) bankOffset = 0;
                        else if (clampScrollOnDelete && bankOffset > 0 && bankOffset + HostLimits.SCENES > scenes)
                            bankOffset = Math.max(0, scenes - HostLimits.SCENES);
                        relabel();
                        publishScenes();
                    });
                }
                return null;
            });
        }
    }

    private void afterDelay(long delayMs, Runnable work) {
        if (delayMs > 0) tasks.schedule(work, delayMs);
        else work.run();
    }

    /** The scene bank ignores scroll requests, as if the host never settled. */
    boolean scrollStuck;
    /** The cursor slot reports no usable scene index of its own. */
    public boolean cursorSceneUnknown;

    boolean applyDuplicate = true, applyRename = true, applySceneLaunch = true, positionalLabels;
    boolean clampScrollOnDelete, resetScrollOnDelete, clampScroll;

    /** Bitwig labels an unnamed scene by its position, so every default label shifts after a duplicate or delete. */
    private void relabel() {
        if (!positionalLabels) return;
        for (int i = 0; i < scenes; i++) if (sceneNames[i].startsWith("Scene ")) sceneNames[i] = "Scene " + (i + 1);
    }

    public void scroll(int offset) {
        bankOffset = clampScroll ? Math.min(offset, Math.max(0, scenes - HostLimits.SCENES)) : offset;
        scrolls++;
        publishScenes();
        for (FakeHost node : contentNodes) node.emit(node.data);
    }

    private void publishScenes() {
        base.bank.child("sceneBank").child("scrollPosition").emit(bankOffset);
        base.bank.child("sceneBank").child("itemCount").emit(scenes);
        for (FakeHost name : nameNodes) name.emit(name.data);
    }

    /** The slot proxy at a window position shows this absolute scene's data. */
    private SlotData data(int position) {
        return slots[bankOffset + position];
    }

    // ---- refs the module hands out, as a test builds them from this world ----

    /** Milliseconds after which a queued stop applies; 0 leaves it queued. */
    int stopAfterMs;

    /** A stop as Bitwig shows it: queued first when queueStop (applied after stopAfterMs), else at once. */
    void stop() {
        stopQueued = queueStop;
        if (!queueStop) applyStop();
        else if (stopAfterMs > 0)
            tasks.schedule(
                    () -> {
                        stopQueued = false;
                        applyStop();
                    },
                    stopAfterMs);
    }

    private void applyStop() {
        stopped = true;
        for (SlotData data : slots) {
            data.playing = false;
            data.queued = false;
        }
    }

    private Object returnToArrangement() {
        playbackDispatches++;
        if (applyReturn) {
            stopped = false;
            for (SlotData data : slots) {
                data.playing = false;
                data.queued = false;
            }
        }
        return null;
    }

    public JsonObject track() {
        return Refs.track(trackId, trackName);
    }

    String sceneName(int scene) {
        return LauncherTargets.sceneName(scene, sceneNames[scene]) == null ? null : sceneNames[scene];
    }

    JsonObject scene(int scene) {
        return Refs.scene(scene, sceneName(scene));
    }

    public JsonObject slot(int scene) {
        return Refs.slot(track(), scene(scene));
    }

    /** The clip ref of the clip currently named in the slot. */
    public JsonObject clip(int scene) {
        return Refs.launcherClip(track(), scene(scene), slots[scene].name);
    }

    // ---- the settings and arranger stand-ins ----

    /** A native settings access over the slot data: reads timing, writes the Next Action fields. */
    final class SettingsAccess implements LauncherSettingsModule.Access {
        int calls, writes;
        boolean failWrite;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public JsonObject apply(
                Object slot, String id, String expectedName, JsonObject changes, Runnable check, Runnable beforeWrite) {
            calls++;
            SlotData data = slots[selectedSlotOf(slot)];
            check.run();
            JsonObject fields = new JsonObject();
            for (String key : LauncherSettingsModule.WRITE_ORDER) {
                if (!changes.has(key)) continue;
                JsonElement before = data.nextAction.get(key), requested = changes.get(key);
                boolean already = LauncherSettingsModule.matches(before, requested);
                if (!already) {
                    beforeWrite.run();
                    writes++;
                    if (failWrite) throw Errors.unknown(Reason.INTERNAL, "fixture native write failure");
                    data.nextAction.add(key, requested);
                }
                fields.add(
                        key,
                        Results.field(
                                requested,
                                data.nextAction.get(key),
                                already ? Outcome.ALREADY_MATCHED : Outcome.APPLIED,
                                null,
                                Verification.NATIVE_READBACK));
            }
            JsonObject out = data.nextAction.deepCopy();
            out.addProperty("loopLength", data.length);
            out.addProperty("loopStart", loopStart);
            out.addProperty("playStart", 0.0);
            out.addProperty("playStop", data.playStop);
            out.addProperty("loopEnabled", true);
            out.addProperty("name", data.name);
            out.add("fields", fields);
            return out;
        }
    }

    /** The dB each of Bitwig's gain commands adds. */
    private static final Map<String, Integer> GAIN =
            Map.of("increase_gain_6db", 6, "increase_gain_1db", 1, "reduce_gain_6db", -6, "reduce_gain_1db", -1);

    /**
     * The clip command bindings: each clip's kind ({@link #kinds} by scene, else {@link #kind}) and the window's
     * keyboard focus, which reaches the Clip Launcher when {@link #focusable} and goes back when {@link #refocusable}.
     */
    public final class CommandsAccess implements ClipCommands.Access {
        public ClipCommands.Kind kind = ClipCommands.Kind.NOTES;
        public final Map<Integer, ClipCommands.Kind> kinds = new HashMap<>();
        public boolean focusable = true, refocusable = true, refocusThrows, strandFocus;
        public int focusRequests, kindReads;
        /** Host time the kind read and the refocus take, in milliseconds. */
        public long kindMs, refocusMs;

        public Object focus = "device panel";
        /** Whether the commands change nothing (an effect that is never observed). */
        public boolean inert;
        /** Whether the readback bindings are missing on this host (snapshot and copied refuse). */
        public boolean unreadable;
        /** The gain curve value Normalize gives the clip: the one observed for a drum loop on 6.1.7. */
        public double normalized = 1.0062208075946188;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public ClipCommands.Kind kind(Object slot, String trackId, String expectedName, Runnable check) {
            kindReads++;
            tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(kindMs));
            return kinds.getOrDefault(nativeNotes.target(slot, trackId, expectedName, check), kind);
        }

        @Override
        public Object focused(Runnable check) {
            check.run();
            return focus;
        }

        @Override
        public ClipCommands.Snapshot snapshot(Object slot, String trackId, String expectedName, Runnable check) {
            unbound();
            int scene = nativeNotes.target(slot, trackId, expectedName, check);
            SlotData data = slots[scene];
            boolean audio = kinds.getOrDefault(scene, kind) == ClipCommands.Kind.AUDIO;
            return new ClipCommands.Snapshot(
                    audio ? copies(data.ranges) : List.of(),
                    audio ? copies(data.gains) : List.of(),
                    users(data.pattern));
        }

        @Override
        public ClipCommands.Copied copied(
                Object slot, Object copy, String trackId, String expectedName, Runnable check) {
            unbound();
            Object source = slots[nativeNotes.target(slot, trackId, expectedName, check)].pattern;
            Object made = slots[nativeNotes.target(copy, trackId, expectedName, check)].pattern;
            return new ClipCommands.Copied(made == source, users(made));
        }

        private void unbound() {
            if (unreadable) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture: no readback bindings");
        }

        /** How many clips use {@code pattern}. */
        private int users(Object pattern) {
            int out = 0;
            for (SlotData data : slots) if (data.content && data.pattern == pattern) out++;
            return out;
        }

        private List<double[]> copies(List<double[]> rows) {
            List<double[]> out = new ArrayList<>();
            for (double[] row : rows) out.add(row.clone());
            return out;
        }

        /**
         * What Bitwig's audio commands do to the selected clip, as read natively (6.1.7): Reverse swaps each event's
         * sample range; a gain step multiplies each gain value by 10^(dB/60), clamped at 2, after giving an empty curve
         * one point at 1; Normalize sets the gain the audio's peak calls for ({@link #normalized}); Make Unique gives the
         * clip a pattern of its own. {@link #inert} drops every effect.
         */
        void effect(String id) {
            if (inert || selected < 0) return;
            SlotData data = slots[selected];
            if (id.equals("reverse")) data.ranges.replaceAll(range -> new double[] {range[1], range[0]});
            else if (GAIN.containsKey(id))
                data.gains.replaceAll(curve -> {
                    double[] values = curve.length == 0 ? new double[] {1} : curve.clone();
                    for (int i = 0; i < values.length; i++)
                        values[i] = Math.min(2, values[i] * Math.pow(10, GAIN.get(id) / 60.0));
                    return values;
                });
            else if (id.equals("normalize")) data.gains.replaceAll(curve -> new double[] {normalized});
            else if (id.equals("make_unique")) data.pattern = new Object();
        }

        @Override
        public boolean focusLauncher(Runnable check) {
            check.run();
            focusRequests++;
            if (focusable || strandFocus) focus = "launcher";
            return focusable;
        }

        @Override
        public boolean focusArranger(Runnable check) {
            check.run();
            focusRequests++;
            if (focusable || strandFocus) focus = "arranger";
            return focusable;
        }

        @Override
        public boolean refocus(Object widget, Runnable check) {
            check.run();
            tasks.advance(java.util.concurrent.TimeUnit.MILLISECONDS.toNanos(refocusMs));
            if (refocusThrows) throw new IllegalStateException("fixture refocus failure");
            if (refocusable) focus = widget;
            return refocusable;
        }
    }

    private int selectedSlotOf(Object slotProxy) {
        ClipLauncherSlotBank bank = tracks[0].clipLauncherSlotBank();
        for (int j = 0; j < HostLimits.SCENES; j++) if (bank.getItemAt(j) == slotProxy) return bankOffset + j;
        throw new AssertionError("The native access got a slot that is not in the window");
    }

    /**
     * Native note reads and writes over the slot data, like the real binding: a read lists every stored note, a write
     * plans against them and applies the change in one transaction. {@code drop} skips the model writes after
     * dispatch; {@code failAfterDispatch} throws inside the transaction.
     */
    final class NotesAccess implements NativeNotes.Access {
        int reads, edits, creates, transactions;
        boolean drop, failAfterDispatch, occupied, defer;
        final Queue<Runnable> queued = new ArrayDeque<>();
        /** The clip name the native model reports, when it differs from the slot's public name. */
        String rename;
        /** Record keys whose bindings do not bind on this host. */
        List<String> unread = List.of();

        @Override
        public void execute(Runnable work) {
            if (defer) queued.add(work);
            else work.run();
        }

        void runQueued() {
            while (!queued.isEmpty()) queued.poll().run();
        }

        @Override
        public List<String> unread() {
            return unread;
        }

        int target(Object slot, String trackId, String expectedName, Runnable check) {
            int scene = selectedSlotOf(slot);
            check.run();
            SlotData data = slots[scene];
            String name = rename != null ? rename : data.name;
            if (!data.content || !name.equals(expectedName) || !trackId.equals(LauncherFake.this.trackId))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture native target changed");
            return scene;
        }

        @Override
        public NativeNotes.Observed read(Object slot, String trackId, String expectedName, Runnable check) {
            reads++;
            if (!trackId.equals(LauncherFake.this.trackId)) return slices.notes(trackId, check);
            return observed(target(slot, trackId, expectedName, check));
        }

        @Override
        public NativeNotes.Observed edit(
                Object slot,
                String trackId,
                String expectedName,
                Runnable check,
                java.util.function.Function<NativeNotes.Observed, dev.bitwigagent.core.RangeEdit.Change<Note>> plan,
                Runnable beforeWrite) {
            edits++;
            int scene = target(slot, trackId, expectedName, check);
            NativeNotes.Observed before = observed(scene);
            dev.bitwigagent.core.RangeEdit.Change<Note> change = plan.apply(before);
            if (change.isEmpty()) return before;
            beforeWrite.run();
            transactions++;
            if (failAfterDispatch) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture native call failed");
            if (!drop) {
                for (Note n : change.remove) remove(scene, n);
                for (dev.bitwigagent.core.RangeEdit.Update<Note> u : change.update) remove(scene, u.before);
                for (Note n : change.written()) put(scene, n);
            }
            return observed(scene);
        }

        @Override
        public NativeNotes.Observed readArranger(Object trackProxy, JsonObject ref, Runnable check) {
            reads++;
            String track = ref.getAsJsonObject("track").get("id").getAsString();
            if (!track.equals(LauncherFake.this.trackId)) return slices.notes(track, check);
            return arranger.read(ref, check);
        }

        @Override
        public NativeNotes.Observed editArranger(
                Object trackProxy,
                JsonObject ref,
                Runnable check,
                java.util.function.Function<NativeNotes.Observed, dev.bitwigagent.core.RangeEdit.Change<Note>> plan,
                Runnable beforeWrite) {
            edits++;
            return arranger.edit(ref, check, plan, beforeWrite);
        }

        @Override
        public NativeNotes.Observed create(
                Object slot,
                String trackId,
                String name,
                int clipLength,
                List<Note> notes,
                Runnable check,
                Runnable beforeWrite) {
            creates++;
            int scene = selectedSlotOf(slot);
            check.run();
            if (slots[scene].content || occupied)
                throw Errors.notApplied(Reason.TARGET_EXISTS, "fixture slot not empty");
            beforeWrite.run();
            transactions++;
            if (failAfterDispatch) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture native call failed");
            SlotData data = slots[scene];
            data.length = clipLength;
            data.playStop = clipLength;
            if (applyName) data.name = name;
            if (!drop) for (Note n : notes) put(scene, n);
            if (emitCreateContent) observeContent(scene, true);
            return observed(scene);
        }
    }

    /** The ids of the tracks that exist, in order. */
    List<String> trackIds() {
        List<String> out = new ArrayList<>();
        for (int t = 0; t < trackCount; t++) out.add(idAt(t));
        return out;
    }

    /** The id of the track at window slot {@code t}. */
    String idAt(int t) {
        return t == 0 ? trackId : t == 1 ? secondTrackId : "track-" + t;
    }

    /** A new sliced Sampler's slicing (6.1.10 native read): Divisions 8, the other modes at their defaults. */
    static final SlicingSettings DEFAULT_SLICING =
            new SlicingSettings(SlicingSettings.Mode.DIVISIONS, 8, SlicingSettings.Beat.SIXTEENTH, 1, 0.7);

    /**
     * Slice to Drum Machine or Multisample: the clip is audio when {@link #audio}; by default the slice appends a track
     * after the last one with a note clip, one note per slice, in the source's scene (launcher) or at the source's
     * start (arranger), and names that track, as Bitwig does (X12a probe, 6.1.7). A slice to a sliced Sampler does the
     * same with a Sampler holding the clip's event (grid8: two seconds over four beats) in Divisions 8 from key C1 and
     * the note clip the plan makes from its slices (6.1.7 native probe), then in the slicing it is asked for: Divisions
     * cuts the two seconds into that many slices, any other mode finds {@link #onsets} slices.
     */
    public final class SlicesAccess implements ClipSlicer.Access {
        /**
         * Whether the slice makes its track ({@link #apply}) and the track's note clip ({@link #noteClip}), and whether
         * that clip reads back ({@link #readable}).
         */
        public boolean audio = true, apply = true, noteClip = true, readable = true;

        public int cut = 8, dispatched;
        public ClipSlicer.Slice slice;
        /** The sliced Sampler's source: its audio events. */
        public int events = 1;
        /**
         * The sliced Sampler's note clip reads back one note short, which only exercises that branch (the harness
         * cannot stage it).
         */
        public boolean dropNote;
        /** The notes the last sliced Sampler planned. */
        public List<Note> planned;
        /** The slicing the last sliced Sampler was asked for. */
        public SlicingSettings sliced;
        /** The slices a non-Divisions mode finds in the fake source. */
        public int onsets = 5;
        /**
         * How many reads of the new Sampler's slices find none yet, as while Bitwig analyses a fresh file (6.1.10: 0
         * onset slices at once, all of them three seconds later); and the reads made.
         */
        public int analysing, reads;

        private List<SamplerNotes.Slice> ready;
        /**
         * The sliced Sampler's slicing reads back as Bitwig's default instead of as asked, which only exercises that
         * branch (the harness cannot stage it).
         */
        public boolean misslice;
        /**
         * Another track appears while the slice makes its own, so two tracks are new and the slice names neither: it
         * returns null, which only exercises that branch (the harness cannot stage it).
         */
        public boolean anotherTrackAppears;
        /** Delay in ms before the sliced track appears in the controller's track bank (0: immediate). */
        public long appearAfterMs;

        public boolean defer;
        public final Queue<Runnable> queued = new ArrayDeque<>();

        private String made;
        private int notes;

        @Override
        public void execute(Runnable work) {
            if (defer) queued.add(work);
            else work.run();
        }

        public void runQueued() {
            while (!queued.isEmpty()) queued.poll().run();
        }

        @Override
        public String slice(
                AudioClipWrite.Clip clip, ClipSlicer.Slice slice, Runnable check, AudioClipWrite.Admit admit) {
            return slice(slice, admit, noteClip(clip, check));
        }

        @Override
        public ClipSlicer.Sampled sampler(
                AudioClipWrite.Clip clip, Runnable check, ClipSlicer.Shape admit, com.google.gson.JsonObject slicing) {
            Runnable noteClip = noteClip(clip, check);
            admit.admit(audio, events);
            dispatched++;
            List<String> before = trackIds();
            trackCount++;
            SlicingSettings asked = slicing == null ? null : DEFAULT_SLICING.with(slicing);
            sliced = asked == null ? DEFAULT_SLICING : asked;
            int count = sliced.mode == SlicingSettings.Mode.DIVISIONS ? sliced.divisions : onsets;
            made = "track-" + (trackCount - 1);
            ready = new ArrayList<>();
            for (int i = 0; i < count; i++)
                ready.add(new SamplerNotes.Slice(i * 2.0 / count, (i + 1) * 2.0 / count, 36 + i));
            return new ClipSlicer.Sampled(
                    dev.bitwigagent.host.TrackFactories.added(before, trackIds()),
                    "Sampler",
                    SamplerNotes.Event.linear(0, 4, 0, 2),
                    asked,
                    asked == null ? null : misslice ? DEFAULT_SLICING : asked,
                    noteClip);
        }

        @Override
        public List<SamplerNotes.Slice> slices(ClipSlicer.Sampled sampled) {
            reads++;
            return analysing-- > 0 ? List.of() : ready;
        }

        @Override
        public void place(ClipSlicer.Sampled sampled, List<Note> plan) {
            planned = plan;
            ((Runnable) sampled.handle).run();
            notes = planned.size() - (dropNote ? 1 : 0);
        }

        /** Locates the clip; what makes its note clip seen on the new track (the launcher slot's content). */
        private Runnable noteClip(AudioClipWrite.Clip clip, Runnable check) {
            if (clip.arrangerRef != null) {
                check.run();
                return () -> {};
            }
            int scene = nativeNotes.target(clip.proxy, clip.trackId, clip.name, check);
            return () -> extraContent[scene] = true;
        }

        private String slice(ClipSlicer.Slice slice, AudioClipWrite.Admit admit, Runnable noteClip) {
            admit.admit(audio);
            this.slice = slice;
            dispatched++;
            List<String> before = trackIds();
            if (anotherTrackAppears) trackCount++;
            if (apply && appearAfterMs > 0) {
                String delayed = "track-" + trackCount;
                notes = Math.min(cut, slice.max);
                made = delayed;
                services.scheduler.post(
                        () -> {
                            trackCount++;
                            if (this.noteClip) noteClip.run();
                        },
                        appearAfterMs);
                return delayed;
            }
            if (apply) trackCount++;
            if (apply && this.noteClip) {
                noteClip.run();
                notes = Math.min(cut, slice.max);
                made = "track-" + (trackCount - 1);
            }
            return dev.bitwigagent.host.TrackFactories.added(before, trackIds());
        }

        /** The note clip of the track the slice made: one note per slice from pitch 36. */
        NativeNotes.Observed notes(String trackId, Runnable check) {
            check.run();
            if (!readable || !trackId.equals(made))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture native target changed");
            List<Note> out = new ArrayList<>();
            for (int i = 0; i < notes; i++) out.add(Note.canonical(0, 36 + i, i * .5, .5, 127));
            return new NativeNotes.Observed(out, 0, 4);
        }
    }

    /**
     * Set Event Tempo and Set Project Tempo on an audio clip of one 4-second event (X12b probe, 6.1.7): Set Event Tempo
     * gives the event the tempo, read back from its float length in beats; Set Project Tempo sets the transport tempo
     * to the clip's tempo, which Set Event Tempo leaves alone. The clip is audio when {@link #audio}; the write takes
     * effect when {@link #apply}.
     */
    public final class TempoAccess implements ClipTempo.Access {
        /** Whether the clip has its one event ({@link #events}) and it plays linearly ({@link #linear}). */
        public boolean audio = true, apply = true, events = true, linear = true;

        public double eventTempo = 120, eventLength = 8, clipTempo = 120;
        public int dispatched;
        public boolean keepEnd;
        /** Runs right after the write, before its readback: a failure there is one after the dispatch. */
        public Runnable afterWrite = () -> {};

        private static final double SECONDS = 4;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        private void locate(AudioClipWrite.Clip clip, Runnable check) {
            if (clip.arrangerRef == null) nativeNotes.target(clip.proxy, clip.trackId, clip.name, check);
            else check.run();
        }

        @Override
        public ClipTempo.Stretched stretch(
                AudioClipWrite.Clip clip, double tempo, boolean keepEnd, Runnable check, ClipTempo.Shape admit) {
            locate(clip, check);
            ClipTempo.Events before = events();
            admit.admit(before);
            dispatched++;
            this.keepEnd = keepEnd;
            if (apply) {
                // keepEnd keeps the audio end, so the length in beats follows the tempo; else the length stays, as
                // far as the audio reaches (90 BPM with keepEnd false still ends at the audio's end, 6 beats).
                double seconds = keepEnd ? SECONDS : Math.min(SECONDS, 60 * eventLength / tempo);
                eventLength = (float) (seconds * tempo / 60);
                eventTempo = 60 * eventLength / seconds;
                linear = true;
            }
            afterWrite.run();
            return new ClipTempo.Stretched(before, events());
        }

        private ClipTempo.Events events() {
            return audio
                    ? new ClipTempo.Events(
                            events ? new double[] {eventTempo} : new double[0],
                            events ? new double[] {eventLength} : new double[0],
                            events ? new boolean[] {linear} : new boolean[0])
                    : null;
        }

        @Override
        public double project(AudioClipWrite.Clip clip, Runnable check, ClipTempo.Elevate admit) {
            locate(clip, check);
            if (admit.admit(audio, clipTempo)) {
                dispatched++;
                if (apply) base.transport.child("tempo").child("value").data = clipTempo;
            }
            return clipTempo;
        }
    }

    /**
     * An arranger audio clip's clip-level fades (native readback, 6.1.7 and 6.1.4): no fade, S-curve, level 1 on an
     * imported clip; a write sets the fields given. The clip is audio when {@link #audio}; the write takes effect when
     * {@link #apply}.
     */
    public final class FadeAccess implements ClipFades.Access {
        public boolean audio = true, apply = true;
        public ClipFades.Fades fades = new ClipFades.Fades(imported(), imported());
        public double length = 8;
        public int dispatched;
        /** Runs right after the write, before its readback: a failure there is one after the dispatch. */
        public Runnable afterWrite = () -> {};

        private ClipFades.Fade imported() {
            return new ClipFades.Fade(0.0, ClipFades.Shape.S_CURVE, 1.0);
        }

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public ClipFades.Faded set(
                AudioClipWrite.Clip clip, ClipFades.Fades patch, Runnable check, ClipFades.Admit admit) {
            check.run();
            ClipFades.Observed before = audio ? new ClipFades.Observed(fades, length) : null;
            if (!admit.admit(before)) return new ClipFades.Faded(before, fades);
            dispatched++;
            if (apply) fades = new ClipFades.Fades(patched(fades.in, patch.in), patched(fades.out, patch.out));
            afterWrite.run();
            return new ClipFades.Faded(before, fades);
        }

        private ClipFades.Fade patched(ClipFades.Fade state, ClipFades.Fade patch) {
            if (patch == null) return state;
            return new ClipFades.Fade(
                    patch.length != null ? Note.beats(Note.ticks(patch.length)) : state.length,
                    patch.shape != null ? patch.shape : state.shape,
                    patch.level != null ? patch.level : state.level);
        }
    }

    /**
     * The native import: a drop records the stretch asked and fills the slot only when a test observes its content;
     * the readback is {@link #events} (6.1.10: Sync to Project read a STRETCH event warped from the tempo Bitwig
     * detected, Raw a RAW event at the file's own length).
     */
    public final class ImportAccess implements ClipImport.Access {
        public int inserted, read;
        public ClipImport.Stretch stretch;
        public String path;
        public List<ClipImport.Event> events = List.of(new ClipImport.Event("RAW", 26.61, 13.305, 120.0));
        public boolean audio = true, failRead;
        public RuntimeException failGuard;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public void insert(
                Object slot,
                String trackId,
                String path,
                ClipImport.Stretch stretch,
                Runnable check,
                Runnable beforeWrite) {
            check.run();
            if (failGuard != null) throw failGuard;
            beforeWrite.run();
            inserted++;
            this.path = path;
            this.stretch = stretch;
            if (failImport) throw Errors.notApplied(Reason.HOST_REFUSED, "Fixture native insertion failure");
        }

        @Override
        public List<ClipImport.Event> events(Object slot, String trackId, String name, Runnable check) {
            check.run();
            read++;
            if (failRead) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Fixture readback failure");
            return audio ? events : null;
        }
    }

    /**
     * An audio clip's Pitch expression as the 6.1.10 native run read it: an imported clip has one event in stretch mode
     * STRETCH without Pitch points; a shift gives an event without points one at the shift and moves every point by
     * it. The clip is audio when {@link #audio}; the shift takes effect when {@link #apply}.
     */
    public final class PitchAccess implements ClipPitch.Access {
        public boolean audio = true, apply = true;
        public List<ClipPitch.Event> events = new ArrayList<>(List.of(new ClipPitch.Event("STRETCH", new double[0])));
        public int dispatched;
        /** Runs right after the write, before its readback: a failure there is one after the dispatch. */
        public Runnable afterWrite = () -> {};

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public ClipPitch.Shifted shift(
                AudioClipWrite.Clip clip, double semitones, Runnable check, ClipPitch.Admit admit) {
            check.run();
            List<ClipPitch.Event> before = audio ? List.copyOf(events) : null;
            admit.admit(before);
            dispatched++;
            if (apply)
                events.replaceAll(e -> new ClipPitch.Event(
                        e.stretchMode,
                        e.pitch.length == 0
                                ? new double[] {semitones}
                                : java.util.Arrays.stream(e.pitch)
                                        .map(v -> v + semitones)
                                        .toArray()));
            afterWrite.run();
            return new ClipPitch.Shifted(before, List.copyOf(events));
        }
    }

    /**
     * An audio clip's gain curves as Bitwig's gain change makes them (6.1.7 command readback, 6.1.10 bytecode): an
     * imported clip has one event with an empty curve; a change by dB gives an empty curve one point at 1 and scales
     * every point by 10^(dB/60), clamped at 2. The clip is audio when {@link #audio}; the change takes effect when
     * {@link #apply}.
     */
    public final class GainAccess implements ClipGain.Access {
        public boolean audio = true, apply = true;
        public List<double[]> curves = new ArrayList<>(List.of(new double[0]));
        public int dispatched;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public ClipGain.Gained gain(AudioClipWrite.Clip clip, int db, Runnable check, ClipGain.Admit admit) {
            check.run();
            List<double[]> before = audio ? List.copyOf(curves) : null;
            if (!admit.admit(before)) return new ClipGain.Gained(before, before);
            dispatched++;
            if (apply) curves = AudioReadback.gained(curves, new int[] {db});
            return new ClipGain.Gained(before, List.copyOf(curves));
        }
    }

    final class LaneAccess implements ArrangerModule.Access {
        final List<double[]> clips = new ArrayList<>();
        final List<String> names = new ArrayList<>();
        final List<JsonElement> seeds = new ArrayList<>();
        boolean seedUnavailable;
        int created, copied, edited;
        /** Runs inside the copy, like a Bitwig model change the copy causes or races with. */
        Runnable onCopy = () -> {};

        List<Note> notes = List.of();

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        private JsonElement seedAt(int index) {
            while (seeds.size() <= index) seeds.add(JsonNull.INSTANCE);
            return seeds.get(index);
        }

        private JsonObject row(int index) {
            JsonObject row = new JsonObject();
            row.addProperty("clipIndex", index);
            row.addProperty("start", clips.get(index)[0]);
            row.addProperty("length", clips.get(index)[1]);
            row.addProperty("name", names.get(index));
            row.add("seed", seedAt(index));
            return row;
        }

        private JsonObject result(Outcome outcome, Integer clip) {
            JsonObject out = Results.outcome(outcome, Verification.NATIVE_READBACK);
            JsonArray rows = new JsonArray();
            for (int i = 0; i < clips.size(); i++) rows.add(row(i));
            out.add("clips", rows);
            out.add("clip", clip == null ? JsonNull.INSTANCE : row(clip));
            return out;
        }

        @Override
        public JsonObject list(Object trackProxy, String trackId, Runnable check) {
            return result(Outcome.APPLIED, null);
        }

        @Override
        public JsonObject create(
                Object trackProxy,
                String trackId,
                double clipStart,
                double clipLength,
                String name,
                List<Note> noteList,
                Runnable check,
                Runnable beforeWrite) {
            beforeWrite.run();
            created++;
            notes = noteList;
            clips.add(new double[] {clipStart, clipLength});
            names.add(name);
            return result(Outcome.APPLIED, clips.size() - 1);
        }

        @Override
        public JsonObject copyFromLauncher(
                Object trackProxy,
                Object slotProxy,
                String trackId,
                String expectedClipName,
                double clipStart,
                Runnable check,
                Runnable beforeWrite) {
            beforeWrite.run();
            copied++;
            onCopy.run();
            clips.add(new double[] {clipStart, 4});
            names.add(expectedClipName);
            return result(Outcome.APPLIED, clips.size() - 1);
        }

        @Override
        public JsonObject edit(
                Object trackProxy, JsonObject ref, String op, JsonObject args, Runnable check, Runnable beforeWrite) {
            double at = ref.get("start").getAsDouble();
            String name = ref.get("name").getAsString();
            for (int i = 0; i < clips.size(); i++) {
                if (clips.get(i)[0] != at) continue;
                if (!names.get(i).equals(name))
                    throw Errors.targetChanged(
                            "fixture", Refs.arrangerClip(ref.getAsJsonObject("track"), at, names.get(i)));
                if ("seed".equals(op) && seedUnavailable)
                    throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture: seed binding unavailable");
                beforeWrite.run();
                edited++;
                switch (op) {
                    case "move":
                        clips.get(i)[0] = args.get("start").getAsDouble();
                        break;
                    case "resize":
                        clips.get(i)[1] = args.get("length").getAsDouble();
                        break;
                    case "rename":
                        names.set(i, args.get("name").getAsString());
                        break;
                    case "seed": {
                        JsonElement requested = args.get("seed");
                        if (seedAt(i).equals(requested)) return result(Outcome.ALREADY_MATCHED, i);
                        seeds.set(i, requested);
                        break;
                    }
                    default:
                        clips.remove(i);
                        names.remove(i);
                        if (i < seeds.size()) seeds.remove(i);
                        return result(Outcome.APPLIED, null);
                }
                return result(Outcome.APPLIED, i);
            }
            throw Errors.targetNotFound(ref, "fixture");
        }
    }

    /**
     * Bitwig's copy of an arranger clip into a slot, as the C1 native probe saw it (6.1.4 and 6.1.7): the slot holds a
     * clip of the source's name and length at once, with its loop on.
     */
    public final class LauncherCopyAccess implements LauncherCopies.Access {
        /** Whether the copy lands, and a failure once it was dispatched. */
        public boolean apply = true, failAfterWrite;

        /** How many holds were placed when a range copy was dispatched. */
        public int copies, heldDuringWrite;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public JsonObject fromArranger(
                Object trackProxy, JsonObject ref, Object slotProxy, int scene, Runnable check, Runnable beforeWrite) {
            check.run();
            double at = ref.get("start").getAsDouble();
            int index = -1;
            for (int i = 0; i < lane.clips.size(); i++) if (lane.clips.get(i)[0] == at) index = i;
            if (index < 0) throw Errors.targetNotFound(ref, "fixture: no arranger clip starts there");
            String name = lane.names.get(index);
            if (!name.equals(ref.get("name").getAsString()))
                throw Errors.targetChanged("fixture", Refs.arrangerClip(ref.getAsJsonObject("track"), at, name));
            if (slots[scene].content)
                throw Errors.notApplied(Reason.TARGET_EXISTS, "clips.copy only accepts an empty target slot");
            beforeWrite.run();
            copies++;
            if (failAfterWrite) throw Errors.notApplied(Reason.TARGET_CHANGED, "fixture: changed after the write");
            if (!apply) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no new clip in the slot");
            slots[scene].name = name;
            slots[scene].length = lane.clips.get(index)[1];
            observeContent(scene, true);
            JsonObject clip = new JsonObject();
            clip.addProperty("name", name);
            clip.addProperty("kind", "instrument");
            clip.addProperty("length", slots[scene].length);
            clip.addProperty("loopEnabled", true);
            JsonObject out = new JsonObject();
            out.add("clip", clip);
            return out;
        }

        /**
         * A range of the tracks' arranger timelines into a scene's slots, as the C1 native probe saw it: each track
         * with clips in the range gets one clip as long as the range, named after its one clip (R0 gave "R0") or ""
         * for several (R1a and R1b gave ""), and a track with nothing in range gets none. Only the first track has
         * arranger clips here; a clip crossing an edge is refused, as the adapter refuses it.
         */
        @Override
        public JsonObject fromRange(
                List<? extends Object> trackProxies,
                List<String> trackIds,
                List<? extends Object> slotProxies,
                int scene,
                double start,
                double end,
                Runnable check,
                Runnable beforeWrite) {
            check.run();
            List<String> inRange = new ArrayList<>();
            for (int i = 0; i < lane.clips.size(); i++) {
                double from = lane.clips.get(i)[0], to = from + lane.clips.get(i)[1];
                TimeEdit.crossing(lane.names.get(i), from, to, start);
                TimeEdit.crossing(lane.names.get(i), from, to, end);
                if (from >= start && to <= end) inRange.add(lane.names.get(i));
            }
            for (String id : trackIds)
                if (id.equals(trackId) ? slots[scene].content : extraContent[scene])
                    throw Errors.notApplied(Reason.TARGET_EXISTS, "clips.copy only accepts an empty target slot");
            if (!trackIds.contains(trackId) || inRange.isEmpty())
                throw Errors.notApplied(Reason.TARGET_NOT_FOUND, "fixture: no arranger clip in range");
            beforeWrite.run();
            heldDuringWrite = services.holds.list().size();
            copies++;
            if (!apply) throw Errors.unknown(Reason.READBACK_MISMATCH, "fixture: no new clip in the slot");
            slots[scene].name = inRange.size() == 1 ? inRange.get(0) : "";
            slots[scene].length = end - start;
            observeContent(scene, true);
            JsonArray rows = new JsonArray();
            for (String id : trackIds) {
                if (!id.equals(trackId)) {
                    rows.add(JsonNull.INSTANCE);
                    continue;
                }
                JsonObject clip = new JsonObject();
                clip.addProperty("name", slots[scene].name);
                clip.addProperty("length", end - start);
                rows.add(clip);
            }
            JsonObject out = new JsonObject();
            out.add("clips", rows);
            return out;
        }
    }

    /**
     * Bitwig's copy of a scene's launcher clips to the arranger for the one track: its clip lands at start on the
     * track's lane (C1 native probe). The other arranger copies are not part of this world and fail closed.
     */
    public final class SceneCopyAccess implements ArrangerCopies.Access {
        public int copies;

        @Override
        public void execute(Runnable work) {
            work.run();
        }

        @Override
        public JsonObject locate(Object trackProxy, JsonObject ref, Runnable check) {
            check.run();
            return arranger.row(arranger.find(ref));
        }

        @Override
        public JsonObject copy(
                Object fromProxy,
                JsonObject ref,
                Object toProxy,
                String toId,
                double start,
                ArrangerCopies.Mode mode,
                Runnable check,
                Runnable beforeWrite) {
            throw unavailable();
        }

        @Override
        public JsonObject makeUnique(Object trackProxy, JsonObject ref, Runnable check, Runnable beforeWrite) {
            throw unavailable();
        }

        @Override
        public ArrangerCopies.Reversed reverse(
                Object trackProxy, JsonObject ref, Runnable check, java.util.function.Consumer<JsonObject> admit) {
            return arranger.reverse(ref, check, admit);
        }

        private RuntimeException unavailable() {
            return Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "fixture: arranger clip copies are not simulated here");
        }

        @Override
        public JsonObject fromScene(
                List<? extends Object> trackProxies,
                List<String> trackIds,
                List<? extends Object> slotProxies,
                double start,
                Runnable check,
                Runnable beforeWrite) {
            check.run();
            SlotData source =
                    slots[((ClipLauncherSlot) slotProxies.get(0)).sceneIndex().get()];
            for (double[] clip : lane.clips)
                if (start < clip[0] + clip[1] && clip[0] < start + source.length)
                    throw Errors.notApplied(Reason.OVERLAP, "fixture: the range overlaps an arranger clip");
            beforeWrite.run();
            copies++;
            lane.clips.add(new double[] {start, source.length});
            lane.names.add(source.name);
            JsonObject row = new JsonObject();
            row.addProperty("clipIndex", lane.clips.size() - 1);
            row.addProperty("start", start);
            row.addProperty("length", source.length);
            row.addProperty("name", source.name);
            JsonArray rows = new JsonArray();
            rows.add(row);
            JsonObject out = new JsonObject();
            out.add("clips", rows);
            return out;
        }
    }

    // ---- fixture plumbing ----

    Object enumValue(Supplier<String> get, Consumer<String> apply, String[] options) {
        FakeHost value = FakeHost.of(SettableEnumValue.class, "value");
        value.on("get", a -> get.get());
        final List<EnumValueChangedCallback> observers = new ArrayList<>();
        value.on("addValueObserver", a -> {
            observers.add((EnumValueChangedCallback) a[a.length - 1]);
            return null;
        });
        value.on("set", a -> {
            launchSets++;
            if (applyLaunch) {
                apply.accept((String) a[0]);
                if (emitLaunch) for (EnumValueChangedCallback o : observers) o.valueChanged((String) a[0]);
            }
            return null;
        });
        FakeHost definition = FakeHost.of(EnumDefinition.class, "definition");
        definition.on("getValueCount", a -> options.length);
        definition.on("valueDefinitionAt", a -> {
            FakeHost option = FakeHost.of(EnumValueDefinition.class, "option");
            option.on("getId", b -> options[(Integer) a[0]]);
            return option.proxy();
        });
        value.on("enumDefinition", a -> definition.proxy());
        return value.proxy();
    }

    public void observeTrackId(String id) {
        trackId = id;
        trackIdentity.emit(id);
    }

    public void observeContent(int scene, boolean content) {
        slots[scene].content = content;
        int position = scene - bankOffset;
        if (position >= 0 && position < HostLimits.SCENES) contentNodes[position].emit(content);
    }

    void applyPendingGrid() {
        if (pendingSize != null) {
            size = pendingSize;
            pendingSize = null;
        }
        if (pendingStart != null) {
            start = pendingStart;
            pendingStart = null;
        }
    }

    /** Moves the selected clip's notes: {@code move} maps {channel, step, pitch} in steps of the current grid. */
    void remap(UnaryOperator<int[]> move) {
        List<Note> moved = new ArrayList<>();
        for (Note n : clipNotes(selected)) {
            int[] to = move.apply(new int[] {n.channel, (int) Math.round(n.beatValue() / size), n.pitch});
            moved.add(Note.canonical(to[0], to[2], to[1] * size, n.durationValue(), n.velocity));
        }
        rows.keySet().removeIf(row -> row.startsWith(selected + ":"));
        for (Note n : moved) put(selected, n);
    }

    /** One launcher clip "Riff" in scene 0 with three channel-0 notes. */
    public static LauncherFake riff() {
        LauncherFake f = new LauncherFake();
        f.slots[0].content = true;
        f.slots[0].name = "Riff";
        f.put(0, 0, 0, 60, 100, 4);
        f.put(0, 0, 1, 64, 90, 4);
        f.put(0, 0, .375, 67, 80, 2);
        return f;
    }

    void put(int scene, int channel, double beat, int pitch, int velocity, double duration) {
        rows.computeIfAbsent(scene + ":" + channel + ":" + pitch, k -> new TreeMap<>())
                .put(Note.ticks(beat), new Stored(velocity, duration));
    }

    void put(int scene, Note n) {
        put(scene, n.channel, n.beatValue(), n.pitch, n.velocity, n.durationValue());
        at(scene, n.channel, n.beatValue(), n.pitch).features = n.features;
    }

    private void remove(int scene, Note n) {
        TreeMap<Long, Stored> row = rows.get(scene + ":" + n.channel + ":" + n.pitch);
        if (row != null) row.remove(n.beat);
    }

    /** The stored note at an onset, or null. */
    Stored at(int scene, int channel, double beat, int pitch) {
        TreeMap<Long, Stored> row = rows.get(scene + ":" + channel + ":" + pitch);
        return row == null ? null : row.get(Note.ticks(beat));
    }

    /** Every stored note of a scene's clip, as the native read reports it. */
    List<Note> clipNotes(int scene) {
        List<Note> out = new ArrayList<>();
        for (Map.Entry<String, TreeMap<Long, Stored>> row : rows.entrySet()) {
            String[] k = row.getKey().split(":");
            if (Integer.parseInt(k[0]) != scene) continue;
            for (Map.Entry<Long, Stored> e : row.getValue().entrySet()) {
                Stored n = e.getValue();
                out.add(Note.read(
                        Integer.parseInt(k[1]),
                        Integer.parseInt(k[2]),
                        Note.beats(e.getKey()),
                        n.duration,
                        n.exact != null ? n.exact : n.velocity / 127.0,
                        n.features));
            }
        }
        out.sort(Note.ORDER);
        return out;
    }

    NativeNotes.Observed observed(int scene) {
        return new NativeNotes.Observed(clipNotes(scene), loopStart, slots[scene].length);
    }

    /** Removes the selected clip's onsets inside one cell of the current grid. */
    private void clearCell(int channel, int x, int pitch) {
        TreeMap<Long, Stored> row = rows.get(selected + ":" + channel + ":" + pitch);
        if (row == null) return;
        long from = Note.ticks((start + x) * size);
        row.subMap(from, from + Note.ticks(size)).clear();
    }

    static Object stateConstant(String name) {
        try {
            for (Object constant :
                    NoteStep.class.getMethod("state").getReturnType().getEnumConstants())
                if (((Enum<?>) constant).name().equals(name)) return constant;
        } catch (NoSuchMethodException e) {
            throw new IllegalStateException(e);
        }
        throw new IllegalStateException("No NoteStep state " + name);
    }

    private NoteStep empty;

    /**
     * The cell as the public grid shows it: a sustain when a note whose onset lies inside the window still sounds at
     * the cell's start, else the first onset inside the cell. A note whose onset lies before the window shows nothing
     * (X2a native E2E, D1: a note from beat 1.5 was not seen in the window from beat 2), and an onset inside a cell
     * whose start lies under an earlier note's sustain is hidden (X2a public E2E, P2: 64@1.75 was not seen in the
     * 1-beat cell from beat 1 while 64@0.5 sounded until 1.5).
     */
    NoteStep note(int channel, int x, int pitch) {
        TreeMap<Long, Stored> row = rows.get(selected + ":" + channel + ":" + pitch);
        long from = Note.ticks((start + x) * size), to = from + Note.ticks(size);
        Map.Entry<Long, Stored> earlier = row == null ? null : row.lowerEntry(from);
        if (earlier != null
                && (earlier.getKey() < Note.ticks(start * size)
                        || earlier.getKey() + Note.ticks(earlier.getValue().duration) <= from)) earlier = null;
        Map.Entry<Long, Stored> on = row == null || earlier != null ? null : row.ceilingEntry(from);
        if (on != null && on.getKey() >= to) on = null;
        if (on == null && earlier == null) {
            if (empty == null) empty = step("Empty", null);
            return empty;
        }
        return step(on != null ? "NoteOn" : "NoteSustain", on != null ? on.getValue() : earlier.getValue());
    }

    private static final NoteFeatures.Repeat NEUTRAL_REPEAT = new NoteFeatures.Repeat(0, 0, 0, 0);

    private static NoteFeatures.Repeat repeat(Stored found) {
        return found.features.repeat == null ? NEUTRAL_REPEAT : found.features.repeat;
    }

    private static NoteFeatures.Recurrence recurrence(Stored found) {
        return found.features.recurrence == null ? NoteFeatures.Recurrence.ALWAYS : found.features.recurrence;
    }

    private static NoteStep step(String state, Stored found) {
        Object actual = stateConstant(state);
        FakeHost n = FakeHost.of(NoteStep.class, "n");
        n.on("state", a -> actual);
        n.on("velocity", a -> found == null ? 0.0 : found.exact != null ? found.exact : found.velocity / 127.0);
        n.on("duration", a -> found == null ? 0.0 : found.duration);
        if (found != null) operators(n, found);
        return n.proxy(NoteStep.class);
    }

    /**
     * The note step's operator getters and setters over the stored note, like Bitwig's new notes: every operator switch
     * is on and an operator that is off shows its neutral value (chance 1, count 0, a one-pass cycle, always; native
     * E2E on 6.1.7). Switching one off sets it back to neutral. {@code operatorWrites} counts the setters that changed
     * a value.
     */
    private static void operators(FakeHost n, Stored found) {
        for (String operator : List.of("Chance", "Repeat", "Recurrence", "Occurrence"))
            n.on("is" + operator + "Enabled", a -> true);
        n.on("chance", a -> found.features.chance == null ? 1.0 : (double) found.features.chance);
        n.on("velocitySpread", a -> (double) found.features.velocitySpread);
        n.on("releaseVelocity", a -> found.features.releaseVelocity / 127.0);
        n.on("repeatCount", a -> repeat(found).count);
        n.on("repeatCurve", a -> (double) repeat(found).curve);
        n.on("repeatVelocityEnd", a -> (double) repeat(found).velocityEnd);
        n.on("repeatVelocityCurve", a -> (double) repeat(found).velocityCurve);
        n.on("recurrenceLength", a -> recurrence(found).length);
        n.on("recurrenceMask", a -> recurrence(found).mask);
        n.on("occurrence", a -> found.features.occurrence == null ? NoteOccurrence.ALWAYS : found.features.occurrence);
        n.on("isMuted", a -> found.features.muted);
        n.on("setIsChanceEnabled", a -> (Boolean) a[0] ? null : found.set(b -> b.chance = null));
        n.on("setChance", a -> found.set(b -> b.chance = (Double) a[0]));
        n.on("setVelocitySpread", a -> found.set(b -> b.velocitySpread = (Double) a[0]));
        n.on("setReleaseVelocity", a -> found.set(b -> b.releaseVelocity = Note.releaseMidi((Double) a[0])));
        n.on("setIsRepeatEnabled", a -> (Boolean) a[0] ? null : found.set(b -> b.repeat = null));
        n.on(
                "setRepeatCount",
                a -> found.repeat(
                        r -> new NoteFeatures.Repeat((Integer) a[0], r.curve, r.velocityEnd, r.velocityCurve)));
        n.on(
                "setRepeatCurve",
                a -> found.repeat(
                        r -> new NoteFeatures.Repeat(r.count, (Double) a[0], r.velocityEnd, r.velocityCurve)));
        n.on(
                "setRepeatVelocityEnd",
                a -> found.repeat(r -> new NoteFeatures.Repeat(r.count, r.curve, (Double) a[0], r.velocityCurve)));
        n.on(
                "setRepeatVelocityCurve",
                a -> found.repeat(r -> new NoteFeatures.Repeat(r.count, r.curve, r.velocityEnd, (Double) a[0])));
        n.on("setIsRecurrenceEnabled", a -> (Boolean) a[0] ? null : found.set(b -> b.recurrence = null));
        n.on(
                "setRecurrence",
                a -> found.set(b -> b.recurrence = new NoteFeatures.Recurrence((Integer) a[0], (Integer) a[1])));
        n.on("setIsOccurrenceEnabled", a -> (Boolean) a[0] ? null : found.set(b -> b.occurrence = null));
        n.on("setOccurrence", a -> found.set(b -> b.occurrence = (NoteOccurrence) a[0]));
        n.on("setIsMuted", a -> found.set(b -> b.muted = (Boolean) a[0]));
    }

    /**
     * Starts the transport at {@code beat}: while it plays the play position follows the virtual clock at the fixture
     * tempo and is reported once per {@link #BLOCK_MS} audio block, as the host does.
     */
    public void play(double beat) {
        long from = tasks.now();
        double bpm = (Double) base.transport.child("tempo").child("value").data;
        transportPlaying = true;
        playFrom = beat;
        base.transport.child("playPosition").reading(() -> playFrom + (tasks.now() - from) * bpm / 60e9);
        base.transport.child("isPlaying").emit(true);
        reportPosition();
    }

    static final long BLOCK_MS = 10;
    /** Where the virtual playback started; a test moves it to model a loop or a relocation. */
    public double playFrom;

    private void reportPosition() {
        if (!transportPlaying) return;
        FakeHost position = base.transport.child("playPosition");
        position.emit(position.proxy(BeatTimeValue.class).get());
        tasks.schedule(this::reportPosition, BLOCK_MS);
    }

    /** The play position at each dispatched launch, with the quantization it was sent with (null for a plain launch). */
    public final List<Object[]> launches = new ArrayList<>();

    private void launchedWith(Object[] args) {
        Object position =
                base.transport.child("playPosition").proxy(BeatTimeValue.class).get();
        launches.add(new Object[] {position, args.length == 0 ? null : args[0]});
    }

    /** What HostBridge does for a request: schema, the module's own rules, then a queued dispatch. */
    public HostOperation start(String method, JsonObject p) {
        return start(new HostOperation(tasks.after(2000)), method, p);
    }

    public HostOperation start(HostOperation op, String method, JsonObject p) {
        HostModule module = modules.get(method);
        try {
            JsonObject filled = HostBridge.checkSchema(HostFixture.SPECS, method, p);
            module.validate(method, filled);
            services.enqueue(op, module, method, filled);
            tasks.take().run();
        } catch (RuntimeException error) {
            op.fail(error);
        }
        return op;
    }

    public HostOperation startAndDrain(String method, JsonObject p) {
        HostOperation op = start(method, p);
        drain(op);
        return op;
    }

    HostOperation startAndDrain(HostOperation operation, String method, JsonObject p) {
        HostOperation op = start(operation, method, p);
        drain(op);
        return op;
    }

    public JsonObject call(String method, JsonObject p) {
        return startAndDrain(method, p).result.join();
    }

    public void next() {
        if (!tasks.isEmpty()) tasks.take().run();
    }

    public void drain(HostOperation op) {
        int iterations = 0;
        while (!op.result.isDone()) {
            if (tasks.isEmpty() || ++iterations > 3000) throw new AssertionError("fixture operation did not settle");
            next();
        }
    }

    public static final class SlotData {
        public boolean content, playing, queued, recording;
        public String name = "";
        double length = 4, playStop = 4;
        final JsonObject nextAction = defaultSettings();

        private static JsonObject defaultSettings() {
            JsonObject settings = new JsonObject();
            settings.add("seed", JsonNull.INSTANCE);
            return settings;
        }
        /** An audio clip's events: each one's sample range {start, end} and its gain curve values (empty: 0 dB). */
        public final List<double[]> ranges = new ArrayList<>(List.of(new double[] {0, 2})),
                gains = new ArrayList<>(List.of(new double[0]));
        /** The pattern the clip uses; clips that share one are aliases. */
        public Object pattern = new Object();

        SlotData copy() {
            SlotData out = new SlotData();
            out.content = content;
            out.name = name;
            out.length = length;
            out.playStop = playStop;
            return out;
        }
    }

    static final class Stored {
        final int velocity;
        final double duration;
        Double exact; // host velocity that is not a whole MIDI step, e.g. a GUI drag
        NoteFeatures features = NoteFeatures.NONE;
        /** Operator setter calls that changed the note (each its own Undo step in Bitwig). */
        static int operatorWrites;

        Stored(int velocity, double duration) {
            this.velocity = velocity;
            this.duration = duration;
        }

        Object set(Consumer<NoteFeatures.Builder> change) {
            NoteFeatures.Builder b = features.toBuilder();
            change.accept(b);
            NoteFeatures next = b.build();
            if (!next.equals(features)) operatorWrites++;
            features = next;
            return null;
        }

        Object repeat(UnaryOperator<NoteFeatures.Repeat> change) {
            return set(b -> b.repeat = change.apply(b.repeat == null ? NEUTRAL_REPEAT : b.repeat));
        }
    }

    private static FakeHost emptyDevice(int position) {
        FakeHost device = FakeHost.of(Device.class, "device");
        HostFixture.emptyDevice(device, position);
        return device;
    }

    private static Object value(Class<?> type, Supplier<Object> supplier) {
        FakeHost node = FakeHost.of(type, "value").reading(supplier);
        return node.proxy();
    }
}
