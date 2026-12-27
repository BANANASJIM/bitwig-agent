package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.device.DirectParameters;
import dev.bitwigagent.device.ModulatorEditor;
import dev.bitwigagent.device.ModulatorSnapshotReader;
import dev.bitwigagent.device.TrackParameters;
import dev.bitwigagent.grid.GridNames;
import dev.bitwigagent.grid.GridParameterContext;
import dev.bitwigagent.grid.GridSnapshotReader;
import dev.bitwigagent.grid.GridTopologyContext;
import dev.bitwigagent.host.DeviceSources;
import dev.bitwigagent.host.NativeReadContext;
import java.io.File;
import java.lang.reflect.*;
import java.util.*;
import java.util.function.Consumer;

/**
 * Exact public descriptors for device-modulator edits. Each native operation is the one Bitwig itself uses:
 * the modulator browser's insertion point (as in Bitwig's own TestModulatorGrid), modulation source add/clear (each
 * wrapped in a named native undo transaction), the auxiliary device grid's delete (shared with Grid module delete)
 * and the external-controller raw write already used for Grid parameters. A device's own (direct) parameters come
 * from {@link NativeDirectParameters}.
 */
public final class NativeModulatorEditAccess implements ModulatorEditor.Access {
    private final NativeHost.Access bindings;
    private final DeviceSources.Native targets;
    private final GridSnapshotReader grid;
    private final NativeGridParameterContext parameterContextAccess;
    private final NativeReadContext readContexts;
    private final GridParameterContext parameterContexts;
    private final GridTopologyContext topologyContexts;
    private final NativeGridParameterWriter rawWriter;
    private final NativeDirectParameters direct;
    private final NativeTrackParameters reach;
    private final NativeGridAdapter gridAccess;
    private final Class<?> modulatorType,
            moduleType,
            deviceType,
            sourceType,
            targetType,
            componentType,
            mappingType,
            insertionType,
            listenerType;
    /**
     * The source class itself and its labelled subclass (a source carrying a label panel); neither overrides the
     * mapping operations.
     */
    private final Set<Class<?>> sourceClasses;

    private final Method collection,
            count,
            index,
            id,
            name,
            contents,
            typeId,
            children,
            x,
            y,
            height,
            identifier,
            owner,
            path;
    private final Method mappings,
            mappingTarget,
            targetParameter,
            amount,
            transfer,
            enabled,
            polyphonic,
            scaled,
            modulationRange,
            range;
    private final Method accepts, skipped, map, unmap, delete, insertionPoint, insertFile, singleton, resource, catalog;
    private final Method entryId, entryName, entryKind;
    private final Object noModifiers;
    private final String completed;
    private final Class<?> transferType;
    private static final String[] TARGET_LIFECYCLE = {
        "deviceDeleted", "containerDeleted", "ownerDeleted", "parameterDeleted", "projectDeleted"
    };
    private static final String UPDATE_LABEL = "Change Modulation";
    private final LazyBinding<Update> update = new LazyBinding<>("Exact modulation mapping setters unavailable: ");

