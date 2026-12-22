package dev.bitwigagent.project;

import com.google.gson.Gson;
import com.google.gson.GsonBuilder;
import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Scheduler;
import java.nio.charset.StandardCharsets;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.Deque;
import java.util.HashMap;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CompletableFuture;
import java.util.function.Consumer;

/**
 * project.read: the reads a project acquisition makes, run inside one request. Each read is the host's own method
 * answering on a child of the request, so an entry holds exactly what that call returns, or the error it answers. The
 * reads of different native domains run side by side and the reads of one domain one after another (a domain refuses a
 * second native operation while one is pending); the notes of every arranger clip are one native job.
 */
public final class ProjectReadModule implements HostModule {
    static final Set<String> METHODS = Set.of("project.read");
    /** The reads the rest is planned from: when one fails there is nothing more to read, and its error is the answer. */
    private static final Set<String> BACKBONE = Set.of("tracks.list", "arranger.list");

    /** The coverage domain each read counts toward. */
    private static final Map<String, String> DOMAIN = Map.ofEntries(
            Map.entry("tracks.list", "tracks"),
            Map.entry("arranger.list", "clips"),
            Map.entry("notes.get", "notes"),
            Map.entry("tracks.get", "mixer"),
            Map.entry("tracks.routing.get", "routing"),
            Map.entry("devices.sidechain.get", "routing"),
            Map.entry("devices.list", "devices"),
            Map.entry("modulators.list", "devices"),
            Map.entry("parameters.list", "parameters"),
            Map.entry("automation.lanes.list", "automation"),
            Map.entry("automation.points.get", "automation"));

    /** Serialized UTF-8 bytes of the entries one response carries; the transport refuses 16 MiB, so half is margin for
     *  the envelope. */
    static final int BUDGET = 8 << 20;

    /** The transport's own serialization, so a byte count here is the one it will send. */
    private static final Gson GSON = new GsonBuilder().serializeNulls().create();

    private static final String DEADLINE_MESSAGE = "Not read before the deadline; read again with a smaller limit.";

    /** A host read method answering on a child of {@code parent}. */
    public interface Reads {
        CompletableFuture<JsonObject> read(HostOperation parent, String method, JsonObject params);
    }

    /** notes.get of arranger clips in one native job: per clip an object with either result or error, in order. */
    public interface Notes {
        void read(HostOperation parent, List<JsonObject> clips, Consumer<List<JsonObject>> done);
    }

    private final Scheduler scheduler;
    private final Reads reads;
    private final Notes notes;

    public ProjectReadModule(Scheduler scheduler, Reads reads, Notes notes) {
        this.scheduler = scheduler;
        this.reads = reads;
        this.notes = notes;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {}

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        new Job(op, p).start();
    }

    /** A failed read as its entry body. */
    public static JsonObject failed(Throwable error) {
        JsonObject out = new JsonObject();
        out.add("error", Errors.error(Errors.cause(error)));
        return out;
    }

    private static JsonObject target(JsonObject ref) {
        JsonObject out = new JsonObject();
        out.add("target", ref);
        return out;
    }

    private static JsonObject transportLane(String id) {
        JsonObject owner = new JsonObject();
        owner.addProperty("kind", "transport");
        JsonObject ref = new JsonObject();
        ref.addProperty("kind", "parameter");
        ref.add("owner", owner);
        ref.addProperty("id", id);
        return target(ref);
    }

    /** Reads one after another: the next starts when the one running has answered. */
    private static final class Lane {
        private final Deque<Runnable> queue = new ArrayDeque<>();
        private boolean busy;

        void run(Runnable start) {
            queue.add(start);
            pump();
        }

        void done() {
            busy = false;
            pump();
        }

        private void pump() {
            if (busy || queue.isEmpty()) return;
            busy = true;
            queue.remove().run();
        }
    }

    private final class Job {
        private final HostOperation op;
        private final Set<String> include = new HashSet<>();
        private final boolean includeMuted;
        private final int offset, limit;
        private final JsonArray entries = new JsonArray();
        private final Lane routing = new Lane(), automation = new Lane();
        private final Set<String> devicesRead = new HashSet<>();
        private int pending, used;
        private boolean planned;
        private JsonObject truncated;
        /** Set once the lists are read: the sizes the coverage counts against. */
        private boolean sized;

        private int trackRows, pageRows, clipRows, mutedClips, pagedOutClips, mutedDevices;
        /** The tracks after this page: what `next` reaches. */
        private final Set<String> later = new HashSet<>();

        Job(HostOperation op, JsonObject p) {
            this.op = op;
            if (p.has("include")) for (JsonElement e : p.getAsJsonArray("include")) include.add(e.getAsString());
            includeMuted = p.has("includeMuted") && p.get("includeMuted").getAsBoolean();
            offset = p.has("offset") ? p.get("offset").getAsInt() : 0;
            limit = p.get("limit").getAsInt();
        }

