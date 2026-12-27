package dev.bitwigagent.grid;

import static dev.bitwigagent.grid.GridSnapshotReader.Field.*;

import com.google.gson.*;
import dev.bitwigagent.core.Batch;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.host.DeviceSources;
import java.util.*;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.function.Consumer;

/** Native loader lifetime is independent of the RPC. Only a later healthy native event settles it. */
public final class GridInsertionWriter {
    public interface Access {
        String resolve(UUID typeId);

        Runnable prepareLoad(Object project, String path, GridInsertionBridge.Callback callback);

        List<?> converted(Object result);

        void requireDetached(Object module);

        void requirePlacementReady(Object graph);

        void place(Object graph, List<?> loaded, int x, int y);

        /**
         * Native Replace Module of {@code old} by the detached {@code incoming}: another type takes its position and
         * the cords of the ports both have; the same type copies the incoming module's state into {@code old}.
         * Returns only after the native completion reported success.
         */
        void replace(Object graph, Object old, Object incoming);

        /** Binds Replace Module on first use; refuses native_unavailable when this jar lacks it, before any load. */
        void requireReplace();

        void reject(Object completion, Exception error);

        void succeed(Object completion, List<?> loaded);

        void execute(Runnable event);
    }

    /**
     * Exactly one of typeId or typeName; typeName is resolved against the native catalog before anything is loaded.
     * file loads that file (a .multisample, .sfz or .wt file) instead of the type's own resource; the loaded
     * module must still be of the requested type. replacing names the module the loaded one replaces in place.
     */
    public static final class Request {
        final UUID typeId;
        final String typeName;
        final int x, y;
        final String file;
        final UUID replacing;

        Request(UUID typeId, int x, int y) {
            this(typeId, null, x, y, null, null);
        }

        Request(UUID typeId, String typeName, int x, int y) {
            this(typeId, typeName, x, y, null, null);
        }

        Request(UUID typeId, String typeName, int x, int y, String file, UUID replacing) {
            this.typeId = typeId;
            this.typeName = typeName;
            this.x = x;
            this.y = y;
            this.file = file;
            this.replacing = replacing;
        }

        static Request parse(JsonObject p) {
            return type(p, GridModuleWriter.Move.coordinate(p, "x"), GridModuleWriter.Move.coordinate(p, "y"), null);
        }

        /** grid.modules.replace: the module to replace and what replaces it; the position is the replaced one's. */
        static Request parseReplace(JsonObject p) {
            GridModule.canonicalUuid(p, "moduleId");
            return type(p, 0, 0, UUID.fromString(p.get("moduleId").getAsString()));
        }

        private static Request type(JsonObject p, int x, int y, UUID replacing) {
            if (p.has("typeId") == p.has("typeName"))
                throw Errors.notApplied(
                        Reason.INVALID_PARAMS, "Supply exactly one of typeId or typeName (a catalog module name).");
            String file = p.has("file") ? moduleFile(Params.string(p, "file")) : null;
            if (p.has("typeName")) {
                String name = Params.string(p, "typeName");
                if (name.length() > 128 || name.isEmpty())
                    throw Errors.notApplied(
                            Reason.INVALID_PARAMS,
                            "typeName must be a catalog module name of at most 128 UTF-16 units.");
                return new Request(null, name, x, y, file, replacing);
            }
            GridModule.canonicalUuid(p, "typeId");
            return new Request(UUID.fromString(p.get("typeId").getAsString()), null, x, y, file, replacing);
        }

        /** The files the Grid module loader takes; it answers "File type not supported" to plain audio. */
        static final List<String> MODULE_FILES = List.of(".multisample", ".sfz", ".wt");

        static String moduleFile(String file) {
            String lower = file.toLowerCase(Locale.ROOT);
            for (String suffix : MODULE_FILES) if (lower.endsWith(suffix)) return file;
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "file must be a .multisample, .sfz or .wt file: the Grid module loader takes no other file.");
        }

        static List<Request> parseBatch(JsonObject p) {
            JsonElement modules = p.get("modules");
            if (!modules.isJsonArray() || modules.getAsJsonArray().size() < 1)
                throw Errors.notApplied(Reason.INVALID_PARAMS, "modules must be a non-empty array of insertions.");
            List<Request> out = new ArrayList<>();
            for (JsonElement element : modules.getAsJsonArray()) {
                if (!element.isJsonObject())
                    throw Errors.notApplied(Reason.INVALID_PARAMS, "Each module must be an object.");
                JsonObject m = element.getAsJsonObject();
                Params.fields(m, Set.of("x", "y"), Set.of("typeId", "typeName", "file"));
                out.add(parse(m));
            }
            return out;
        }

        Request resolved(UUID id) {
            return new Request(id, null, x, y, file, replacing);
        }

        /** The path the loader opens: the given file, or the catalog type's own module resource. */
        String path(Access access) {
            if (file == null) return access.resolve(typeId);
            if (!new java.io.File(file).isFile())
                throw Errors.notApplied(Reason.INVALID_FILE, "file is not a readable file: " + file);
            return file;
        }

        String operation() {
            return replacing == null ? "insert" : "replace";
        }