    public NativeModulatorEditAccess(NativeHost.Access bindings, NativeGridAdapter gridAccess)
            throws ReflectiveOperationException {
        this.bindings = bindings;
        direct = new NativeDirectParameters(bindings);
        reach = new NativeTrackParameters(bindings);
        this.gridAccess = gridAccess;
        targets = new DeviceSources.Native(new NativeDeviceTargetAccess(bindings));
        grid = new GridSnapshotReader(gridAccess);
        parameterContextAccess = new NativeGridParameterContext(bindings, null, null, gridAccess.stepArrays(), null);
        readContexts = new NativeReadContext(parameterContextAccess);
        parameterContexts = new GridParameterContext(parameterContextAccess);
        topologyContexts = new GridTopologyContext(new NativeGridTopologyContext(bindings));
        rawWriter = new NativeGridParameterWriter(bindings);
        bindings.requireModelThreadAvailable();
        Class<?> collectionType = bindings.type("modulator.collection"),
                contentsType = bindings.type("modulator.content");
        modulatorType = bindings.type("modulator");
        moduleType = bindings.type("grid.module");
        deviceType = bindings.type("device");
        sourceType = bindings.type("modulation.source");
        targetType = bindings.type("parameter");
        componentType = bindings.type("routing.component");
        mappingType = bindings.type("modulation.mapping");
        Class<?> source = bindings.type("modulation.sourceBase"),
                mapping = bindings.type("modulation.mappingBase"),
                reference = bindings.type("parameter.reference");
        Class<?> labelled = bindings.type("modulation.labelledSource");
        if (labelled.getSuperclass() != bindings.type("modulation.panelSource")
                || labelled.getSuperclass().getSuperclass() != sourceType)
            throw new NoSuchMethodException("Inspected labelled modulation source ancestry differs.");
        sourceClasses = Set.of(sourceType, labelled);
        transferType = bindings.type("modulation.transfer");
        if (!transferType.isEnum() || transferType.getEnumConstants().length != ModulatorEditor.TRANSFERS.size())
            throw new NoSuchMethodException("Inspected transfer-function enum differs.");
        for (Object constant : transferType.getEnumConstants())
            if (!ModulatorEditor.TRANSFERS.contains(((Enum<?>) constant).name().toLowerCase(Locale.ROOT)))
                throw new NoSuchMethodException("Inspected transfer-function constants differ.");
        if (!source.isAssignableFrom(sourceType) || !mapping.isAssignableFrom(mappingType))
            throw new NoSuchMethodException("Inspected modulation source/mapping ancestry differs.");
        collection = bindings.exactMethod("device.modulators", collectionType, false);
        count = bindings.exactMethod("modulator.collection.count", int.class, false);
        index = bindings.exactMethod("modulator.collection.get", modulatorType, false, int.class);
        id = bindings.exactMethod("modulator.id", UUID.class, false);
        name = bindings.exactMethod("modulator.name", String.class, false);
        contents = bindings.exactMethod("modulator.contents", contentsType, false);
        typeId = bindings.exactMethod("modulator.content.typeId", UUID.class, false);
        children = bindings.exactMethod("modulator.content.children", List.class, false);
        x = bindings.exactMethod("modulator.x", int.class, false);
        y = bindings.exactMethod("modulator.y", int.class, false);
        height = bindings.exactMethod("modulator.height", int.class, false);
        identifier = bindings.exactMethod("document.identified.id", String.class, false);
        owner = bindings.exactMethod("model.object.ancestor", Object.class, false, Class.class);
        path = bindings.exactMethod("model.node.path", String.class, false);
        mappings = bindings.exactMethod("modulation.sourceBase.mappings", List.class, false);
        mappingTarget = bindings.exactMethod("modulation.mappingBase.target", reference, false);
        targetParameter = bindings.exactMethod("parameter.reference.parameter", targetType, false);
        amount = bindings.exactMethod("modulation.mappingBase.amount", double.class, false);
        transfer = bindings.exactMethod("modulation.mappingBase.transfer", transferType, false);
        enabled = bindings.exactMethod("modulation.mappingBase.enabled", boolean.class, false);
        polyphonic = bindings.exactMethod("modulation.mappingBase.polyphonic", boolean.class, false);
        scaled = bindings.exactMethod("modulation.mappingBase.scaled", boolean.class, false);
        Class<?> rangeOwner = bindings.type("parameter.range");
        modulationRange = bindings.exactMethod("parameter.modulationRange", rangeOwner, false);
        range = bindings.exactMethod("parameter.range.span", double.class, false);
        accepts = bindings.exactMethod(
                "modulation.source.accepts", boolean.class, false, bindings.type("parameter.target"));
        skipped = bindings.exactMethod("model.element.skipped", boolean.class, false);
        map = NativeModulationMap.bind(bindings, sourceClasses);
        // A public final wrapper: "Clear modulation".
        unmap = bindings.exactMethod("modulation.sourceBase.unmap", void.class, false, targetType);
        if (!Modifier.isFinal(unmap.getModifiers()))
            throw new NoSuchMethodException("Inspected public final modulation wrappers changed.");
        // A transaction "auxiliary_device_grid.operations.delete_modulators", shared with Grid module delete.
        delete = bindings.exactMethod("device.componentList.delete", void.class, false, List.class);
        Class<?> point = bindings.type("modulator.insertionPoint");
        insertionType = point;
        insertionPoint = bindings.exactMethod(
                "modulator.collection.insertionPoint",
                point,
                false,
                int.class,
                int.class,
                bindings.type("insertion.anchor"));
        listenerType = bindings.type("async.task");
        if (!listenerType.isInterface())
            throw new NoSuchMethodException("Inspected insertion listener is not an interface.");
        completed = bindings.name("async.task.completed");
        Class<?> modifiers = bindings.type("insertion.modifiers");
        insertFile = bindings.exactMethod(
                "insertion.point.insertFile", boolean.class, false, File.class, modifiers, listenerType);
        noModifiers = bindings.exactConstant("insertion.modifiers.none", modifiers);
        Class<?> app = bindings.type("app");
        singleton = bindings.exactMethod("app.singleton", app, true);
        resource = bindings.exactMethod("app.resource", File.class, false, UUID.class);
        catalog = bindings.exactMethod("catalog.entries", List.class, true);
        entryId = bindings.exactMethod("catalog.entry.id", UUID.class, false);
        entryName = bindings.exactMethod("catalog.entry.name", String.class, false);
        entryKind = bindings.exactMethod("catalog.entry.kind", bindings.type("catalog.kind"), false);
    }

