package dev.bitwigagent.grid;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;
import dev.bitwigagent.core.BoundedJson;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.HostModule;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.PortHandle;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Scheduler;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.device.ReachedRefs;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.TransportSafety;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.UUID;
import java.util.function.Consumer;
import java.util.function.Function;

/** Strict RPC boundary and observed public-device targeting; native operations use a separate adapter. */
public final class GridModule implements HostModule {
    private static final String UUID_PATTERN =
            "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";
    private static final Map<String, Route<?>> ROUTES = Map.ofEntries(
            Map.entry(
                    "grid.catalog",
                    Route.sync(
                            TargetMode.NONE,
                            false,
                            GridModule::parseCatalog,
                            (req, exec) -> exec.adapter.catalog(req.query, req.offset, req.limit, exec.check))),
            Map.entry(
                    "grid.get",
                    Route.sync(
                            TargetMode.ROOT_DEVICE,
                            false,
                            GridModule::parseSnapshot,
                            (req, exec) -> exec.adapter.snapshot(
                                    exec.source(),
                                    req.offset,
                                    req.limit,
                                    req.includeParameters,
                                    req.diagnostics,
                                    req.moduleIds,
                                    req.full,
                                    exec.check))),
            Map.entry(
                    "grid.parameters.set",
                    Route.sync(
                            TargetMode.ROOT_DEVICE,
                            true,
                            GridModule::parseParameterWrite,
                            (req, exec) -> req.entries != null
                                    ? exec.adapter.setParameters(
                                            exec.source(),
                                            req.entries,
                                            exec::remaining,
                                            exec.check,
                                            exec.markDispatched)
                                    : GridDiff.shape(
                                            exec.adapter.setParameter(
                                                    exec.source(),
                                                    req.moduleId,
                                                    req.parameterId,
                                                    req.single,
                                                    exec.check,
                                                    exec.markDispatched),
                                            true))),
            Map.entry(
                    "grid.modules.move",
                    Route.topology(
                            GridModule::parseMove,
                            (req, exec, complete, fail) -> exec.adapter.moveModule(
                                    exec.source(),
                                    req.moduleId,
                                    req.move,
                                    exec.check,
                                    exec.markDispatched,
                                    complete,
                                    fail))),
            Map.entry(
                    "grid.modules.delete",
                    Route.topology(
                            GridModule::parseDelete,
                            (moduleId, exec, complete, fail) -> exec.adapter.deleteModule(
                                    exec.source(), moduleId, exec.check, exec.markDispatched, complete, fail))),
            Map.entry("grid.modules.insert", Route.topology(GridModule::parseInsert, (req, exec, complete, fail) -> {
                if (req.batch != null)
                    exec.adapter.insertModules(
                            exec.source(), req.batch, exec::remaining, exec.check, exec.markDispatched, complete, fail);
                else
                    exec.adapter.insertModule(
                            exec.source(), req.single, exec.check, exec.markDispatched, complete, fail);
            })),
            Map.entry(
                    "grid.modules.replace",
                    Route.topology(
                            GridModule::parseReplace,
                            (req, exec, complete, fail) -> exec.adapter.insertModule(
                                    exec.source(), req, exec.check, exec.markDispatched, complete, fail))),
            Map.entry(
                    "grid.modules.set",
                    Route.topology(
                            GridModule::parseRename,
                            (req, exec, complete, fail) -> exec.adapter.renameModule(
                                    exec.source(),
                                    req.moduleId,
                                    req.name,
                                    exec.check,
                                    exec.markDispatched,
                                    complete,
                                    fail))),
            Map.entry(
                    "grid.connections.set", Route.topology(GridModule::parseConnection, (req, exec, complete, fail) -> {
                        if (req.batch != null)
                            exec.adapter.setConnections(
                                    exec.source(),
                                    req.batch,
                                    exec::remaining,
                                    exec.check,
                                    exec.markDispatched,
                                    complete,
                                    fail);
                        else
                            exec.adapter.setConnection(
                                    exec.source(), req.single, exec.check, exec.markDispatched, complete, fail);
                    })),
            Map.entry(
                    "grid.voicing.get",
                    Route.sync(TargetMode.ROOT_DEVICE, false, GridModule::parseVoicingGet, (fullDetail, exec) -> {
                        JsonObject value = exec.adapter.voicing(exec.source(), exec.check);
                        if (!fullDetail) value.remove("editContext");
                        return value;
                    })),
            Map.entry(
                    "grid.voicing.set",
                    Route.sync(
                            TargetMode.ROOT_DEVICE,
                            true,
                            GridModule::parseVoicingSet,
                            (req, exec) ->
                                    exec.adapter.setVoicing(exec.source(), req, exec.check, exec.markDispatched))),
            Map.entry(
                    "devices.remote.define",
                    new Route<>(
                            TargetMode.REMOTE_OWNER,
                            true,
                            GridModule::parseRemoteDefine,
                            (module, op, adapter, ticket, request, isWrite) -> {
                                if (ticket.owner() instanceof DeviceSources.Controls) request.place(module.sources);
                                module.execute(
                                        op,
                                        adapter,
                                        ticket,
                                        isWrite,
                                        exec -> exec.deliver(adapter.defineRemotePage(
                                                exec.owner(), request, exec.check, exec.markDispatched)));
                            })),
            Map.entry(
                    "devices.remote.delete",
                    Route.sync(
                            TargetMode.REMOTE_OWNER,
                            true,
                            GridModule::parseRemoteDelete,
                            (page, exec) -> exec.adapter.deleteRemotePage(
                                    exec.owner(), page, exec.check, exec.markDispatched))));
    private static final Route<RemoteGetRequest> REMOTE_GET = new Route<>(
            TargetMode.REMOTE_OWNER,
            false,
            GridModule::parseRemoteGet,
            (module, op, adapter, ticket, request, isWrite) -> {
                ReachedRefs reached = new ReachedRefs(module.sources);
                module.execute(
                        op,
                        adapter,
                        ticket,
                        isWrite,
                        exec -> exec.deliver(adapter.readRemotePages(
                                exec.owner(), request.device, request.page, reached, exec.check)));
            });
    static final Set<String> METHODS = ROUTES.keySet();
    private final Scheduler scheduler;
    private final DeviceSources sources;
    private final TransportSafety transportSafety;
    private final PortHandle<GridAdapter> adapter;

