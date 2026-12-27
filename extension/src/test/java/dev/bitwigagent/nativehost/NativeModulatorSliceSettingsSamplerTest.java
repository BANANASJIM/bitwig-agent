package dev.bitwigagent.nativehost;

import static dev.bitwigagent.RpcAssert.assertRpcError;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.JsonNull;
import com.google.gson.JsonObject;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.launcher.AudioClipWrite;
import dev.bitwigagent.launcher.ClipSlicer;
import dev.bitwigagent.launcher.Note;
import dev.bitwigagent.launcher.SamplerNotes;
import java.io.File;
import java.io.IOException;
import java.lang.reflect.Constructor;
import java.lang.reflect.Field;
import java.lang.reflect.Method;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.*;
import java.util.stream.Stream;
import org.junit.jupiter.api.Test;

/**
 * Stand-in host tests for #555 (NativeModulatorEditAccess), #561 (NativeClipSliceAccess) and #573
 * (NativeLauncherSettingsAccess, NativeSamplerAccess).
 */
final class NativeModulatorSliceSettingsSamplerTest {
    private static final UUID TRACK_ID = UUID.fromString(HostFixture.A);

    // ------------------------------------------------------------------ #573 NativeSamplerAccess.file()

    @Test
    void samplerFileMapsHostIoExceptionToInvalidTargetAndKeepsNonIoErrorsNativeUnavailable() throws Exception {
        Path existing = Files.createTempFile("bwa-sampler-test", ".wav");
        try {
            Files.writeString(existing, "not-a-real-wav");
            samplerHost().run(access -> {
                NativeSamplerAccess sampler = new NativeSamplerAccess(access);
                Path missing = existing.resolveSibling("does-not-exist-bwa.wav");
                assertRpcError(Reason.INVALID_TARGET.wire(), () -> sampler.file(missing.toString()));

                Class<?> media = access.type("media.file");
                media.getField("mode").set(null, "io_msg");
                RpcException notAudio =
                        assertRpcError(Reason.INVALID_TARGET.wire(), () -> sampler.file(existing.toString()));
                assertTrue(notAudio.getMessage().contains("File is not an audio file"), notAudio.getMessage());

                media.getField("mode").set(null, "io_null");
                RpcException blankIo =
                        assertRpcError(Reason.INVALID_TARGET.wire(), () -> sampler.file(existing.toString()));
                assertTrue(blankIo.getMessage().contains("Cannot open audio file"), blankIo.getMessage());

                media.getField("mode").set(null, "illegal");
                assertRpcError(Reason.NATIVE_UNAVAILABLE.wire(), () -> sampler.file(existing.toString()));

                media.getField("mode").set(null, "ok");
                Object opened = sampler.file(existing.toString());
                assertNotNull(opened);
                assertTrue(media.isInstance(opened));
            });
        } finally {
            Files.deleteIfExists(existing);
        }
    }

    private static StandInHost samplerHost() {
        return new StandInHost()
                .type("device.atomic", SamplerStub.class)
                .type("device.atomContents", SamplerStub.class)
                .type("document.identified", SamplerStub.class)
                .type("sampler", SamplerStub.class)
                .type("sampler.resourceComponent", SamplerStub.class)
                .type("sample.resource", SamplerStub.class)
                .type("sample.sliced", SamplerStub.class)
                .type("sample.multisample", SamplerStub.class)
                .type("sample.single", SamplerStub.class)
                .type("io.file", IoFileStub.class)
                .type("media.file", MediaFileStub.class)
                .member("device.atomic.contents", "device.atomic", "contents")
                .member("device.contentsList.find", "device.atomContents", "find")
                .member("sampler.resourceComponent", "sampler", "component")
                .member("sampler.resourceSlot.resource", "sampler.resourceComponent", "resource")
                .member("media.file.open", "media.file", "open")
                .member("sampler.resourceComponent.load", "sampler.resourceComponent", "load");
    }

    public static final class IoFileStub {
        public final File file;

        public IoFileStub(File file) {
            this.file = file;
        }
    }

    public static final class MediaFileStub {
        public static String mode = "ok";

        public static MediaFileStub open(IoFileStub file) throws IOException {
            if ("io_msg".equals(mode)) throw new IOException("File is not an audio file");
            if ("io_null".equals(mode)) throw new IOException((String) null);
            if ("illegal".equals(mode)) throw new IllegalStateException("host failure");
            return new MediaFileStub();
        }
    }

    public static final class SamplerStub {
        public SamplerStub contents() {
            return this;
        }

        public SamplerStub find(String id) {
            return this;
        }

        public SamplerStub component() {
            return this;
        }

        public SamplerStub resource() {
            return this;
        }

        public void load(MediaFileStub media, boolean keyTrack) {}
    }

    // ------------------------------------------------------------------ #573 NativeLauncherSettingsAccess.apply()

