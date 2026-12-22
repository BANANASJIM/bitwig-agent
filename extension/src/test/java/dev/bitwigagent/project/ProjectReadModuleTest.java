package dev.bitwigagent.project;

import static org.junit.jupiter.api.Assertions.*;

import com.bitwig.extension.controller.api.ControllerHost;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.bitwigagent.FakeHost;
import dev.bitwigagent.ScheduledTasks;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Scheduler;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CompletableFuture;
import java.util.function.Consumer;
import org.junit.jupiter.api.Test;

/** project.read over scripted reads on virtual time: what is read, in which order, and what an unreadable read says. */
public final class ProjectReadModuleTest {
    private static JsonObject json(String text) {
        return JsonParser.parseString(text).getAsJsonObject();
    }

    private static JsonObject ref(String id) {
        return json("{\"kind\":\"track\",\"id\":\"" + id + "\",\"name\":\"" + id + "\"}");
    }

    private static JsonObject row(String id, boolean mute) {
        JsonObject row = json("{\"name\":\"" + id + "\",\"type\":\"Instrument\"}");
        row.add("ref", ref(id));
        row.addProperty("mute", mute);
        return row;
    }

    private static JsonObject clip(String track, double start, String kind) {
        JsonObject clip = json("{\"start\":" + start + ",\"kind\":\"" + kind + "\"}");
        clip.add("ref", json("{\"kind\":\"clip\",\"start\":" + start + ",\"name\":\"c\"}"));
        clip.getAsJsonObject("ref").add("track", ref(track));
        return clip;
    }

    private final ScheduledTasks tasks = new ScheduledTasks();
    private final Scheduler scheduler;
    private final List<String> calls = new ArrayList<>();
    private final Map<String, JsonObject> answers = new HashMap<>();
    private final Map<String, Integer> running = new HashMap<>(), widest = new HashMap<>();
    private final ProjectReadModule module;
    private JsonArray rows = new JsonArray(), clips = new JsonArray();
    private final List<List<JsonObject>> noteBatches = new ArrayList<>();
    private RuntimeException notesRefused;
    private String hang;

    public ProjectReadModuleTest() {
        FakeHost host = new FakeHost("host");
        host.on("scheduleTask", args -> {
            tasks.schedule((Runnable) args[0], ((Number) args[1]).longValue());
            return null;
        });
        scheduler = new Scheduler(host.proxy(ControllerHost.class), tasks::now);
        module = new ProjectReadModule(scheduler, this::read, this::notes);
    }

    private static String family(String method) {
        return method.startsWith("automation.")
                ? "automation"
                : method.endsWith("sidechain.get") || method.equals("tracks.routing.get") ? "routing" : method;
    }