        void start() {
            long wait = Math.max(0, scheduler.remaining(scheduler.deadlineUntil(op)));
            scheduler.post(this::expire, (wait + 999_999) / 1_000_000);
            read(
                    "tracks.list",
                    new JsonObject(),
                    null,
                    tracks -> read(
                            "arranger.list",
                            new JsonObject(),
                            null,
                            arranger -> plan(tracks.getAsJsonArray("tracks"), arranger.getAsJsonArray("clips"))));
        }

        private void plan(JsonArray rows, JsonArray clips) {
            int from = Math.min(offset, rows.size()), to = Math.min(rows.size(), from + limit);
            sized = true;
            trackRows = rows.size();
            pageRows = to - from;
            clipRows = clips.size();
            if (to < rows.size()) {
                truncated = new JsonObject();
                truncated.addProperty("shown", to - from);
                truncated.addProperty("total", rows.size());
                truncated.addProperty("nextOffset", to);
            }
            for (int i = to; i < rows.size(); i++)
                later.add(rows.get(i)
                        .getAsJsonObject()
                        .getAsJsonObject("ref")
                        .get("id")
                        .getAsString());
            List<JsonObject> page = new ArrayList<>();
            for (int i = from; i < to; i++) page.add(rows.get(i).getAsJsonObject());
            if (offset == 0) {
                read("automation.points.get", transportLane("tempo"), automation, null);
                read("automation.points.get", transportLane("timeSignature"), automation, null);
            }
            for (JsonObject row : page) {
                JsonObject ref = row.getAsJsonObject("ref");
                if (include.contains("mixer")) read("tracks.get", target(ref), null, null);
                if (listsDevices()) readDevices(row);
            }
            for (JsonObject row : page) {
                JsonObject ref = row.getAsJsonObject("ref");
                if (include.contains("devices")) read("tracks.routing.get", target(ref), routing, null);
                if (include.contains("automation"))
                    read("automation.lanes.list", target(ref), automation, this::readLanePoints);
            }
            readNotes(page, clips);
            planned = true;
            finish();
        }

        private void readDevices(JsonObject row) {
            if (!devicesRead.add(row.getAsJsonObject("ref").get("id").getAsString())) return;
            read("devices.list", target(row.getAsJsonObject("ref")), null, listed -> {
                for (JsonElement device : listed.getAsJsonArray("devices")) {
                    JsonObject ref = device.getAsJsonObject().getAsJsonObject("ref");
                    if (include.contains("devices")) {
                        read("modulators.list", target(ref), null, null);
                        read("devices.sidechain.get", target(ref), routing, null);
                    }
                    if (include.contains("parameters")) read("parameters.list", target(ref), null, null);
                }
            });
        }

        private boolean listsDevices() {
            return include.contains("devices") || include.contains("parameters");
        }

        /** Marks each parameters.list row with whether its track's lane list names it; true needs a mapped lane, false needs every lane of the track mapped, otherwise the row is unmarked. */
        private void markAutomated() {
            if (!include.contains("automation")) return;
            Map<String, Set<String>> lanes = new HashMap<>();
            Set<String> unmapped = new HashSet<>();
            for (JsonElement e : entries) {
                JsonObject entry = e.getAsJsonObject();
                if (!entry.get("method").getAsString().equals("automation.lanes.list") || !entry.has("result"))
                    continue;
                Set<String> keys = new HashSet<>();
                String lanesTrack = entry.getAsJsonObject("target").get("id").getAsString();
                for (JsonElement lane : entry.getAsJsonObject("result").getAsJsonArray("lanes")) {
                    JsonElement target = lane.getAsJsonObject().get("target");
                    if (target != null && target.isJsonObject()) keys.add(parameterKey(target.getAsJsonObject()));
                    else unmapped.add(lanesTrack);
                }
                lanes.put(lanesTrack, keys);
            }
            for (JsonElement e : entries) {
                JsonObject entry = e.getAsJsonObject();
                if (!entry.get("method").getAsString().equals("parameters.list") || !entry.has("result")) continue;
                JsonObject device = entry.getAsJsonObject("target");
                if (!device.has("track")) continue;
                String track = device.getAsJsonObject("track").get("id").getAsString();
                Set<String> keys = lanes.get(track);
                if (keys == null) continue;
                for (JsonElement row : entry.getAsJsonObject("result").getAsJsonArray("parameters")) {
                    JsonObject parameter = row.getAsJsonObject();
                    boolean named = keys.contains(parameterKey(parameter.getAsJsonObject("ref")));
                    if (named || !unmapped.contains(track)) parameter.addProperty("automated", named);
                }
            }
        }