    @Override
    public void documentThread() {
        bindings.documentThread();
    }

    @Override
    public void provenance(JsonObject out) {
        bindings.provenance(out);
    }

    @Override
    public void execute(Runnable task) {
        bindings.execute(task);
    }

    @Override
    public Object device(DeviceSources.Owner source, Runnable check) {
        return targets.capture(source, check).device;
    }

    @Override
    public void guardDevice(DeviceSources.Owner source, Object device, Runnable check) {
        DeviceSources.Native.Capture now = targets.capture(source, check);
        if (now.device != device)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The device changed during the operation.");
    }

    @Override
    public Object collection(Object device) {
        Object value = bindings.invoke(collection, device);
        if (value != null) bindings.requireModelThread(value);
        return value;
    }

    @Override
    public List<Object> modulators(Object collection) {
        int size = (Integer) bindings.invoke(count, collection);
        if (size < 0 || size > ModulatorSnapshotReader.MAX_MODULATORS)
            throw Errors.notApplied(Reason.OUT_OF_BOUNDS, "Primary modulator collection size is outside 0..4096.");
        List<Object> result = new ArrayList<>(size);
        for (int i = 0; i < size; i++) {
            Object member = bindings.invoke(index, collection, i);
            if (member == null || member.getClass() != modulatorType)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown primary modulator model.");
            bindings.requireModelThread(member);
            result.add(member);
        }
        return result;
    }

    @Override
    public UUID id(Object modulator) {
        return (UUID) bindings.invoke(id, modulator);
    }

    @Override
    public String name(Object modulator) {
        return text(bindings.invoke(name, modulator));
    }

    @Override
    public UUID typeId(Object modulator) {
        Object value = bindings.invoke(contents, modulator);
        return value == null ? null : (UUID) bindings.invoke(typeId, value);
    }

    @Override
    public int[] cell(Object modulator) {
        return new int[] {
            (Integer) bindings.invoke(x, modulator),
            (Integer) bindings.invoke(y, modulator),
            1,
            (Integer) bindings.invoke(height, modulator)
        };
    }

    @Override
    public List<Object> children(Object modulator) {
        Object value = bindings.invoke(contents, modulator);
        if (value == null) return null;
        Object list = bindings.invoke(children, value);
        if (!(list instanceof List<?>))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Modulator contents children are not a list.");
        List<Object> result = new ArrayList<>(((List<?>) list).size());
        for (Object child : (List<?>) list) {
            if (child != null) bindings.requireModelThread(child);
            result.add(child);
        }
        return result;
    }

    @Override
    public boolean isSource(Object child) {
        return child != null && sourceClasses.contains(child.getClass());
    }

    @Override
    public boolean isTarget(Object child) {
        return targetType.isInstance(child);
    }