    public GridModule(
            Scheduler scheduler,
            DeviceSources sources,
            TransportSafety transportSafety,
            PortHandle<GridAdapter> adapter) {
        this.scheduler = scheduler;
        this.sources = sources;
        this.transportSafety = transportSafety;
        this.adapter = adapter;
    }

    @Override
    public Set<String> methods() {
        return METHODS;
    }

    @Override
    public void validate(String method, JsonObject params) {
        validateParams(method, params);
    }

    public static void validateParams(String method, JsonObject p) {
        route(method).parse.apply(p);
    }

    private static Route<?> route(String method) {
        Route<?> route = ROUTES.get(method);
        if (route == null) throw Errors.notApplied(Reason.UNKNOWN_METHOD, "Unknown Grid operation.");
        return route;
    }

    /** The target of a Grid method is a device ref; the schema has already checked its shape. */
    static JsonObject deviceRef(JsonObject p) {
        JsonElement target = p.get("target");
        if (target == null || !target.isJsonObject() || !"device".equals(Refs.kind(target.getAsJsonObject())))
            throw Errors.invalid("target must be a device ref.");
        return target.getAsJsonObject();
    }

    @Override
    public void status(HostOperation operation, JsonObject out, boolean full) {
        if (!full) return;
        out.add("grid", adapter.get(operation).capabilities());
    }