        private String parameterKey(JsonObject ref) {
            return ref.get("owner") + "|" + ref.get("id").getAsString();
        }

        private void readLanePoints(JsonObject listed) {
            for (JsonElement lane : listed.getAsJsonArray("lanes")) {
                JsonElement ref = lane.getAsJsonObject().get("target");
                if (ref != null && !ref.isJsonNull())
                    read("automation.points.get", target(ref.getAsJsonObject()), automation, null);
            }
        }

        /** The notes of the instrument clips of the page's tracks (muted ones only when asked), one native job. */
        private void readNotes(List<JsonObject> page, JsonArray clips) {
            Set<String> wanted = new LinkedHashSet<>(), onPage = new HashSet<>(), mutedWithClips = new HashSet<>();
            for (JsonObject row : page) {
                String id = row.getAsJsonObject("ref").get("id").getAsString();
                onPage.add(id);
                if (includeMuted || !row.has("mute") || !row.get("mute").getAsBoolean()) wanted.add(id);
            }
            List<JsonObject> targets = new ArrayList<>(), slots = new ArrayList<>();
            for (JsonElement e : clips) {
                JsonObject clip = e.getAsJsonObject();
                String track = clip.getAsJsonObject("ref")
                        .getAsJsonObject("track")
                        .get("id")
                        .getAsString();
                if (!"instrument".equals(clip.get("kind").getAsString())) continue;
                if (!wanted.contains(track)) {
                    if (onPage.contains(track)) {
                        mutedClips++;
                        mutedWithClips.add(track);
                    } else if (later.contains(track)) pagedOutClips++;
                    continue;
                }
                targets.add(clip.getAsJsonObject("ref"));
                slots.add(entry("notes.get", target(clip.getAsJsonObject("ref"))));
            }
            mutedWithClips.removeAll(devicesRead);
            mutedDevices = mutedWithClips.size();
            if (targets.isEmpty()) return;
            for (JsonObject slot : slots) entries.add(slot);
            pending++;
            Consumer<List<JsonObject>> done = results -> {
                if (op.result.isDone()) return;
                Set<String> sounding = new LinkedHashSet<>();
                for (int i = 0; i < slots.size(); i++) {
                    JsonObject result = results.get(i).getAsJsonObject("result");
                    if (result != null) fit(slots.get(i), result);
                    else fail(slots.get(i), results.get(i).getAsJsonObject("error"));
                    if (result != null && result.getAsJsonArray("notes").size() > 0)
                        sounding.add(targets.get(i)
                                .getAsJsonObject("track")
                                .get("id")
                                .getAsString());
                }
                for (JsonObject row : page)
                    if (sounding.contains(row.getAsJsonObject("ref").get("id").getAsString())) readDevices(row);
                pending--;
                finish();
            };
            try {
                notes.read(op, targets, done);
            } catch (RpcException refused) {
                List<JsonObject> all = new ArrayList<>();
                for (int i = 0; i < slots.size(); i++) all.add(failed(refused));
                done.accept(all);
            }
        }

        private JsonObject entry(String method, JsonObject params) {
            JsonObject entry = new JsonObject();
            entry.addProperty("method", method);
            if (params.has("target")) entry.add("target", params.get("target"));
            return entry;
        }

        private void read(String method, JsonObject params, Lane lane, Consumer<JsonObject> then) {
            if (op.result.isDone()) return;
            JsonObject entry = entry(method, params);
            entries.add(entry);
            pending++;
            Runnable start = () -> issue(entry, method, params, lane, then);
            if (lane == null) start.run();
            else lane.run(start);
        }

        private void issue(JsonObject entry, String method, JsonObject params, Lane lane, Consumer<JsonObject> then) {
            if (scheduler.expired(scheduler.deadlineUntil(op))) {
                settle(entry, null, Errors.notApplied(Reason.DEADLINE, DEADLINE_MESSAGE), lane, then);
                return;
            }
            reads.read(op, method, params).whenComplete((result, error) -> {
                if (error == null) guarded(() -> settle(entry, result, null, lane, then));
                else scheduler.post(() -> settle(entry, null, error, lane, then), 0);
            });
        }

        private void guarded(Runnable work) {
            try {
                work.run();
            } catch (RuntimeException | Error failure) {
                op.fail(failure);
            }
        }

        private void settle(
                JsonObject entry, JsonObject result, Throwable error, Lane lane, Consumer<JsonObject> then) {
            if (op.result.isDone()) return;
            if (error == null) fit(entry, result);
            else fail(entry, failed(error).getAsJsonObject("error"));
            if (lane != null) lane.done();
            if (error != null && BACKBONE.contains(entry.get("method").getAsString())) planned = true;
            if (error == null && then != null) then.accept(result);
            pending--;
            finish();
        }