    @Override
    public boolean isSidechain(Object child) {
        return componentType.isInstance(child);
    }

    @Override
    public String identifier(Object child) {
        return child != null && identifier.getDeclaringClass().isInstance(child)
                ? text(bindings.invoke(identifier, child))
                : null;
    }

    @Override
    public Object owner(Object model, ModulatorEditor.Owner kind) {
        Class<?> type = kind == ModulatorEditor.Owner.MODULATOR
                ? modulatorType
                : kind == ModulatorEditor.Owner.MODULE ? moduleType : deviceType;
        return bindings.invoke(owner, model, type);
    }

    @Override
    public String path(Object model) {
        return text(bindings.invoke(path, model));
    }

    @Override
    public String kind(Object parameter) {
        GridSnapshotReader.Kind kind = grid.detachedKind(parameter);
        if (kind == GridSnapshotReader.Kind.STEP_ARRAY) return "steps";
        return kind == null ? null : kind.name().toLowerCase(Locale.ROOT);
    }

    @Override
    public JsonObject value(Object parameter, Runnable check, Collection<String> unsupported) {
        return grid.detachedParameter(parameter, check, unsupported);
    }

    @Override
    public String modelClass(Object model) {
        return model == null ? "null" : model.getClass().getName();
    }

    @Override
    public List<Object> mappings(Object source) {
        Object list = bindings.invoke(mappings, source);
        if (!(list instanceof List<?>))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Modulation mappings are not a list.");
        List<Object> result = new ArrayList<>();
        for (Object item : (List<?>) list) {
            if (item == null || item.getClass() != mappingType)
                throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown modulation mapping model.");
            result.add(item);
        }
        return result;
    }

    @Override
    public Object mappingTarget(Object mapping) {
        Object reference = bindings.invoke(mappingTarget, mapping);
        return reference == null ? null : bindings.invoke(targetParameter, reference);
    }

    @Override
    public double amount(Object mapping) {
        return (Double) bindings.invoke(amount, mapping);
    }

    @Override
    public String transfer(Object mapping) {
        Object value = bindings.invoke(transfer, mapping);
        if (value == null) return null;
        if (!transferType.isInstance(value))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Unknown transfer-function value.");
        return ((Enum<?>) value).name().toLowerCase(Locale.ROOT);
    }

    @Override
    public boolean enabled(Object mapping) {
        return (Boolean) bindings.invoke(enabled, mapping);
    }

    @Override
    public boolean polyphonic(Object mapping) {
        return (Boolean) bindings.invoke(polyphonic, mapping);
    }

    @Override
    public boolean scaled(Object mapping) {
        return (Boolean) bindings.invoke(scaled, mapping);
    }

    @Override
    public double range(Object target) {
        Object owner = bindings.invoke(modulationRange, target);
        if (owner == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Target has no modulation range descriptor.");
        return (Double) bindings.invoke(range, owner);
    }

    @Override
    public boolean canModulate(Object source, Object target) {
        return !Boolean.TRUE.equals(bindings.invoke(skipped, source))
                && Boolean.TRUE.equals(bindings.invoke(accepts, source, target));
    }

    @Override
    public DirectParameters.Lookup direct() {
        return direct;
    }

    @Override
    public TrackParameters reach() {
        return reach;
    }

    @Override
    public Object remoteSlot(DeviceSources.Owner owner, JsonObject page, int slot, Runnable check) {
        return gridAccess.remoteSlot(owner, page, slot, check);
    }

    @Override
    public Object[] gridParameter(DeviceSources.Source source, UUID moduleId, String parameterId, Runnable check) {
        GridSnapshotReader.ParameterBinding binding = grid.bindParameterIfPresent(source, moduleId, parameterId, check);
        if (binding == null) return null;
        grid.guardParameter(binding);
        return new Object[] {binding.graph, binding.module, binding.parameter};
    }

    @Override
    public String moduleId(Object module) {
        return grid.moduleId(module);
    }

    @Override
    public String moduleName(Object module) {
        String name = grid.moduleRefName(module, () -> {});
        return name == null ? "" : name;
    }

    @Override
    public DeviceSources.Native natives() {
        return targets;
    }

    @Override
    public void requireParameterWritable(
            Object device, Object container, Object owner, Object parameter, Runnable check) {
        GridSnapshotReader.Kind kind = grid.detachedKind(parameter);
        if (kind == null)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, "Only float, integer, enum and boolean controls are supported.");
        parameterContexts.requireWritable(device, container, owner, parameter, kind, null, check);
    }