    private static boolean graphMode(JsonObject p) {
        if (!p.has("graph")) return false;
        JsonElement value = p.get("graph");
        if (!value.isJsonPrimitive()
                || !value.getAsJsonPrimitive().isString()
                || !(value.getAsString().equals("diff") || value.getAsString().equals("full")))
            throw Errors.notApplied(Reason.INVALID_PARAMS, "graph must be \"diff\" or \"full\".");
        return value.getAsString().equals("full");
    }

    private static Set<String> moduleIds(JsonObject p) {
        JsonElement value = p.get("moduleIds");
        if (!value.isJsonArray()
                || value.getAsJsonArray().size() < 1
                || value.getAsJsonArray().size() > 256)
            throw Errors.notApplied(Reason.INVALID_PARAMS, "moduleIds must be an array of 1..256 canonical UUIDs.");
        Set<String> ids = new HashSet<>();
        for (JsonElement item : value.getAsJsonArray()) {
            if (!item.isJsonPrimitive()
                    || !item.getAsJsonPrimitive().isString()
                    || !item.getAsString().matches(UUID_PATTERN))
                throw Errors.notApplied(Reason.INVALID_PARAMS, "moduleIds must be an array of 1..256 canonical UUIDs.");
            ids.add(item.getAsString().toLowerCase(Locale.ROOT));
        }
        return ids;
    }

    private static List<GridParameterWriter.Entry> batch(JsonObject p) {
        List<GridParameterWriter.Entry> entries = new ArrayList<>();
        Set<String> seen = new HashSet<>();
        for (JsonElement element : p.getAsJsonArray("writes")) {
            JsonObject w = element.getAsJsonObject();
            UUID module = UUID.fromString(w.get("moduleId").getAsString());
            String parameter = w.get("parameterId").getAsString();
            if (!seen.add(module + "/" + parameter))
                throw Errors.notApplied(Reason.INVALID_PARAMS, "writes must not repeat a moduleId/parameterId pair.");
            entries.add(new GridParameterWriter.Entry(module, parameter, GridParameterWriter.Request.parse(w)));
        }
        return entries;
    }

    private static CatalogRequest parseCatalog(JsonObject p) {
        Params.fields(p, Set.of(), Set.of("query", "offset", "limit"));
        String query = "";
        if (p.has("query")) {
            if (!p.get("query").isJsonPrimitive()
                    || !p.get("query").getAsJsonPrimitive().isString())
                throw Errors.notApplied(Reason.INVALID_PARAMS, "query must be a string of at most 128 UTF-16 units.");
            query = p.get("query").getAsString();
            if (query.length() > 128)
                throw Errors.notApplied(Reason.INVALID_PARAMS, "query must be a string of at most 128 UTF-16 units.");
        }
        int offset = p.has("offset") ? Params.integer(p, "offset", 0, 100000) : 0;
        int limit = p.has("limit") ? Params.integer(p, "limit", 1, 256) : 64;
        return new CatalogRequest(query, offset, limit);
    }

    private static SnapshotRequest parseSnapshot(JsonObject p) {
        Params.fields(
                p,
                Set.of("target"),
                Set.of("moduleOffset", "moduleLimit", "includeParameters", "diagnostics", "moduleIds", "full"));
        deviceRef(p);
        boolean full = p.has("full") && Params.bool(p, "full");
        int offset = p.has("moduleOffset") ? Params.integer(p, "moduleOffset", 0, 100000) : 0;
        int limit = p.has("moduleLimit")
                ? Params.integer(p, "moduleLimit", 1, HostLimits.GRID_MODULES)
                : HostLimits.GRID_MODULES;
        boolean includeParameters = !p.has("includeParameters") || Params.bool(p, "includeParameters");
        boolean diagnostics = p.has("diagnostics") && Params.bool(p, "diagnostics");
        Set<String> moduleIds = p.has("moduleIds") ? moduleIds(p) : null;
        return new SnapshotRequest(offset, limit, includeParameters, diagnostics, moduleIds, full);
    }