        /** The result as the entry's, or, when the entries would pass the budget, an error naming the direct read. */
        private void fit(JsonObject entry, JsonObject result) {
            entry.add("result", result);
            int size = bytes(entry);
            if (used + size <= BUDGET) {
                used += size;
                return;
            }
            entry.remove("result");
            RpcException tooLarge = Errors.notApplied(
                    Reason.LIMIT_REACHED,
                    "The response is at its size limit; this result was left out.",
                    "Read " + entry.get("method").getAsString() + " directly"
                            + (entry.has("target") ? " with target " + entry.get("target") : "") + ".");
            fail(entry, Errors.error(tooLarge));
        }

        private void fail(JsonObject entry, JsonObject error) {
            entry.add("error", error);
            used += bytes(entry);
        }

        private int bytes(JsonObject entry) {
            return GSON.toJson(entry).getBytes(StandardCharsets.UTF_8).length + 1;
        }

        /** At the deadline: whatever is still unread becomes a deadline entry and the reads so far are the answer. */
        private void expire() {
            if (op.result.isDone()) return;
            for (JsonElement e : entries) {
                JsonObject entry = e.getAsJsonObject();
                if (!entry.has("result") && !entry.has("error"))
                    fail(entry, Errors.error(Errors.notApplied(Reason.DEADLINE, DEADLINE_MESSAGE)));
            }
            planned = true;
            pending = 0;
            finish();
        }

        /** What this page read against what the project holds, per domain: total, read, skipped by reason, failed by
         *  error code. complete is true only when nothing was skipped or failed and no page follows;
         *  paged_out counts only what lies after this page. */
        private JsonObject coverage() {
            Map<String, JsonObject> domains = new LinkedHashMap<>();
            for (JsonElement e : entries) {
                JsonObject entry = e.getAsJsonObject();
                JsonObject domain =
                        domains.computeIfAbsent(DOMAIN.get(entry.get("method").getAsString()), d -> counts());
                add(domain, "total", 1);
                if (entry.has("result")) add(domain, "read", 1);
                else
                    tally(
                            domain,
                            "failed",
                            entry.getAsJsonObject("error").get("code").getAsString(),
                            1);
            }
            if (sized) {
                tally(size(domains, "tracks", trackRows, pageRows), "skipped", "paged_out", later.size());
                size(domains, "clips", clipRows, clipRows);
            }
            if (mutedDevices > 0) {
                JsonObject devices = domains.computeIfAbsent("devices", d -> counts());
                add(devices, "total", mutedDevices);
                tally(devices, "skipped", "muted", mutedDevices);
            }
            if (mutedClips + pagedOutClips > 0) {
                JsonObject notes = domains.computeIfAbsent("notes", d -> counts());
                add(notes, "total", mutedClips + pagedOutClips);
                tally(notes, "skipped", "muted", mutedClips);
                tally(notes, "skipped", "paged_out", pagedOutClips);
            }
            boolean complete = truncated == null;
            JsonObject byDomain = new JsonObject();
            for (Map.Entry<String, JsonObject> domain : domains.entrySet()) {
                complete &=
                        !domain.getValue().has("skipped") && !domain.getValue().has("failed");
                byDomain.add(domain.getKey(), domain.getValue());
            }
            JsonObject out = new JsonObject();
            out.addProperty("complete", complete);
            if (truncated != null) {
                JsonObject next = new JsonObject();
                next.add("offset", truncated.get("nextOffset"));
                out.add("next", next);
            }
            out.add("domains", byDomain);
            return out;
        }

        private JsonObject counts() {
            JsonObject out = new JsonObject();
            out.addProperty("total", 0);
            out.addProperty("read", 0);
            return out;
        }

        private void add(JsonObject domain, String key, int by) {
            domain.addProperty(key, domain.get(key).getAsInt() + by);
        }

        private void tally(JsonObject domain, String group, String key, int by) {
            if (by == 0) return;
            if (!domain.has(group)) domain.add(group, new JsonObject());
            JsonObject counts = domain.getAsJsonObject(group);
            counts.addProperty(key, (counts.has(key) ? counts.get(key).getAsInt() : 0) + by);
        }

        /** A domain whose size is known from the lists rather than from the reads issued. */
        private JsonObject size(Map<String, JsonObject> domains, String name, int total, int read) {
            JsonObject domain = domains.computeIfAbsent(name, d -> counts());
            domain.addProperty("total", total);
            domain.addProperty("read", read);
            return domain;
        }

        private void finish() {
            if (pending > 0 || !planned || op.result.isDone()) return;
            markAutomated();
            JsonObject out = new JsonObject();
            out.add("reads", entries);
            if (truncated != null) out.add("truncated", truncated);
            out.add("coverage", coverage());
            op.result.complete(out);
        }
    }
}