    @Test
    void launcherSettingsWrapsAllChangedSettersInOneUndoTransactionAndCallsBeforeWriteOnce() throws Exception {
        launcherSettingsHost().run(access -> {
            NativeLauncherSettingsAccess settings = new NativeLauncherSettingsAccess(access);
            Object[] fixture = setupLauncherClip(access);
            Object project = fixture[0], clip = fixture[1], proxy = fixture[2];

            List<String> log = new ArrayList<>();
            setField(project, "log", log);
            setField(clip, "log", log);

            // Empty read / no-op write: zero beforeWrite, zero begin/end, zero setters.
            int[] beforeWrites = {0};
            JsonObject read = settings.apply(
                    proxy, TRACK_ID.toString(), "Loop", new JsonObject(), () -> {}, () -> beforeWrites[0]++);
            assertEquals("do_nothing", read.get("nextAction").getAsString());
            assertEquals(0, beforeWrites[0]);
            assertTrue(log.isEmpty());

            JsonObject noop = new JsonObject();
            noop.addProperty("nextAction", "do_nothing");
            noop.addProperty("nextActionEnabled", false);
            JsonObject noopOut =
                    settings.apply(proxy, TRACK_ID.toString(), "Loop", noop, () -> {}, () -> beforeWrites[0]++);
            assertEquals(
                    "already_matched",
                    noopOut.getAsJsonObject("fields")
                            .getAsJsonObject("nextAction")
                            .get("outcome")
                            .getAsString());
            assertEquals(0, beforeWrites[0]);
            assertTrue(log.isEmpty());

            // Multi-field write: all 5 launch fields + seed -> 1 beforeWrite, 1 begin, setters in WRITE_ORDER, 1 end.
            JsonObject all = new JsonObject();
            all.addProperty("nextAction", "play_next");
            all.addProperty("nextActionLinkToLoop", false);
            all.addProperty("nextActionLoopCount", 4);
            all.addProperty("nextActionDelay", 2.5);
            all.addProperty("nextActionEnabled", true);
            all.addProperty("seed", 77);
            JsonObject applied = settings.apply(proxy, TRACK_ID.toString(), "Loop", all, () -> {}, () -> {
                beforeWrites[0]++;
                log.add("beforeWrite");
            });
            assertEquals(1, beforeWrites[0]);
            assertEquals(
                    List.of(
                            "beforeWrite",
                            "begin:Set Clip Launch Settings:false",
                            "setNextAction:play_next",
                            "setNextActionLinkToLoop:false",
                            "setNextActionLoopCount:4",
                            "setNextActionDelayBeats:2.5",
                            "setNextActionEnabled:true",
                            "setSeed:77",
                            "end:false"),
                    log);
            assertEquals("play_next", applied.get("nextAction").getAsString());
            assertEquals(77, applied.get("seed").getAsInt());
            for (String key : all.keySet()) {
                assertEquals(
                        "applied",
                        applied.getAsJsonObject("fields")
                                .getAsJsonObject(key)
                                .get("outcome")
                                .getAsString(),
                        key);
            }

            // Partial write: only changed fields invoke setters, matching ones report already_matched.
            log.clear();
            beforeWrites[0] = 0;
            JsonObject partial = new JsonObject();
            partial.addProperty("nextAction", "play_next");
            partial.add("seed", JsonNull.INSTANCE);
            JsonObject partialOut = settings.apply(proxy, TRACK_ID.toString(), "Loop", partial, () -> {}, () -> {
                beforeWrites[0]++;
                log.add("beforeWrite");
            });
            assertEquals(1, beforeWrites[0]);
            assertEquals(List.of("beforeWrite", "begin:Set Clip Launch Settings:false", "setSeed:0", "end:false"), log);
            assertEquals(
                    "already_matched",
                    partialOut
                            .getAsJsonObject("fields")
                            .getAsJsonObject("nextAction")
                            .get("outcome")
                            .getAsString());
            assertEquals(
                    "applied",
                    partialOut
                            .getAsJsonObject("fields")
                            .getAsJsonObject("seed")
                            .get("outcome")
                            .getAsString());

            // Setter throws mid-loop: project.end(false) still closes the Undo transaction in finally.
            log.clear();
            beforeWrites[0] = 0;
            setField(clip, "failOnEnabled", true);
            JsonObject fail = new JsonObject();
            fail.addProperty("nextActionLoopCount", 2);
            fail.addProperty("nextActionEnabled", false);
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> settings.apply(proxy, TRACK_ID.toString(), "Loop", fail, () -> {}, () -> {
                        beforeWrites[0]++;
                        log.add("beforeWrite");
                    }));
            assertEquals(1, beforeWrites[0]);
            assertEquals(
                    List.of(
                            "beforeWrite",
                            "begin:Set Clip Launch Settings:false",
                            "setNextActionLoopCount:2",
                            "end:false"),
                    log);

            // Guard runs before each setter inside the transaction: if check fails mid-loop, remaining setters stop
            // immediately while project.end(false) still runs in finally.
            setField(clip, "failOnEnabled", false);
            log.clear();
            beforeWrites[0] = 0;
            boolean[] tripAfterFirstSetter = {false};
            setField(clip, "onLoopCountSet", (Runnable) () -> tripAfterFirstSetter[0] = true);
            JsonObject midGuard = new JsonObject();
            midGuard.addProperty("nextActionLoopCount", 5);
            midGuard.addProperty("nextActionEnabled", false);
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> settings.apply(
                            proxy,
                            TRACK_ID.toString(),
                            "Loop",
                            midGuard,
                            () -> {
                                if (tripAfterFirstSetter[0])
                                    throw dev.bitwigagent.core.Errors.notApplied(
                                            Reason.TARGET_CHANGED, "transport started mid-loop");
                            },
                            () -> {
                                beforeWrites[0]++;
                                log.add("beforeWrite");
                            }));
            assertEquals(1, beforeWrites[0]);
            assertEquals(
                    List.of(
                            "beforeWrite",
                            "begin:Set Clip Launch Settings:false",
                            "setNextActionLoopCount:5",
                            "end:false"),
                    log);
        });

        // Lazy transaction binding: when project.begin/project.end are absent, reads and already_matched writes still
        // succeed while a mutating write fails closed with native_unavailable before calling beforeWrite.
        launcherSettingsHost(false).run(access -> {
            NativeLauncherSettingsAccess settings = new NativeLauncherSettingsAccess(access);
            Object proxy = setupLauncherClip(access)[2];

            int[] beforeWrites = {0};
            JsonObject read = settings.apply(
                    proxy, TRACK_ID.toString(), "Loop", new JsonObject(), () -> {}, () -> beforeWrites[0]++);
            assertEquals("do_nothing", read.get("nextAction").getAsString());

            JsonObject same = new JsonObject();
            same.addProperty("nextAction", "do_nothing");
            JsonObject already =
                    settings.apply(proxy, TRACK_ID.toString(), "Loop", same, () -> {}, () -> beforeWrites[0]++);
            assertEquals(
                    "already_matched",
                    already.getAsJsonObject("fields")
                            .getAsJsonObject("nextAction")
                            .get("outcome")
                            .getAsString());

            JsonObject mutate = new JsonObject();
            mutate.addProperty("nextAction", "play_next");
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> settings.apply(
                            proxy, TRACK_ID.toString(), "Loop", mutate, () -> {}, () -> beforeWrites[0]++));
            assertEquals(0, beforeWrites[0], "missing transaction binding must refuse before beforeWrite");
        });
    }

    private static Object[] setupLauncherClip(NativeHost.Access access) throws Exception {
        Object project = newInstance(access, "project");
        Object track = newInstance(access, "track.channel");
        setField(track, "uuid", TRACK_ID);
        setField(track, "project", project);
        Object slot = newInstance(access, "launcher.slot");
        setField(slot, "project", project);
        setField(slot, "track", track);
        Object clip = newInstance(access, "clip.event");
        setField(clip, "project", project);
        setField(clip, "slot", slot);
        setField(clip, "name", "Loop");
        setField(clip, "action", enumConst(access, "clip.followAction", "do_nothing"));
        Object proxy = newInstance(access, "proxy");
        setField(proxy, "target", slot);
        setField(proxy, "clip", clip);
        return new Object[] {project, clip, proxy};
    }

    private static StandInHost launcherSettingsHost() {
        return launcherSettingsHost(true);
    }

    private static StandInHost launcherSettingsHost(boolean withTransaction) {
        StandInHost h = baseModelHost(withTransaction);
        for (String key : List.of(
                "clip",
                "clip.event",
                "clip.launch",
                "clip.timing",
                "clip.playStart",
                "clip.playStop",
                "time.range",
                "model.floatProperty",
                "model.booleanProperty",
                "launcher.slot")) {
            h.type(key, LaunchClipStub.class);
        }
        return h.type("proxy", ProxyStub.class)
                .type("clip", SliceNodeStub.class)
                .type("clip.event", SliceNodeStub.class)
                .type("clip.launch", SliceNodeStub.class)
                .type("clip.followAction", FollowActionStub.class)
                .member("proxy.controlSurface.deepestTarget", "proxy", "target")
                .member("proxy.controlSurface.target", "proxy", "target")
                .member("proxy.clipSlot.clip", "proxy", "clip")
                .member("clip.slot", "clip", "slot")
                .member("clip.name", "clip", "name")
                .member("clip.timed.timing", "clip.event", "timing")
                .member("clip.playRange.start", "clip.timing", "playStart")
                .member("clip.playRange.stop", "clip.timing", "playStop")
                .member("clip.loopSettings.range", "clip.timing", "loopRange")
                .member("clip.loopSettings.enabled", "clip.timing", "loopEnabled")
                .member("time.positioned.position", "clip.timing", "position")
                .member("time.sized.duration", "clip.timing", "duration")
                .member("model.floatProperty.get", "model.floatProperty", "floatGet")
                .member("model.booleanProperty.get", "model.booleanProperty", "boolGet")
                .member("clip.launch.nextAction", "clip.launch", "nextAction")
                .member("clip.launch.setNextAction", "clip.launch", "setNextAction")
                .member("clip.launch.nextActionEnabled", "clip.launch", "nextActionEnabled")
                .member("clip.launch.setNextActionEnabled", "clip.launch", "setNextActionEnabled")
                .member("clip.launch.nextActionLinkToLoop", "clip.launch", "nextActionLinkToLoop")
                .member("clip.launch.setNextActionLinkToLoop", "clip.launch", "setNextActionLinkToLoop")
                .member("clip.launch.nextActionLoopCount", "clip.launch", "nextActionLoopCount")
                .member("clip.launch.setNextActionLoopCount", "clip.launch", "setNextActionLoopCount")
                .member("clip.launch.nextActionDelayBeats", "clip.launch", "nextActionDelayBeats")
                .member("clip.launch.setNextActionDelayBeats", "clip.launch", "setNextActionDelayBeats")
                .member("clip.followAction.wireName", "clip.followAction", "wireName")
                .member("clip.launch.seed", "clip.launch", "seed")
                .member("clip.launch.setSeed", "clip.launch", "setSeed");
    }

    public enum FollowActionStub {
        DO_NOTHING,
        STOP,
        RETURN_TO_ARRANGEMENT,
        RETURN_TO_PREVIOUS_CLIP,
        PLAY_NEXT,
        PLAY_PREVIOUS,
        PLAY_FIRST,
        PLAY_LAST,
        PLAY_RANDOM,
        PLAY_OTHER,
        ROUND_ROBIN,
        PLAY_FIRST_IN_BLOCK,
        PLAY_LAST_IN_BLOCK,
        PLAY_RANDOM_IN_BLOCK,
        PLAY_OTHER_IN_BLOCK,
        ROUND_ROBIN_IN_BLOCK,
        PLAY_FIRST_IN_PREVIOUS_BLOCK,
        PLAY_RANDOM_IN_PREVIOUS_BLOCK,
        PLAY_FIRST_IN_NEXT_BLOCK,
        PLAY_RANDOM_IN_NEXT_BLOCK,
        PLAY_FIRST_IN_OTHER_BLOCK,
        PLAY_RANDOM_IN_OTHER_BLOCK;

        public String wireName() {
            return name().toLowerCase(Locale.ROOT);
        }
    }

    public static class LaunchClipStub extends ModelBase {
        public LaunchClipStub slot;
        public FollowActionStub action = FollowActionStub.DO_NOTHING;
        public boolean enabled;
        public boolean linkToLoop = true;
        public int loopCount = 1;
        public double delayBeats;
        public int seedVal;
        public boolean failOnEnabled;
        public Runnable onLoopCountSet;

        public LaunchClipStub slot() {
            return slot;
        }

        public String name() {
            return name;
        }

        public LaunchClipStub timing() {
            return this;
        }

        public LaunchClipStub playStart() {
            return this;
        }

        public LaunchClipStub playStop() {
            return this;
        }

        public LaunchClipStub loopRange() {
            return this;
        }

        public LaunchClipStub loopEnabled() {
            return this;
        }

        public LaunchClipStub position() {
            return this;
        }

        public LaunchClipStub duration() {
            return this;
        }

        public double floatGet() {
            return 0.0;
        }

        public boolean boolGet() {
            return false;
        }

        public FollowActionStub nextAction() {
            return action;
        }

        public void setNextAction(FollowActionStub v) {
            if (log != null) log.add("setNextAction:" + v.wireName());
            action = v;
        }

        public boolean nextActionEnabled() {
            return enabled;
        }

        public void setNextActionEnabled(boolean v) {
            if (failOnEnabled) throw new IllegalStateException("setter boom");
            if (log != null) log.add("setNextActionEnabled:" + v);
            enabled = v;
        }

        public boolean nextActionLinkToLoop() {
            return linkToLoop;
        }

        public void setNextActionLinkToLoop(boolean v) {
            if (log != null) log.add("setNextActionLinkToLoop:" + v);
            linkToLoop = v;
        }

        public int nextActionLoopCount() {
            return loopCount;
        }

        public void setNextActionLoopCount(int v) {
            if (log != null) log.add("setNextActionLoopCount:" + v);
            loopCount = v;
            if (onLoopCountSet != null) onLoopCountSet.run();
        }

        public double nextActionDelayBeats() {
            return delayBeats;
        }

        public void setNextActionDelayBeats(double v) {
            if (log != null) log.add("setNextActionDelayBeats:" + v);
            delayBeats = v;
        }

        public void setLength(double len) {}

        public void setFloat(double v) {}

        public int seed() {
            return seedVal;
        }

        public void setSeed(int v) {
            if (log != null) log.add("setSeed:" + v);
            seedVal = v;
        }
    }

    // ------------------------------------------------------------------ #561 NativeClipSliceAccess.sampler()

    @Test
    void clipSliceSamplerSupportsReversedEventsAndRefusesDegenerateEventsBeforeAdmit() throws Exception {
        sliceHost().run(access -> {
            NativeClipSliceAccess slicer = new NativeClipSliceAccess(access);
            Object project = newInstance(access, "project");
            Object track = newInstance(access, "track.channel");
            setField(track, "uuid", TRACK_ID);
            setField(track, "project", project);
            Object mainLane = newInstance(access, "arranger.mainLane");
            Object timeline = newInstance(access, "arranger.clipTimeline");
            setField(mainLane, "project", project);
            setField(timeline, "project", project);
            setField(track, "lane", mainLane);
            setField(mainLane, "timeline", timeline);

            Object clip = newInstance(access, "clip.audio");
            setField(clip, "project", project);
            setField(clip, "name", "Rev");
            setField(clip, "startVal", 0.0);
            setField(clip, "lengthVal", 8.0);
            setField(timeline, "events", new ArrayList<>(List.of(clip)));

            Object audioContent = newInstance(access, "audio.content");
            Object audioLane = newInstance(access, "audio.content");
            Object event = newInstance(access, "audio.content");
            Object warpMap = newInstance(access, "audio.warpMap");
            setField(event, "warpMap", warpMap);
            setField(event, "startVal", 0.0);
            setField(event, "lengthVal", 4.0);
            setField(event, "sampleStartVal", 2.0);
            setField(event, "sampleEndVal", 0.0);
            setField(audioLane, "events", new ArrayList<>(List.of(event)));
            setField(audioContent, "audioLanes", List.of(audioLane));
            setField(clip, "audioContent", audioContent);

            Object proxy = newInstance(access, "proxy");
            setField(proxy, "target", track);
            JsonObject ref = Refs.arrangerClip(Refs.track(TRACK_ID.toString(), "Track 0"), 0.0, "Rev");
            AudioClipWrite.Clip target = arrangerClip(proxy, ref);

            // 1. Reversed linear event (sampleStart=2.0 > sampleEnd=0.0, 2 anchors): succeeds with positive notes.
            setField(warpMap, "warpPoints", List.of(warpPoint(access, 2.0, 0.0), warpPoint(access, 0.0, 4.0)));
            boolean[] admitted = {false};
            ClipSlicer.Sampled revLinear = slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null);
            assertTrue(admitted[0]);
            SamplerNotes.Event revLinearEvent = (SamplerNotes.Event) readDeclared(revLinear, "event");
            assertEquals(
                    List.of(Note.canonical(0, 36, 2, 2, 127), Note.canonical(0, 37, 0, 2, 127)),
                    SamplerNotes.notes(
                            revLinearEvent,
                            List.of(new SamplerNotes.Slice(0, 1, 36), new SamplerNotes.Slice(1, 2, 37))));

            // 2. Reversed warped event (3 anchors, decreasing sampleTime [2.0, 1.0, 0.0], beats [0.0, 1.0, 4.0]):
            setField(
                    warpMap,
                    "warpPoints",
                    List.of(warpPoint(access, 2.0, 0.0), warpPoint(access, 1.0, 1.0), warpPoint(access, 0.0, 4.0)));
            ClipSlicer.Sampled revWarped = slicer.sampler(target, () -> {}, (au, n) -> {}, null);
            SamplerNotes.Event revWarpedEvent = (SamplerNotes.Event) readDeclared(revWarped, "event");
            assertEquals(
                    List.of(Note.canonical(0, 36, 1, 3, 127), Note.canonical(0, 37, 0, 1, 127)),
                    SamplerNotes.notes(
                            revWarpedEvent,
                            List.of(new SamplerNotes.Slice(0, 1, 36), new SamplerNotes.Slice(1, 2, 37))));

            // 3. Degenerate cases must all refuse with unsupported_scope BEFORE admit.admit() is invoked.
            Class<?> sourceCls = access.type("slice.arrangerSource");
            sourceCls.getField("constructed").setInt(null, 0);

            // < 2 warp anchors (0 anchors, 1 anchor, null warpMap)
            for (List<?> badPoints : List.of(List.of(), List.of(warpPoint(access, 0.0, 0.0)))) {
                admitted[0] = false;
                setField(warpMap, "warpPoints", badPoints);
                assertRpcError(
                        Reason.UNSUPPORTED_SCOPE.wire(),
                        () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
                assertFalse(admitted[0], "must refuse before dispatch for " + badPoints.size() + " anchors");
            }
            admitted[0] = false;
            setField(event, "warpMap", null);
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
            assertFalse(admitted[0], "null warp map refused before dispatch");
            setField(event, "warpMap", warpMap);

            // Zero-span sample range (sampleStart == sampleEnd)
            setField(warpMap, "warpPoints", List.of(warpPoint(access, 0.0, 0.0), warpPoint(access, 1.0, 4.0)));
            setField(event, "sampleStartVal", 1.5);
            setField(event, "sampleEndVal", 1.5);
            admitted[0] = false;
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
            assertFalse(admitted[0]);

            // Negative sample offset
            setField(event, "sampleStartVal", -0.5);
            setField(event, "sampleEndVal", 1.0);
            admitted[0] = false;
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
            assertFalse(admitted[0]);

            // Non-positive linear length
            setField(event, "sampleStartVal", 0.0);
            setField(event, "sampleEndVal", 2.0);
            setField(event, "lengthVal", 0.0);
            admitted[0] = false;
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
            assertFalse(admitted[0]);
            setField(event, "lengthVal", 4.0);

            // Warped event with duplicate consecutive sampleTime, non-monotonic sampleTime, or non-increasing beats
            for (List<?> badWarp : List.of(
                    List.of(warpPoint(access, 0.0, 0.0), warpPoint(access, 1.0, 2.0), warpPoint(access, 1.0, 4.0)),
                    List.of(warpPoint(access, 0.0, 0.0), warpPoint(access, 1.0, 2.0), warpPoint(access, 0.5, 4.0)),
                    List.of(warpPoint(access, 0.0, 0.0), warpPoint(access, 1.0, 0.0), warpPoint(access, 2.0, 4.0)),
                    List.of(warpPoint(access, 0.0, 0.0), warpPoint(access, 1.0, 4.0), warpPoint(access, 2.0, 2.0)))) {
                admitted[0] = false;
                setField(warpMap, "warpPoints", badWarp);
                assertRpcError(
                        Reason.UNSUPPORTED_SCOPE.wire(),
                        () -> slicer.sampler(target, () -> {}, (au, n) -> admitted[0] = true, null));
                assertFalse(admitted[0]);
            }

            assertEquals(0, sourceCls.getField("constructed").getInt(null), "refused events construct no slice source");
        });
    }

    private static Object warpPoint(NativeHost.Access access, double sec, double beat) throws Exception {
        Object pt = newInstance(access, "audio.warpPoint");
        setField(pt, "sampleTimeVal", sec);
        setField(pt, "startVal", beat);
        return pt;
    }

    private static StandInHost sliceHost() {
        StandInHost h = launcherSettingsHost()
                .type("clip.audio", AudioClipStub.class)
                .type("clip.event", SliceNodeStub.class)
                .type("clip", SliceNodeStub.class)
                .type("clip.copyMode", CopyModeStub.class)
                .type("launcher.laneSlot", SliceNodeStub.class)
                .type("arranger.lane", SliceNodeStub.class)
                .type("timeline.insertContext", SliceNodeStub.class)
                .type("audio.content", SliceNodeStub.class)
                .type("audio.warpMap", SliceNodeStub.class)
                .type("audio.warpPoint", SliceNodeStub.class)
                .type("arranger.mainLane", SliceNodeStub.class)
                .type("arranger.clipTimeline", SliceNodeStub.class)
                .type("arranger.noteClip", SliceNodeStub.class)
                .type("selection.document", SliceNodeStub.class)
                .type("selection.arranger", SliceNodeStub.class)
                .type("selection.arrangerObjects", SliceNodeStub.class)
                .type("slice.mode", SliceModeStub.class)
                .type("track.kind", TrackKindStub.class)
                .type("slice.launcherSource", SliceSourceStub.class)
                .type("slice.arrangerSource", SliceSourceStub.class)
                .type("slice.drumMachine", SliceDestStub.class)
                .type("slice.multisample", SliceDestStub.class)
                .type("sampler.device", SliceNodeStub.class)
                .type("device", SliceNodeStub.class)
                .type("track.root", SliceNodeStub.class)
                .type("track.player", SliceNodeStub.class)
                .type("track.mixer", SliceNodeStub.class)
                .type("chain.deviceList", SliceNodeStub.class)
                .type("async.task", SliceNodeStub.class)
                .type("event", SliceNodeStub.class)
                .type("note", SliceNodeStub.class)
                .type("note.clip", SliceNodeStub.class)
                .type("note.clipContent", SliceNodeStub.class)
                .type("note.polyTimeline", SliceNodeStub.class)
                .type("note.keyRow", SliceNodeStub.class)
                .type("note.rowOwner", SliceNodeStub.class)
                .type("note.rows", SliceNodeStub.class)
                .type("note.selection", SliceNodeStub.class)
                .type("slice.slicer", SliceNodeStub.class)
                .type("slice.source", SliceNodeStub.class)
                .type("device.atomic", SliceNodeStub.class)
                .type("device.atomContents", SliceNodeStub.class)
                .type("document.identified", SliceNodeStub.class)
                .type("sampler", SliceNodeStub.class)
                .type("sampler.resourceComponent", SliceNodeStub.class)
                .type("sample.resource", SliceNodeStub.class)
                .type("sample.sliced", SliceNodeStub.class)
                .type("sample.multisample", SliceNodeStub.class)
                .type("sample.single", SliceNodeStub.class)
                .type("sample.sliceItem", SliceNodeStub.class)
                .type("media.file", SliceNodeStub.class)
                .type("clip.instrument", SliceNodeStub.class);
        for (String[] m : new String[][] {
            {"project.rootTrack", "project", "sliceRootTrack"},
            {"clip.slot", "clip", "sliceSlot"},
            {"clip.rename", "clip.event", "rename"},
            {"note.muted", "clip.event", "falseFlag"},
            {"note.setMuted", "clip.event", "setMuted"},
            {"event.timed.setStart", "event", "setStart"},
            {"event.enduring.setLength", "event", "setLength"},
            {"timeline.insert", "arranger.clipTimeline", "timelineInsert"},
            {"timeline.delete", "arranger.clipTimeline", "deleteRows"},
            {"arranger.lane.copyFromLauncher", "arranger.lane", "copyFromLauncher"},
            {"clip.event.arrangeLength", "clip.event", "length"},
            {"launcher.laneSlot.lane", "launcher.laneSlot", "self"},
            {"track.channel.mainLane", "track.channel", "mainLane"},
            {"arranger.clipLane.timeline", "arranger.mainLane", "clipTimeline"},
            {"event.list.events", "arranger.clipTimeline", "events"},
            {"event.timed.start", "event", "start"},
            {"event.enduring.length", "event", "length"},
            {"clip.audio.content", "clip.audio", "audioContent"},
            {"audio.content.lanes", "audio.content", "audioLanes"},
            {"audio.lane.events", "audio.content", "events"},
            {"audio.event.warpMap", "audio.content", "warpMap"},
            {"audio.event.sampleStart", "audio.content", "sampleStart"},
            {"audio.event.sampleEnd", "audio.content", "sampleEnd"},
            {"audio.warpMap.points", "audio.warpMap", "warpPoints"},
            {"audio.warpPoint.sampleTime", "audio.warpPoint", "sampleTime"},
            {"audio.event.file", "audio.content", "mediaFile"},
            {"project.state.selections", "project", "self"},
            {"selection.document.arranger", "selection.document", "self"},
            {"selection.panel.objects", "selection.arranger", "self"},
            {"track.root.tracks", "track.root", "rootTracks"},
            {"slice.slicer.of", "slice.slicer", "slicerOf"},
            {"slice.splitter.slices", "slice.slicer", "splitSlices"},
            {"slice.destination.create", "slice.drumMachine", "createDest"},
            {"device.atomic.contents", "device.atomic", "self"},
            {"device.contentsList.find", "device.atomContents", "findAtom"},
            {"sampler.resourceComponent", "sampler", "self"},
            {"sampler.resourceSlot.resource", "sampler.resourceComponent", "self"},
            {"note.create", "note", "createNote"},
            {"note.clip.add", "arranger.noteClip", "addNote"},
            {"note.clipContent.notes", "note.clipContent", "self"},
            {"note.polyTimeline.rows", "note.polyTimeline", "emptyList"},
            {"note.keyRow.channel", "note.keyRow", "zero"},
            {"note.keyRow.key", "note.keyRow", "zero"},
            {"note.event.velocity", "note", "one"},
            {"note.rowOwner.rows", "note.rowOwner", "self"},
            {"note.rowEvents.delete", "note.rows", "deleteRows"},
            {"launcher.emptySlot.createClip", "audio.content", "createEmpty"},
            {"clip.lengthRange", "note.clip", "timing"},
            {"time.range.setLength", "time.range", "setLength"},
            {"model.floatProperty.set", "model.floatProperty", "setFloat"},
            {"sampler.factory.create", "sampler.device", "createSampler"},
            {"sampler.factory.slice", "sampler.device", "sliceSampler"},
            {"track.root.create", "track.root", "createTrack"},
            {"track.groupNode.add", "track.root", "addTrack"},
            {"track.channel.devices", "track.player", "self"},
            {"device.list.insert", "chain.deviceList", "insertDevice"},
            {"device.named.name", "device", "name"},
            {"sample.slice.start", "sample.sliceItem", "sampleStart"},
            {"sample.slice.end", "sample.sliceItem", "sampleEnd"},
            {"sample.sliced.sliceKey", "sample.sliced", "sliceKey"},
            {"slice.source.start", "slice.source", "start"},
            {"slice.source.end", "slice.source", "length"},
            {"arranger.noteClip.create", "arranger.noteClip", "createNoteClip"},
            {"slice.source.place", "slice.source", "placeClip"},
        }) {
            h.member(m[0], m[1], m[2]);
        }
        return h;
    }

    public enum SliceModeStub {
        ONSET,
        BAR,
        HALF_NOTE,
        QUARTER_NOTE,
        EIGHTH_NOTE,
        SIXTEENTH_NOTE,
        THIRTY_TWO_NOTE
    }

    public enum TrackKindStub {
        INSTRUMENT
    }

    public enum CopyModeStub {
        COPY
    }

    public static final class AudioClipStub extends SliceNodeStub {}

    public static final class SliceSourceStub extends SliceNodeStub {
        public static int constructed;

        public SliceSourceStub(SliceNodeStub clip) {
            constructed++;
        }
    }

    public static final class SliceDestStub extends SliceNodeStub {
        public SliceDestStub(SliceNodeStub root) {}
    }

    public static class SliceNodeStub extends LaunchClipStub {
        public SliceNodeStub lane;
        public SliceNodeStub timeline;
        public SliceNodeStub audioContent;
        public SliceNodeStub warpMap;
        public List<Object> events = new ArrayList<>();
        public List<Object> audioLanes = List.of();
        public List<Object> warpPoints = List.of();
        public List<Object> rootTracks = new ArrayList<>();
        public double startVal, lengthVal, sampleStartVal, sampleEndVal, sampleTimeVal;

        public SliceNodeStub self() {
            return this;
        }

        public SliceNodeStub sliceRootTrack() {
            return this;
        }

        public LaunchClipStub sliceSlot() {
            return slot;
        }

        public void rename(String s) {
            name = s;
        }

        public void setMuted(boolean m) {}

        public void setStart(double s) {
            startVal = s;
        }

        public void timelineInsert(SliceNodeStub e, boolean a, boolean b, SliceNodeStub ctx) {}

        public void copyFromLauncher(
                List<?> slots,
                SliceNodeStub anchor,
                double s,
                CopyModeStub mode,
                boolean flag,
                SliceNodeStub sel,
                SliceNodeStub task) {}

        public SliceNodeStub mainLane() {
            return lane;
        }

        public SliceNodeStub clipTimeline() {
            return timeline;
        }

        public List<?> events() {
            return events;
        }

        public double start() {
            return startVal;
        }

        public double length() {
            return lengthVal;
        }

        public SliceNodeStub audioContent() {
            return audioContent;
        }

        public List<?> audioLanes() {
            return audioLanes;
        }

        public SliceNodeStub warpMap() {
            return warpMap;
        }

        public double sampleStart() {
            return sampleStartVal;
        }

        public double sampleEnd() {
            return sampleEndVal;
        }

        public List<?> warpPoints() {
            return warpPoints;
        }

        public double sampleTime() {
            return sampleTimeVal;
        }

        public SliceNodeStub mediaFile() {
            return this;
        }

        public List<?> rootTracks() {
            return rootTracks;
        }

        public static SliceNodeStub slicerOf(SliceModeStub mode, double sens) {
            return new SliceNodeStub();
        }

        public List<?> splitSlices(SliceNodeStub src) {
            return List.of();
        }

        public void createDest(List<?> list, int max) {}

        public SliceNodeStub findAtom(String id) {
            return this;
        }

        public static SliceNodeStub createNote(double a, double b, double c) {
            return new SliceNodeStub();
        }

        public void addNote(SliceNodeStub n, int ch, int k, SliceNodeStub sel) {}

        public List<?> emptyList() {
            return List.of();
        }

        public int zero() {
            return 0;
        }

        public double one() {
            return 1.0;
        }

        public void deleteRows(Collection<?> c) {}

        public void createEmpty() {}

        public void setLength(double len) {
            lengthVal = len;
        }

        public void setFloat(double v) {}

        public static SliceNodeStub createSampler(SliceNodeStub media, double s, double e, boolean flag) {
            SliceNodeStub out = new SliceNodeStub();
            out.name = "Sampler";
            return out;
        }

        public static void sliceSampler(SliceNodeStub dev) {}

        public SliceNodeStub createTrack(TrackKindStub kind) {
            SliceNodeStub t = new SliceNodeStub();
            t.uuid = UUID.randomUUID();
            return t;
        }

        public void addTrack(SliceNodeStub t) {
            rootTracks.add(t);
        }

        public void insertDevice(SliceNodeStub dev, int idx, boolean flag, SliceNodeStub task) {}

        public int sliceKey(SliceNodeStub item) {
            return 36;
        }

        public static SliceNodeStub createNoteClip(double from, double len) {
            return new SliceNodeStub();
        }

        public void placeClip(SliceNodeStub clip, SliceNodeStub track) {}
    }

    // ------------------------------------------------------------------ #555 NativeModulatorEditAccess

    @Test
    void mappingTargetWritabilityAcceptsPluginParametersAndEnforcesContextGuards() throws Exception {
        modulatorHost(true).run(access -> {
            NativeGridAdapter grid = new NativeGridAdapter(access);
            NativeModulatorEditAccess mod = new NativeModulatorEditAccess(access, grid);

            Object project = newInstance(access, "project");
            Object device = newInstance(access, "device");
            setField(device, "project", project);
            Object floatParam = newInstance(access, "parameter.float");
            setField(floatParam, "project", project);
            Object pluginParam = newInstance(access, "test.pluginParam");
            setField(pluginParam, "project", project);

            // Plugin parameter (HXB subclass, NOT XKL): rejected by requireParameterWritable, accepted by
            // requireMappingTargetWritable!
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> mod.requireParameterWritable(device, device, device, pluginParam, () -> {}));
            assertDoesNotThrow(() -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            assertDoesNotThrow(() -> mod.requireParameterWritable(device, device, device, floatParam, () -> {}));
            assertDoesNotThrow(() -> mod.requireMappingTargetWritable(device, device, device, floatParam, () -> {}));

            // Non-parameter object -> unsupported_scope
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, device, () -> {}));
            assertRpcError(
                    Reason.UNSUPPORTED_SCOPE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, null, () -> {}));

            // Null lifecycle owners -> target_changed (no uncaught NPE)
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> mod.requireMappingTargetWritable(null, device, device, pluginParam, () -> {}));
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> mod.requireMappingTargetWritable(device, null, device, pluginParam, () -> {}));
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, null, pluginParam, () -> {}));

            // Null owning project -> native_unavailable
            setField(pluginParam, "project", null);
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "project", project);

            // Deleted parameter -> target_changed
            setField(pluginParam, "deleted", true);
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "deleted", false);

            // Uninitialized context -> unsafe_state
            setField(project, "initialized", false);
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(project, "initialized", true);

            // Root != project -> target_changed
            setField(project, "rootOverride", device);
            assertRpcError(
                    Reason.TARGET_CHANGED.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(project, "rootOverride", null);

            // Missing default DT -> native_unavailable
            setField(project, "nullDefaultDt", true);
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(project, "nullDefaultDt", false);

            // Current DT != default DT (same context) -> unsafe_state
            Object otherDt = newInstance(access, "model.thread");
            setField(otherDt, "project", project);
            setField(project, "otherCurrentDt", otherDt);
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(project, "otherCurrentDt", null);

            // Unlicensed -> unsafe_state
            setField(pluginParam, "licensed", false);
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "licensed", true);

            // Skipped or touched -> unsafe_state
            setField(pluginParam, "skipped", true);
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "skipped", false);

            setField(pluginParam, "touched", true);
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "touched", false);

            // Undo missing / active / executing / recording
            setField(pluginParam, "nullUndo", true);
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(pluginParam, "nullUndo", false);

            for (String flag : List.of("undoExecuting", "undoActive", "undoRecording")) {
                setField(pluginParam, flag, true);
                assertRpcError(
                        Reason.UNSAFE_STATE.wire(),
                        () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
                setField(pluginParam, flag, false);
            }

            // Missing lock or lock owner / mismatched lock owner
            setField(device, "nullLock", true);
            assertRpcError(
                    Reason.NATIVE_UNAVAILABLE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(device, "nullLock", false);

            setField(device, "lockOwnerOverride", newInstance(access, "model.thread"));
            assertRpcError(
                    Reason.UNSAFE_STATE.wire(),
                    () -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
            setField(device, "lockOwnerOverride", null);
        });

        // Also verify host without model.lock.owner (e.g. 6.2+) passes without lock check!
        modulatorHost(false).run(access -> {
            NativeGridAdapter grid = new NativeGridAdapter(access);
            NativeModulatorEditAccess mod = new NativeModulatorEditAccess(access, grid);
            Object project = newInstance(access, "project");
            Object device = newInstance(access, "device");
            setField(device, "project", project);
            setField(device, "nullLock", true);
            Object pluginParam = newInstance(access, "test.pluginParam");
            setField(pluginParam, "project", project);
            assertDoesNotThrow(() -> mod.requireMappingTargetWritable(device, device, device, pluginParam, () -> {}));
        });
    }

    private static StandInHost modulatorHost(boolean withLockOwner) {
        StandInHost h = baseModelHost()
                .type("proxy", ProxyStub.class)
                .type("device", ModNodeStub.class)
                .type("device.base", ModNodeStub.class)
                .type("device.element", ModNodeStub.class)
                .type("device.componentList", ModNodeStub.class)
                .type("model.element", ModNodeStub.class)
                .type("model.lock", ModNodeStub.class)
                .type("model.floatProperty", ModNodeStub.class)
                .type("model.valueProperty", ModNodeStub.class)
                .type("model.booleanProperty", ModNodeStub.class)
                .type("model.property", ModNodeStub.class)
                .type("document.undo", ModNodeStub.class)
                .type("document.identified", ModNodeStub.class)
                .type("project", ProjectStub.class)
                .type("project.state", ProjectStub.class)
                .type("track.channel", ChannelStub.class)
                .type("track.group", GroupStub.class)
                .type("mixer.channel", ModNodeStub.class)
                .type("mixer.volume", ModNodeStub.class)
                .type("mixer.pan", ModNodeStub.class)
                .type("modulator.collection", ModNodeStub.class)
                .type("modulator.content", ModNodeStub.class)
                .type("modulator", ModNodeStub.class)
                .type("modulator.insertionPoint", ModNodeStub.class)
                .type("grid.patchGraph", ModNodeStub.class)
                .type("grid.module", ModNodeStub.class)
                .type("grid.moduleDescriptor", ModNodeStub.class)
                .type("grid.input", ModNodeStub.class)
                .type("grid.output", ModNodeStub.class)
                .type("routing.component", ModNodeStub.class)
                .type("modulation.sourceBase", ModSourceBaseStub.class)
                .type("modulation.source", ModSourceStub.class)
                .type("modulation.panelSource", ModPanelSourceStub.class)
                .type("modulation.labelledSource", ModLabelledSourceStub.class)
                .type("modulation.mappingBase", ModNodeStub.class)
                .type("modulation.mapping", ModNodeStub.class)
                .type("modulation.transfer", TransferStub.class)
                .type("parameter.target", ModParamBaseStub.class)
                .type("parameter.controller", ModParamBaseStub.class)
                .type("parameter", ModParamBaseStub.class)
                .type("parameter.float", ModFloatParamStub.class)
                .type("parameter.floatController", ModFloatParamStub.class)
                .type("parameter.integer", ModIntParamStub.class)
                .type("parameter.integerController", ModIntParamStub.class)
                .type("parameter.enum", ModEnumParamStub.class)
                .type("parameter.enumController", ModEnumParamStub.class)
                .type("parameter.boolean", ModBoolParamStub.class)
                .type("parameter.booleanController", ModBoolParamStub.class)
                .type("parameter.bipolarBase", ModBipolarBaseStub.class)
                .type("parameter.bipolar", ModBipolarStub.class)
                .type("parameter.derivedBooleanBase", ModDerivedBoolBaseStub.class)
                .type("parameter.derivedBoolean", ModDerivedBoolStub.class)
                .type("test.pluginParam", ModPluginParamStub.class)
                .type("parameter.reference", ModNodeStub.class)
                .type("parameter.range", ModNodeStub.class)
                .type("parameter.floatDefinition", ModNodeStub.class)
                .type("parameter.integerDefinition", ModNodeStub.class)
                .type("parameter.enumDefinition", ModNodeStub.class)
                .type("parameter.option", ModNodeStub.class)
                .type("parameter.identified", ModNodeStub.class)
                .type("parameter.unitOwner", ModNodeStub.class)
                .type("parameter.unit", ModNodeStub.class)
                .type("insertion.anchor", ModNodeStub.class)
                .type("insertion.modifiers", ModNodeStub.class)
                .type("insertion.point", ModNodeStub.class)
                .type("async.task", AsyncTaskStub.class)
                .type("catalog.entries", ModNodeStub.class)
                .type("catalog.entry", ModNodeStub.class)
                .type("catalog.kind", ModNodeStub.class)
                .type("app", ModAppStub.class)
                .member("app.singleton", "app", "singleton")
                .member("app.asyncExec", "app", "asyncExec")
                .member("app.isDocumentThread", "app", "isDocumentThread")
                .member("app.resource", "app", "resource");

        for (String[] m : new String[][] {
            {"proxy.controlSurface.deepestTarget", "proxy", "target"},
            {"device.base.parameterIds", "device.base", "paramIds"},
            {"device.base.parameter", "device.base", "param"},
            {"parameter.target.name", "parameter.target", "paramName"},
            {"track.channel.mixer", "track.channel", "modMixer"},
            {"mixer.channel.volume", "mixer.channel", "self"},
            {"mixer.channel.pan", "mixer.channel", "self"},
            {"model.element.project", "model.element", "project"},
            {"parameter.controller.licensed", "parameter.controller", "licensed"},
            {"parameter.float.guiProperty", "parameter.float", "guiFloat"},
            {"parameter.integer.guiProperty", "parameter.integer", "guiInt"},
            {"parameter.enum.guiProperty", "parameter.enum", "guiEnum"},
            {"parameter.boolean.guiProperty", "parameter.boolean", "guiBool"},
            {"model.property.isSettable", "model.property", "isSettable"},
            {"model.element.skipped", "model.element", "skipped"},
            {"parameter.touched", "parameter", "touched"},
            {"document.undo.of", "document.undo", "undoOf"},
            {"document.undo.executing", "document.undo", "undoExecuting"},
            {"document.undo.active", "document.undo", "undoActive"},
            {"document.undo.recording", "document.undo", "undoRecording"},
            {"project.state.closing", "project.state", "falseFlag"},
            {"project.state.saving", "project.state", "falseFlag"},
            {"parameter.controller.setRaw", "parameter.controller", "setRaw"},
            {"parameter.floatController.setRaw", "parameter.floatController", "setRaw"},
            {"parameter.integerController.setRaw", "parameter.integerController", "setRaw"},
            {"parameter.enumController.setRaw", "parameter.enumController", "setRaw"},
            {"parameter.booleanController.setRaw", "parameter.booleanController", "setRaw"},
            {"parameter.bipolar.setRaw", "parameter.bipolar", "setRaw"},
            {"parameter.derivedBoolean.setRaw", "parameter.derivedBoolean", "setRaw"},
            {"device.modulators", "device", "self"},
            {"modulator.collection.count", "modulator.collection", "zero"},
            {"modulator.collection.get", "modulator.collection", "modAt"},
            {"modulator.id", "modulator", "uuid"},
            {"modulator.name", "modulator", "name"},
            {"modulator.contents", "modulator", "self"},
            {"modulator.content.typeId", "modulator.content", "uuid"},
            {"modulator.content.children", "modulator.content", "emptyList"},
            {"modulator.x", "modulator", "zero"},
            {"modulator.y", "modulator", "zero"},
            {"modulator.height", "modulator", "zero"},
            {"document.identified.id", "document.identified", "name"},
            {"model.node.path", "model.node", "name"},
            {"modulation.sourceBase.mappings", "modulation.sourceBase", "emptyList"},
            {"modulation.mappingBase.target", "modulation.mappingBase", "self"},
            {"parameter.reference.parameter", "parameter.reference", "paramRef"},
            {"modulation.mappingBase.amount", "modulation.mappingBase", "zeroD"},
            {"modulation.mappingBase.transfer", "modulation.mappingBase", "transferVal"},
            {"modulation.mappingBase.enabled", "modulation.mappingBase", "falseFlag"},
            {"modulation.mappingBase.polyphonic", "modulation.mappingBase", "falseFlag"},
            {"modulation.mappingBase.scaled", "modulation.mappingBase", "falseFlag"},
            {"parameter.modulationRange", "parameter", "self"},
            {"parameter.range.span", "parameter.range", "zeroD"},
            {"modulation.source.accepts", "modulation.source", "accepts"},
            {"modulation.sourceBase.map", "modulation.sourceBase", "map"},
            {"modulation.sourceBase.unmap", "modulation.sourceBase", "unmap"},
            {"device.componentList.delete", "device.componentList", "deleteList"},
            {"modulator.collection.insertionPoint", "modulator.collection", "insertPoint"},
            {"async.task.completed", "async.task", "completed"},
            {"insertion.point.insertFile", "insertion.point", "insertFile"},
            {"insertion.modifiers.none", "insertion.modifiers", "NONE"},
            {"catalog.entries", "catalog.entries", "catalogEntries"},
            {"catalog.entry.id", "catalog.entry", "uuid"},
            {"catalog.entry.name", "catalog.entry", "name"},
            {"catalog.entry.kind", "catalog.entry", "self"},
            // Minimal GridSnapshotReader parameter bindings so detachedKind() resolves parameter.float/int/enum/bool.
            {"device.grid", "device", "self"},
            {"grid.patchGraph.modules", "grid.patchGraph", "emptyStream"},
            {"grid.module.id", "grid.module", "uuid"},
            {"grid.module.key", "grid.module", "name"},
            {"grid.module.x", "grid.module", "zero"},
            {"grid.module.y", "grid.module", "zero"},
            {"grid.module.descriptor", "grid.module", "self"},
            {"grid.moduleDescriptor.typeId", "grid.moduleDescriptor", "uuid"},
            {"grid.module.inputs", "grid.module", "emptyStream"},
            {"grid.module.outputs", "grid.module", "emptyStream"},
            {"grid.module.children", "grid.module", "emptyStream"},
            {"grid.module.graph", "grid.module", "self"},
            {"grid.input.source", "grid.input", "self"},
            {"grid.input.key", "grid.input", "name"},
            {"grid.output.key", "grid.output", "name"},
            {"parameter.identified.id", "parameter.identified", "name"},
            {"parameter.identified.name", "parameter.identified", "name"},
            {"parameter.identified.shortName", "parameter.identified", "name"},
            {"parameter.float.value", "parameter.float", "zeroD"},
            {"parameter.float.definition", "parameter.float", "self"},
            {"parameter.floatDefinition.min", "parameter.floatDefinition", "zeroD"},
            {"parameter.floatDefinition.max", "parameter.floatDefinition", "zeroD"},
            {"parameter.integer.value", "parameter.integer", "zero"},
            {"parameter.integer.definition", "parameter.integer", "self"},
            {"parameter.integerDefinition.min", "parameter.integerDefinition", "zero"},
            {"parameter.integerDefinition.max", "parameter.integerDefinition", "zero"},
            {"parameter.enum.value", "parameter.enum", "zero"},
            {"parameter.enum.definition", "parameter.enum", "self"},
            {"parameter.enumDefinition.options", "parameter.enumDefinition", "emptyList"},
            {"parameter.option.value", "parameter.option", "zero"},
            {"parameter.option.label", "parameter.option", "name"},
            {"parameter.boolean.value", "parameter.boolean", "falseFlag"},
            {"parameter.controller.display", "parameter.controller", "name"},
            {"parameter.unitOwner.unit", "parameter.unitOwner", "self"},
            {"parameter.unit.token", "parameter.unit", "name"},
            {"parameter.bipolar.linkedPanel", "parameter.bipolar", "self"},
        }) {
            h.member(m[0], m[1], m[2]);
        }
        for (int i = 0; i < 8; i++) h.type("grid.internalChild." + i, ModNodeStub.class);
        if (withLockOwner) {
            h.member("device.element.lock", "device.element", "lock")
                    .member("model.lock.owner", "model.lock", "lockOwner");
        } else {
            h.absent("model.lock.owner");
        }
        return h;
    }

    public static final class ModAppStub {
        private static final ModAppStub INSTANCE = new ModAppStub();

        public static ModAppStub singleton() {
            return INSTANCE;
        }

        public void asyncExec(Runnable work) {
            work.run();
        }

        public boolean isDocumentThread() {
            return true;
        }

        public File resource(UUID id) {
            return null;
        }
    }

    public enum TransferStub {
        LINEAR,
        RECTIFY_POS,
        RECTIFY_NEG,
        ABS_LINEAR,
        INV_ABS_LINEAR,
        CUBIC,
        INV_CUBIC
    }

    public interface AsyncTaskStub {
        void completed();
    }

    public static class ModNodeStub extends ModelBase {
        public static final ModNodeStub NONE = new ModNodeStub();
        public boolean licensed = true, skipped, touched, nullUndo, undoExecuting, undoActive, undoRecording, nullLock;
        public ModelBase lockOwnerOverride;

        public ModNodeStub self() {
            return this;
        }

        public String[] paramIds() {
            return new String[0];
        }

        public ModParamBaseStub param(String id) {
            return null;
        }

        public String paramName() {
            return name;
        }

        public String name() {
            return name;
        }

        public boolean licensed() {
            return licensed;
        }

        public boolean skipped() {
            return skipped;
        }

        public boolean touched() {
            return touched;
        }

        public boolean isSettable() {
            return true;
        }

        public static ModNodeStub undoOf(ModelBase model) {
            return model instanceof ModNodeStub && ((ModNodeStub) model).nullUndo ? null : (ModNodeStub) model;
        }

        public boolean undoExecuting() {
            return undoExecuting;
        }

        public boolean undoActive() {
            return undoActive;
        }

        public boolean undoRecording() {
            return undoRecording;
        }

        public ModNodeStub lock() {
            return nullLock ? null : this;
        }

        public ModelBase lockOwner() {
            return lockOwnerOverride != null ? lockOwnerOverride : context();
        }

        public boolean falseFlag() {
            return false;
        }

        public int zero() {
            return 0;
        }

        public double zeroD() {
            return 0.0;
        }

        public List<?> emptyList() {
            return List.of();
        }

        public Stream<?> emptyStream() {
            return Stream.empty();
        }

        public ModNodeStub modAt(int i) {
            return this;
        }

        public ModParamBaseStub paramRef() {
            return null;
        }

        public TransferStub transferVal() {
            return TransferStub.LINEAR;
        }

        public void deleteList(List<?> list) {}

        public ModNodeStub insertPoint(int x, int y, ModNodeStub anchor) {
            return this;
        }

        public boolean insertFile(File file, ModNodeStub mods, AsyncTaskStub task) {
            return true;
        }

        public static List<?> catalogEntries() {
            return List.of();
        }
    }

    public static class ModParamBaseStub extends ModNodeStub {
        public final void setRaw(double v) {}
    }

    public static class ModFloatParamStub extends ModParamBaseStub {
        public ModNodeStub guiFloat() {
            return this;
        }
    }

    public static class ModIntParamStub extends ModParamBaseStub {
        public ModNodeStub guiInt() {
            return this;
        }
    }

    public static class ModEnumParamStub extends ModParamBaseStub {
        public ModNodeStub guiEnum() {
            return this;
        }
    }

    public static class ModBoolParamStub extends ModParamBaseStub {
        public ModNodeStub guiBool() {
            return this;
        }
    }

    public static class ModBipolarBaseStub extends ModFloatParamStub {}

    public static final class ModBipolarStub extends ModBipolarBaseStub {}

    public static class ModDerivedBoolBaseStub extends ModBoolParamStub {}

    public static final class ModDerivedBoolStub extends ModDerivedBoolBaseStub {}

    /** Models VST2/VST3/CLAP parameter (aAI -> ... -> HXB): subclass of parameter, sibling of parameter.float. */
    public static final class ModPluginParamStub extends ModParamBaseStub {}

    public static class ModSourceBaseStub extends ModNodeStub {
        public final void map(
                ModParamBaseStub target, double amount, boolean on, TransferStub transfer, ModSourceStub scale) {}

        public final void unmap(ModParamBaseStub target) {}
    }

    public static class ModSourceStub extends ModSourceBaseStub {
        public boolean accepts(ModParamBaseStub target) {
            return true;
        }
    }

    public static class ModPanelSourceStub extends ModSourceStub {}

    public static final class ModLabelledSourceStub extends ModPanelSourceStub {}

    // ------------------------------------------------------------------ shared stand-in model base

    private static StandInHost baseModelHost() {
        return baseModelHost(true);
    }

    private static StandInHost baseModelHost(boolean withProjectTransaction) {
        StandInHost h = new StandInHost()
                .unnamed(
                        FollowActionStub.class,
                        CopyModeStub.class,
                        SliceModeStub.class,
                        TrackKindStub.class,
                        ModNodeStub.class,
                        ModParamBaseStub.class,
                        ModSourceBaseStub.class,
                        ModSourceStub.class,
                        TransferStub.class,
                        AsyncTaskStub.class)
                .type("model.object", ModelBase.class)
                .type("model.executor", ModelBase.class)
                .type("model.node", ModelBase.class)
                .type("model.context", ModelBase.class)
                .type("model.defaultContext", ModelBase.class)
                .type("model.thread", ModelBase.class)
                .type("project", ProjectStub.class)
                .type("track", ModelBase.class)
                .type("track.channel", ChannelStub.class)
                .type("track.group", GroupStub.class)
                .type("track.alias", ModelBase.class)
                .type("track.root", ModelBase.class)
                .type("document.channel", ModelBase.class)
                .member("model.object.executor", "model.object", "executor")
                .member("model.executor.isModelThread", "model.executor", "isModelThread")
                .member("model.node.deleted", "model.node", "deleted")
                .member("model.object.context", "model.object", "context")
                .member("model.object.ancestor", "model.object", "ancestor")
                .member("model.context.root", "model.context", "root")
                .member("model.context.initialized", "model.context", "initialized")
                .member("model.context.disposed", "model.context", "disposed")
                .member("model.context.isContextThread", "model.context", "isContextThread")
                .member("model.context.currentThread", "model.context", "currentThread")
                .member("model.defaultContext.thread", "model.defaultContext", "defaultThread")
                .member("model.thread.context", "model.thread", "context")
                .member("document.channel.uuid", "document.channel", "uuid")
                .member("document.channel.parent", "document.channel", "parent")
                .member("track.group.alias", "track.group", "alias")
                .member("track.alias.uuid", "track.alias", "uuid")
                .member("launcher.trackSlot.track", "model.object", "slotTrack")
                .member("project.rootTrack", "project", "rootTrack");
        if (withProjectTransaction) {
            h.member("project.begin", "project", "begin").member("project.end", "project", "end");
        }
        return h;
    }

    public static class ModelBase {
        public UUID uuid;
        public String name = "";
        public ProjectStub project;
        public ModelBase track;
        public boolean deleted;
        public boolean initialized = true;
        public boolean disposed;
        public ModelBase rootOverride;
        public ModelBase otherCurrentDt;
        public boolean nullDefaultDt;
        public List<String> log;

        public ModelBase executor() {
            return this;
        }

        public boolean isModelThread() {
            return true;
        }

        public boolean deleted() {
            return deleted;
        }

        public ModelBase context() {
            return project == null ? this : project;
        }

        public Object ancestor(Class<?> type) {
            if (project != null && type.isInstance(project)) return project;
            if (track != null && type.isInstance(track)) return track;
            return null;
        }

        public ModelBase root() {
            return rootOverride != null ? rootOverride : context();
        }

        public boolean initialized() {
            return initialized;
        }

        public boolean disposed() {
            return disposed;
        }

        public boolean isContextThread() {
            return true;
        }

        public ModelBase currentThread() {
            return otherCurrentDt != null ? otherCurrentDt : context();
        }

        public ModelBase defaultThread() {
            return nullDefaultDt ? null : context();
        }

        public UUID uuid() {
            return uuid;
        }

        public String name() {
            return name;
        }

        public ModelBase alias() {
            return this;
        }

        public GroupStub parent() {
            return null;
        }

        public ModelBase slotTrack() {
            return track;
        }

        public ModelBase rootTrack() {
            return this;
        }

        public ProjectStub project() {
            return project;
        }

        public boolean falseFlag() {
            return false;
        }

        public ModNodeStub modMixer() {
            return null;
        }

        public void begin(String label, boolean flag) {
            if (log != null) log.add("begin:" + label + ":" + flag);
        }

        public void end(boolean flag) {
            if (log != null) log.add("end:" + flag);
        }
    }

    public static final class ProjectStub extends SliceNodeStub {}

    public static final class ChannelStub extends SliceNodeStub {}

    public static final class GroupStub extends SliceNodeStub {}

    public static final class ProxyStub {
        public Object target;
        public SliceNodeStub clip;

        public Object target() {
            return target;
        }

        public SliceNodeStub clip() {
            return clip;
        }
    }

    // ------------------------------------------------------------------ reflection helpers

    private static Object newInstance(NativeHost.Access access, String key) throws Exception {
        return access.type(key).getConstructor().newInstance();
    }

    private static Object enumConst(NativeHost.Access access, String key, String wire) throws Exception {
        Class<?> type = access.type(key);
        Method wireName = type.getMethod("wireName");
        for (Object item : type.getEnumConstants()) if (wire.equals(wireName.invoke(item))) return item;
        throw new AssertionError("No constant " + wire);
    }

    private static void setField(Object target, String name, Object value) throws Exception {
        target.getClass().getField(name).set(target, value);
    }

    private static Object readDeclared(Object target, String name) throws Exception {
        Field f = target.getClass().getDeclaredField(name);
        f.setAccessible(true);
        return f.get(target);
    }

    private static AudioClipWrite.Clip arrangerClip(Object proxy, JsonObject ref) throws Exception {
        Constructor<AudioClipWrite.Clip> ctor = AudioClipWrite.Clip.class.getDeclaredConstructor(
                Object.class, String.class, String.class, JsonObject.class);
        ctor.setAccessible(true);
        return ctor.newInstance(proxy, null, null, ref);
    }
}