    private static ParameterWriteRequest parseParameterWrite(JsonObject p) {
        if (p.has("writes")) return new ParameterWriteRequest(batch(p), null, null, null);
        GridParameterWriter.Request single = GridParameterWriter.Request.parse(p);
        return new ParameterWriteRequest(
                null,
                UUID.fromString(p.get("moduleId").getAsString()),
                p.get("parameterId").getAsString(),
                single);
    }

    private static TopologyRequest<MoveRequest> parseMove(JsonObject p) {
        Params.fields(p, Set.of("target", "moduleId", "expectedX", "expectedY", "x", "y"), Set.of("graph"));
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(
                fullGraph, new MoveRequest(parseUuid(p, "moduleId"), GridModuleWriter.Move.parse(p)));
    }

    private static TopologyRequest<UUID> parseDelete(JsonObject p) {
        Params.fields(p, Set.of("target", "moduleId"), Set.of("graph"));
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(fullGraph, parseUuid(p, "moduleId"));
    }

    private static TopologyRequest<InsertRequest> parseInsert(JsonObject p) {
        boolean many = p != null && p.has("modules");
        Params.fields(
                p,
                many ? Set.of("target", "modules") : Set.of("target", "x", "y"),
                many ? Set.of("graph") : Set.of("graph", "typeId", "typeName", "file"));
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(
                fullGraph,
                many
                        ? new InsertRequest(GridInsertionWriter.Request.parseBatch(p), null)
                        : new InsertRequest(null, GridInsertionWriter.Request.parse(p)));
    }

    private static TopologyRequest<GridInsertionWriter.Request> parseReplace(JsonObject p) {
        Params.fields(p, Set.of("target", "moduleId"), Set.of("graph", "typeId", "typeName", "file"));
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(fullGraph, GridInsertionWriter.Request.parseReplace(p));
    }

    private static TopologyRequest<RenameRequest> parseRename(JsonObject p) {
        Params.fields(p, Set.of("target", "moduleId", "expectedCustomName", "customName"), Set.of("graph"));
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(
                fullGraph, new RenameRequest(parseUuid(p, "moduleId"), GridModuleNameWriter.Request.parse(p)));
    }

    private static TopologyRequest<ConnectionRequest> parseConnection(JsonObject p) {
        if (p != null && p.has("connections")) {
            Params.fields(p, Set.of("target", "connections"), Set.of("graph"));
            boolean fullGraph = graphMode(p);
            deviceRef(p);
            return new TopologyRequest<>(
                    fullGraph, new ConnectionRequest(GridConnectionWriter.Request.parseBatch(p), null));
        }
        Set<String> cable = Set.of("target", "targetModuleId", "targetPortKey", "expectedSource", "source");
        if (p == null || !p.keySet().containsAll(cable))
            throw Errors.notApplied(
                    Reason.INVALID_PARAMS,
                    "Connection edits require target, targetModuleId, targetPortKey, expectedSource and source (optional graph); source fields must be explicitly nullable.");
        for (String key : p.keySet())
            if (!key.equals("graph") && !cable.contains(key))
                throw Errors.notApplied(Reason.INVALID_PARAMS, "Unknown parameter: " + key);
        boolean fullGraph = graphMode(p);
        deviceRef(p);
        return new TopologyRequest<>(fullGraph, new ConnectionRequest(null, GridConnectionWriter.Request.parse(p)));
    }

    private static Boolean parseVoicingGet(JsonObject p) {
        Params.fields(p, Set.of("target"), Set.of("detail"));
        boolean full = false;
        if (p.has("detail")) {
            if (!(p.get("detail").isJsonPrimitive()
                    && p.get("detail").getAsJsonPrimitive().isString()
                    && Set.of("summary", "full").contains(p.get("detail").getAsString())))
                throw Errors.notApplied(Reason.INVALID_PARAMS, "detail must be \"summary\" or \"full\".");
            full = p.get("detail").getAsString().equals("full");
        }
        deviceRef(p);
        return full;
    }

    private static GridVoicingWriter.Request parseVoicingSet(JsonObject p) {
        Params.fields(p, Set.of("target", "expected", "set"), Set.of());
        deviceRef(p);
        return GridVoicingWriter.Request.parse(p);
    }

