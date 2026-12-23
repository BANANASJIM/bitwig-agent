package dev.bitwigagent.render;

import static dev.bitwigagent.RpcAssert.*;
import static org.junit.jupiter.api.Assertions.*;

import com.google.gson.*;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.HostBridge;
import dev.bitwigagent.HostFixture;
import dev.bitwigagent.TestPaths;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Holds;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.project.ProjectSaveAsPlan;
import dev.bitwigagent.recovery.JobsModule;
import dev.bitwigagent.rpc.RpcServer;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.file.*;
import java.util.*;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.Test;

/** Host-free export.audio/tracks.bounce: planning, header checks and a simulated native job; not native acceptance. */
public final class RenderModuleTest {
    static final String A = HostFixture.A,
            B = HostFixture.B,
            C = "00000000-0000-0000-0000-000000000003",
            D = "00000000-0000-0000-0000-000000000004";
    private static final List<Path> temporary = new ArrayList<>();

    @AfterAll
    static void deleteTemporaryTrees() throws Exception {
        for (Path tree : temporary) delete(tree);
    }

    @Test
    void validationIsStrict() {
        valid("export.audio", export(TestPaths.absolute("/tmp"), "master"));
        valid("tracks.bounce", bounce(A));
        JsonObject p;
        JsonObject flac24 = export(TestPaths.absolute("/tmp"), A);
        flac24.addProperty("fileType", "flac");
        flac24.addProperty("bitDepth", 24);
        valid("export.audio", flac24);
        for (String types : List.of("\"mp3\"", "\"ogg\"", "\"opus\"", "[\"wav\",\"flac\",\"mp3\",\"ogg\",\"opus\"]")) {
            p = export(TestPaths.absolute("/tmp"), "master");
            p.add("fileType", JsonParser.parseString(types));
            p.addProperty("bitDepth", types.contains("flac") ? 24 : 32);
            valid("export.audio", p);
        }
        List<JsonObject> bad = new ArrayList<>();
        p = export(TestPaths.absolute("/tmp"), "master");
        p.add("sources", new JsonArray());
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master", "master");
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), A, A.toUpperCase());
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "Master");
        bad.add(p);
        p = export("relative", "master");
        bad.add(p);
        p = export("/tmp/../x", "master");
        bad.add(p);
        for (String name : List.of("", ".hidden", " a", "a ", "a/b", "a\\b", "x".repeat(129))) {
            p = export(TestPaths.absolute("/tmp"), "master");
            p.addProperty("baseName", name);
            bad.add(p);
        }
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("end", 0);
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("end", 65537);
        bad.add(p);
        for (String types : List.of("\"aiff\"", "[]", "[\"wav\",\"wav\"]", "[\"wav\",\"aiff\"]")) {
            p = export(TestPaths.absolute("/tmp"), "master");
            p.add("fileType", JsonParser.parseString(types));
            bad.add(p);
        }
        p = export(TestPaths.absolute("/tmp"), "master");
        p.add("fileType", JsonParser.parseString("[\"mp3\",\"flac\"]"));
        p.addProperty("bitDepth", 32);
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("bitDepth", 20);
        bad.add(p);
        p = flac24.deepCopy();
        p.addProperty("bitDepth", 32);
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("sampleRate", 96000);
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("tap", "pre_fx");
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("overwrite", "yes");
        bad.add(p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("realtime", true);
        bad.add(p);
        for (JsonObject b : bad) invalid("export.audio", b);
        p = bounce(A);
        p.getAsJsonArray("targets").set(0, new JsonPrimitive("master"));
        invalid("tracks.bounce", p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.getAsJsonArray("sources").set(0, new JsonPrimitive(A));
        invalid("export.audio", p);
        p = export(TestPaths.absolute("/tmp"), "master");
        p.addProperty("format", "wav");
        invalid("export.audio", p);
        p = bounce(A);
        p.addProperty("inPlace", false);
        valid("tracks.bounce", p);
        p.addProperty("inPlace", "no");
        invalid("tracks.bounce", p);
        p = bounce(A);
        p.remove("inPlace");
        valid("tracks.bounce", p);
        p = bounce(A);
        p.addProperty("tap", "custom");
        invalid("tracks.bounce", p);
        p = bounce(A);
        p.remove("tap");
        invalid("tracks.bounce", p);
        p = bounce(A, A);
        invalid("tracks.bounce", p);
        assertTrue(HostFixture.SPECS.methods().containsAll(RenderModule.METHODS), "render methods registered");
    }

    @Test
    void aRenamedTrackRefStopsABounceButNotAnExport() throws IOException {
        Sim sim = new Sim();
        JsonObject renamed = bounce(A);
        renamed.getAsJsonArray("targets").get(0).getAsJsonObject().addProperty("name", "Old name");
        HostOperation op = sim.start("tracks.bounce", renamed, 5000);
        sim.drainUntil(op);
        assertEquals(ref(A), assertRpcError("target_changed", op).current, "the error carries the current ref");
        JsonObject export = export(sim.dir.toString(), "master", A);
        export.getAsJsonArray("sources").get(1).getAsJsonObject().addProperty("name", "Old name");
        assertTrue(sim.dispatches == 0, "a stale ref is refused before dispatch");
        op = sim.start("export.audio", export, 5000);
        sim.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        assertEquals(
                ref(A),
                result.getAsJsonArray("files").get(1).getAsJsonObject().get("source"),
                "an export source is identified by its id: a renamed track still renders, and the row has the current ref");
    }

    @Test
    void ungatedHostIsUnavailable() throws IOException {
        assertRpcError("unknown_method", () -> RenderModule.validateParams("render.status", new JsonObject()));
        HostFixture fixture = new HostFixture();
        RenderModule module = fixture.services.render(null);
        JsonObject capability = module.capability(new HostOperation(fixture.tasks.after(5000)));
        assertTrue(
                !capability.get("available").getAsBoolean() && capability.has("reason"),
                "capabilities report the binding unavailable off the gated host");
        HostOperation op = fixture.submit(
                module, "export.audio", export(temp("bwa-render-gate").toString(), "master"));
        fixture.next();
        assertRpcError("host_mismatch", op);
    }

    @Test
    void planningNamesFilesAndRefusesExisting() throws IOException {
        Path dir = temp("bwa-render-plan");
        RenderPlan one = RenderPlan.export(dir, "Mix", 1, List.of("wav"), false);
        assertTrue(
                one.files.equals(List.of(dir.resolve("Mix.wav")))
                        && one.basePaths()[0].equals(dir.resolve("Mix").toString()),
                "one source: <baseName>.<format>, dispatched without the extension Bitwig appends");
        RenderPlan stems = RenderPlan.export(dir, "Stem", 3, List.of("flac"), false);
        assertTrue(
                stems.files.get(0).equals(dir.resolve("Stem-01.flac"))
                        && stems.files.get(2).equals(dir.resolve("Stem-03.flac")),
                "several: -01, -02, ...");
        RenderPlan both = RenderPlan.export(dir, "Both", 2, List.of("wav", "mp3"), false);
        assertEquals(
                List.of(
                        dir.resolve("Both-01.wav"),
                        dir.resolve("Both-01.mp3"),
                        dir.resolve("Both-02.wav"),
                        dir.resolve("Both-02.mp3")),
                both.files,
                "one file per source and type, source-major");
        assertEquals(List.of("wav", "mp3", "wav", "mp3"), both.types);
        assertEquals(List.of(0, 0, 1, 1), both.sources);
        assertEquals(2, both.basePaths().length, "one extensionless base per source");
        Files.write(dir.resolve("Mix.wav"), new byte[] {1});
        assertRpcError("target_exists", () -> RenderPlan.export(dir, "Mix", 1, List.of("wav"), false));
        assertTrue(
                RenderPlan.export(dir, "Mix", 1, List.of("wav"), true).before.get(0).exists,
                "overwrite records the old file for change detection");
        Files.createDirectory(dir.resolve("Dir.wav"));
        assertRpcError("invalid_target", () -> RenderPlan.export(dir, "Dir", 1, List.of("wav"), true));
        assertRpcError(
                "invalid_target", () -> RenderPlan.export(dir.resolve("missing"), "Mix", 1, List.of("wav"), false));
        Path locked = Files.createDirectory(dir.resolve("locked"));
        // Windows ignores the read-only flag on directories, so the refusal is asserted only where it is enforced.
        if (locked.toFile().setWritable(false) && !Files.isWritable(locked)) {
            assertRpcError("invalid_target", () -> RenderPlan.export(locked, "Mix", 1, List.of("wav"), false));
        }
        locked.toFile().setWritable(true);
    }

    @Test
    void settleReplacesExistingTargetOnlyWhenOverwriteIsTrue() throws IOException {
        Path dir = temp("bwa-render-overwrite");
        Path existing = wav(dir.resolve("Mix.wav"), 1, 2, 48000, 24, 50);
        RenderPlan plan = RenderPlan.export(dir, "Mix", 1, List.of("wav"), true);
        plan.stage();
        Path staged = Path.of(plan.basePaths()[0] + ".wav");
        byte[] replacement = Files.readAllBytes(wav(staged, 1, 2, 48000, 24, 200));
        RenderPlan.Settled settled = plan.settle(24, 48000, true);
        assertTrue(settled.verified);
        assertEquals(List.of(existing.toString()), settled.moved);
        assertNull(settled.stagingLeft);
        assertArrayEquals(replacement, Files.readAllBytes(existing));

        RenderPlan noOverwrite = RenderPlan.export(dir, "Mix", 1, List.of("wav"), true);
        noOverwrite.stage();
        wav(Path.of(noOverwrite.basePaths()[0] + ".wav"), 1, 2, 48000, 24, 300);
        RenderPlan.Settled refused = noOverwrite.settle(24, 48000, false);
        assertFalse(refused.verified);
        assertEquals(Reason.TARGET_EXISTS, refused.reason);
        assertTrue(refused.moved.isEmpty());
        assertArrayEquals(replacement, Files.readAllBytes(existing));
    }

    @Test
    void headersAreCheckedNotJustFiles() throws IOException {
        Path dir = temp("bwa-render-headers");
        ProjectSaveAsPlan.Stat none = ProjectSaveAsPlan.Stat.of(dir.resolve("none"));
        Path pcm = wav(dir.resolve("a.wav"), 1, 2, 48000, 24, 100);
        JsonObject row = RenderPlan.inspect(pcm, none, "wav", 24, 48000);
        assertTrue(
                row.get("valid").getAsBoolean()
                        && row.get("frames").getAsLong() == 100
                        && row.get("channels").getAsInt() == 2
                        && row.get("encoding").getAsString().equals("pcm"),
                "24-bit PCM WAV parsed from its chunks");
        assertTrue(!RenderPlan.inspect(pcm, none, "wav", 16, 0).get("valid").getAsBoolean(), "bit depth must match");
        assertTrue(
                RenderPlan.inspect(pcm, none, "wav", 24, 44100)
                        .get("problem")
                        .getAsString()
                        .equals("sample_rate_mismatch"),
                "sample rate must match when given");
        assertTrue(
                RenderPlan.inspect(pcm, ProjectSaveAsPlan.Stat.of(pcm), "wav", 24, 0)
                        .get("problem")
                        .getAsString()
                        .equals("not_written_by_this_export"),
                "an untouched pre-existing file is not this export's output");
        Path fl = wav(dir.resolve("f.wav"), 3, 2, 44100, 32, 10);
        assertTrue(
                RenderPlan.inspect(fl, none, "wav", 32, 44100)
                        .get("encoding")
                        .getAsString()
                        .equals("float"),
                "32-bit float WAV");
        assertTrue(
                RenderPlan.inspect(wav(dir.resolve("e.wav"), 1, 2, 48000, 24, 0), none, "wav", 24, 0)
                        .get("problem")
                        .getAsString()
                        .equals("no_audio_frames"),
                "empty data chunk fails");
        Path junk = Files.write(dir.resolve("j.wav"), new byte[64]);
        assertTrue(
                RenderPlan.inspect(junk, none, "wav", 24, 0)
                        .get("problem")
                        .getAsString()
                        .equals("not_riff_wav"),
                "nonempty garbage fails");
        Path flac = flac(dir.resolve("a.flac"), 48000, 2, 24, 4800);
        row = RenderPlan.inspect(flac, none, "flac", 24, 48000);
        assertTrue(
                row.get("valid").getAsBoolean()
                        && row.get("frames").getAsLong() == 4800
                        && row.get("durationSeconds").getAsDouble() == 0.1,
                "FLAC STREAMINFO parsed");
    }

    @Test
    void compressedFilesAreIdentifiedByContainerAndCodec() throws IOException {
        Path dir = temp("bwa-render-codecs");
        ProjectSaveAsPlan.Stat none = ProjectSaveAsPlan.Stat.of(dir.resolve("none"));
        JsonObject row = RenderPlan.inspect(mp3(dir.resolve("a.mp3"), true), none, "mp3", 24, 48000);
        assertTrue(row.get("valid").getAsBoolean(), "an ID3-tagged mp3");
        assertEquals("mp3", row.get("codec").getAsString());
        assertFalse(row.has("bitDepth") || row.has("frames"), "never decoded");
        assertTrue(
                RenderPlan.inspect(mp3(dir.resolve("b.mp3"), false), none, "mp3", 16, 44100)
                        .get("valid")
                        .getAsBoolean(),
                "an untagged mp3 starts with a frame sync; bit depth and rate are not checked");
        assertEquals("not_mp3", problem(Files.write(dir.resolve("c.mp3"), new byte[64]), none, "mp3"));
        byte[] tagOnly = java.util.Arrays.copyOf(new byte[] {'I', 'D', '3', 4, 0, 0, 0, 0, 0, 20}, 64);
        assertEquals(
                "not_mp3",
                problem(Files.write(dir.resolve("d.mp3"), tagOnly), none, "mp3"),
                "a tag with no frame after");
        byte[] footer = java.util.Arrays.copyOf(new byte[] {'I', 'D', '3', 4, 0, 0x10, 0, 0, 0, 20}, 64);
        footer[40] = (byte) 0xFF;
        footer[41] = (byte) 0xFB;
        assertTrue(
                RenderPlan.inspect(Files.write(dir.resolve("f.mp3"), footer), none, "mp3", 24, 0)
                        .get("valid")
                        .getAsBoolean(),
                "a flagged footer is skipped with the tag");
        assertEquals(
                "not_mp3",
                problem(Files.write(dir.resolve("g.mp3"), new byte[] {(byte) 0xFF, (byte) 0xF9, 0, 0}), none, "mp3"),
                "reserved layer");
        assertEquals(
                "not_mp3",
                problem(Files.write(dir.resolve("h.mp3"), new byte[] {(byte) 0xFF, (byte) 0xEB, 0, 0}), none, "mp3"),
                "reserved version");
        assertEquals(
                "not_mp3",
                problem(Files.write(dir.resolve("i.mp3"), new byte[] {(byte) 0xFF}), none, "mp3"),
                "too short for a frame header");
        row = RenderPlan.inspect(ogg(dir.resolve("a.ogg"), "\u0001vorbis"), none, "ogg", 24, 0);
        assertTrue(row.get("valid").getAsBoolean()
                && row.get("codec").getAsString().equals("vorbis"));
        row = RenderPlan.inspect(ogg(dir.resolve("a.opus"), "OpusHead"), none, "opus", 24, 0);
        assertTrue(row.get("valid").getAsBoolean()
                && row.get("codec").getAsString().equals("opus"));
        assertEquals("codec_mismatch", problem(ogg(dir.resolve("b.ogg"), "OpusHead"), none, "ogg"));
        assertEquals("not_ogg", problem(ogg(dir.resolve("c.ogg"), "garbage!"), none, "ogg"));
        assertEquals("not_ogg", problem(Files.write(dir.resolve("d.opus"), new byte[64]), none, "opus"));
        assertEquals("not_ogg", problem(Files.write(dir.resolve("e.opus"), new byte[] {'O'}), none, "opus"));
        assertEquals("missing", problem(dir.resolve("absent.mp3"), none, "mp3"));
    }

    @Test
    void aMultiFormatExportRendersEveryTypeInOnePassAndChecksEachFile() throws IOException {
        Sim sim = new Sim();
        JsonObject p = export(sim.dir.toString(), "master", A);
        p.add("fileType", JsonParser.parseString("[\"wav\",\"mp3\",\"ogg\",\"opus\"]"));
        HostOperation op = sim.start("export.audio", p, 5000);
        sim.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        assertEquals(1, sim.dispatches, "one native export renders every type");
        assertEquals(List.of("wav", "mp3", "ogg", "opus"), sim.options.fileTypes);
        assertEquals(p.get("fileType"), result.get("fileType"), "the requested list is echoed");
        JsonArray files = result.getAsJsonArray("files");
        assertEquals(8, files.size());
        JsonObject opus = files.get(7).getAsJsonObject();
        assertEquals(ref(A), opus.get("source"), "rows keep source order, each type under its source");
        assertEquals("opus", opus.get("codec").getAsString());
        assertEquals(sim.dir.resolve("Mix-02.opus").toString(), opus.get("file").getAsString());
        assertEquals("wav", files.get(4).getAsJsonObject().get("fileType").getAsString());

        Sim wrong = new Sim();
        wrong.codecs = false;
        p = export(wrong.dir.toString(), "master");
        p.add("fileType", JsonParser.parseString("[\"wav\",\"opus\"]"));
        op = wrong.start("export.audio", p, 5000);
        wrong.drainUntil(op);
        RpcException failed = assertRpcError("job_failed", op);
        assertTrue(
                !failed.unknown && failed.getMessage().contains("not_ogg"),
                "the opus file did not verify, so not even the valid WAV was moved: nothing changed");
        assertEquals(Set.of(), names(wrong.dir));
    }

    private static String problem(Path file, ProjectSaveAsPlan.Stat before, String type) {
        return RenderPlan.inspect(file, before, type, 24, 0).get("problem").getAsString();
    }

    static Path mp3(Path file, boolean id3) throws IOException {
        byte[] frame = {(byte) 0xFF, (byte) 0xFB, (byte) 0x90, 0x64};
        byte[] out = new byte[128];
        int at = 0;
        if (id3) {
            System.arraycopy(new byte[] {'I', 'D', '3', 4, 0, 0, 0, 0, 0, 20}, 0, out, 0, 10);
            at = 30; // ten header bytes and a 20-byte tag
        }
        System.arraycopy(frame, 0, out, at, frame.length);
        return Files.write(file, out);
    }

    /** One Ogg page with a single segment whose packet starts with the codec's identification magic. */
    static Path ogg(Path file, String magic) throws IOException {
        ByteBuffer b = ByteBuffer.allocate(28 + 30);
        b.put("OggS".getBytes()).put(new byte[22]).put((byte) 1).put((byte) 30);
        b.put(magic.getBytes(java.nio.charset.StandardCharsets.ISO_8859_1));
        return Files.write(file, b.array());
    }

    @Test
    void jobsGetReturnsTheWarningsAndNextOfTheOriginalExport() throws IOException {
        Sim bare = new Sim();
        bare.launcherContent = true;
        bare.finish = false;
        HostOperation op = bare.start("export.audio", export(bare.dir.toString(), "master", A), 200);
        bare.drainUntil(op);
        assertRunning(op);
        bare.complete();
        JsonObject job = bare.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("applied")
                        && job.get("mayOpenFileManager").getAsBoolean()
                        && job.getAsJsonArray("warnings").size() == 1
                        && job.get("next").getAsString().contains("clips.copy"),
                "the ended result keeps the export's warnings, next and mayOpenFileManager");
    }

    @Test
    void exportWarnsWhenALauncherTrackHasNoArrangerClipInTheRange() throws IOException {
        Sim bare = new Sim();
        bare.launcherContent = true;
        HostOperation op = bare.start("export.audio", export(bare.dir.toString(), "master", A), 5000);
        bare.drainUntil(op);
        JsonArray warnings = assertOutcome("applied", op).getAsJsonArray("warnings");
        assertTrue(
                warnings.size() == 1
                        && warnings.get(0).getAsString().contains(A)
                        && warnings.get(0).getAsString().contains("clips.copy")
                        && warnings.get(0).getAsString().contains("follows the arranger"),
                "launcher clips and an empty arranger lane warn, naming the track and the fix");

        Sim covered = new Sim();
        covered.launcherContent = true;
        covered.clips.put(A, lanes(clip(8, 16, "Verse", "instrument")));
        HostOperation fine = covered.start("export.audio", export(covered.dir.toString(), "master", A), 5000);
        covered.drainUntil(fine);
        assertFalse(assertOutcome("applied", fine).has("warnings"), "an overlapping arranger clip is enough");

        RenderModule.LauncherContent only = slot -> true;
        assertTrue(only.playing(0) == null && only.stopped(0) == null && only.scenesComplete());
        Sim quiet = new Sim();
        quiet.launcherContent = false;
        HostOperation none = quiet.start("export.audio", export(quiet.dir.toString(), "master", A), 5000);
        quiet.drainUntil(none);
        assertFalse(assertOutcome("applied", none).has("warnings"));
    }

    @Test
    void exportWarnsWhenLauncherStateIsIncompleteOrUnobserved() throws IOException {
        Sim partial = new Sim();
        partial.launcherScenesComplete = false;
        HostOperation partialOp = partial.start("export.audio", export(partial.dir.toString(), "master", A), 5000);
        partial.drainUntil(partialOp);
        JsonObject partialResult = assertOutcome("applied", partialOp);
        JsonArray partialWarnings = partialResult.getAsJsonArray("warnings");
        assertEquals(1, partialWarnings.size());
        assertTrue(partialWarnings.get(0).getAsString().contains("16-scene window"));
        assertFalse(partialResult.has("next"));

        Sim unobservedPlaying = new Sim();
        unobservedPlaying.launcherPlaying = null;
        HostOperation playingOp =
                unobservedPlaying.start("export.audio", export(unobservedPlaying.dir.toString(), "master", A), 5000);
        unobservedPlaying.drainUntil(playingOp);
        JsonObject playingResult = assertOutcome("applied", playingOp);
        assertEquals(1, playingResult.getAsJsonArray("warnings").size());
        assertTrue(playingResult.getAsJsonArray("warnings").get(0).getAsString().contains("not fully observed"));
        assertFalse(playingResult.has("next"));

        Sim unobservedStopped = new Sim();
        unobservedStopped.launcherStopped = null;
        HostOperation stoppedOp =
                unobservedStopped.start("export.audio", export(unobservedStopped.dir.toString(), "master", A), 5000);
        unobservedStopped.drainUntil(stoppedOp);
        JsonObject stoppedResult = assertOutcome("applied", stoppedOp);
        assertEquals(1, stoppedResult.getAsJsonArray("warnings").size());
        assertTrue(stoppedResult.getAsJsonArray("warnings").get(0).getAsString().contains("not fully observed"));
        assertFalse(stoppedResult.has("next"));

        Sim barePartial = new Sim();
        barePartial.launcherContent = true;
        barePartial.launcherScenesComplete = false;
        HostOperation bareOp = barePartial.start("export.audio", export(barePartial.dir.toString(), "master", A), 5000);
        barePartial.drainUntil(bareOp);
        JsonObject bareResult = assertOutcome("applied", bareOp);
        assertEquals(2, bareResult.getAsJsonArray("warnings").size());
        assertTrue(bareResult.get("next").getAsString().contains("clips.copy"));

        Sim stoppedBare = new Sim();
        stoppedBare.launcherContent = true;
        stoppedBare.launcherStopped = true;
        HostOperation stoppedBareOp =
                stoppedBare.start("export.audio", export(stoppedBare.dir.toString(), "master", A), 5000);
        stoppedBare.drainUntil(stoppedBareOp);
        JsonObject stoppedBareResult = assertOutcome("applied", stoppedBareOp);
        assertEquals(1, stoppedBareResult.getAsJsonArray("warnings").size());
        assertTrue(stoppedBareResult
                .getAsJsonArray("warnings")
                .get(0)
                .getAsString()
                .contains("clips.copy"));
    }

    @Test
    void jobsGetSkipsPlayheadRestoreWhenUserMovedPlayhead() throws IOException {
        Sim movedBeforePoll = new Sim();
        movedBeforePoll.finish = false;
        HostOperation op1 =
                movedBeforePoll.start("export.audio", export(movedBeforePoll.dir.toString(), "master"), 200);
        movedBeforePoll.drainUntil(op1);
        assertRunning(op1);
        movedBeforePoll.complete();
        movedBeforePoll.head = 24.0;
        JsonObject res1 = movedBeforePoll.job("render:t:1");
        assertEquals("applied", res1.get("outcome").getAsString());
        assertFalse(res1.get("positionRestored").getAsBoolean());
        assertTrue(res1.get("positionReason").getAsString().contains("moved"));
        assertEquals(24.0, movedBeforePoll.head);
        assertEquals(0, movedBeforePoll.seeks);

        Sim movedAfterDone = new Sim();
        movedAfterDone.finish = false;
        HostOperation op2 = movedAfterDone.start("export.audio", export(movedAfterDone.dir.toString(), "master"), 200);
        movedAfterDone.drainUntil(op2);
        assertRunning(op2);
        movedAfterDone.complete();
        assertEquals(1, movedAfterDone.holds().size());
        movedAfterDone.head = 16.0;
        JsonObject res2 = movedAfterDone.job("render:t:1");
        assertEquals("applied", res2.get("outcome").getAsString());
        assertFalse(res2.get("positionRestored").getAsBoolean());
        assertEquals(16.0, movedAfterDone.head);
        assertEquals(0, movedAfterDone.seeks);

        Sim atEnd = new Sim();
        atEnd.finish = false;
        HostOperation op3 = atEnd.start("export.audio", export(atEnd.dir.toString(), "master"), 200);
        atEnd.drainUntil(op3);
        assertRunning(op3);
        atEnd.complete();
        atEnd.head = 16.0;
        JsonObject res3 = atEnd.job("render:t:1");
        assertEquals("applied", res3.get("outcome").getAsString());
        assertTrue(res3.get("positionRestored").getAsBoolean());
        assertEquals(8.0, atEnd.head);
        assertEquals(1, atEnd.seeks);

        Sim fastMoved = new Sim();
        HostOperation op4 = fastMoved.start("export.audio", export(fastMoved.dir.toString(), "master"), 5000);
        fastMoved.fixture.next();
        fastMoved.document.removeFirst().run();
        fastMoved.fixture.next();
        fastMoved.head = 24.0;
        fastMoved.drainUntil(op4);
        JsonObject res4 = assertOutcome("applied", op4);
        assertFalse(res4.get("positionRestored").getAsBoolean());
        assertEquals(24.0, fastMoved.head);
        assertEquals(0, fastMoved.seeks);
    }

    @Test
    void aGroupIsArrangedByTheClipsOfTheTracksInsideIt() throws IOException {
        Sim group = new Sim();
        group.launcherContent = true;
        parent(group, 1, A);
        group.clips.put(B, lanes(clip(8, 16, "Verse", "instrument")));
        HostOperation op = group.start("export.audio", export(group.dir.toString(), "master", A), 5000);
        group.drainUntil(op);
        assertFalse(assertOutcome("applied", op).has("warnings"), "a clip on a track inside the group is enough");

        Sim empty = new Sim();
        empty.launcherContent = true;
        empty.fixture.addTrack(2, C, "Instrument");
        parent(empty, 1, A);
        empty.clips.put(C, lanes(clip(8, 16, "Verse", "instrument")));
        op = empty.start("export.audio", export(empty.dir.toString(), "master", A), 5000);
        empty.drainUntil(op);
        assertTrue(
                assertOutcome("applied", op)
                        .getAsJsonArray("warnings")
                        .get(0)
                        .getAsString()
                        .contains("follows the arranger"),
                "a clip on a track outside the group does not count");

        Sim nested = new Sim();
        nested.launcherContent = true;
        nested.fixture.addTrack(2, C, "Instrument");
        parent(nested, 1, A);
        parent(nested, 2, B);
        nested.clips.put(C, lanes(clip(8, 16, "Verse", "instrument")));
        op = nested.start("export.audio", export(nested.dir.toString(), "master", A), 5000);
        nested.drainUntil(op);
        JsonObject deep = assertOutcome("applied", op);
        assertFalse(deep.has("warnings"), "a clip in a group inside the group counts too: " + deep);
    }

    @Test
    void exportWarnsPerTrackWhenItsRenderDiffersFromTheArranger() throws IOException {
        // Playing a launcher clip overrides the arranger, whether or not the arranger holds a clip in range.
        for (boolean covered : new boolean[] {false, true}) {
            Sim playing = new Sim();
            playing.launcherContent = true;
            playing.launcherPlaying = true;
            if (covered) playing.clips.put(A, lanes(clip(8, 16, "Verse", "instrument")));
            HostOperation op = playing.start("export.audio", export(playing.dir.toString(), "master", A), 5000);
            playing.drainUntil(op);
            JsonObject result = assertOutcome("applied", op);
            String warning = result.getAsJsonArray("warnings").get(0).getAsString();
            assertTrue(
                    result.getAsJsonArray("warnings").size() == 1
                            && warning.contains(A)
                            && warning.contains("playing a launcher clip")
                            && warning.contains("launcher.returnToArrangement target=all")
                            && warning.contains("clips.copy") == !covered,
                    "a playing launcher clip warns with the switch fix, and the copy fix only for an empty arranger");
            assertTrue(
                    result.get("next").getAsString().contains("launcher.returnToArrangement target=all"),
                    "next names the fix");
        }

        // Stopped from the launcher: silent even with arranger clips in range, and the copy fix only when it is empty.
        Sim stopped = new Sim();
        stopped.launcherContent = true;
        stopped.launcherStopped = true;
        stopped.clips.put(A, lanes(clip(8, 16, "Verse", "instrument")));
        HostOperation op = stopped.start("export.audio", export(stopped.dir.toString(), "master", A), 5000);
        stopped.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        String warning = result.getAsJsonArray("warnings").get(0).getAsString();
        assertTrue(
                warning.contains("stopped from the launcher")
                        && warning.contains("renders silent")
                        && warning.contains("launcher.returnToArrangement target=all")
                        && !warning.contains("clips.copy")
                        && !result.get("next").getAsString().contains("clips.copy"),
                "a launcher-stopped track warns even with an arranger clip in range");

        // Following the arranger with the launcher unobserved or idle and nothing to copy: no warning, no next.
        Sim following = new Sim();
        following.launcherContent = false;
        following.launcherPlaying = false;
        following.launcherStopped = false;
        HostOperation quiet = following.start("export.audio", export(following.dir.toString(), "master", A), 5000);
        following.drainUntil(quiet);
        JsonObject clean = assertOutcome("applied", quiet);
        assertFalse(clean.has("warnings") || clean.has("next"), "a track following its arranger is not warned");
    }

    @Test
    void overlapIsHalfOpen() {
        JsonArray rows = new JsonArray();
        rows.add(clip(0, 8, "a", "audio"));
        assertTrue(RenderModule.overlaps(rows, 4, 16));
        assertTrue(!RenderModule.overlaps(rows, 8, 16), "a clip ending at the start does not overlap");
        assertTrue(!RenderModule.overlaps(rows, -4, 0), "a clip starting at the end does not overlap");
    }

    @Test
    void exportIsAppliedOnlyWithLatchAndValidFiles() throws IOException {
        Sim sim = new Sim();
        JsonObject p = export(sim.dir.toString(), "master", A);
        p.addProperty("bitDepth", 16);
        p.addProperty("sampleRate", 44100);
        p.addProperty("tap", "pre_fader");
        p.addProperty("dither", true);
        HostOperation op = sim.start("export.audio", p, 5000);
        sim.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        assertTrue(
                sim.dispatches == 1 && sim.sources.get(0) == null && sim.sources.get(1) != null,
                "one dispatch; master is the null source, the track its proxy");
        assertTrue(
                sim.options.bitDepth == 16
                        && sim.options.sampleRate == 44100
                        && sim.options.tap.equals("pre_fader")
                        && sim.options.dither
                        && sim.options.start == 0
                        && sim.options.end == 16,
                "options reach the native call unchanged");
        Path staging = Path.of(sim.paths[0]).getParent();
        assertTrue(
                Path.of(sim.paths[0]).getFileName().toString().equals("Mix-01")
                        && staging.getParent().equals(sim.dir)
                        && staging.getFileName().toString().startsWith(RenderPlan.STAGING_PREFIX),
                "extensionless base paths inside a hidden staging folder next to the targets");
        assertTrue(
                result.get("positionRestored").getAsBoolean() && sim.head == 8.0 && sim.seeks == 1,
                "the play position the render moved to the range start is put back");
        assertEquals(
                Set.of("Mix-01.wav", "Mix-02.wav"),
                names(sim.dir),
                "the files are in place and the staging folder is gone");
        assertTrue(
                result.getAsJsonArray("files").size() == 2
                        && result.get("mayOpenFileManager").getAsBoolean()
                        && !result.has("status"),
                "applied export with verified files");
        assertTrue(
                result.getAsJsonArray("files")
                        .get(1)
                        .getAsJsonObject()
                        .get("source")
                        .equals(ref(A)),
                "rows keep source order");
        assertTrue(sim.holds().isEmpty(), "a completed job holds nothing");
        JsonObject job = sim.job("render:t:1");
        JsonObject meta = job.getAsJsonObject("job");
        assertTrue(
                meta.get("id").getAsString().equals("render:t:1")
                        && meta.get("method").getAsString().equals("export.audio")
                        && meta.get("state").getAsString().equals("completed")
                        && job.get("outcome").getAsString().equals("applied")
                        && job.getAsJsonArray("files").size() == 2,
                "jobs.get returns the export's own result with job attached");
        long elapsed = job.get("elapsedMs").getAsLong();
        sim.fixture.tasks.advance(10_000_000_000L);
        assertEquals(
                elapsed, sim.job("render:t:1").get("elapsedMs").getAsLong(), "a completed job's elapsedMs is frozen");
        HostOperation again = sim.start("export.audio", export(sim.dir.toString(), "master", A), 5000);
        sim.drainUntil(again);
        assertRpcError("target_exists", again);
        assertTrue(sim.dispatches == 1, "existing files refused before dispatch");
        assertTrue(
                sim.job("render:t:1").get("outcome").getAsString().equals("applied"),
                "a job refused before dispatch keeps the previous job current");
        assertUnknown("not_observed", sim.jobsGet("render:t:2"));

        Sim playing = new Sim();
        playing.fixture.transport.child("isPlaying").emit(true);
        HostOperation refused = playing.start("export.audio", export(playing.dir.toString(), "master"), 5000);
        playing.drainUntil(refused);
        assertRpcError("unsafe_state", refused);
        assertTrue(playing.dispatches == 0, "playing transport refuses before dispatch");
    }

    @Test
    void longExportStaysBusyAndIsFollowedWithJobsGet() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 200);
        sim.drainUntil(op);
        JsonObject result = assertRunning(op);
        JsonObject handle = result.getAsJsonObject("job");
        assertTrue(
                handle.get("id").getAsString().equals("render:t:1")
                        && handle.get("method").getAsString().equals("export.audio")
                        && handle.getAsJsonObject("progress")
                                .get("phase")
                                .getAsString()
                                .equals("rendering")
                        && handle.getAsJsonObject("progress").get("elapsedMs").getAsLong() >= 0
                        && result.get("next").getAsString().contains("jobs.get render:t:1"),
                "no latch within the deadline: a running handle with the job id and progress");
        assertTrue(
                sim.holds().size() == 1
                        && sim.holds().get(0).ackable
                        && sim.holds().get(0).description.contains("jobs.get render:t:1"),
                "a running job whose request returned is a job hold ack may give up");
        HostOperation busy = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(busy);
        assertTrue(assertRpcError("busy", busy).next.contains("jobs.get render:t:1"), "busy points at jobs.get");
        assertTrue(state(sim.job("render:t:1")).equals("running"), "jobs.get reports running");
        assertTrue(!sim.job("render:t:1").has("outcome"), "a running job has no outcome yet");
        assertUnknown("not_observed", sim.jobsGet("render:t:9"));
        assertRpcError("target_not_found", sim.jobsGet("saveAs:t:1"));
        assertRpcError("target_not_found", sim.jobsGet("render"));
        sim.complete();
        JsonObject job = sim.job("render:t:1");
        assertTrue(
                state(job).equals("completed")
                        && job.get("outcome").getAsString().equals("applied")
                        && sim.holds().isEmpty(),
                "after the latch the job verifies and nothing is held");
        assertTrue(sim.dispatches == 1, "never re-dispatched");
    }

    @Test
    void refusalsBeforeDispatchAreErrors() throws IOException {
        Sim sim = new Sim();
        sim.refusal = Reason.NEEDS_CONFIRMATION;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(op);
        assertTrue(!assertRpcError("needs_confirmation", op).unknown, "native preflight refusal changes nothing");
        assertUnknown("not_observed", sim.jobsGet("render:t:1"));
        assertTrue(sim.holds().isEmpty(), "a refused job leaves no job or hold");
        sim.refusal = null;
        HostOperation next = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(next);
        assertOutcome("applied", next);
    }

    @Test
    void jobsGetWhileDispatchingReportsARunningHandle() throws IOException {
        Sim sim = new Sim();
        sim.probe = true;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(op);
        assertOutcome("applied", op);
        assertTrue(
                state(sim.dispatching).equals("running")
                        && !sim.dispatching.has("outcome")
                        && sim.dispatching
                                .getAsJsonObject("job")
                                .getAsJsonObject("progress")
                                .get("phase")
                                .getAsString()
                                .equals("dispatching"),
                "before Bitwig returns a native job the handle says dispatching and keeps the caller waiting");
    }

    @Test
    void dispatchWithoutNativeJobIsUnknown() throws IOException {
        Sim sim = new Sim();
        sim.lost = true;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(op);
        assertUnknown("job_failed", op);
        JsonObject job = sim.job("render:t:1");
        assertTrue(
                state(job).equals("unknown")
                        && job.get("outcome").getAsString().equals("unknown")
                        && job.get("reason").getAsString().equals("not_observed")
                        && job.get("next").getAsString().contains("never retry"),
                "a dispatched call without a native job is an unknown result, state unknown");
        assertTrue(sim.holds().isEmpty(), "a lost export does not quarantine");

        Sim bounce = new Sim();
        bounce.lost = true;
        op = bounce.start("tracks.bounce", bounce(A), 5000);
        bounce.drainUntil(op);
        assertTrue(
                assertUnknown("job_failed", op) != null
                        && bounce.holds().size() == 1
                        && bounce.holds().get(0).ackable,
                "a lost bounce quarantines bounces");
    }

    @Test
    void aLostBounceReleasedByAckAdmitsTheNextRender() throws IOException {
        Sim bounce = new Sim();
        bounce.lost = true;
        HostOperation op = bounce.start("tracks.bounce", bounce(A), 5000);
        bounce.drainUntil(op);
        assertEquals(
                "render:t:1",
                assertUnknown("job_failed", op).getAsJsonObject("job").get("id").getAsString(),
                "it names its job");
        bounce.fixture.services.holds.ack("render.quarantine");
        bounce.lost = false;
        bounce.job("render:t:1");
        assertTrue(bounce.holds().isEmpty(), "nothing is held after the ack");
        HostOperation export = bounce.start("export.audio", export(bounce.dir.toString(), "master"), 5000);
        bounce.drainUntil(export);
        assertOutcome("applied", export);
    }

    @Test
    void completedExportWithoutFilesFails() throws IOException {
        Sim sim = new Sim();
        sim.write = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(op);
        assertTrue(!assertRpcError("job_failed", op).unknown, "latch without files: nothing was written");
        JsonObject job = sim.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("not_applied")
                        && job.get("reason").getAsString().equals("job_failed"),
                "jobs.get reports the same evaluation");
        Sim garbage = new Sim();
        garbage.garbage = true;
        op = garbage.start("export.audio", export(garbage.dir.toString(), "master"), 5000);
        garbage.drainUntil(op);
        assertTrue(!assertRpcError("job_failed", op).unknown, "invalid staged output changed no target");
        job = garbage.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("not_applied")
                        && job.get("reason").getAsString().equals("job_failed"),
                "written but invalid output is not applied: only the staging folder was written");
        Sim kept = new Sim();
        kept.write = false;
        Files.write(kept.dir.resolve("Mix.wav"), new byte[] {1, 2});
        JsonObject p = export(kept.dir.toString(), "master");
        p.addProperty("overwrite", true);
        op = kept.start("export.audio", p, 5000);
        kept.drainUntil(op);
        assertTrue(!assertRpcError("job_failed", op).unknown, "a render that wrote nothing changed nothing");
        assertArrayEquals(
                new byte[] {1, 2}, Files.readAllBytes(kept.dir.resolve("Mix.wav")), "the existing target is untouched");
        assertEquals(Set.of("Mix.wav"), names(kept.dir), "and no staging folder is left");
    }

    @Test
    void aPartialRenderNeverReachesTheTargetPath() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 200);
        sim.drainUntil(op);
        assertRunning(op);
        Path staged = Path.of(sim.paths[0] + ".wav");
        byte[] whole = Files.readAllBytes(wav(sim.dir.resolve("whole.wav"), 1, 2, 48000, 24, 480));
        Files.delete(sim.dir.resolve("whole.wav"));
        Files.write(staged, java.util.Arrays.copyOf(whole, whole.length - 100));
        assertTrue(
                !Files.exists(sim.dir.resolve("Mix.wav")),
                "while Bitwig writes, the target path holds nothing; the partial file is in the hidden folder");
        sim.done = true;
        JsonObject job = sim.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("not_applied")
                        && job.getAsJsonArray("files")
                                .get(0)
                                .getAsJsonObject()
                                .get("problem")
                                .getAsString()
                                .equals("truncated_riff"),
                "a truncated file is reported as failed verification");
        JsonObject row = job.getAsJsonArray("files").get(0).getAsJsonObject();
        assertTrue(
                !row.get("exists").getAsBoolean()
                        && !row.has("bytes")
                        && !row.has("frames")
                        && row.getAsJsonObject("staged").get("bytes").getAsLong() > 0
                        && row.getAsJsonObject("staged").get("removed").getAsBoolean(),
                "the row describes the target (absent); the staged file is reported apart");
        assertEquals(Set.of(), names(sim.dir), "nothing reaches the target and the staging files are removed");
    }

    @Test
    void anUnwritableTargetFolderChangesNothingAndNamesTheLeftoverStaging() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 200);
        sim.drainUntil(op);
        assertRunning(op);
        sim.complete();
        // Windows ignores the read-only flag on directories, so the refusal is asserted only where it is enforced.
        if (!sim.dir.toFile().setWritable(false) || Files.isWritable(sim.dir)) return;
        try {
            JsonObject job = sim.job("render:t:1");
            assertTrue(
                    job.get("outcome").getAsString().equals("not_applied")
                            && job.get("reason").getAsString().equals("invalid_target")
                            && job.get("stagingLeft").getAsString().contains(RenderPlan.STAGING_PREFIX),
                    "nothing moved: not applied, and the leftover folder is named");
            JsonObject row = job.getAsJsonArray("files").get(0).getAsJsonObject();
            assertTrue(
                    !row.get("exists").getAsBoolean()
                            && !row.has("bytes")
                            && row.getAsJsonObject("staged").get("frames").getAsLong() > 0
                            && row.getAsJsonObject("staged").get("removed").getAsBoolean()
                            && row.get("problem").getAsString().startsWith("move_failed"),
                    "the target is absent; the staged file's facts and removal are reported apart");
        } finally {
            sim.dir.toFile().setWritable(true);
        }
    }

    @Test
    void aPartialMoveNamesTheTargetsThatChanged() throws IOException {
        Path dir = temp("bwa-render-partial");
        RenderPlan plan = RenderPlan.export(dir, "Stem", 2, List.of("wav"), true);
        plan.stage();
        wav(Path.of(plan.basePaths()[0] + ".wav"), 1, 2, 48000, 24, 100);
        wav(Path.of(plan.basePaths()[1] + ".wav"), 1, 2, 48000, 24, 100);
        Files.createDirectories(dir.resolve("Stem-02.wav").resolve("occupied"));
        RenderPlan.Settled settled = plan.settle(24, 0, true);
        assertTrue(!settled.verified && settled.reason == Reason.INVALID_TARGET, "the second move failed");
        assertEquals(List.of(dir.resolve("Stem-01.wav").toString()), settled.moved, "the first target changed");
        assertTrue(settled.rows.get(0).get("exists").getAsBoolean()
                && settled.rows.get(0).has("frames"));
        assertTrue(settled.rows.get(1).has("staged") && settled.stagingLeft == null);
    }

    @Test
    void anOverwriteReplacesTheOldFileOnlyWithACompleteOne() throws IOException {
        Sim sim = new Sim();
        Files.write(sim.dir.resolve("Mix.wav"), new byte[] {1, 2});
        JsonObject p = export(sim.dir.toString(), "master");
        p.addProperty("overwrite", true);
        HostOperation op = sim.start("export.audio", p, 5000);
        sim.drainUntil(op);
        assertOutcome("applied", op);
        assertTrue(Files.size(sim.dir.resolve("Mix.wav")) > 100, "the old file is replaced by the verified one");
    }

    @Test
    void thePositionIsReportedNotRestoredWhenItCannotBeConfirmed() throws IOException {
        Sim stuck = new Sim();
        stuck.seekHonored = false;
        HostOperation op = stuck.start("export.audio", export(stuck.dir.toString(), "master"), 5000);
        stuck.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        assertTrue(
                !result.get("positionRestored").getAsBoolean()
                        && result.get("positionReason").getAsString().contains("did not read back"),
                "a position that does not read back is reported, not claimed");
        Sim unobserved = new Sim();
        unobserved.head = null;
        op = unobserved.start("export.audio", export(unobserved.dir.toString(), "master"), 5000);
        unobserved.drainUntil(op);
        result = assertOutcome("applied", op);
        assertTrue(
                !result.get("positionRestored").getAsBoolean() && unobserved.seeks == 0,
                "an unobserved position is never written");
    }

    @Test
    void stagedFilesMoveOnlyWhenEveryOneVerifies() throws IOException {
        Path dir = temp("bwa-render-settle");
        RenderPlan plan = RenderPlan.export(dir, "Stem", 2, List.of("wav"), false);
        plan.stage();
        Path first = Path.of(plan.basePaths()[0] + ".wav"), second = Path.of(plan.basePaths()[1] + ".wav");
        wav(first, 1, 2, 48000, 24, 100);
        Files.write(second, new byte[64]);
        RenderPlan.Settled bad = plan.settle(24, 0, false);
        assertTrue(!bad.verified && bad.moved.isEmpty(), "one invalid file fails the export");
        assertEquals(Set.of(), names(dir), "no target written, the staging files and folder removed");
        assertEquals("not_riff_wav", bad.rows.get(1).get("problem").getAsString());
        assertEquals(
                dir.resolve("Stem-02.wav").toString(),
                bad.rows.get(1).get("file").getAsString());

        RenderPlan good = RenderPlan.export(dir, "Stem", 2, List.of("wav"), false);
        good.stage();
        wav(Path.of(good.basePaths()[0] + ".wav"), 1, 2, 48000, 24, 100);
        wav(Path.of(good.basePaths()[1] + ".wav"), 1, 2, 48000, 24, 100);
        RenderPlan.Settled moved = good.settle(24, 0, false);
        assertTrue(moved.verified, "all valid");
        assertEquals(Set.of("Stem-01.wav", "Stem-02.wav"), names(dir));
        assertTrue(moved.rows.get(0).get("valid").getAsBoolean());
    }

    @Test
    void aTargetThatAppearedMeanwhileIsNotReplacedWithoutOverwrite() throws IOException {
        Path dir = temp("bwa-render-race");
        RenderPlan plan = RenderPlan.export(dir, "Mix", 1, List.of("wav"), false);
        plan.stage();
        wav(Path.of(plan.basePaths()[0] + ".wav"), 1, 2, 48000, 24, 100);
        Files.write(dir.resolve("Mix.wav"), new byte[] {7});
        RenderPlan.Settled settled = plan.settle(24, 0, false);
        assertTrue(
                !settled.verified
                        && settled.rows.get(0).get("problem").getAsString().equals("target_exists"),
                "the late file is reported");
        assertEquals(Set.of("Mix.wav"), names(dir), "the late file is untouched and the staged file removed");
        RenderPlan unstaged = RenderPlan.export(dir, "Other", 1, List.of("wav"), false);
        unstaged.stage();
        unstaged.discard();
        assertEquals(Set.of("Mix.wav"), names(dir), "discarding an empty staging folder removes it");
    }

    private static Set<String> names(Path dir) throws IOException {
        try (var entries = Files.list(dir)) {
            return entries.map(path -> path.getFileName().toString()).collect(java.util.stream.Collectors.toSet());
        }
    }

    @Test
    void bounceIsVerifiedByArrangerReadback() throws IOException {
        Sim sim = new Sim();
        JsonObject tail = clip(32, 4, "Tail", "instrument");
        sim.clips.put(A, lanes(clip(0, 8, "Verse", "instrument"), tail));
        sim.fixture.tracks[0].child("trackType").emit("Instrument");
        sim.afterBounce = before -> {
            sim.fixture.tracks[0].child("trackType").emit("Hybrid");
            return lanes(clip(0, 16, "Bounce", "audio"), tail);
        };
        HostOperation op = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        assertTrue(sim.dispatches == 1 && sim.tap.equals("pre_fader"), "one bounce dispatch with the requested tap");
        JsonObject track = result.getAsJsonArray("tracks").get(0).getAsJsonObject();
        assertEquals(ref(A), track.get("track"), "the row names the track by its ref");
        assertEquals(
                Refs.arrangerClip(ref(A), 0, "Bounce"),
                track.get("clipRef"),
                "the new clip is named by its arranger ref");
        assertTrue(
                track.get("trackTypeBefore").getAsString().equals("Instrument")
                        && track.get("trackTypeAfter").getAsString().equals("Hybrid")
                        && track.has("warning"),
                "an instrument track turned Hybrid by the bounce is reported");
        assertTrue(
                result.get("nativeUndo").getAsBoolean()
                        && track.getAsJsonObject("clip")
                                .get("kind")
                                .getAsString()
                                .equals("audio")
                        && track.get("clipsBefore").getAsInt() == 2,
                "applied only with one new audio clip over the range");
        sim.clips.put(A, lanes(clip(64, 4, "Other", "instrument")));
        assertTrue(
                sim.job("render:t:1").get("outcome").getAsString().equals("unknown")
                        && sim.holds().isEmpty(),
                "re-reading a reported job reports, never quarantines");

        Sim partial = new Sim();
        JsonObject longClip = clip(-8, 40, "Long", "instrument");
        partial.clips.put(A, lanes(longClip));
        partial.afterBounce = before -> lanes(
                clip(-8, 8, "Long", "instrument"), clip(0, 16, "Long", "audio"), clip(16, 16, "Long", "instrument"));
        op = partial.start("tracks.bounce", bounce(A), 5000);
        partial.drainUntil(op);
        assertOutcome("applied", op);

        Sim again = new Sim();
        again.clips.put(A, lanes(clip(0, 16, "Bounce", "audio")));
        again.afterBounce = before -> lanes(clip(0, 16, "Bounce", "audio"));
        op = again.start("tracks.bounce", bounce(A), 5000);
        again.drainUntil(op);
        assertOutcome("applied", op);

        Sim none = new Sim();
        none.module.applyGraceNanos = 0;
        op = none.start("tracks.bounce", bounce(A), 5000);
        none.drainUntil(op);
        assertTrue(
                !assertRpcError("job_failed", op).unknown && none.holds().isEmpty(),
                "a finished job that changed nothing is an error");

        Sim slow = new Sim();
        op = slow.start("tracks.bounce", bounce(A), 200);
        slow.drainUntil(op);
        assertTrue(
                assertRunning(op)
                        .getAsJsonObject("job")
                        .getAsJsonObject("progress")
                        .get("phase")
                        .getAsString()
                        .equals("verifying"),
                "a finished bounce whose lane has not changed within the deadline is followed with jobs.get");
        JsonObject early = slow.job("render:t:1");
        assertTrue(
                state(early).equals("running")
                        && !early.has("outcome")
                        && early.getAsJsonObject("job")
                                .getAsJsonObject("progress")
                                .get("phase")
                                .getAsString()
                                .equals("verifying"),
                "jobs.get inside the apply grace keeps verifying instead of deciding");
        slow.fixture.tasks.advance(3_000_000_000L);
        JsonObject job = slow.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("not_applied")
                        && job.get("reason").getAsString().equals("job_failed")
                        && job.get("message").getAsString().contains("without changing any lane")
                        && slow.holds().isEmpty(),
                "jobs.get decides it once the grace passed: nothing changed");
    }

    @Test
    void aBounceWhoseLaneChangesAfterTheRequestReturnedIsAppliedByJobsGet() throws IOException {
        Sim slow = new Sim();
        HostOperation op = slow.start("tracks.bounce", bounce(A), 200);
        slow.drainUntil(op);
        assertRunning(op);
        assertTrue(state(slow.job("render:t:1")).equals("running"), "inside the grace the job is not decided");
        slow.clips.put(A, lanes(clip(0, 16, "Bounce", "audio")));
        JsonObject job = slow.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("applied")
                        && state(job).equals("completed")
                        && job.get("nativeUndo").getAsBoolean()
                        && job.getAsJsonArray("tracks").get(0).getAsJsonObject().has("trackTypeBefore"),
                "the late lane change is applied with the original call's bounce fields");
        assertTrue(slow.holds().isEmpty(), "an applied bounce holds nothing");
    }

    @Test
    void aGroupBouncedToANewTrackGetsItAfterTheTracksInsideTheGroup() throws IOException {
        Sim sim = new Sim();
        sim.fixture.tracks[0].child("trackType").emit("Group");
        parent(sim, 0, A);
        parent(sim, 1, A);
        sim.newTracks = List.of(C);
        sim.shift = 1;
        HostOperation op = sim.start("tracks.bounce", newTrack(A), 5000);
        sim.drainUntil(op);
        JsonObject track =
                assertOutcome("applied", op).getAsJsonArray("tracks").get(0).getAsJsonObject();
        assertEquals(Refs.track(C, "^Track 0"), track.get("newTrack"), "the track after the group's own tracks");

        // The new track below a track that reports itself as its own parent, as the master and groups do natively.
        Sim self = new Sim();
        parent(self, 1, B);
        parent(self, 2, B);
        self.newTracks = List.of(C);
        op = self.start("tracks.bounce", newTrack(A), 5000);
        self.drainUntil(op);
        assertOutcome("applied", op);
    }

    private static void parent(Sim sim, int slot, String id) {
        FakeHost parent = sim.fixture.tracks[slot].child("createParentTrack");
        parent.child("exists").data = true;
        parent.child("channelId").data = id;
    }

    @Test
    void aBounceToANewTrackIsVerifiedByTheTrackAfterTheSourceAndTheUnchangedSource() throws IOException {
        Sim sim = new Sim();
        JsonObject verse = clip(0, 8, "Verse", "instrument");
        sim.clips.put(A, lanes(verse));
        sim.fixture.tracks[0].child("trackType").emit("Instrument");
        sim.newTracks = List.of(C);
        HostOperation op = sim.start("tracks.bounce", newTrack(A), 5000);
        sim.drainUntil(op);
        JsonObject result = assertOutcome("applied", op);
        JsonObject track = result.getAsJsonArray("tracks").get(0).getAsJsonObject();
        assertTrue(!sim.inPlace && sim.dispatches == 1, "one dispatch, not in place");
        assertEquals(Refs.track(C, "^Track 0"), track.get("newTrack"), "the new track is named by its ref");
        assertEquals(
                Refs.arrangerClip(Refs.track(C, "^Track 0"), 0, "Bounce"),
                track.get("clipRef"),
                "the clip is on the new track");
        assertTrue(
                track.get("clipsBefore").getAsInt() == 1
                        && track.get("clipsAfter").getAsInt() == 1
                        && track.get("trackTypeAfter").getAsString().equals("Instrument")
                        && !track.has("warning"),
                "the source keeps its clip and its type");

        Sim two = new Sim();
        two.newTracks = List.of(C, D);
        op = two.start("tracks.bounce", newTrack(A, B), 5000);
        two.drainUntil(op);
        JsonArray rows = assertOutcome("applied", op).getAsJsonArray("tracks");
        assertTrue(
                rows.get(0).getAsJsonObject().get("newTrack").equals(Refs.track(C, "^Track 0"))
                        && rows.get(1).getAsJsonObject().get("newTrack").equals(Refs.track(D, "^Track 1"))
                        && rows.get(1)
                                .getAsJsonObject()
                                .get("trackTypeAfter")
                                .getAsString()
                                .equals("Audio"),
                "each source is read where the new tracks before it moved it");

        Sim slow = new Sim();
        slow.newTracks = List.of(C);
        slow.finish = false;
        op = slow.start("tracks.bounce", newTrack(A), 200);
        slow.drainUntil(op);
        assertRunning(op);
        slow.completeBounce();
        assertEquals(
                "applied",
                slow.job("render:t:1").get("outcome").getAsString(),
                "jobs.get verifies a late bounce against the track list read now");

        Sim none = new Sim();
        none.module.applyGraceNanos = 0;
        op = none.start("tracks.bounce", newTrack(A), 5000);
        none.drainUntil(op);
        assertTrue(
                !assertRpcError("job_failed", op).unknown && none.holds().isEmpty(),
                "no new track and an unchanged source is an error");

        Sim touched = new Sim();
        touched.newTracks = List.of(C);
        touched.afterBounce = before -> lanes(clip(0, 16, "Bounce", "audio"));
        op = touched.start("tracks.bounce", newTrack(A), 5000);
        touched.drainUntil(op);
        assertTrue(
                assertUnknown("readback_mismatch", op)
                                .get("message")
                                .getAsString()
                                .contains("source_lane_changed")
                        && touched.holds().size() == 1,
                "a changed source lane is unknown and holds bounces");

        Sim empty = new Sim();
        empty.newTracks = List.of(C);
        empty.newLane = lanes();
        op = empty.start("tracks.bounce", newTrack(A), 5000);
        empty.drainUntil(op);
        assertTrue(
                assertUnknown("readback_mismatch", op)
                        .get("message")
                        .getAsString()
                        .contains("new_track_lacks_one_audio_clip_at_range"),
                "a new track without the bounced clip is unknown");

        Sim elsewhere = new Sim();
        elsewhere.newTracks = List.of(C);
        elsewhere.shift = 1;
        op = elsewhere.start("tracks.bounce", newTrack(A), 5000);
        elsewhere.drainUntil(op);
        assertTrue(
                assertUnknown("readback_mismatch", op)
                        .get("message")
                        .getAsString()
                        .contains("no_new_track_after_source"),
                "a track added anywhere but right after the source is unknown");

        Sim other = new Sim();
        other.newTracks = List.of(C, D);
        other.extraTrack = "00000000-0000-0000-0000-000000000005";
        op = other.start("tracks.bounce", newTrack(A, B), 5000);
        other.drainUntil(op);
        assertTrue(
                assertUnknown("readback_mismatch", op)
                                .get("message")
                                .getAsString()
                                .contains("other_tracks_changed")
                        && other.holds().size() == 1,
                "new tracks right after every target plus a change elsewhere is unknown and holds bounces");

        Sim full = new Sim();
        for (int slot = 2; slot < HostLimits.TRACKS; slot++) full.fixture.addTrack(slot, "t" + slot, "Audio");
        op = full.start("tracks.bounce", newTrack(A), 5000);
        full.drainUntil(op);
        assertTrue(
                !assertRpcError("outside_window", op).unknown && full.dispatches == 0,
                "a new track the window could not show is refused before dispatch");
    }

    @Test
    void unverifiedBounceHoldsBouncesUntilAck() throws IOException {
        Sim sim = new Sim();
        sim.afterBounce = before -> lanes(clip(0, 8, "Half", "audio"));
        HostOperation op = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(op);
        assertTrue(
                assertUnknown("readback_mismatch", op)
                        .get("message")
                        .getAsString()
                        .contains("ack render.quarantine"),
                "a different lane is unknown and names the hold");
        assertTrue(
                sim.holds().size() == 1
                        && sim.holds().get(0).ackable
                        && sim.holds().get(0).id.equals("render.quarantine"),
                "the unknown bounce is an unresolved hold");
        HostOperation again = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(again);
        String next = assertRpcError("unresolved", again).next;
        assertTrue(
                next.contains("arranger.list") && next.contains("ack render.quarantine"),
                "the refusal says what to inspect and what to ack");
        HostOperation export = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(export);
        assertTrue(assertOutcome("applied", export) != null && sim.dispatches == 2, "exports stay available");
        sim.fixture.services.holds.ack("render.quarantine");
        sim.afterBounce = before -> lanes(clip(0, 16, "Bounce", "audio"));
        again = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(again);
        assertTrue(assertOutcome("applied", again) != null && sim.dispatches == 3, "ack lifts the hold");
    }

    @Test
    void aRenderTheTransportExpiredBeforeDispatchNeverStarts() throws IOException {
        Sim sim = new Sim();
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        assertTrue(((RpcServer.Expiring) op.result).expire(), "the deadline fired while the request still waited");
        sim.drainUntil(op);
        assertRpcError("deadline", op);
        assertTrue(sim.dispatches == 0 && sim.holds().isEmpty(), "nothing was dispatched or held");
        assertUnknown("not_observed", sim.jobsGet("render:t:1"));
    }

    @Test
    void ackGivesUpARunningJobWhoseRequestReturned() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 200);
        sim.drainUntil(op);
        assertRunning(op);
        sim.fixture.services.holds.ack("render.job");
        assertTrue(
                sim.holds().size() == 1
                        && sim.holds().get(0).id.equals("render.abandoned")
                        && !sim.holds().get(0).ackable,
                "ack released the job hold; the native render still shows as an abandoned one");
        assertTrue(
                sim.job("render:t:1").getAsJsonObject("job").get("acknowledged").getAsBoolean(),
                "jobs.get still reports it");
        assertTrue(
                assertRpcError("busy", () -> sim.fixture.services.holds.ack("render.abandoned"))
                        .next
                        .contains("extension restarts"),
                "the abandoned hold says when it clears");
        assertUnknown("not_observed", sim.jobsGet("render:other:1"));
        sim.finish = true;
        HostOperation next = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(next);
        assertTrue(sim.dispatches == 2, "the next render is admitted");
    }

    @Test
    void aBounceAckedWhileRunningMustStillBeVerifiedWhenItFinishes() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        sim.afterBounce = before -> lanes(clip(0, 16, "Bounce", "audio"));
        HostOperation op = sim.start("tracks.bounce", bounce(A), 200);
        sim.drainUntil(op);
        assertTrue(
                assertRunning(op).get("next").getAsString().contains("jobs.get render:t:1"),
                "the running handle names the job");
        sim.fixture.services.holds.ack("render.job");
        assertTrue(
                sim.holds().size() == 1 && sim.holds().get(0).id.equals("render.abandoned"),
                "the running bounce was given up");
        sim.completeBounce();
        assertTrue(
                sim.holds().size() == 1 && sim.holds().get(0).id.equals("render.finished"),
                "its late finish raises the finished hold");
        HostOperation again = sim.start("tracks.bounce", bounce(B), 5000);
        sim.drainUntil(again);
        assertRpcError("busy", again);
        assertTrue(sim.job("render:t:1").get("outcome").getAsString().equals("applied"), "jobs.get verifies it");
        assertTrue(sim.holds().isEmpty(), "verification clears the hold");
        sim.finish = true;
        again = sim.start("tracks.bounce", bounce(B), 5000);
        sim.drainUntil(again);
        assertOutcome("applied", again);
    }

    @Test
    void lateBounceMustBeVerifiedBeforeAnother() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        sim.afterBounce = before -> lanes(clip(0, 16, "Bounce", "audio"));
        HostOperation op = sim.start("tracks.bounce", bounce(A), 200);
        sim.drainUntil(op);
        assertTrue(
                assertRunning(op).getAsJsonObject("job").get("id").getAsString().equals("render:t:1"),
                "bounce without latch by the deadline returns its job");
        JsonObject running = sim.job("render:t:1");
        assertTrue(
                running.getAsJsonObject("job").get("method").getAsString().equals("tracks.bounce")
                        && state(running).equals("running"),
                "jobs.get reports the new method name while the job runs");
        sim.completeBounce();
        assertTrue(
                sim.holds().size() == 1
                        && sim.holds().get(0).ackable
                        && sim.holds().get(0).description.contains("jobs.get render:t:1"),
                "a finished but unverified bounce is held until jobs.get or ack");
        HostOperation again = sim.start("tracks.bounce", bounce(B), 5000);
        sim.drainUntil(again);
        assertTrue(assertRpcError("busy", again).next.contains("jobs.get render:t:1"), "verify first");
        HostOperation export = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(export);
        assertRpcError("busy", export);
        assertTrue(
                sim.job("render:t:1").get("outcome").getAsString().equals("applied")
                        && sim.holds().isEmpty(),
                "jobs.get verifies and clears it");
        sim.finish = true;
        again = sim.start("tracks.bounce", bounce(B), 5000);
        sim.drainUntil(again);
        assertTrue(
                assertOutcome("applied", again) != null && sim.dispatches == 2,
                "the next bounce runs after verification");

        Sim wrong = new Sim();
        wrong.finish = false;
        wrong.afterBounce = before -> lanes(clip(0, 8, "Half", "audio"));
        op = wrong.start("tracks.bounce", bounce(A), 200);
        wrong.drainUntil(op);
        wrong.completeBounce();
        JsonObject job = wrong.job("render:t:1");
        assertTrue(
                job.get("outcome").getAsString().equals("unknown")
                        && job.get("reason").getAsString().equals("readback_mismatch")
                        && wrong.holds().size() == 1
                        && wrong.holds().get(0).id.equals("render.quarantine"),
                "a late bounce's first verification decides the quarantine");
    }

    @Test
    void unretrievedCompletedExportBlocksNextRenderUntilJobsGetOrAck() throws IOException {
        Sim sim = new Sim();
        sim.finish = false;
        HostOperation op = sim.start("export.audio", export(sim.dir.toString(), "master"), 200);
        sim.drainUntil(op);
        assertRunning(op);
        sim.complete();
        assertTrue(sim.holds().size() == 1
                && sim.holds().get(0).id.equals("render.finished")
                && sim.holds().get(0).ackable
                && sim.holds().get(0).description.contains("jobs.get render:t:1"));
        HostOperation second = sim.start("export.audio", export(sim.dir.toString(), "master"), 5000);
        sim.drainUntil(second);
        assertTrue(assertRpcError("busy", second).next.contains("jobs.get render:t:1"));
        HostOperation bounce = sim.start("tracks.bounce", bounce(A), 5000);
        sim.drainUntil(bounce);
        assertTrue(assertRpcError("busy", bounce).next.contains("jobs.get render:t:1"));
        assertEquals(1, sim.dispatches);
        JsonObject delivered = sim.job("render:t:1");
        assertEquals("applied", delivered.get("outcome").getAsString());
        assertEquals(Set.of("Mix.wav"), names(sim.dir));
        assertTrue(sim.holds().isEmpty());
        sim.finish = true;
        JsonObject overwrite = export(sim.dir.toString(), "master");
        overwrite.addProperty("overwrite", true);
        HostOperation next = sim.start("export.audio", overwrite, 5000);
        sim.drainUntil(next);
        assertOutcome("applied", next);
        assertEquals(2, sim.dispatches);

        Sim acked = new Sim();
        acked.finish = false;
        HostOperation timedOut = acked.start("export.audio", export(acked.dir.toString(), "master"), 200);
        acked.drainUntil(timedOut);
        assertRunning(timedOut);
        acked.complete();
        Path staging = Path.of(acked.paths[0]).getParent();
        assertTrue(Files.isDirectory(staging));
        acked.fixture.services.holds.ack("render.finished");
        assertTrue(acked.holds().isEmpty());
        acked.finish = true;
        HostOperation replacement = acked.start("export.audio", export(acked.dir.toString(), "master"), 5000);
        acked.drainUntil(replacement);
        assertOutcome("applied", replacement);
        assertFalse(Files.exists(staging));
        assertEquals(Set.of("Mix.wav"), names(acked.dir));
        assertEquals(2, acked.dispatches);
    }

    /** Simulated native side: a job that writes its files or replaces lanes, and completes when told. */
    private static final class Sim {
        final HostFixture fixture = new HostFixture();
        final Deque<Runnable> document = new ArrayDeque<>();
        final Path dir;
        final RenderModule module;
        final JobsModule jobs;
        /** Lane per track; the JsonObject instances stand in for native clip objects (identity). */
        final Map<String, List<JsonObject>> clips = new HashMap<>();

        /** What a bounce leaves in each bounced lane; null: in place empties it, to a new track leaves it. */
        java.util.function.Function<List<JsonObject>, List<JsonObject>> afterBounce;

        boolean finish = true, write = true, garbage, deleteOld, done, lost, codecs = true, probe;
        JsonObject dispatching;
        Boolean launcherContent = false;
        Boolean launcherPlaying = false, launcherStopped = false;
        boolean launcherScenesComplete = true;

        /** The simulated play position: a render leaves it at the range start; seek moves it when it is honored. */
        Double head = 8.0;

        boolean seekHonored = true;
        int seeks;
        Reason refusal;
        String tap;
        boolean inPlace;
        int dispatches;
        List<Object> sources;
        String[] paths;
        RenderModule.Export options;
        List<String> bounced;

        /**
         * Bounce to new tracks, as observed natively: one audio track per source, inserted right after it (shift moves it
         * further down), named "^" + the source's name, holding one audio clip over the range; null ids add none.
         * extraTrack, when set, is one more track appended to the list by something else.
         */
        List<String> newTracks = new ArrayList<>();

        String extraTrack;

        int shift;
        List<JsonObject> newLane = lanes(clip(0, 16, "Bounce", "audio"));

        void completeBounce() {
            if (inPlace || afterBounce != null)
                for (String id : bounced)
                    clips.put(
                            id,
                            afterBounce == null
                                    ? new ArrayList<>()
                                    : afterBounce.apply(clips.getOrDefault(id, new ArrayList<>())));
            if (!inPlace) {
                List<String[]> list = new ArrayList<>();
                int count = (Integer) fixture.bank.child("itemCount").data;
                for (int slot = 0; slot < count; slot++)
                    list.add(new String[] {
                        (String) fixture.tracks[slot].child("channelId").data,
                        (String) fixture.tracks[slot].child("name").data
                    });
                for (int k = 0; k < Math.min(bounced.size(), newTracks.size()); k++) {
                    int at = 0;
                    while (!list.get(at)[0].equals(bounced.get(k))) at++;
                    list.add(
                            Math.min(at + 1 + shift, list.size()),
                            new String[] {newTracks.get(k), "^" + list.get(at)[1]});
                    clips.put(newTracks.get(k), newLane);
                }
                if (extraTrack != null) list.add(new String[] {extraTrack, "Other"});
                for (int slot = 0; slot < list.size(); slot++) {
                    fixture.tracks[slot].child("exists").emit(true);
                    fixture.tracks[slot].child("channelId").emit(list.get(slot)[0]);
                    fixture.tracks[slot].child("name").emit(list.get(slot)[1]);
                }
                fixture.bank.child("itemCount").emit(list.size());
            }
            done = true;
        }

        Sim() throws IOException {
            dir = temp("bwa-render-sim");
            module = fixture.services.render(
                    new RenderModule.Access() {
                        public void execute(Runnable work) {
                            document.add(work);
                        }

                        public void provenance(JsonObject out) {
                            out.addProperty("nativeVersion", "simulated");
                        }

                        public RenderModule.Handle export(
                                Object project,
                                List<Object> s,
                                List<String> ids,
                                String[] basePaths,
                                RenderModule.Export o,
                                Runnable check,
                                Runnable before) {
                            check.run();
                            if (refusal != null) throw Errors.notApplied(refusal, "simulated refusal");
                            before.run();
                            dispatches++;
                            if (probe) dispatching = job("render:t:1");
                            if (lost) throw Errors.unknown(Reason.JOB_FAILED, "simulated: no job registered");
                            sources = s;
                            paths = basePaths;
                            options = o;
                            done = false;
                            if (finish) complete();
                            return () -> done;
                        }

                        public RenderModule.Handle bounce(
                                Object project,
                                List<Object> tracks,
                                List<String> ids,
                                double start,
                                double end,
                                String t,
                                boolean place,
                                Runnable check,
                                Runnable before) {
                            check.run();
                            before.run();
                            dispatches++;
                            if (lost) throw Errors.unknown(Reason.JOB_FAILED, "simulated: no job registered");
                            tap = t;
                            inPlace = place;
                            done = false;
                            bounced = ids;
                            if (finish) completeBounce();
                            return () -> done;
                        }

                        public RenderModule.Clips clips(Object track, String id, Runnable check) {
                            check.run();
                            List<JsonObject> lane = new ArrayList<>(clips.getOrDefault(id, new ArrayList<>()));
                            JsonArray rows = new JsonArray();
                            for (JsonObject c : lane) rows.add(c.deepCopy());
                            return new RenderModule.Clips(new ArrayList<>(lane), rows);
                        }
                    },
                    new RenderModule.LauncherContent() {
                        public Boolean hasContent(int slot) {
                            return launcherContent;
                        }

                        public Boolean playing(int slot) {
                            return launcherPlaying;
                        }

                        public Boolean stopped(int slot) {
                            return launcherStopped;
                        }

                        public boolean scenesComplete() {
                            return launcherScenesComplete;
                        }
                    },
                    new RenderModule.Playhead() {
                        public Double beats() {
                            return head;
                        }

                        public void seek(double beats) {
                            seeks++;
                            if (seekHonored) head = beats;
                        }
                    });
            jobs = new JobsModule(module);
        }

        void complete() {
            try {
                for (String type : options.fileTypes) {
                    if (deleteOld) for (String base : paths) Files.deleteIfExists(Path.of(base + "." + type));
                    if (write)
                        for (String base : paths) {
                            Path file = Path.of(base + "." + type);
                            if (garbage || !codecs && !type.equals("wav")) Files.write(file, new byte[64]);
                            else if (type.equals("mp3")) mp3(file, true);
                            else if (type.equals("ogg")) ogg(file, "\u0001vorbis");
                            else if (type.equals("opus")) ogg(file, "OpusHead");
                            else
                                wav(
                                        file,
                                        options.bitDepth == 32 ? 3 : 1,
                                        2,
                                        options.sampleRate == 0 ? 48000 : options.sampleRate,
                                        options.bitDepth,
                                        480);
                        }
                }
            } catch (IOException error) {
                throw new AssertionError(error);
            }
            head = options.start;
            done = true;
        }

        HostOperation start(String method, JsonObject p, long timeoutMs) {
            return fixture.submit(module, method, p, fixture.tasks.after(timeoutMs));
        }

        HostOperation jobsGet(String id) {
            JsonObject p = new JsonObject();
            p.addProperty("id", id);
            HostOperation op = fixture.submit(jobs, "jobs.get", p, fixture.tasks.after(5000));
            drainUntil(op);
            return op;
        }

        JsonObject job(String id) {
            return jobsGet(id).result.join();
        }

        List<Holds.View> holds() {
            return fixture.services.holds.list();
        }

        void drainUntil(HostOperation op) {
            long spins = 0;
            while (!op.result.isDone() && spins++ < 100000000) {
                if (!document.isEmpty()) document.removeFirst().run();
                else if (!fixture.tasks.isEmpty()) fixture.next();
            }
        }
    }

    private static String state(JsonObject result) {
        return result.getAsJsonObject("job").get("state").getAsString();
    }

    private static JsonObject export(String dir, String... sources) {
        JsonObject p = new JsonObject();
        JsonArray list = new JsonArray();
        for (String source : sources) list.add(source.equals("master") ? new JsonPrimitive(source) : ref(source));
        p.add("sources", list);
        p.addProperty("directory", dir);
        p.addProperty("baseName", "Mix");
        p.addProperty("start", 0);
        p.addProperty("end", 16);
        p.addProperty("fileType", "wav");
        return p;
    }

    private static JsonObject bounce(String... ids) {
        JsonObject p = new JsonObject();
        JsonArray list = new JsonArray();
        for (String id : ids) list.add(ref(id));
        p.add("targets", list);
        p.addProperty("inPlace", true);
        p.addProperty("start", 0);
        p.addProperty("end", 16);
        p.addProperty("tap", "pre_fader");
        return p;
    }

    private static JsonObject newTrack(String... ids) {
        JsonObject p = bounce(ids);
        p.addProperty("inPlace", false);
        return p;
    }

    private static JsonObject ref(String id) {
        return Refs.track(id, id.equals(A) ? "Track 0" : "Track 1");
    }

    private static JsonObject clip(double start, double length, String name, String kind) {
        JsonObject c = new JsonObject();
        c.addProperty("start", start);
        c.addProperty("length", length);
        c.addProperty("end", start + length);
        c.addProperty("name", name);
        c.addProperty("kind", kind);
        return c;
    }

    private static List<JsonObject> lanes(JsonObject... clips) {
        return new ArrayList<>(List.of(clips));
    }

    static Path wav(Path file, int format, int channels, int rate, int bits, int frames) throws IOException {
        int block = channels * bits / 8, data = frames * block;
        ByteBuffer b = ByteBuffer.allocate(44 + data).order(ByteOrder.LITTLE_ENDIAN);
        b.put("RIFF".getBytes())
                .putInt(36 + data)
                .put("WAVE".getBytes())
                .put("fmt ".getBytes())
                .putInt(16)
                .putShort((short) format)
                .putShort((short) channels)
                .putInt(rate)
                .putInt(rate * block)
                .putShort((short) block)
                .putShort((short) bits)
                .put("data".getBytes())
                .putInt(data);
        return Files.write(file, b.array());
    }

    static Path flac(Path file, int rate, int channels, int bits, long frames) throws IOException {
        ByteBuffer b = ByteBuffer.allocate(4 + 4 + 34 + 16);
        b.put("fLaC".getBytes()).put((byte) 0x80).put((byte) 0).put((byte) 0).put((byte) 34);
        b.putShort((short) 4096).putShort((short) 4096).put(new byte[6]);
        b.putLong(((long) rate << 44) | ((long) (channels - 1) << 41) | ((long) (bits - 1) << 36) | frames);
        b.put(new byte[16]);
        return Files.write(file, b.array());
    }

    private static Path temp(String prefix) throws IOException {
        Path tree = Files.createTempDirectory(prefix);
        temporary.add(tree);
        return tree;
    }

    private static void delete(Path tree) throws IOException {
        try (var walk = Files.walk(tree)) {
            for (Path path : (Iterable<Path>) walk.sorted(Comparator.reverseOrder())::iterator)
                Files.deleteIfExists(path);
        }
    }

    private static void valid(String method, JsonObject params) {
        RenderModule.validateParams(method, HostBridge.checkSchema(HostFixture.SPECS, method, params));
    }

    private static void invalid(String method, JsonObject params) {
        assertRpcError("invalid_params", () -> valid(method, params));
    }
}