    @Override
    public void requireMappingTargetWritable(
            Object device, Object container, Object owner, Object parameter, Runnable check) {
        check.run();
        if (!targetType.isInstance(parameter))
            throw Errors.notApplied(Reason.UNSUPPORTED_SCOPE, "Target is not a supported modulation parameter.");
        if (device == null || container == null || owner == null)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "Mapping target lifecycle owner is unavailable.");
        Object project = parameterContextAccess.read(GridParameterContext.Field.PARAMETER_PROJECT, parameter);
        if (project == null) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Owning project is unavailable.");
        NativeReadContext.Capture ctx = readContexts.capture(
                project, new Object[] {device, container, owner, parameter}, TARGET_LIFECYCLE, check, false);
        requireTargetContext(ctx, project);
        requireTargetState(device, parameter, ctx);
        check.run();
    }

    private void requireTargetContext(NativeReadContext.Capture ctx, Object project) {
        if (!ctx.initialized) throw Errors.notApplied(Reason.UNSAFE_STATE, "Document context is not initialized.");
        if (ctx.root != project)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "Attached context root differs from owning project.");
        if (!ctx.hasDefault || ctx.current == null || ctx.defaultDt == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Default transaction context is unavailable.");
        if (ctx.current != ctx.defaultDt || ctx.defaultDtContext != ctx.context)
            throw Errors.notApplied(Reason.UNSAFE_STATE, "Transaction is outside the default document context.");
    }

    private void requireTargetState(Object device, Object parameter, NativeReadContext.Capture ctx) {
        if (!contextFlag(GridParameterContext.Field.LICENSED, parameter))
            throw Errors.notApplied(Reason.UNSAFE_STATE, "Target parameter effective licensing is false.");
        if (contextFlag(GridParameterContext.Field.CIU, parameter)
                || contextFlag(GridParameterContext.Field.TOUCHED, parameter))
            throw Errors.notApplied(Reason.UNSAFE_STATE, "Target parameter skip or active touch blocks mapping.");
        Object undo = parameterContextAccess.read(GridParameterContext.Field.UNDO, parameter);
        if (undo == null) throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Ancestor undo manager is unavailable.");
        if (contextFlag(GridParameterContext.Field.UNDO_EXECUTING, undo)
                || contextFlag(GridParameterContext.Field.UNDO_ACTIVE, undo)
                || contextFlag(GridParameterContext.Field.UNDO_ICL, undo))
            throw Errors.notApplied(Reason.UNSAFE_STATE, "Undo manager is not in an idle state.");
        if (!parameterContextAccess.lockHasOwner()) return;
        Object lock = parameterContextAccess.read(GridParameterContext.Field.LOCK, device);
        Object lockOwner =
                lock == null ? null : parameterContextAccess.read(GridParameterContext.Field.LOCK_OWNER, lock);
        if (lock == null || lockOwner == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Device lock or owner is unavailable.");
        Object lockContext = parameterContextAccess.read(NativeReadContext.Field.DT_CONTEXT, lockOwner);
        if (lockOwner != ctx.current || lockOwner != ctx.defaultDt || lockContext != ctx.context)
            throw Errors.notApplied(Reason.UNSAFE_STATE, "Device lock owner differs from the default context.");
    }

    private boolean contextFlag(GridParameterContext.Field field, Object object) {
        Object value = parameterContextAccess.read(field, object);
        if (!(value instanceof Boolean))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Context predicate unavailable: " + field);
        return (Boolean) value;
    }

    @Override
    public void requireStructureWritable(Object device, Object collection, List<Object> members, Runnable check) {
        topologyContexts.capture(device, collection, members, null, check);
    }

    @Override
    public ModulatorEditor.Type resolveType(UUID wantedId, String wantedName) {
        Object value = bindings.invoke(catalog, null);
        if (!(value instanceof List<?>))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native catalog is not a list.");
        Map<String, ModulatorEditor.Type> byName = new LinkedHashMap<>();
        List<ModulatorEditor.Type> types = new ArrayList<>();
        for (Object entry : (List<?>) value) {
            if (!"MODULATOR".equals(String.valueOf(bindings.invoke(entryKind, entry)))) continue;
            ModulatorEditor.Type type = new ModulatorEditor.Type(
                    (UUID) bindings.invoke(entryId, entry), text(bindings.invoke(entryName, entry)));
            types.add(type);
            byName.putIfAbsent(type.name, type);
        }
        List<ModulatorEditor.Type> hits = wantedId != null
                ? types.stream().filter(type -> wantedId.equals(type.id)).collect(java.util.stream.Collectors.toList())
                : GridNames.resolve(types, type -> type.name, wantedName);
        if (hits.size() == 1) return hits.get(0);
        if (hits.size() > 1)
            throw Errors.notApplied(Reason.INVALID_PARAMS, "Modulator type name is ambiguous; pass typeId.");
        throw Errors.notApplied(
                Reason.TARGET_NOT_FOUND,
                "No modulator type " + (wantedId != null ? wantedId : "'" + wantedName + "'")
                        + (wantedName == null
                                ? ""
                                : "; nearest: " + GridNames.nearest(byName.keySet(), wantedName, GridNames.SUGGESTIONS))
                        + ". Use modulators.describe.");
    }

    @Override
    public float[] steps(Object parameter) {
        return stepAccess().current(parameter);
    }

    @Override
    public Runnable prepareSetSteps(Object parameter, float[] values) {
        NativeStepArrayAccess steps = stepAccess();
        steps.requireSupported(parameter);
        if (steps.setterError() != null)
            throw Errors.notApplied(
                    Reason.NATIVE_UNAVAILABLE, "Step array write operation is not bound: " + steps.setterError());
        return () -> steps.set(parameter, values);
    }

    private NativeStepArrayAccess stepAccess() {
        NativeStepArrayAccess steps = gridAccess.stepArrays();
        if (steps == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Step array bindings are unavailable on this host.");
        return steps;
    }

    @Override
    public Runnable prepareSet(Object parameter, String kind, double raw) {
        rawWriter.requireSupported(parameter, GridSnapshotReader.Kind.valueOf(kind.toUpperCase(Locale.ROOT)));
        return () -> rawWriter.setRaw(parameter, raw);
    }

    @Override
    public Runnable prepareMap(Object source, Object target, double value, boolean on, String function) {
        requireExact(source, target);
        Object chosen = transfer(function);
        return () -> bindings.invoke(map, source, target, value, on, chosen, null);
    }

    /**
     * Bitwig's map of an existing mapping sets only its amount, so the amount goes through the same map and the
     * transfer and enabled through the mapping's own setters (the ones Bitwig's inspector and "Invert enable all
     * modulations" call), all inside one project transaction.
     */
    @Override
    public Runnable prepareUpdate(
            Object source, Object target, Object mapping, double value, boolean on, String function) {
        Update u = update();
        requireExact(source, target);
        Object chosen = transfer(function);
        Object project = bindings.invoke(u.project, source);
        return () -> {
            bindings.invoke(u.begin, project, UPDATE_LABEL, false);
            try {
                bindings.invoke(map, source, target, value, on, chosen, null);
                bindings.invoke(u.transfer, mapping, chosen);
                bindings.invoke(u.enabled, mapping, on);
            } finally {
                bindings.invoke(u.end, project, false);
            }
        };
    }

    /** The mapping setters, bound on first use. */
    Update update() {
        return update.get(() -> new Update(bindings, transferType));
    }

    private Object transfer(String function) {
        for (Object item : transferType.getEnumConstants())
            if (((Enum<?>) item).name().equalsIgnoreCase(function)) return item;
        throw Errors.notApplied(Reason.INVALID_PARAMS, "Unknown transfer function.");
    }

    /** The mapping setters and the project transaction an update runs in, bound on first use. */
    static final class Update {
        final Method transfer, enabled, project, begin, end;

        Update(NativeHost.Access bindings, Class<?> transferType) throws ReflectiveOperationException {
            transfer = bindings.exactMethod("modulation.mappingBase.setTransfer", void.class, false, transferType);
            enabled = bindings.exactMethod("modulation.mappingBase.setEnabled", void.class, false, boolean.class);
            project = bindings.exactMethod("model.element.project", bindings.type("project"), false);
            begin = bindings.exactMethod("project.begin", void.class, false, String.class, boolean.class);
            end = bindings.exactMethod("project.end", void.class, false, boolean.class);
        }
    }

    @Override
    public Runnable prepareUnmap(Object source, Object target) {
        requireExact(source, target);
        return () -> bindings.invoke(unmap, source, target);
    }

    private void requireExact(Object source, Object target) {
        if (!isSource(source) || !targetType.isInstance(target))
            throw Errors.notApplied(
                    Reason.NATIVE_UNAVAILABLE,
                    "Mapping requires the inspected exact source class and a parameter target.");
    }

    @Override
    public Runnable prepareDelete(Object collection, Object modulator) {
        if (modulator == null || modulator.getClass() != modulatorType)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Not an inspected modulator model.");
        List<Object> selected = Collections.singletonList(modulator);
        return () -> bindings.invoke(delete, collection, selected);
    }

    @Override
    public Runnable prepareInsert(Object collection, UUID type, int column, int row, Consumer<String> settled) {
        Object app = bindings.invoke(singleton, null);
        if (app == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native application singleton is unavailable.");
        Object file = bindings.invoke(resource, app, type);
        if (!(file instanceof File) || !((File) file).isFile())
            throw Errors.notApplied(
                    Reason.NATIVE_UNAVAILABLE, "Modulator resource is unavailable through the native resolver.");
        Object point = bindings.invoke(insertionPoint, collection, column, row, null);
        if (point == null || point.getClass() != insertionType)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native insertion point differs.");
        Object listener = Proxy.newProxyInstance(
                listenerType.getClassLoader(), new Class<?>[] {listenerType}, new Listener(settled, completed));
        return () -> {
            Object accepted = bindings.invoke(insertFile, point, file, noModifiers, listener);
            // false: no native task; the listener has already been told why. Readback still decides.
            if (!Boolean.TRUE.equals(accepted)) settled.accept("insertion point refused the modulator file");
        };
    }

    /** Captures only the outcome; never throws into the native task or touches the model from its thread. */
    private static final class Listener implements InvocationHandler {
        private final Consumer<String> settled;
        private final String completed;

        Listener(Consumer<String> settled, String completed) {
            this.settled = settled;
            this.completed = completed;
        }

        @Override
        public Object invoke(Object proxy, Method method, Object[] args) {
            try {
                if (method.getDeclaringClass() == Object.class) {
                    if (method.getName().equals("equals")) return args != null && args.length == 1 && proxy == args[0];
                    if (method.getName().equals("hashCode")) return System.identityHashCode(proxy);
                    return "ModulatorInsertListener";
                }
                Class<?>[] types = method.getParameterTypes();
                if (method.getName().equals(completed) && types.length == 0) settled.accept(null);
                else if (types.length == 1 && types[0] == Object.class) settled.accept(null);
                else if (types.length == 1 && types[0] == Exception.class)
                    settled.accept(
                            args[0] == null
                                    ? "native failure"
                                    : args[0].getClass().getSimpleName());
                else if (types.length == 1 && types[0] == String.class) settled.accept(String.valueOf(args[0]));
                else settled.accept("unexpected native callback " + method.getName());
            } catch (Throwable ignored) {
                /* the editor treats a missing settlement as a timeout/unknown */
            }
            return null;
        }
    }

    private static String text(Object value) {
        if (value != null && !(value instanceof String))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native text has an unexpected type.");
        String text = (String) value;
        if (text != null && text.length() > ModulatorEditor.MAX_TEXT)
            throw Errors.notApplied(
                    Reason.OUT_OF_BOUNDS,
                    "Native text exceeds " + ModulatorEditor.MAX_TEXT + " UTF-16 units; values are never truncated.");
        return text;
    }
}