    private static GridRemotePageWriter.Request parseRemoteDefine(JsonObject p) {
        Params.fields(p, Set.of("target", "name", "slots"), Set.of());
        deviceRef(p);
        return GridRemotePageWriter.Request.parse(p);
    }

    private static JsonObject parseRemoteDelete(JsonObject p) {
        Params.fields(p, Set.of("target"), Set.of());
        return GridRemotePageWriter.Request.page(p);
    }

    private static RemoteGetRequest parseRemoteGet(JsonObject p) {
        return new RemoteGetRequest(deviceOf(p), p.has("page") ? p.get("page").getAsInt() : null);
    }

    @Override
    public void dispatch(HostOperation op, String method, JsonObject p) {
        scheduler.check(op);
        GridAdapter adapter = this.adapter.get(op);
        Route<?> route = method.equals("devices.remote.get") ? REMOTE_GET : route(method);
        route.dispatch(this, op, adapter, p);
    }

    private DeviceSources.ReadTicket resolveTarget(TargetMode mode, JsonObject p) {
        if (mode == TargetMode.NONE) return null;
        return target(p, mode == TargetMode.REMOTE_OWNER);
    }

    private void execute(
            HostOperation op,
            GridAdapter adapter,
            DeviceSources.ReadTicket target,
            boolean writing,
            Consumer<Execution> nativeAction) {
        Runnable safety = writing ? () -> transportSafety.recheck(op) : null;
        guard(op, target);
        scheduler.runNative(
                op,
                adapter::execute,
                () -> {
                    Runnable check = () -> {
                        scheduler.check(op);
                        if (target != null) target.check();
                        if (writing) safety.run();
                    };
                    check.run();
                    nativeAction.accept(new Execution(op, adapter, target, safety, writing, check));
                },
                error -> Errors.nativeFailure("Grid operation", error));
    }

    public void ackTopology(HostOperation op, String device) {
        scheduler.check(op);
        String trackId = device.substring(0, device.indexOf('/'));
        GridAdapter adapter = this.adapter.get(op);
        boolean complete = sources.completeTrackWindow();
        boolean present = sources.hasTrack(trackId);
        List<DeviceSources.RootReadTicket> targets = !present && complete ? List.of() : sources.rootReads(trackId);
        boolean canOrphan = complete && (!present || sources.completeDeviceWindow(trackId, targets.size()));
        scheduler.runNative(op, adapter::execute, () -> {
            for (DeviceSources.RootReadTicket target : targets) {
                Runnable check = () -> {
                    scheduler.check(op);
                    target.check();
                };
                check.run();
                JsonObject value = adapter.ackTopology(target.source, device, check);
                if (value != null) {
                    deliver(op, target, () -> {}, true, check, value);
                    return;
                }
            }
            if (canOrphan) {
                Runnable check = () -> scheduler.check(op);
                JsonObject value = adapter.ackOrphanedTopology(device, sources.projectName(), check);
                if (value != null) {
                    deliver(op, null, () -> {}, false, check, value);
                    return;
                }
            }
            scheduler.fail(
                    op,
                    Errors.notApplied(
                            Reason.UNKNOWN_HOLD,
                            "No observed Grid device on track " + trackId + " has this topology hold.",
                            "status lists the holds, including the held devices."));
        });
    }

    private void deliver(
            HostOperation op,
            DeviceSources.ReadTicket target,
            Runnable safety,
            boolean writing,
            Runnable check,
            JsonObject value) {
        check.run();
        // No native model, stream, or mutable JSON crosses the document-to-controller boundary.
        final String serialized = BoundedJson.serialize(
                value,
                HostLimits.RESPONSE_CHARS,
                Reason.OUT_OF_BOUNDS,
                "Grid response exceeds bounded transport size; reduce moduleLimit or exclude parameters.");
        check.run();
        scheduler.schedule(
                op,
                () -> {
                    guard(op, target);
                    if (writing) safety.run();
                    JsonObject result = JsonParser.parseString(serialized).getAsJsonObject();
                    if (target != null) result.add("target", target.owner().ref());
                    op.result.complete(result);
                },
                0);
    }