    /** Answers on a later task, so reads of one family overlap unless the module queues them. */
    private CompletableFuture<JsonObject> read(HostOperation parent, String method, JsonObject params) {
        String key = method
                + (params.has("target")
                        ? " " + params.get("target").getAsJsonObject().get("id").getAsString()
                        : "");
        calls.add(key);
        CompletableFuture<JsonObject> future = new CompletableFuture<>();
        String family = family(method);
        int now = running.merge(family, 1, Integer::sum);
        widest.merge(family, now, Math::max);
        if (key.equals(hang)) return future;
        tasks.add(() -> {
            running.merge(family, -1, Integer::sum);
            JsonObject answer = answers.get(key);
            if (answer != null && answer.has("error")) {
                future.completeExceptionally(Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "no binding"));
                return;
            }
            future.complete(
                    answer != null
                            ? answer
                            : method.equals("tracks.list")
                                    ? tracks()
                                    : method.equals("arranger.list")
                                            ? arranger()
                                            : method.equals("devices.list")
                                                    ? json("{\"devices\":[]}")
                                                    : new JsonObject());
        });
        return future;
    }

    private JsonObject tracks() {
        JsonObject out = new JsonObject();
        out.add("tracks", rows);
        return out;
    }

    private JsonObject arranger() {
        JsonObject out = new JsonObject();
        out.add("clips", clips);
        return out;
    }

    private void notes(HostOperation parent, List<JsonObject> targets, Consumer<List<JsonObject>> done) {
        if (notesRefused != null) throw notesRefused;
        noteBatches.add(targets);
        List<JsonObject> out = new ArrayList<>();
        for (JsonObject target : targets) {
            JsonObject entry = new JsonObject();
            String track = target.getAsJsonObject("track").get("id").getAsString();
            JsonObject result = json("{\"notes\":[]}");
            if (!track.equals("silent")) result.getAsJsonArray("notes").add(new JsonObject());
            entry.add("result", result);
            out.add(entry);
        }
        tasks.add(() -> done.accept(out));
    }

    private JsonObject run(String params) {
        JsonObject p = json(params);
        if (!p.has("limit")) p.addProperty("limit", 50);
        HostOperation op = new HostOperation(tasks.after(60_000));
        scheduler.schedule(op, () -> module.dispatch(op, "project.read", p), 0);
        while (!tasks.isEmpty() && !op.result.isDone()) tasks.take().run();
        assertTrue(op.result.isDone());
        return op.result.join();
    }

    private void world(JsonObject... trackRows) {
        rows = new JsonArray();
        for (JsonObject r : trackRows) rows.add(r);
        clips = new JsonArray();
    }

    private List<String> methods(JsonObject out) {
        List<String> names = new ArrayList<>();
        for (JsonElement e : out.getAsJsonArray("reads")) {
            JsonObject entry = e.getAsJsonObject();
            String target =
                    entry.has("target") && entry.getAsJsonObject("target").has("id")
                            ? " " + entry.getAsJsonObject("target").get("id").getAsString()
                            : "";
            names.add(entry.get("method").getAsString() + target);
        }
        return names;
    }

    @Test
    void readsTheArrangementNotesOfSoundingTracksAndTheTransportLanes() {
        world(row("lead", false), row("pad", true), row("silent", false));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("lead", 4, "audio"));
        clips.add(clip("pad", 0, "instrument"));
        clips.add(clip("silent", 0, "instrument"));
        JsonObject out = run("{}");
        assertEquals(
                List.of(
                        "tracks.list",
                        "arranger.list",
                        "automation.points.get tempo",
                        "automation.points.get timeSignature",
                        "notes.get",
                        "notes.get",
                        "devices.list lead"),
                methods(out));
        assertEquals(1, noteBatches.size(), "the notes of every clip are one job");
        assertEquals(2, noteBatches.get(0).size(), "the audio clip and the muted track are left out");
        assertFalse(out.has("truncated"));
    }

    @Test
    void mutedTracksAreReadWhenAsked() {
        world(row("pad", true));
        clips.add(clip("pad", 0, "instrument"));
        run("{\"includeMuted\":true}");
        assertEquals(1, noteBatches.get(0).size());
    }

    @Test
    void everyIncludedReadRunsAndLanesWithoutATargetAreSkipped() {
        world(row("lead", false));
        JsonObject devices = json("{\"devices\":[{\"ref\":{\"id\":\"eq\"}},{\"ref\":{\"id\":\"comp\"}}]}");
        answers.put("devices.list lead", devices);
        answers.put(
                "automation.lanes.list lead",
                json("{\"lanes\":[{\"target\":{\"id\":\"volume\"}},{\"target\":null},{\"name\":\"x\"}]}"));
        JsonObject out = run("{\"include\":[\"mixer\",\"devices\",\"automation\"]}");
        assertEquals(
                List.of(
                        "tracks.list",
                        "arranger.list",
                        "automation.points.get tempo",
                        "automation.points.get timeSignature",
                        "tracks.get lead",
                        "devices.list lead",
                        "tracks.routing.get lead",
                        "automation.lanes.list lead",
                        "modulators.list eq",
                        "devices.sidechain.get eq",
                        "modulators.list comp",
                        "devices.sidechain.get comp",
                        "automation.points.get volume"),
                methods(out));
        assertEquals(1, widest.get("routing"), "one native routing read at a time");
        assertEquals(1, widest.get("automation"), "one native automation read at a time");
    }

    @Test
    void anUnreadableReadIsAnErrorEntryAndTheRestStillRun() {
        world(row("lead", false));
        answers.put("tracks.get lead", json("{\"error\":true}"));
        JsonObject out = run("{\"include\":[\"mixer\"]}");
        JsonObject failed = out.getAsJsonArray("reads").get(4).getAsJsonObject();
        assertEquals("tracks.get", failed.get("method").getAsString());
        assertEquals(
                "native_unavailable",
                failed.getAsJsonObject("error").get("reason").getAsString());
        assertFalse(failed.has("result"));
    }

    @Test
    void aRefusedNoteJobMakesEveryClipNotesAnError() {
        world(row("lead", false));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("lead", 4, "instrument"));
        notesRefused = Errors.notApplied(Reason.BUSY, "Another native arranger operation is pending.");
        JsonObject out = run("{}");
        int errors = 0;
        for (JsonElement e : out.getAsJsonArray("reads")) {
            JsonObject entry = e.getAsJsonObject();
            if (entry.get("method").getAsString().equals("notes.get")) {
                assertEquals(
                        "busy", entry.getAsJsonObject("error").get("reason").getAsString());
                errors++;
            }
        }
        assertEquals(2, errors);
        assertFalse(methods(out).contains("devices.list lead"), "no notes were read");
    }

    @Test
    void aPageCoversLimitRowsAndNamesTheNextOffset() {
        world(row("a", false), row("b", false), row("c", false));
        clips.add(clip("b", 0, "instrument"));
        JsonObject first = run("{\"limit\":2,\"include\":[\"mixer\"]}");
        assertEquals(
                List.of(
                        "tracks.list",
                        "arranger.list",
                        "automation.points.get tempo",
                        "automation.points.get timeSignature",
                        "tracks.get a",
                        "tracks.get b",
                        "notes.get",
                        "devices.list b"),
                methods(first));
        assertEquals(json("{\"shown\":2,\"total\":3,\"nextOffset\":2}"), first.getAsJsonObject("truncated"));
        JsonObject last = run("{\"limit\":2,\"offset\":2,\"include\":[\"mixer\"]}");
        assertEquals(List.of("tracks.list", "arranger.list", "tracks.get c"), methods(last));
        assertFalse(last.has("truncated"));
    }

    @Test
    void readsPastTheDeadlineAreErrorEntries() {
        world(row("lead", false));
        HostOperation op = new HostOperation(tasks.after(1000));
        JsonObject p = json("{\"limit\":50,\"include\":[\"mixer\"]}");
        scheduler.schedule(op, () -> module.dispatch(op, "project.read", p), 0);
        tasks.take().run();
        tasks.advance(2_000_000_000L);
        while (!tasks.isEmpty() && !op.result.isDone()) tasks.take().run();
        JsonObject out = op.result.join();
        JsonObject late = out.getAsJsonArray("reads").get(1).getAsJsonObject();
        assertEquals("deadline", late.getAsJsonObject("error").get("reason").getAsString());
    }

    @Test
    void aReadStillRunningAtTheDeadlineIsADeadlineEntryAndTheRestIsReturned() {
        world(row("lead", false));
        answers.put("tracks.get lead", json("{\"hang\":true}"));
        hang = "tracks.get lead";
        HostOperation op = new HostOperation(tasks.after(1000));
        JsonObject p = json("{\"limit\":50,\"include\":[\"mixer\"]}");
        scheduler.schedule(op, () -> module.dispatch(op, "project.read", p), 0);
        while (!calls.contains("tracks.get lead")) tasks.take().run();
        tasks.advance(5_000_000_000L); // a stalled controller: the request is past its deadline when the watchdog runs
        while (!tasks.isEmpty() && !op.result.isDone()) tasks.take().run();
        JsonObject out = op.result.join();
        assertTrue(out.getAsJsonArray("reads").get(0).getAsJsonObject().has("result"), "what was read is kept");
        JsonObject hung = out.getAsJsonArray("reads").get(4).getAsJsonObject();
        assertEquals("tracks.get", hung.get("method").getAsString());
        assertEquals("deadline", hung.getAsJsonObject("error").get("reason").getAsString());
    }

    @Test
    void resultsPastTheResponseBudgetAreErrorEntriesNamingTheDirectRead() {
        world(row("lead", false));
        JsonObject big = new JsonObject();
        big.addProperty("text", "x".repeat(ProjectReadModule.BUDGET));
        answers.put("tracks.get lead", big);
        JsonObject out = run("{\"include\":[\"mixer\"]}");
        JsonObject left = out.getAsJsonArray("reads").get(4).getAsJsonObject();
        assertEquals(
                "limit_reached", left.getAsJsonObject("error").get("reason").getAsString());
        assertTrue(left.getAsJsonObject("error").get("next").getAsString().contains("tracks.get"));
        assertTrue(out.getAsJsonArray("reads").get(0).getAsJsonObject().has("result"), "smaller reads stay");
    }

    @Test
    void theBudgetCountsUtf8BytesNotCharacters() {
        world(row("lead", false));
        JsonObject wide = new JsonObject();
        wide.addProperty("text", "\u6f22".repeat(ProjectReadModule.BUDGET / 3 + 100));
        answers.put("tracks.get lead", wide);
        JsonObject out = run("{\"include\":[\"mixer\"]}");
        assertEquals(
                "limit_reached",
                out.getAsJsonArray("reads")
                        .get(4)
                        .getAsJsonObject()
                        .getAsJsonObject("error")
                        .get("reason")
                        .getAsString());
    }

    @Test
    void coverageCountsSkippedMutedPagedOutAndUnsupportedClipsAndIsIncomplete() {
        world(row("lead", false), row("pad", true), row("later", false));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("lead", 4, "audio"));
        clips.add(clip("pad", 0, "instrument"));
        clips.add(clip("later", 0, "instrument"));
        JsonObject coverage = run("{\"limit\":2}").getAsJsonObject("coverage");
        assertFalse(coverage.get("complete").getAsBoolean());
        assertEquals(json("{\"offset\":2}"), coverage.getAsJsonObject("next"));
        JsonObject domains = coverage.getAsJsonObject("domains");
        assertEquals(json("{\"total\":3,\"read\":2,\"skipped\":{\"paged_out\":1}}"), domains.get("tracks"));
        assertEquals(json("{\"total\":4,\"read\":4}"), domains.get("clips"));
        assertEquals(json("{\"total\":3,\"read\":1,\"skipped\":{\"muted\":1,\"paged_out\":1}}"), domains.get("notes"));
    }

    @Test
    void pagedOutCountsOnlyWhatLiesAfterThePage() {
        world(row("first", false), row("middle", false), row("last", false));
        clips.add(clip("first", 0, "instrument"));
        clips.add(clip("middle", 0, "instrument"));
        clips.add(clip("last", 0, "instrument"));
        JsonObject domains =
                run("{\"offset\":1,\"limit\":1}").getAsJsonObject("coverage").getAsJsonObject("domains");
        assertEquals(json("{\"total\":3,\"read\":1,\"skipped\":{\"paged_out\":1}}"), domains.get("tracks"));
        assertEquals(json("{\"total\":2,\"read\":1,\"skipped\":{\"paged_out\":1}}"), domains.get("notes"));
    }

    @Test
    void theLastPageIsCompleteWhenNothingElseWasSkipped() {
        world(row("first", false), row("middle", false), row("last", false));
        clips.add(clip("first", 0, "instrument"));
        clips.add(clip("last", 0, "instrument"));
        JsonObject coverage = run("{\"offset\":2,\"limit\":1}").getAsJsonObject("coverage");
        assertTrue(coverage.get("complete").getAsBoolean());
        assertFalse(coverage.has("next"));
        assertEquals(
                json("{\"total\":3,\"read\":1}"),
                coverage.getAsJsonObject("domains").get("tracks"));
    }

    @Test
    void devicesOfAMutedTrackAreCountedAsSkipped() {
        world(row("lead", false), row("pad", true));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("pad", 0, "instrument"));
        JsonObject coverage = run("{}").getAsJsonObject("coverage");
        assertFalse(coverage.get("complete").getAsBoolean());
        assertEquals(
                json("{\"total\":2,\"read\":1,\"skipped\":{\"muted\":1}}"),
                coverage.getAsJsonObject("domains").get("devices"));
    }

    @Test
    void coverageIsCompleteWhenEverythingWasRead() {
        world(row("lead", false));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("lead", 4, "audio"));
        JsonObject coverage = run("{}").getAsJsonObject("coverage");
        assertTrue(coverage.get("complete").getAsBoolean());
        assertFalse(coverage.has("next"));
        assertEquals(
                json("{\"total\":1,\"read\":1}"),
                coverage.getAsJsonObject("domains").get("notes"));
    }

    @Test
    void coverageNamesFailedReadsByErrorCode() {
        world(row("lead", false));
        answers.put("tracks.get lead", json("{\"error\":true}"));
        JsonObject coverage = run("{\"include\":[\"mixer\"]}").getAsJsonObject("coverage");
        assertFalse(coverage.get("complete").getAsBoolean());
        JsonObject mixer = coverage.getAsJsonObject("domains").getAsJsonObject("mixer");
        assertEquals(1, mixer.get("total").getAsInt());
        assertEquals(0, mixer.get("read").getAsInt());
        assertEquals(
                1,
                mixer.getAsJsonObject("failed").entrySet().stream()
                        .findFirst()
                        .get()
                        .getValue()
                        .getAsInt());
    }

    @Test
    void coverageCountsEveryClipNotesFailedWhenTheNoteJobIsRefused() {
        world(row("lead", false));
        clips.add(clip("lead", 0, "instrument"));
        clips.add(clip("lead", 4, "instrument"));
        notesRefused = Errors.notApplied(Reason.BUSY, "Another native arranger operation is pending.");
        JsonObject notes =
                run("{}").getAsJsonObject("coverage").getAsJsonObject("domains").getAsJsonObject("notes");
        assertEquals(2, notes.get("total").getAsInt());
        assertEquals(0, notes.get("read").getAsInt());
        assertEquals(
                2,
                notes.getAsJsonObject("failed")
                        .entrySet()
                        .iterator()
                        .next()
                        .getValue()
                        .getAsInt());
    }

    private static JsonObject device(String id, String track) {
        JsonObject ref = json("{\"kind\":\"device\",\"id\":\"" + id + "\"}");
        ref.add("track", ref(track));
        return ref;
    }

    private static JsonObject parameters(JsonObject device, String... ids) {
        JsonArray rows = new JsonArray();
        for (String id : ids) {
            JsonObject row = json("{\"name\":\"" + id + "\",\"value\":{\"value\":0.5}}");
            JsonObject parameter = json("{\"kind\":\"parameter\",\"id\":\"" + id + "\"}");
            parameter.add("owner", device);
            row.add("ref", parameter);
            rows.add(row);
        }
        JsonObject out = new JsonObject();
        out.add("target", device);
        out.add("parameters", rows);
        return out;
    }

    private void devicesOf(String track, JsonObject... devices) {
        JsonArray listed = new JsonArray();
        for (JsonObject d : devices) {
            JsonObject item = new JsonObject();
            item.add("ref", d);
            listed.add(item);
        }
        JsonObject out = new JsonObject();
        out.add("devices", listed);
        answers.put("devices.list " + track, out);
    }

    private JsonObject entryOf(JsonObject out, String key) {
        for (JsonElement e : out.getAsJsonArray("reads")) {
            JsonObject entry = e.getAsJsonObject();
            String target =
                    entry.has("target") && entry.getAsJsonObject("target").has("id")
                            ? " " + entry.getAsJsonObject("target").get("id").getAsString()
                            : "";
            if ((entry.get("method").getAsString() + target).equals(key)) return entry;
        }
        throw new AssertionError(key);
    }

    @Test
    void parametersReadsEveryDevicesParametersWithoutModulatorsOrSidechains() {
        world(row("lead", false), row("bus", false));
        JsonObject eq = device("eq", "lead"), comp = device("comp", "bus");
        devicesOf("lead", eq);
        devicesOf("bus", comp);
        answers.put("parameters.list eq", parameters(eq, "gain", "freq"));
        answers.put("parameters.list comp", parameters(comp, "ratio"));
        JsonObject out = run("{\"include\":[\"parameters\"]}");
        assertEquals(
                List.of(
                        "tracks.list",
                        "arranger.list",
                        "automation.points.get tempo",
                        "automation.points.get timeSignature",
                        "devices.list lead",
                        "devices.list bus",
                        "parameters.list eq",
                        "parameters.list comp"),
                methods(out));
        assertEquals(
                parameters(eq, "gain", "freq"),
                entryOf(out, "parameters.list eq").getAsJsonObject("result"),
                "the rows are the call's own");
    }

    @Test
    void parametersAndDevicesTogetherReadModulatorsAndSidechainsToo() {
        world(row("lead", false));
        JsonObject eq = device("eq", "lead");
        devicesOf("lead", eq);
        JsonObject out = run("{\"include\":[\"devices\",\"parameters\"]}");
        assertEquals(1, java.util.Collections.frequency(methods(out), "devices.list lead"));
        assertTrue(methods(out)
                .containsAll(List.of("modulators.list eq", "devices.sidechain.get eq", "parameters.list eq")));
    }

    @Test
    void anUnreadableDevicesParametersAreAnErrorEntry() {
        world(row("lead", false));
        JsonObject eq = device("eq", "lead");
        devicesOf("lead", eq);
        answers.put("parameters.list eq", json("{\"error\":true}"));
        JsonObject entry = entryOf(run("{\"include\":[\"parameters\"]}"), "parameters.list eq");
        assertFalse(entry.has("result"));
        assertEquals(
                "native_unavailable",
                entry.getAsJsonObject("error").get("reason").getAsString());
    }

    @Test
    void parametersOfAPagePastTheBudgetAreAnErrorEntryNamingTheDirectRead() {
        world(row("lead", false));
        JsonObject eq = device("eq", "lead");
        devicesOf("lead", eq);
        JsonObject big = parameters(eq, "gain");
        big.addProperty("text", "x".repeat(ProjectReadModule.BUDGET));
        answers.put("parameters.list eq", big);
        JsonObject entry = entryOf(run("{\"include\":[\"parameters\"]}"), "parameters.list eq");
        assertEquals(
                "limit_reached", entry.getAsJsonObject("error").get("reason").getAsString());
        assertTrue(entry.getAsJsonObject("error").get("next").getAsString().contains("parameters.list"));
    }

    @Test
    void parametersPageWithTheTracksAndNameTheNextOffset() {
        world(row("a", false), row("b", false), row("c", false));
        JsonObject da = device("da", "a"), db = device("db", "b"), dc = device("dc", "c");
        devicesOf("a", da);
        devicesOf("b", db);
        devicesOf("c", dc);
        JsonObject first = run("{\"limit\":2,\"include\":[\"parameters\"]}");
        assertTrue(methods(first).contains("parameters.list da"));
        assertTrue(methods(first).contains("parameters.list db"));
        assertFalse(methods(first).contains("parameters.list dc"));
        assertEquals(json("{\"shown\":2,\"total\":3,\"nextOffset\":2}"), first.getAsJsonObject("truncated"));
        JsonObject last = run("{\"limit\":2,\"offset\":2,\"include\":[\"parameters\"]}");
        assertTrue(methods(last).contains("parameters.list dc"));
        assertFalse(last.has("truncated"));
    }

    @Test
    void automatedMarksTheParametersAnArrangerLaneNamesAndLeavesUnreadLanesUnknown() {
        world(row("lead", false), row("bus", false));
        JsonObject eq = device("eq", "lead"), comp = device("comp", "bus");
        devicesOf("lead", eq);
        devicesOf("bus", comp);
        answers.put("parameters.list eq", parameters(eq, "gain", "freq"));
        answers.put("parameters.list comp", parameters(comp, "ratio"));
        JsonObject lane = new JsonObject();
        lane.add(
                "target",
                parameters(eq, "gain")
                        .getAsJsonArray("parameters")
                        .get(0)
                        .getAsJsonObject()
                        .get("ref"));
        JsonArray lanes = new JsonArray();
        lanes.add(lane);
        JsonObject listed = new JsonObject();
        listed.add("lanes", lanes);
        answers.put("automation.lanes.list lead", listed);
        answers.put("automation.lanes.list bus", json("{\"error\":true}"));
        JsonObject out = run("{\"include\":[\"parameters\",\"automation\"]}");
        JsonArray eqRows =
                entryOf(out, "parameters.list eq").getAsJsonObject("result").getAsJsonArray("parameters");
        assertTrue(eqRows.get(0).getAsJsonObject().get("automated").getAsBoolean());
        assertFalse(eqRows.get(1).getAsJsonObject().get("automated").getAsBoolean());
        JsonObject compRow = entryOf(out, "parameters.list comp")
                .getAsJsonObject("result")
                .getAsJsonArray("parameters")
                .get(0)
                .getAsJsonObject();
        assertFalse(compRow.has("automated"), "its track's lanes were not read");
    }

    @Test
    void automatedIsNotAddedWithoutAutomation() {
        world(row("lead", false));
        JsonObject eq = device("eq", "lead");
        devicesOf("lead", eq);
        answers.put("parameters.list eq", parameters(eq, "gain"));
        JsonObject out = run("{\"include\":[\"parameters\"]}");
        assertFalse(entryOf(out, "parameters.list eq")
                .getAsJsonObject("result")
                .getAsJsonArray("parameters")
                .get(0)
                .getAsJsonObject()
                .has("automated"));
    }

    @Test
    void anUnmappedLaneLeavesParametersThatMatchNoLaneUnknownButKeepsTheTrueOnes() {
        world(row("lead", false));
        JsonObject eq = device("eq", "lead");
        devicesOf("lead", eq);
        answers.put("parameters.list eq", parameters(eq, "gain", "freq"));
        JsonObject mapped = new JsonObject();
        mapped.add(
                "target",
                parameters(eq, "gain")
                        .getAsJsonArray("parameters")
                        .get(0)
                        .getAsJsonObject()
                        .get("ref"));
        JsonObject unmapped = json("{\"target\":null,\"reason\":\"unmapped\"}");
        JsonArray lanes = new JsonArray();
        lanes.add(mapped);
        lanes.add(unmapped);
        JsonObject listed = new JsonObject();
        listed.add("lanes", lanes);
        answers.put("automation.lanes.list lead", listed);
        JsonArray rows = entryOf(run("{\"include\":[\"parameters\",\"automation\"]}"), "parameters.list eq")
                .getAsJsonObject("result")
                .getAsJsonArray("parameters");
        assertTrue(rows.get(0).getAsJsonObject().get("automated").getAsBoolean());
        assertFalse(rows.get(1).getAsJsonObject().has("automated"), "a lane the read cannot map may be its own");
    }

    @Test
    void readsChildTracksClipsAndNotesInsideAFoldedGroup() {
        JsonObject group = json("{\"name\":\"drums\",\"type\":\"Group\",\"isGroup\":true,\"groupExpanded\":false}");
        group.add("ref", ref("drums"));
        group.addProperty("mute", false);
        JsonObject child = row("kick", false);
        child.add("parent", ref("drums"));
        child.addProperty("depth", 1);
        world(group, child);
        clips.add(clip("kick", 0, "instrument"));
        JsonObject out = run("{}");
        assertEquals(
                List.of(
                        "tracks.list",
                        "arranger.list",
                        "automation.points.get tempo",
                        "automation.points.get timeSignature",
                        "notes.get",
                        "devices.list kick"),
                methods(out));
        assertEquals(1, noteBatches.size());
        assertEquals(1, noteBatches.get(0).size());
        assertEquals(
                "kick",
                noteBatches.get(0).get(0).getAsJsonObject("track").get("id").getAsString());
        JsonObject coverage = out.getAsJsonObject("coverage");
        assertTrue(coverage.get("complete").getAsBoolean());
        assertEquals(
                json("{\"total\":2,\"read\":2}"),
                coverage.getAsJsonObject("domains").get("tracks"));
        assertEquals(
                json("{\"total\":1,\"read\":1}"),
                coverage.getAsJsonObject("domains").get("clips"));
        assertEquals(
                json("{\"total\":1,\"read\":1}"),
                coverage.getAsJsonObject("domains").get("notes"));
    }
}