        int extraModules() {
            return replacing == null ? 1 : 0;
        }
    }

    private static final Runnable NATIVE_LIFETIME = () -> {};
    private final GridSnapshotReader snapshots;
    private final GridSnapshotReader.Access values;
    private final GridTopologyContext contexts;
    private final Access nativeWriter;
    private final GridTopologyQuarantine quarantine;

    public GridInsertionWriter(
            GridSnapshotReader snapshots,
            GridSnapshotReader.Access values,
            GridTopologyContext contexts,
            Access nativeWriter,
            GridTopologyQuarantine quarantine) {
        this.snapshots = snapshots;
        this.values = values;
        this.contexts = contexts;
        this.nativeWriter = nativeWriter;
        this.quarantine = quarantine;
    }

    public void insert(
            DeviceSources.Source source,
            Request given,
            Runnable check,
            Runnable dispatch,
            Consumer<JsonObject> complete,
            Consumer<Throwable> fail) {
        values.documentThread();
        check.run();
        Request request = resolveNames(List.of(given), check).get(0);
        requireKnownModule(request.typeId, check);
        GridSnapshotReader.NativeTarget target = snapshots.target(source);
        String device = GridTopologyQuarantine.device(target.ownership.trackId, target.graph);
        quarantine.requireAvailable(device);
        Layout before = layout(target.graph, check);
        before.capacity(request.extraModules());
        before.bounds(null);
        GridTopologyContext.Capture context =
                contexts.capture(target.target, target.graph, before.modules, null, check);
        nativeWriter.requirePlacementReady(target.graph);
        if (request.replacing != null && before.find(request.replacing) == null)
            throw Errors.notApplied(Reason.TARGET_NOT_FOUND, "moduleId is not a module of this Grid device.");
        if (request.replacing != null) nativeWriter.requireReplace();
        String path = request.path(nativeWriter);
        check.run();
        JsonObject graphBefore =
                snapshots.snapshot(source, 0, GridTopologyContext.MAX_MODULES, false, false, null, check);
        String owner = quarantine.reserve(device);
        Lifetime lifetime = new Lifetime(owner, source, request, target, before, context, check, complete, fail);
        lifetime.graphBefore = graphBefore;
        try {
            Runnable load = nativeWriter.prepareLoad(context.project(), path, lifetime);
            snapshots.guardTarget(target);
            Layout ready = layout(target.graph, check);
            ready.capacity(request.extraModules());
            before.same(ready);
            contexts.capture(target.target, target.graph, ready.modules, context, check);
            nativeWriter.requirePlacementReady(target.graph);
            check.run();
            quarantine.requireOwner(owner);
            dispatch.run();
            lifetime.loaderDispatched = true; // Parsing/conversion is not a pure read; mark before native launch.
            load.run();
        } catch (Throwable error) {
            if (lifetime.loaderDispatched) lifetime.adapterFailure(error);
            else {
                if (!quarantine.release(owner))
                    throw Errors.notApplied(
                            Reason.NATIVE_UNAVAILABLE, "Prelaunch insertion reservation changed unexpectedly.");
                if (error instanceof RuntimeException) throw (RuntimeException) error;
                if (error instanceof Error) throw (Error) error;
                throw Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "Insertion preparation failed before native launch.");
            }
        }
    }
    /** Catalog MODULE entries as (id, name); one bounded read. */
    private List<Map.Entry<UUID, String>> moduleEntries(Runnable check) {
        Object catalog = values.read(CATALOG, null);
        if (!(catalog instanceof List<?>))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native module catalog is unavailable.");
        List<?> entries = (List<?>) catalog;
        if (entries.size() > GridSnapshotReader.MAX_CATALOG)
            throw Errors.notApplied(Reason.OUT_OF_BOUNDS, "Native module catalog exceeds its bound.");
        List<Map.Entry<UUID, String>> out = new ArrayList<>();
        for (Object entry : entries) {
            check.run();
            if (!values.is(GridSnapshotReader.Kind.ENTRY, entry))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown native catalog entry.");
            if (!"MODULE".equals(values.read(ENTRY_KIND, entry))) continue;
            Object id = values.read(ENTRY_ID, entry);
            if (!(id instanceof UUID))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown native catalog entry.");
            out.add(Map.entry((UUID) id, GridSnapshotReader.text(values.read(ENTRY_NAME, entry))));
        }
        return out;
    }
    /**
     * Resolves every typeName to exactly one catalog entry (typeId entries are checked for membership); any failure
     * rejects not_applied naming each entry, so a batch never starts with an unresolved type.
     */
    private List<Request> resolveNames(List<Request> requests, Runnable check) {
        List<Map.Entry<UUID, String>> catalog = null;
        List<Request> out = new ArrayList<>();
        StringBuilder rejected = new StringBuilder();
        int failures = 0;
        for (int i = 0; i < requests.size(); i++) {
            Request request = requests.get(i);
            if (request.typeName == null) {
                if (requests.size() == 1) {
                    out.add(request);
                    continue;
                }
                try {
                    requireKnownModule(request.typeId, check);
                    out.add(request);
                } catch (RpcException error) {
                    failures = reject(rejected, failures, i, error.getMessage());
                }
                continue;
            }
            if (catalog == null) catalog = moduleEntries(check);
            List<Map.Entry<UUID, String>> exact = GridNames.resolve(catalog, Map.Entry::getValue, request.typeName);
            if (exact.size() == 1) {
                out.add(request.resolved(exact.get(0).getKey()));
                continue;
            }
            List<String> candidates = new ArrayList<>();
            if (exact.isEmpty()) {
                List<String> names = new ArrayList<>();
                for (Map.Entry<UUID, String> entry : catalog) {
                    if (GridNames.matches(entry.getValue(), request.typeName)
                            && candidates.size() < GridNames.SUGGESTIONS) candidates.add(entry.getValue());
                    names.add(entry.getValue());
                }
                if (candidates.isEmpty())
                    candidates = GridNames.nearest(names, request.typeName, GridNames.SUGGESTIONS);
            } else for (Map.Entry<UUID, String> entry : exact) candidates.add(entry.getValue() + " " + entry.getKey());
            failures = reject(
                    rejected,
                    failures,
                    i,
                    "typeName '" + request.typeName + "' "
                            + (exact.isEmpty() ? "matches no catalog module exactly" : "is ambiguous (use typeId)")
                            + (candidates.isEmpty() ? "" : "; candidates: " + String.join(", ", candidates)));
        }
        if (failures > 0)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    (requests.size() == 1
                                    ? ""
                                    : "No module was inserted; " + failures + " of " + requests.size()
                                            + " entries failed type lookup: ")
                            + rejected
                            + (failures > 8 ? "; ..." : ""));
        return out;
    }

    private static int reject(StringBuilder rejected, int failures, int index, String message) {
        if (failures < 8)
            rejected.append(rejected.length() == 0 ? "" : "; ")
                    .append('#')
                    .append(index)
                    .append(' ')
                    .append(message);
        return failures + 1;
    }

    /** Monotonic clock for entry durations; replaceable by host-free tests. */
    java.util.function.LongSupplier clock = System::nanoTime;

    /**
     * Same-device batch: types and geometry first (any failure inserts nothing), then entries run in order through the
     * ordinary single path, each settling before the next starts; stops at the first failure or unknown.
     */
    public void insertAll(
            DeviceSources.Source source,
            List<Request> given,
            java.util.function.LongSupplier timeLeft,
            Runnable check,
            Runnable dispatch,
            Consumer<JsonObject> complete,
            Consumer<Throwable> fail) {
        values.documentThread();
        check.run();
        List<Request> requests = resolveNames(given, check);
        GridSnapshotReader.NativeTarget target = snapshots.target(source);
        String device = GridTopologyQuarantine.device(target.ownership.trackId, target.graph);
        quarantine.requireAvailable(device);
        Layout before = layout(target.graph, check);
        before.capacity(requests.size());
        before.requested(requests);
        JsonObject graphBefore =
                snapshots.snapshot(source, 0, GridTopologyContext.MAX_MODULES, false, false, null, check);
        new Batch(source, requests, graphBefore, timeLeft, check, dispatch, complete, fail).next(0);
    }

    private final class Batch {
        final DeviceSources.Source source;
        final List<Request> requests;
        final JsonObject graphBefore;
        final Runnable check, dispatch;
        final Consumer<JsonObject> complete;
        final Consumer<Throwable> fail;
        final JsonArray items = new JsonArray();
        JsonObject lastGraph;
        int written;
        boolean done, stale;
        long slowest;
        final java.util.function.LongSupplier timeLeft;

        Batch(
                DeviceSources.Source source,
                List<Request> requests,
                JsonObject graphBefore,
                java.util.function.LongSupplier timeLeft,
                Runnable check,
                Runnable dispatch,
                Consumer<JsonObject> complete,
                Consumer<Throwable> fail) {
            this.timeLeft = timeLeft;
            this.source = source;
            this.requests = requests;
            this.graphBefore = graphBefore;
            this.check = check;
            this.dispatch = dispatch;
            this.complete = complete;
            this.fail = fail;
        }

        JsonObject item(Request request) {
            JsonObject item = new JsonObject();
            item.addProperty("typeId", request.typeId.toString());
            if (request.file != null) {
                item.addProperty("file", request.file);
                item.addProperty("fileContentReadBack", false);
            }
            item.add("requestedPosition", GridModuleWriter.position(request.x, request.y));
            return item;
        }

        void next(int i) {
            if (done) return;
            if (i == requests.size()) {
                finish();
                return;
            }
            // Stop cleanly while per-entry results can still be delivered; slow entries (large graphs) stop earlier.
            if (i > 0 && GridDeadline.tooLate(timeLeft, slowest)) {
                JsonObject cut = item(requests.get(i));
                GridDiff.notApplied(cut, Reason.DEADLINE);
                items.add(cut);
                stop(i);
                return;
            }
            Request request = requests.get(i);
            JsonObject item = item(request);
            items.add(item);
            boolean[] sent = {false};
            long started = clock.getAsLong();
            try {
                insert(
                        source,
                        request,
                        check,
                        () -> {
                            dispatch.run();
                            sent[0] = true;
                        },
                        one -> {
                            if (done) return;
                            try {
                                Results.copyOutcome(item, one);
                                item.add("moduleId", one.get("moduleId"));
                                item.add("actualPosition", one.get("actualPosition"));
                                lastGraph = one.getAsJsonObject("graph");
                                written++;
                                slowest = Math.max(slowest, clock.getAsLong() - started);
                                next(i + 1);
                            } catch (Throwable error) {
                                failed(i, item, error, sent[0]);
                            }
                        },
                        error -> failed(i, item, error, sent[0]));
            } catch (Throwable error) {
                failed(i, item, error, sent[0]);
            }
        }

        private void failed(int i, JsonObject item, Throwable error, boolean dispatched) {
            if (done) return;
            boolean unknown = dispatched || error instanceof RpcException && ((RpcException) error).unknown;
            if (written == 0 && !unknown) {
                done = true;
                fail.accept(error);
                return;
            }
            GridDiff.failed(item, error, unknown);
            stale = unknown;
            stop(i);
        }

        private void stop(int i) {
            for (int k = i + 1; k < requests.size(); k++) {
                JsonObject rest = item(requests.get(k));
                GridDiff.notApplied(rest, Reason.NOT_REACHED);
                items.add(rest);
            }
            finish();
        }
        /** Later inserts can push earlier modules right: report where each module is in the final graph. */
        private void refreshPositions() {
            for (JsonElement row : lastGraph.getAsJsonArray("modules")) {
                JsonObject module = row.getAsJsonObject();
                for (JsonElement element : items) {
                    JsonObject item = element.getAsJsonObject();
                    if (!item.has("moduleId")
                            || !item.get("moduleId")
                                    .getAsString()
                                    .equals(module.get("instanceId").getAsString())) continue;
                    item.add(
                            "actualPosition",
                            GridModuleWriter.position(
                                    module.get("x").getAsInt(), module.get("y").getAsInt()));
                }
            }
        }

        private void finish() {
            if (done) return;
            done = true;
            try {
                if (lastGraph != null && !stale) refreshPositions();
                JsonObject result = Results.ofEntries(items);
                result.addProperty("written", written);
                result.addProperty("slowestEntryMs", slowest / 1_000_000L);
                result.add("modules", items);
                result.addProperty("mutationDispatched", written > 0 || stale);
                result.addProperty("nativeMutation", written > 0 || stale);
                result.addProperty("nativeUndo", written > 0 || stale);
                // After an unknown entry the last observed graph is not the current one: no diff is offered.
                if (lastGraph != null && !stale) {
                    result.add("graph", lastGraph);
                    result.add("graphBefore", graphBefore);
                }
                complete.accept(result);
            } catch (Throwable error) {
                fail.accept(error);
            }
        }
    }

    private void requireKnownModule(UUID id, Runnable check) {
        Object catalog = values.read(CATALOG, null);
        if (!(catalog instanceof List<?>))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native module catalog is unavailable.");
        List<?> entries = (List<?>) catalog;
        if (entries.size() > GridSnapshotReader.MAX_CATALOG)
            throw Errors.notApplied(Reason.OUT_OF_BOUNDS, "Native module catalog exceeds its bound.");
        boolean found = false;
        for (Object entry : entries) {
            check.run();
            if (!values.is(GridSnapshotReader.Kind.ENTRY, entry))
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown native catalog entry.");
            if (!id.equals(values.read(ENTRY_ID, entry))) continue;
            if (found || !"MODULE".equals(values.read(ENTRY_KIND, entry)))
                throw Errors.notApplied(
                        Reason.INVALID_PARAMS, "typeId must identify exactly one known MODULE catalog entry.");
            found = true;
        }
        if (!found)
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS, "typeId is not a known MODULE catalog entry; use grid.describe.");
    }

    private final class Lifetime implements GridInsertionBridge.Callback {
        final String owner;
        final DeviceSources.Source source;
        final String device, project;
        final Request request;
        final GridSnapshotReader.NativeTarget target;
        final Layout before;
        final GridTopologyContext.Capture context;
        final Runnable check;
        final Consumer<JsonObject> complete;
        final Consumer<Throwable> fail;
        final AtomicBoolean claimed = new AtomicBoolean(), queued = new AtomicBoolean();
        volatile boolean loaderDispatched, placementDispatched, normalHandling;
        volatile Throwable lifecycleError, rejection;
        Row incoming;
        JsonObject graphBefore;

        Lifetime(
                String owner,
                DeviceSources.Source source,
                Request request,
                GridSnapshotReader.NativeTarget target,
                Layout before,
                GridTopologyContext.Capture context,
                Runnable check,
                Consumer<JsonObject> complete,
                Consumer<Throwable> fail) {
            this.owner = owner;
            this.source = source;
            this.device = GridTopologyQuarantine.device(target.ownership.trackId, target.graph);
            this.project = source.projectName();
            this.request = request;
            this.target = target;
            this.before = before;
            this.context = context;
            this.check = check;
            this.complete = complete;
            this.fail = fail;
        }

        /** Where the incoming module lands: the requested anchor, or the replaced module's position. */
        private int anchorX() {
            return request.replacing == null ? request.x : before.find(request.replacing).x;
        }

        private int anchorY() {
            return request.replacing == null ? request.y : before.find(request.replacing).y;
        }

        @Override
        public boolean delivered(Object result, Object completion) {
            // Claim before even checking deadline/future/target. Every first delivery owes native cleanup or placement.
            if (!claimed.compareAndSet(false, true)) {
                adapterFailure(Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE,
                        "Duplicate native loader delivery; no repeated placement or cleanup is permitted."));
                return false;
            }
            List<?> loaded;
            try {
                if (lifecycleError != null)
                    throw Errors.notApplied(
                            Reason.NATIVE_UNAVAILABLE, "Native loader previously reported an unacknowledged failure.");
                values.documentThread();
                check.run();
                quarantine.requireOwner(owner);
                snapshots.guardTarget(target);
                Layout ready = layout(target.graph, check);
                ready.capacity(request.extraModules());
                before.same(ready);
                contexts.capture(target.target, target.graph, ready.modules, context, check);
                loaded = nativeWriter.converted(result);
                if (loaded == null || loaded.size() != 1 || !values.is(GridSnapshotReader.Kind.MODULE, loaded.get(0)))
                    throw Errors.notApplied(
                            Reason.NATIVE_UNAVAILABLE, "Native MODULE loader must deliver exactly one mapped module.");
                Object module = loaded.get(0);
                nativeWriter.requireDetached(module);
                incoming = row(module, anchorX(), anchorY());
                if (!request.typeId.equals(incoming.typeId) || before.find(incoming.id) != null)
                    throw Errors.notApplied(
                            Reason.TARGET_CHANGED,
                            "Loaded singleton has the wrong catalog type or a non-fresh instance UUID.");
                ready.bounds(incoming);
                nativeWriter.requirePlacementReady(target.graph);
                snapshots.guardTarget(target);
                Layout adjacent = layout(target.graph, check);
                adjacent.capacity(request.extraModules());
                before.same(adjacent);
                adjacent.bounds(incoming);
                contexts.capture(target.target, target.graph, adjacent.modules, context, check);
                nativeWriter.requireDetached(module);
                incoming.identity(row(module, anchorX(), anchorY()));
                nativeWriter.requirePlacementReady(target.graph);
                check.run();
                quarantine.requireOwner(owner);
            } catch (Throwable error) {
                rejection = error;
                try {
                    nativeWriter.reject(
                            completion,
                            error instanceof Exception
                                    ? (Exception) error
                                    : new Exception("Insertion preplacement gate failed", error));
                    normalHandling = true; // Record normal delivered cleanup BEFORE any outward notification.
                    if (!(error instanceof RpcException) || Errors.isHostCallFailure(error)) adapterFailure(error);
                    return true;
                } catch (Throwable cleanupError) {
                    adapterFailure(cleanupError);
                    return false;
                }
            }
            try {
                placementDispatched = true;
                if (request.replacing == null) nativeWriter.place(target.graph, loaded, request.x, request.y);
                else nativeWriter.replace(target.graph, before.find(request.replacing).module, loaded.get(0));
                nativeWriter.succeed(
                        completion, loaded); // Only after placement returned, never cancellation-as-success.
                normalHandling = true;
                return true;
            } catch (Throwable error) {
                adapterFailure(error);
                return false;
            }
        }

        @Override
        public void returned() {
            if (!normalHandling || !queued.compareAndSet(false, true)) {
                adapterFailure(Errors.notApplied(
                        Reason.NATIVE_UNAVAILABLE, "Unexpected native callback return/settlement sequence."));
                return;
            }
            try {
                nativeWriter.execute(this::settle);
            } catch (Throwable error) {
                adapterFailure(error);
            }
        }

        @Override
        public void earlyError(String message) {
            String text = message == null ? "unspecified" : message.substring(0, Math.min(message.length(), 512));
            adapterFailure(Errors.notApplied(
                    Reason.NATIVE_UNAVAILABLE, "Native loader early error is not cleanup acknowledgement: " + text));
        }

        @Override
        public void adapterFailure(Throwable error) {
            poison(error);
            notifyFailure(error);
        }

        private void poison(Throwable error) {
            lifecycleError = error;
            try {
                quarantine.poison(owner, device, detail(error));
            } catch (Throwable guardError) {
                lifecycleError = guardError;
            } // Guard itself retains inaccessible/fail-closed state.
        }
        /**
         * The native callbacks returned normally; only the later graph check disagreed (which may include a pending
         * placement list, busy undo or another Dt). Released only by ack observing all clear.
         */
        private void mismatch(Throwable error) {
            try {
                if (!quarantine.mismatch(owner, device, detail(error))) lifecycleError = error;
            } catch (Throwable guardError) {
                lifecycleError = guardError;
            }
            try {
                fail.accept(error);
            } catch (Throwable notificationError) {
                lifecycleError = notificationError;
            }
        }

        private JsonObject detail(Throwable error) {
            JsonObject d = new JsonObject();
            d.addProperty("operation", request.operation());
            if (project != null) d.addProperty(GridTopologyQuarantine.PROJECT, project);
            d.addProperty("typeId", request.typeId.toString());
            if (request.file != null) d.addProperty("file", request.file);
            if (request.replacing != null) d.addProperty("replacedModuleId", request.replacing.toString());
            else d.add("requestedPosition", GridModuleWriter.position(request.x, request.y));
            if (incoming != null) d.addProperty("moduleId", incoming.id.toString());
            d.addProperty("modulesBefore", before.rows.size());
            d.addProperty("loaderDispatched", loaderDispatched);
            d.addProperty("placementDispatched", placementDispatched);
            JsonObject why = new JsonObject();
            why.addProperty(
                    "code",
                    error instanceof RpcException
                            ? ((RpcException) error).reason.wire()
                            : error.getClass().getSimpleName());
            String message = String.valueOf(error.getMessage());
            why.addProperty("message", message.substring(0, Math.min(message.length(), 512)));
            d.add("error", why);
            return d;
        }

        private void notifyFailure(Throwable error) {
            try {
                fail.accept(error);
            } catch (Throwable deliveryError) {
                poison(deliveryError);
            }
        }

        private void settle() {
            Layout after;
            try {
                // No RPC check/controller scheduling here: timeout or extension close cannot suppress native
                // settlement.
                values.documentThread();
                snapshots.guardTarget(target);
                after = layout(target.graph, NATIVE_LIFETIME);
                contexts.capture(target.target, target.graph, after.modules, context, NATIVE_LIFETIME);
                nativeWriter.requirePlacementReady(target.graph);
                if (placementDispatched)
                    if (request.replacing == null) before.inserted(after, incoming);
                    else before.replaced(after, before.find(request.replacing), incoming);
                snapshots.guardTarget(target);
                contexts.capture(target.target, target.graph, after.modules, context, NATIVE_LIFETIME);
                if (lifecycleError != null)
                    return; // Early error/duplicate/cleanup failure is sticky, never normal settlement.
                if (!quarantine.release(owner))
                    throw Errors.notApplied(
                            Reason.NATIVE_UNAVAILABLE,
                            "Native insertion settlement no longer owns the process reservation.");
            } catch (Throwable error) {
                if (lifecycleError == null && settlementMismatch(error)) mismatch(error);
                else adapterFailure(error);
                return;
            }
            // Native lifetime is now settled. Delivery-only failure must not put it back into pending/quarantine.
            try {
                if (rejection != null) {
                    fail.accept(rejection);
                    return;
                }
                check.run();
                JsonObject graph =
                        snapshots.snapshot(source, 0, GridTopologyContext.MAX_MODULES, false, false, null, check);
                after.same(layout(target.graph, check));
                snapshots.guardTarget(target);
                contexts.capture(target.target, target.graph, after.modules, context, check);
                Row actual = after.find(incoming.id);
                if (actual == null) actual = after.find(request.replacing); // the same type keeps the replaced module
                JsonObject result = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
                result.addProperty("operation", request.operation());
                result.addProperty("moduleId", actual.id.toString());
                result.addProperty("typeId", actual.typeId.toString());
                if (request.file != null) {
                    result.addProperty("file", request.file);
                    result.addProperty("fileContentReadBack", false);
                }
                if (request.replacing == null)
                    result.add("requestedPosition", GridModuleWriter.position(request.x, request.y));
                else {
                    result.addProperty("replacedModuleId", request.replacing.toString());
                    result.addProperty("sameModule", actual.id.equals(request.replacing));
                    result.addProperty("customName", GridSnapshotReader.text(values.read(CUSTOM_NAME, actual.module)));
                    cords(graphBefore, graph, request.replacing, actual.id, result);
                }
                result.add("actualPosition", GridModuleWriter.position(actual.x, actual.y));
                result.addProperty("loaderDispatched", loaderDispatched);
                result.addProperty("placementDispatched", placementDispatched);
                result.addProperty("mutationDispatched", loaderDispatched);
                result.addProperty("nativeMutation", true);
                result.addProperty("nativeUndo", true);
                result.addProperty("undoGroupingVerified", false);
                result.addProperty("engineAcknowledgement", false);
                result.addProperty("nativeLifetimeSettled", true);
                result.addProperty("nativeUndoScope", "native_operation_not_verified_grouping_or_commit");
                result.addProperty(
                        "contextScope",
                        "same_project_root_default_Dt_idle_undo_lock_owner_not_balanced_stack_or_atomic_permission");
                result.addProperty(
                        "safetyScope", "observed_stopped_nonrecording_nonautomation_not_native_transport_atomicity");
                result.addProperty(
                        "graphScope",
                        "bounded_actual_membership_types_layout_and_mapped_incoming_connections_not_DSP_or_opaque_children");
                result.addProperty("maximumModules", GridTopologyContext.MAX_MODULES);
                result.addProperty("maximumOccupiedYSpan", GridModuleWriter.MAX_Y_SPAN);
                result.add("graph", graph);
                result.add("graphBefore", graphBefore);
                check.run();
                complete.accept(result);
            } catch (Throwable error) {
                // A failed external notification cannot resurrect a positively settled native lifetime.
                try {
                    fail.accept(error);
                } catch (Throwable notificationError) {
                    lifecycleError = notificationError;
                }
            }
        }
    }
    /**
     * The cords that touched the replaced module before, read back on the replacing one: kept when the same cord, with
     * the replaced module's id swapped for the replacing one's, is in the graph after; dropped otherwise.
     */
    static void cords(JsonObject before, JsonObject after, UUID replaced, UUID replacing, JsonObject out) {
        Set<String> now = new HashSet<>();
        for (JsonElement row : after.getAsJsonArray("connections")) now.add(cord(row.getAsJsonObject(), null, null));
        JsonArray kept = new JsonArray(), dropped = new JsonArray();
        String old = replaced.toString();
        for (JsonElement row : before.getAsJsonArray("connections")) {
            JsonObject cable = row.getAsJsonObject();
            if (!old.equals(cable.get("sourceModuleId").getAsString())
                    && !old.equals(cable.get("targetModuleId").getAsString())) continue;
            JsonObject item = new JsonObject();
            item.addProperty(
                    "from",
                    cable.get("sourceModuleId").getAsString() + "."
                            + cable.get("sourcePortKey").getAsString());
            item.addProperty(
                    "to",
                    cable.get("targetModuleId").getAsString() + "."
                            + cable.get("targetPortKey").getAsString());
            (now.contains(cord(cable, old, replacing.toString())) ? kept : dropped).add(item);
        }
        out.add("connectionsKept", kept);
        out.add("connectionsDropped", dropped);
    }

    private static String cord(JsonObject cable, String from, String to) {
        String source = cable.get("sourceModuleId").getAsString(),
                target = cable.get("targetModuleId").getAsString();
        if (from != null) {
            if (source.equals(from)) source = to;
            if (target.equals(from)) target = to;
        }
        return source + "." + cable.get("sourcePortKey").getAsString() + ">" + target + "."
                + cable.get("targetPortKey").getAsString();
    }

    /** Observed graph disagreements; anything else at settlement (reader/binding/thread failures) stays sticky. */
    private static final Set<Reason> MISMATCH_CODES =
            EnumSet.of(Reason.READBACK_MISMATCH, Reason.TARGET_CHANGED, Reason.UNSAFE_STATE, Reason.OUT_OF_BOUNDS);

    static boolean settlementMismatch(Throwable error) {
        return error instanceof RpcException
                && !Errors.isHostCallFailure(error)
                && MISMATCH_CODES.stream().anyMatch(((RpcException) error)::is);
    }

    /**
     * Releases the topology hold on {@code device} after re-reading it: every module mapped with a unique UUID and
     * valid footprint, a complete bounded graph, idle topology context and no pending native placement. Reads only;
     * nothing native is invoked and no other device is affected. Null when {@code proxy} is another device.
     */
    public JsonObject ack(DeviceSources.Source source, String device, Runnable check) {
        return ack(snapshots, values, contexts, nativeWriter, quarantine, source, device, check);
    }

    public static JsonObject ack(
            GridSnapshotReader snapshots,
            GridSnapshotReader.Access values,
            GridTopologyContext contexts,
            Access nativeWriter,
            GridTopologyQuarantine quarantine,
            DeviceSources.Source source,
            String device,
            Runnable check) {
        values.documentThread();
        check.run();
        GridSnapshotReader.NativeTarget target;
        try {
            target = snapshots.target(source);
        } catch (RpcException notGrid) {
            if (notGrid.is(Reason.KIND_MISMATCH)) return null;
            throw notGrid;
        }
        if (!device.equals(GridTopologyQuarantine.device(target.ownership.trackId, target.graph))) return null;
        String detail = quarantine.detail(device);
        if (quarantine.origin(device) == null)
            throw Errors.notApplied(Reason.UNKNOWN_HOLD, "This Grid device holds no topology hold.");
        JsonObject recorded = null;
        try {
            if (detail != null) recorded = JsonParser.parseString(detail).getAsJsonObject();
        } catch (RuntimeException malformed) {
            recorded = null;
        }
        boolean footprints = values.metadataAvailable(GridSnapshotReader.Metadata.FOOTPRINT);
        JsonObject found = new JsonObject();
        try {
            Layout now = layout(snapshots, values, target.graph, check, footprints);
            if (contexts != null) contexts.capture(target.target, target.graph, now.modules, null, check);
            if (nativeWriter != null) nativeWriter.requirePlacementReady(target.graph);
            JsonObject graph =
                    snapshots.snapshot(source, 0, GridTopologyContext.MAX_MODULES, false, false, null, check);
            now.same(layout(snapshots, values, target.graph, check, footprints), footprints);
            snapshots.guardTarget(target);
            found.addProperty("moduleCount", now.rows.size());
            if (recorded != null && recorded.has("modulesBefore"))
                found.addProperty("modulesBefore", recorded.get("modulesBefore").getAsInt());
            found.addProperty(
                    "connectionCount", graph.getAsJsonArray("connections").size());
            if (recorded != null && recorded.has("moduleId")) {
                Row module = now.find(UUID.fromString(recorded.get("moduleId").getAsString()));
                JsonObject late = new JsonObject();
                late.addProperty("moduleId", recorded.get("moduleId").getAsString());
                late.addProperty("inserted", module != null);
                if (module != null) {
                    if (!module.typeId.toString().equals(recorded.get("typeId").getAsString()))
                        throw Errors.notApplied(
                                Reason.READBACK_MISMATCH, "Recorded module UUID now has a different type.");
                    late.addProperty("typeId", module.typeId.toString());
                    late.add("actualPosition", GridModuleWriter.position(module.x, module.y));
                    if (footprints) {
                        late.addProperty("width", module.width);
                        late.addProperty("height", module.height);
                    }
                }
                found.add("module", late);
            }
        } catch (RpcException inconsistent) {
            throw Errors.notApplied(
                    Reason.READBACK_MISMATCH,
                    "The graph is not consistent (" + inconsistent.reason.wire() + ": " + inconsistent.getMessage()
                            + "); the hold stays.",
                    "Inspect with grid.export; ack again once the graph is consistent.");
        }
        check.run();
        if (!quarantine.ack(device, detail))
            throw Errors.notApplied(Reason.UNKNOWN_HOLD, "The hold changed while it was checked; it stays as it is.");
        JsonObject result = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        if (recorded != null) result.add("recorded", recorded);
        result.add("found", found);
        result.addProperty("next", "Topology writes on this device are admitted again; read with grid.export first.");
        return result;
    }

    private Layout layout(Object graph, Runnable check) {
        return layout(snapshots, values, graph, check, true);
    }

    private static Layout layout(
            GridSnapshotReader snapshots,
            GridSnapshotReader.Access values,
            Object graph,
            Runnable check,
            boolean footprints) {
        List<Object> modules = snapshots.topologyModules(graph, check);
        List<Row> rows = new ArrayList<>(modules.size());
        for (Object module : modules) {
            check.run();
            rows.add(row(values, module, integer(values, X, module), integer(values, Y, module), footprints));
        }
        Layout result = new Layout(modules, rows);
        if (footprints) result.bounds(null, false);
        return result;
    }

    private Row row(Object module, int x, int y) {
        return row(values, module, x, y, true);
    }

    private static Row row(GridSnapshotReader.Access values, Object module, int x, int y, boolean footprints) {
        Object id = values.read(INSTANCE_ID, module), descriptor = values.read(DESCRIPTOR, module);
        Object typeId = descriptor == null ? null : values.read(TYPE_ID, descriptor);
        if (!(id instanceof UUID) || !(typeId instanceof UUID))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Insertion requires native instance and type UUIDs.");
        return new Row(
                module,
                (UUID) id,
                (UUID) typeId,
                x,
                y,
                footprints ? integer(values, WIDTH, module) : 0,
                footprints ? integer(values, HEIGHT, module) : 0);
    }

    private static int integer(GridSnapshotReader.Access values, GridSnapshotReader.Field field, Object module) {
        Object value = values.read(field, module);
        if (!(value instanceof Integer))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Insertion geometry reader is unavailable: " + field);
        return (Integer) value;
    }

    private static final class Row {
        final Object module;
        final UUID id, typeId;
        final int x, y, width, height;

        Row(Object module, UUID id, UUID typeId, int x, int y, int width, int height) {
            this.module = module;
            this.id = id;
            this.typeId = typeId;
            this.x = x;
            this.y = y;
            this.width = width;
            this.height = height;
        }

        void identity(Row actual) {
            identity(actual, true);
        }

        void identity(Row actual, boolean footprint) {
            if (actual == null
                    || module != actual.module
                    || !id.equals(actual.id)
                    || !typeId.equals(actual.typeId)
                    || footprint && (width != actual.width || height != actual.height))
                throw Errors.notApplied(Reason.TARGET_CHANGED, "Native insertion membership/type/footprint changed.");
        }
    }

    private static final class Layout {
        final List<Object> modules;
        final List<Row> rows;
        private final Map<UUID, Row> index = new HashMap<>();

        Layout(List<Object> modules, List<Row> rows) {
            this.modules = modules;
            this.rows = rows;
            for (Row row : rows) index.putIfAbsent(row.id, row);
        }

        Row find(UUID id) {
            return index.get(id);
        }

        void capacity() {
            capacity(1);
        }

        void capacity(int extra) {
            if (rows.size() + extra > GridTopologyContext.MAX_MODULES)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS,
                        "Insertion requires destination module count plus " + extra + " <="
                                + GridTopologyContext.MAX_MODULES + " before loading and placement.");
        }
        /** Requested anchors only (footprints are unknown before loading): int32 endpoints and the occupied y-span. */
        void requested(List<Request> requests) {
            long minY = Long.MAX_VALUE, maxY = Long.MIN_VALUE;
            for (Row row : rows) {
                minY = Math.min(minY, row.y);
                maxY = Math.max(maxY, (long) row.y + row.height);
            }
            for (Request request : requests) {
                checked((long) request.x + 1);
                checked((long) request.y + 1);
                minY = Math.min(minY, request.y);
                maxY = Math.max(maxY, (long) request.y + 1);
            }
            if (maxY - minY > GridModuleWriter.MAX_Y_SPAN)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS, "Insertion occupied y-span exceeds 65536 before native allocation.");
        }

        void same(Layout actual) {
            same(actual, true);
        }

        void same(Layout actual, boolean footprint) {
            if (rows.size() != actual.rows.size())
                throw Errors.notApplied(
                        Reason.TARGET_CHANGED, "Native destination membership changed during insertion.");
            for (Row row : rows) {
                Row now = actual.find(row.id);
                row.identity(now, footprint);
                if (now.x != row.x || now.y != row.y)
                    throw Errors.notApplied(
                            Reason.TARGET_CHANGED, "Native destination layout changed during insertion.");
            }
        }

        void inserted(Layout actual, Row incoming) {
            if (actual.rows.size() != rows.size() + 1)
                throw Errors.notApplied(
                        Reason.READBACK_MISMATCH, "Later graph did not contain exactly one additional module.");
            for (Row row : rows) rightward(row, actual.find(row.id), true);
            // Variable-size modules (Merge, Sum, ...) size themselves once attached: the detached footprint is not an
            // invariant. Survivors stay exact; the after layout re-checks every footprint and bound.
            rightward(incoming, actual.find(incoming.id), false);
        }

        /**
         * Another type: one module for one, the replacing module at the replaced one's row and not left of it. The same
         * type keeps the replaced module (its state copied in) and the membership as it was. Survivors as in insertion.
         */
        void replaced(Layout actual, Row old, Row incoming) {
            if (actual.rows.size() != rows.size())
                throw Errors.notApplied(
                        Reason.READBACK_MISMATCH,
                        "Later graph does not hold the same number of modules after replace.");
            boolean other = actual.find(incoming.id) != null;
            if (other == (actual.find(old.id) != null))
                throw Errors.notApplied(
                        Reason.READBACK_MISMATCH,
                        "Later graph does not hold exactly one of the replaced and replacing modules.");
            for (Row row : rows) if (row != old) rightward(row, actual.find(row.id), true);
            if (other) rightward(incoming, actual.find(incoming.id), false);
            else rightward(old, actual.find(old.id), false);
        }

        private static void rightward(Row before, Row after, boolean footprint) {
            before.identity(after, footprint);
            if (after.y != before.y || after.x < before.x)
                throw Errors.notApplied(
                        Reason.READBACK_MISMATCH,
                        "Native insertion layout violates absolute-row/rightward-reflow invariants.");
        }

        void bounds(Row incoming) {
            bounds(incoming, true);
        }

        void bounds(Row incoming, boolean prospectiveReflow) {
            long minY = Long.MAX_VALUE, maxY = Long.MIN_VALUE, maxX = Long.MIN_VALUE, widths = 0;
            int size = rows.size() + (incoming == null ? 0 : 1);
            for (int i = 0; i < size; i++) {
                Row row = i == rows.size() ? incoming : rows.get(i);
                if (row.width <= 0 || row.height <= 0)
                    throw Errors.notApplied(Reason.OUT_OF_BOUNDS, "Insertion requires positive native footprints.");
                checked((long) row.x + row.width);
                checked((long) row.y + row.height);
                minY = Math.min(minY, row.y);
                maxY = Math.max(maxY, (long) row.y + row.height);
                maxX = Math.max(maxX, row.x);
                widths += row.width;
            }
            if (size == 0) return;
            if (maxY - minY > GridModuleWriter.MAX_Y_SPAN)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS, "Insertion occupied y-span exceeds 65536 before native allocation.");
            if (prospectiveReflow)
                checked(maxX + widths); // Preallocation bound, not a second hypothetical reflow of the observed result.
        }

        private static void checked(long value) {
            if (value < Integer.MIN_VALUE || value > Integer.MAX_VALUE)
                throw Errors.notApplied(
                        Reason.OUT_OF_BOUNDS,
                        "Insertion endpoint or cumulative horizontal reflow could overflow int32.");
        }
    }
}