    /**
     * The root device a ref names (target_not_found or target_changed otherwise), or a track's Track Controls. A device
     * inside a chain is read below its root device for Remote Controls pages ({@code nested}); a Grid device inside a
     * chain is not read.
     */
    private DeviceSources.ReadTicket target(JsonObject p, boolean nested) {
        JsonObject ref = deviceOf(p);
        if (DeviceSources.controls(ref)) return sources.read(sources.owner(ref));
        if (!NativeChains.nested(ref)) return sources.rootRead(sources.device(ref, true));
        if (!nested)
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Grid devices inside a chain are not addressed.");
        return sources.rootRead(sources.device(NativeChains.rootDevice(ref), false));
    }

    /** The device ref a request addresses: its target, or the device of the Remote Controls page it deletes. */
    private static JsonObject deviceOf(JsonObject p) {
        JsonObject target = p.getAsJsonObject("target");
        return Refs.kind(target).equals("remotePage") ? target.getAsJsonObject("device") : target;
    }

    private void guard(HostOperation op, DeviceSources.ReadTicket target) {
        scheduler.check(op);
        if (target != null) sources.guard(target);
    }

    static void canonicalUuid(JsonObject p, String key) {
        if (!Params.string(p, key).matches(UUID_PATTERN))
            throw Errors.notApplied(Reason.INVALID_PARAMS, key + " must be a canonical UUID.");
    }

    private static UUID parseUuid(JsonObject p, String key) {
        canonicalUuid(p, key);
        return UUID.fromString(p.get(key).getAsString());
    }

    private enum TargetMode {
        NONE,
        ROOT_DEVICE,
        REMOTE_OWNER
    }

    @FunctionalInterface
    private interface SyncAction<R> {
        JsonObject run(R request, Execution exec);
    }

    @FunctionalInterface
    private interface TopologyAction<R> {
        void run(R request, Execution exec, Consumer<JsonObject> complete, Consumer<Throwable> fail);
    }

    @FunctionalInterface
    private interface Handler<R> {
        void handle(
                GridModule module,
                HostOperation op,
                GridAdapter adapter,
                DeviceSources.ReadTicket target,
                R request,
                boolean write);
    }

    private static final class Route<R> {
        final TargetMode target;
        final boolean write;
        final Function<JsonObject, R> parse;
        final Handler<R> handler;

        private Route(TargetMode target, boolean write, Function<JsonObject, R> parse, Handler<R> handler) {
            this.target = target;
            this.write = write;
            this.parse = parse;
            this.handler = handler;
        }

        void dispatch(GridModule module, HostOperation op, GridAdapter adapter, JsonObject params) {
            R request = parse.apply(params);
            DeviceSources.ReadTicket ticket = module.resolveTarget(target, params);
            handler.handle(module, op, adapter, ticket, request, write);
        }

        static <R> Route<R> sync(
                TargetMode target, boolean write, Function<JsonObject, R> parse, SyncAction<R> action) {
            return new Route<>(
                    target,
                    write,
                    parse,
                    (module, op, adapter, ticket, request, isWrite) -> module.execute(
                            op, adapter, ticket, isWrite, exec -> exec.deliver(action.run(request, exec))));
        }

        static <R> Route<TopologyRequest<R>> topology(
                Function<JsonObject, TopologyRequest<R>> parse, TopologyAction<R> action) {
            return new Route<>(
                    TargetMode.ROOT_DEVICE,
                    true,
                    parse,
                    (module, op, adapter, ticket, request, isWrite) -> module.execute(
                            op,
                            adapter,
                            ticket,
                            isWrite,
                            exec -> action.run(
                                    request.payload,
                                    exec,
                                    value -> exec.deliver(GridDiff.shape(value, request.fullGraph)),
                                    exec::fail)));
        }
    }

    private final class Execution {
        final HostOperation op;
        final GridAdapter adapter;
        final DeviceSources.ReadTicket target;
        final Runnable safety;
        final boolean writing;
        final Runnable check;
        final Runnable markDispatched;

        Execution(
                HostOperation op,
                GridAdapter adapter,
                DeviceSources.ReadTicket target,
                Runnable safety,
                boolean writing,
                Runnable check) {
            this.op = op;
            this.adapter = adapter;
            this.target = target;
            this.safety = safety;
            this.writing = writing;
            this.check = check;
            this.markDispatched = () -> {
                check.run();
                op.markDispatched();
            };
        }

        DeviceSources.Source source() {
            return (DeviceSources.Source) target.owner();
        }

        DeviceSources.Owner owner() {
            return target.owner();
        }

        long remaining() {
            return scheduler.remaining(op.deadline);
        }

        void deliver(JsonObject value) {
            GridModule.this.deliver(op, target, safety, writing, check, value);
        }

        void fail(Throwable error) {
            scheduler.fail(op, error);
        }
    }

    private static final class TopologyRequest<T> {
        final boolean fullGraph;
        final T payload;

        TopologyRequest(boolean fullGraph, T payload) {
            this.fullGraph = fullGraph;
            this.payload = payload;
        }
    }

    private static final class CatalogRequest {
        final String query;
        final int offset;
        final int limit;

        CatalogRequest(String query, int offset, int limit) {
            this.query = query;
            this.offset = offset;
            this.limit = limit;
        }
    }

    private static final class SnapshotRequest {
        final int offset;
        final int limit;
        final boolean includeParameters;
        final boolean diagnostics;
        final Set<String> moduleIds;
        final boolean full;

        SnapshotRequest(
                int offset,
                int limit,
                boolean includeParameters,
                boolean diagnostics,
                Set<String> moduleIds,
                boolean full) {
            this.offset = offset;
            this.limit = limit;
            this.includeParameters = includeParameters;
            this.diagnostics = diagnostics;
            this.moduleIds = moduleIds;
            this.full = full;
        }
    }

    private static final class ParameterWriteRequest {
        final List<GridParameterWriter.Entry> entries;
        final UUID moduleId;
        final String parameterId;
        final GridParameterWriter.Request single;

        ParameterWriteRequest(
                List<GridParameterWriter.Entry> entries,
                UUID moduleId,
                String parameterId,
                GridParameterWriter.Request single) {
            this.entries = entries;
            this.moduleId = moduleId;
            this.parameterId = parameterId;
            this.single = single;
        }
    }

    private static final class MoveRequest {
        final UUID moduleId;
        final GridModuleWriter.Move move;

        MoveRequest(UUID moduleId, GridModuleWriter.Move move) {
            this.moduleId = moduleId;
            this.move = move;
        }
    }

    private static final class InsertRequest {
        final List<GridInsertionWriter.Request> batch;
        final GridInsertionWriter.Request single;

        InsertRequest(List<GridInsertionWriter.Request> batch, GridInsertionWriter.Request single) {
            this.batch = batch;
            this.single = single;
        }
    }

    private static final class RenameRequest {
        final UUID moduleId;
        final GridModuleNameWriter.Request name;

        RenameRequest(UUID moduleId, GridModuleNameWriter.Request name) {
            this.moduleId = moduleId;
            this.name = name;
        }
    }

    private static final class ConnectionRequest {
        final List<GridConnectionWriter.Request> batch;
        final GridConnectionWriter.Request single;

        ConnectionRequest(List<GridConnectionWriter.Request> batch, GridConnectionWriter.Request single) {
            this.batch = batch;
            this.single = single;
        }
    }

    private static final class RemoteGetRequest {
        final JsonObject device;
        final Integer page;

        RemoteGetRequest(JsonObject device, Integer page) {
            this.device = device;
            this.page = page;
        }
    }
}
