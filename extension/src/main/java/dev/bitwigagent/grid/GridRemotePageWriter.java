package dev.bitwigagent.grid;

import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostLimits;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Verification;
import dev.bitwigagent.device.DirectParameters;
import dev.bitwigagent.device.NativeChains;
import dev.bitwigagent.device.ReachedRefs;
import dev.bitwigagent.device.TrackParameters;
import dev.bitwigagent.host.DeviceSources;
import java.util.*;
import java.util.function.Supplier;

/**
 * One user Remote Controls page in a device's preset-page list (the list the UI's "Add New Page" uses; device pages
 * refuse Grid module parameters): define (create, or change the page of that name) its eight slots from the device's
 * own parameters or, on a Grid device, its modules' parameters, or delete it. Each native
 * step is its own undo-aware model change; there is no outer group, retry or rollback. Device, module and plugin
 * pages are listed for name conflicts but never edited. A track's Track Controls holds the track's (on the master
 * track, the project's) pages: their slots take any parameter the page itself accepts (a device parameter on the track,
 * a track's volume or pan), its pages are counted without its modulators' own pages, and they are read here too.
 */
public final class GridRemotePageWriter {
    public static final int SLOTS = HostLimits.LIMITS.remotePageSlots;
    private static final Set<GridSnapshotReader.Kind> SCALARS = EnumSet.of(
            GridSnapshotReader.Kind.FLOAT,
            GridSnapshotReader.Kind.BOOLEAN,
            GridSnapshotReader.Kind.INTEGER,
            GridSnapshotReader.Kind.ENUM);

    public interface Access {
        Object host(Object device);
        /** The host's preset-page list: the only list edited here. */
        Object presetPages(Object host);
        /** The host's device-page list (read for name conflicts only). */
        Object devicePages(Object host);
        /** Every page in native display order: preset, plugin, device, chain, module and modulator pages. */
        List<Object> allPages(Object host);
        /** The pages the device's page selector shows, in order (the public Remote Controls page list). */
        List<Object> visiblePages(Object host);
        /** Pages of the preset- or device-page list, in list order. */
        List<Object> pages(Object pageList);

        Object pageList(Object page);

        Object pageOwner(Object page);

        String pageName(Object page);

        boolean licensed(Object device);
        /** A native remote-mappable parameter whose nearest owning device is device. */
        boolean mappable(Object parameter, Object device);
        /** The page's own eligibility predicate for this parameter. */
        boolean eligible(Object page, Object parameter);
        /** The device's direct parameters, for slots on the device's own parameters. */
        DirectParameters.Lookup direct();

        Object slot(Object page, int index);

        Object slotTarget(Object slot);

        String slotLabel(Object slot);

        Object createPage(Object pageList);

        void renamePage(Object page, String name);

        void mapSlot(Object page, int index, String label, Object parameter);

        void clearSlot(Object page, int index);

        void deletePage(Object pageList, Object page);
    }

    /** A track's Track Controls device and the parameters its pages reach. */
    public interface Reach {
        DeviceSources.Native natives();

        TrackParameters parameters();
    }

    private final GridSnapshotReader values;
    private final GridParameterContext contexts;
    private final Access nativeAccess;
    private final Reach reach;

    public GridRemotePageWriter(
            GridSnapshotReader values, GridParameterContext contexts, Access nativeAccess, Reach reach) {
        this.values = values;
        this.contexts = contexts;
        this.nativeAccess = nativeAccess;
        this.reach = reach;
    }

    /** The bound device whose pages are read or edited, and how its slots and page indexes work. */
    private abstract static class Owner {
        final Object device;
        final JsonObject ref;

        Owner(Object device, JsonObject ref) {
            this.device = device;
            this.ref = ref;
        }

        /** Still the device bound; else target_changed. */
        abstract void guard();

        /** The native parameter a slot names, refused when this device's pages cannot hold it. */
        abstract Slot slot(int index, SlotSpec spec, Runnable check);

        /** Track Controls: no licence, slots anywhere its pages accept, its own pages only. */
        abstract boolean controls();
    }

    /** The device {@code deviceRef} names: the owner itself, or a device inside a chain below the root device owner. */
    private Owner bind(DeviceSources.Owner owner, JsonObject deviceRef, Runnable check) {
        if (owner instanceof DeviceSources.Source && NativeChains.nested(deviceRef)) {
            DeviceSources.Source root = (DeviceSources.Source) owner;
            Object device = reach.parameters().owner(deviceRef, root, check);
            return new Owner(device, deviceRef) {
                @Override
                void guard() {
                    if (reach.parameters().owner(deviceRef, root, check) != device)
                        throw Errors.notApplied(Reason.TARGET_CHANGED, "The device changed during the operation.");
                }

                @Override
                Slot slot(int index, SlotSpec spec, Runnable check) {
                    return own(index, spec, device, ref, null, check);
                }

                @Override
                boolean controls() {
                    return false;
                }
            };
        }
        if (owner instanceof DeviceSources.Source) {
            DeviceSources.Source source = (DeviceSources.Source) owner;
            GridSnapshotReader.NativeTarget target = values.bindDevice(source, check);
            return new Owner(target.target, source.ref()) {
                @Override
                void guard() {
                    values.guardTarget(target);
                }

                @Override
                Slot slot(int index, SlotSpec spec, Runnable check) {
                    return own(index, spec, device, ref, source, check);
                }

                @Override
                boolean controls() {
                    return false;
                }
            };
        }
        DeviceSources.Native.Capture captured = reach.natives().capture(owner, check);
        return new Owner(captured.device, owner.ref()) {
            @Override
            void guard() {
                reach.natives().guard(captured, check);
            }

            @Override
            Slot slot(int index, SlotSpec spec, Runnable check) {
                Supplier<Object> find = () -> spec.track != null
                        ? reach.parameters()
                                .mixer(spec.track.proxy, spec.device.get("id").getAsString(), spec.parameterId, check)
                        : reach.parameters().device(spec.ref, spec.root, check)[1];
                Object parameter = find.get();
                return new Slot(index, spec, parameter, () -> {
                    if (find.get() != parameter)
                        throw Errors.notApplied(Reason.TARGET_CHANGED, "The parameter changed during the operation.");
                });
            }

            @Override
            boolean controls() {
                return true;
            }
        };
    }

    /**
     * A slot on a device's own page: one of its own parameters or, on a root Grid device ({@code grid} not null), one of
     * its modules' scalar parameters, which the device's pages can map.
     */
    private Slot own(
            int index, SlotSpec spec, Object device, JsonObject ref, DeviceSources.Source grid, Runnable check) {
        if (!Refs.matches(spec.device, ref, false))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, "slot " + index + " names a parameter of another device.");
        if (spec.moduleId != null && grid == null)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, "slot " + index + " names a Grid module inside a chain, not addressed.");
        Slot slot = spec.moduleId == null ? direct(index, spec, device, ref) : module(index, spec, grid, check);
        if (!nativeAccess.mappable(slot.parameter, device))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE, slot.describe() + " is not a remote-mappable parameter of this device.");
        return slot;
    }

    public JsonObject define(DeviceSources.Owner source, Request request, Runnable check, Runnable dispatch) {
        Owner target = bind(source, request.device, check);
        Object device = target.device;
        Host host = host(target);
        Slot[] wanted = resolve(target, request, check);
        Object existing = existing(host, request.pageName);
        if (existing != null)
            for (Slot slot : wanted)
                if (slot != null && !nativeAccess.eligible(existing, slot.parameter))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE,
                            "Remote Controls page refuses " + slot.describe() + " (native page eligibility).");
        GridParameterContext.Capture context =
                contexts.requireRemoteWritable(device, host.host, host.pages, null, check);
        target.guard();
        for (Slot slot : wanted) if (slot != null) slot.guard.run();
        if (existing != existing(host, request.pageName))
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The named Remote Controls page changed before dispatch.");
        contexts.requireRemoteWritable(device, host.host, host.pages, context, check);
        check.run();

        JsonArray operations = new JsonArray();
        boolean created = existing == null;
        Object page = existing;
        boolean dispatched = false;
        try {
            if (created) {
                dispatch.run();
                dispatched = true;
                page = nativeAccess.createPage(host.pages);
                operations.add(operation("create", -1));
                if (page == null
                        || nativeAccess.pageList(page) != host.pages
                        || !nativeAccess.pages(host.pages).contains(page))
                    throw Errors.unknown(
                            Reason.READBACK_MISMATCH,
                            "Native page creation returned no page in the preset-page list; inspect devices.remote.get.");
                check.run();
                nativeAccess.renamePage(page, request.pageName);
                operations.add(operation("rename", -1));
                // The page exists now: its own predicate is authoritative before any slot is mapped.
                for (Slot slot : wanted)
                    if (slot != null && !nativeAccess.eligible(page, slot.parameter)) {
                        int shown = host.shown().indexOf(page);
                        throw Errors.unknown(
                                Reason.UNSUPPORTED_SCOPE,
                                "The new page refuses " + slot.describe()
                                        + "; it was created empty and named. Remove it with devices.remote.delete"
                                        + (shown < 0 ? "." : " {target: ref}."),
                                shown < 0 ? null : Refs.remotePage(target.ref, shown, request.pageName));
                    }
            }
            for (int index = 0; index < SLOTS; index++) {
                Slot slot = wanted[index];
                Object current = nativeAccess.slot(page, index);
                if (slot == null) {
                    if (current == null) continue;
                    if (!dispatched) {
                        dispatch.run();
                        dispatched = true;
                    }
                    check.run();
                    nativeAccess.clearSlot(page, index);
                    operations.add(operation("clear", index));
                } else {
                    boolean sameTarget = current != null && nativeAccess.slotTarget(current) == slot.parameter;
                    if (sameTarget && slot.spec.labelMatches(nativeAccess.slotLabel(current))) continue;
                    if (!dispatched) {
                        dispatch.run();
                        dispatched = true;
                    }
                    check.run();
                    if (sameTarget) {
                        // The native map is a no-op for an unchanged target, label included: clear, then map.
                        nativeAccess.clearSlot(page, index);
                        operations.add(operation("clear", index));
                        check.run();
                    }
                    nativeAccess.mapSlot(page, index, slot.spec.label == null ? "" : slot.spec.label, slot.parameter);
                    operations.add(operation("map", index));
                }
            }
        } catch (RuntimeException error) {
            if (!dispatched) throw error;
            if (error instanceof RpcException && ((RpcException) error).unknown) throw error;
            RpcException unknown = Errors.unknown(
                    error instanceof RpcException ? ((RpcException) error).reason : Reason.NATIVE_UNAVAILABLE,
                    "Remote Controls page edit failed after dispatch (" + operations.size() + " native step(s) done): "
                            + error.getMessage() + " Inspect devices.remote.get before another write.");
            unknown.initCause(error);
            throw unknown;
        }
        check.run();
        try {
            target.guard();
            contexts.guardRemote(context, device, host.host, host.pages, check);
            verify(host, page, request, wanted);
        } catch (RpcException error) {
            if (!dispatched) throw error;
            throw Errors.unknown(
                    error.reason, error.getMessage() + " Inspect devices.remote.get before another write.");
        }
        check.run();
        JsonObject result =
                Results.outcome(dispatched ? Outcome.APPLIED : Outcome.ALREADY_MATCHED, Verification.NATIVE_READBACK);
        result.add("page", pageJson(host, page));
        int shown = host.shown().indexOf(page);
        if (shown >= 0) result.add("ref", Refs.remotePage(target.ref, shown, request.pageName));
        result.addProperty("created", created);
        JsonArray slots = new JsonArray();
        for (int index = 0; index < SLOTS; index++)
            slots.add(
                    wanted[index] == null
                            ? JsonNull.INSTANCE
                            : wanted[index].json(nativeAccess.slotLabel(nativeAccess.slot(page, index))));
        result.add("slots", slots);
        result.add("operations", operations);
        result.add("pages", visibleNames(host));
        return finish(result, dispatched);
    }

    public JsonObject deletePage(DeviceSources.Owner source, JsonObject ref, Runnable check, Runnable dispatch) {
        String pageName = ref.get("name").getAsString();
        Owner target = bind(source, ref.getAsJsonObject("device"), check);
        Host host = host(target);
        Object page = deletable(host, ref);
        int shown = host.shown().indexOf(page);
        if (shown != ref.get("index").getAsInt())
            throw Errors.targetChanged(
                    "The page is at another index than the one read.",
                    shown < 0 ? null : Refs.remotePage(target.ref, shown, pageName));
        GridParameterContext.Capture context =
                contexts.requireRemoteWritable(target.device, host.host, host.pages, null, check);
        target.guard();
        if (deletable(host, ref) != page)
            throw Errors.notApplied(Reason.TARGET_CHANGED, "The named Remote Controls page changed before dispatch.");
        contexts.requireRemoteWritable(target.device, host.host, host.pages, context, check);
        check.run();
        dispatch.run();
        try {
            nativeAccess.deletePage(host.pages, page);
            check.run();
            target.guard();
            contexts.guardRemote(context, target.device, host.host, host.pages, check);
            if (nativeAccess.pages(host.pages).contains(page)
                    || nativeAccess.allPages(host.host).contains(page))
                throw Errors.unknown(Reason.READBACK_MISMATCH, "The page is still listed after the native delete.");
        } catch (RpcException error) {
            if (error.unknown) throw error;
            throw Errors.unknown(
                    error.reason, error.getMessage() + " Inspect devices.remote.get before another write.");
        } catch (RuntimeException error) {
            RpcException unknown = Errors.unknown(
                    Reason.NATIVE_UNAVAILABLE, "Native page delete failed after dispatch; inspect devices.remote.get.");
            unknown.initCause(error);
            throw unknown;
        }
        check.run();
        JsonObject result = Results.outcome(Outcome.APPLIED, Verification.NATIVE_READBACK);
        result.addProperty("deletedPage", pageName);
        result.add("pages", visibleNames(host));
        return finish(result, true);
    }

    /**
     * The pages of a Track Controls device or a device inside a chain as devices.remote.get reads them natively: the
     * device's pages (Track Controls: its own, not its modulators'), and the slots of one of them (default the first)
     * with the name each shows and its parameter's value.
     */
    public JsonObject read(
            DeviceSources.Owner source, JsonObject deviceRef, Integer index, ReachedRefs reached, Runnable check) {
        Owner target = bind(source, deviceRef, check);
        Host host = host(target);
        List<Object> pages = host.shown();
        int selected = index == null ? 0 : index;
        if (selected >= pages.size() && (index != null || !pages.isEmpty()))
            throw Errors.targetNotFound(
                    Refs.remotePage(target.ref, selected, ""),
                    (target.controls() ? "Track Controls has " : "The device has ") + pages.size()
                            + " Remote Controls page(s), so page " + selected + " does not exist.");
        JsonObject result = new JsonObject();
        result.add("ref", target.ref);
        result.addProperty("scope", target.controls() ? "track_controls_pages" : "nested_device_pages");
        result.addProperty("followsUiPageSelection", false);
        JsonArray refs = new JsonArray();
        for (int i = 0; i < pages.size(); i++)
            refs.add(Refs.remotePage(target.ref, i, displayName(host, pages.get(i), kind(host, pages.get(i)))));
        result.add("page", pages.isEmpty() ? JsonNull.INSTANCE : refs.get(selected));
        result.addProperty("pageCount", pages.size());
        result.add("pages", refs);
        result.add("pageWindow", Results.window(0, 4096, pages.size()));
        JsonArray controls = new JsonArray();
        for (int i = 0; !pages.isEmpty() && i < SLOTS; i++) {
            Object slot = nativeAccess.slot(pages.get(selected), i);
            Object parameter = slot == null ? null : nativeAccess.slotTarget(slot);
            JsonObject item = new JsonObject();
            item.addProperty("index", i);
            item.addProperty("exists", parameter != null);
            String label = slot == null ? null : nativeAccess.slotLabel(slot);
            String name = parameter == null
                    ? null
                    : label != null && !label.isEmpty()
                            ? label
                            : nativeAccess.direct().parameterName(parameter);
            item.addProperty("name", name);
            item.addProperty(
                    "value", parameter == null ? null : reach.parameters().value(parameter));
            if (parameter != null) item.add("parameter", mapped(target, parameter, reached, check));
            if (name != null && !name.isEmpty())
                item.add("ref", Refs.parameter(refs.get(selected).getAsJsonObject(), Integer.toString(i), name));
            controls.add(item);
        }
        result.add("controls", controls);
        result.addProperty("complete", true);
        target.guard();
        check.run();
        return result;
    }

    /**
     * The parameter slot {@code slot} of a remotePage ref's page maps: the page found by its index among the device's
     * pages, compared by the name it shows, for a modulation mapping onto what a Remote Control drives.
     */
    public Object slotTarget(DeviceSources.Owner source, JsonObject page, int slot, Runnable check) {
        Owner target = bind(source, page.getAsJsonObject("device"), check);
        Host host = host(target);
        List<Object> pages = host.shown();
        int index = page.get("index").getAsInt();
        if (index >= pages.size())
            throw Errors.targetNotFound(page, "The device has " + pages.size() + " Remote Controls page(s).");
        Object found = pages.get(index);
        String name = displayName(host, found, kind(host, found));
        if (!page.get("name").getAsString().equals(name))
            throw Errors.targetChanged(
                    "Another page is at this index than the one read.", Refs.remotePage(target.ref, index, name));
        Object mapped = nativeAccess.slot(found, slot);
        Object parameter = mapped == null ? null : nativeAccess.slotTarget(mapped);
        if (parameter == null)
            throw Errors.targetNotFound(page, "Remote Controls slot " + slot + " of this page maps no parameter.");
        target.guard();
        return parameter;
    }

    /**
     * A slot's parameter as a ref, when it is the device's own parameter, a window track's volume or pan or a window
     * root device's parameter.
     */
    private JsonObject mapped(Owner target, Object parameter, ReachedRefs reached, Runnable check) {
        JsonObject ref = DirectParameters.find(nativeAccess.direct(), target.device, target.ref, parameter);
        if (ref == null)
            ref = reached.ref(parameter, reach.parameters(), nativeAccess.direct(), reach.natives(), check);
        if (ref != null) return ref;
        JsonObject external = new JsonObject();
        external.addProperty("location", "external");
        return external;
    }

    // ---- reads -----------------------------------------------------------------------------------------------

    /** pages: the edited preset-page list; devicePages: read for name conflicts only. */
    private final class Host {
        final Object host, pages, devicePages;
        final Owner owner;

        Host(Object host, Object pages, Object devicePages, Owner owner) {
            this.host = host;
            this.pages = pages;
            this.devicePages = devicePages;
            this.owner = owner;
        }

        /** The pages a page ref's index counts: the device's visible pages; Track Controls' own ones only. */
        List<Object> shown() {
            List<Object> visible = nativeAccess.visiblePages(host);
            if (!owner.controls()) return visible;
            List<Object> own = new ArrayList<>();
            for (Object page : visible) if (nativeAccess.pageOwner(page) == owner.device) own.add(page);
            return own;
        }
    }

    private Host host(Owner owner) {
        Object device = owner.device;
        Object host = nativeAccess.host(device);
        if (host == null)
            throw Errors.notApplied(
                    Reason.NATIVE_UNAVAILABLE, "Native Remote Controls host is unavailable for this device.");
        values.requireModelThread(host);
        Object pages = nativeAccess.presetPages(host), devicePages = nativeAccess.devicePages(host);
        if (pages == null || devicePages == null)
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "Native Remote Controls page lists are unavailable.");
        values.requireModelThread(pages);
        if (!owner.controls() && !nativeAccess.licensed(device))
            throw Errors.notApplied(
                    Reason.UNSAFE_STATE,
                    "Device is not licensed: Bitwig does not create Remote Controls pages for it.");
        return new Host(host, pages, devicePages, owner);
    }

    /**
     * The one preset page named name, or null when none exists. A same-named page of another kind (device, module,
     * plugin) is a conflict; several preset pages of that name are ambiguous.
     */
    private Object existing(Host host, String name) {
        Named named = named(host, name);
        if (named.otherKind != null)
            throw Errors.notApplied(
                    Reason.TARGET_EXISTS,
                    "A " + named.otherKind + " Remote Controls page is already named " + quote(name)
                            + "; only preset pages are edited here. Choose another name.");
        return named.page;
    }

    private Object deletable(Host host, JsonObject ref) {
        String name = ref.get("name").getAsString();
        Named named = named(host, name);
        if (named.page == null && named.otherKind != null)
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "The page named " + quote(name) + " is a " + named.otherKind
                            + " page; only preset pages can be deleted here.");
        if (named.page == null)
            throw Errors.targetNotFound(ref, "No preset Remote Controls page is named " + quote(name) + ".");
        return named.page;
    }

    private static final class Named {
        Object page;
        String otherKind;
    }

    /** The unique preset page shown as name (several are ambiguous), and the kind of any other same-named page. */
    private Named named(Host host, String name) {
        Named result = new Named();
        int edited = 0;
        for (Object page : nativeAccess.allPages(host.host)) {
            String kind = kind(host, page);
            if (!name.equals(displayName(host, page, kind))) continue;
            if (kind.equals("preset")) {
                edited++;
                result.page = page;
            } else if (result.otherKind == null) result.otherKind = kind;
        }
        if (edited > 1)
            throw Errors.notApplied(
                    Reason.AMBIGUOUS_NAME,
                    edited + " preset Remote Controls pages are named " + quote(name)
                            + "; rename or delete the extras first.");
        return result;
    }

    private String kind(Host host, Object page) {
        Object list = nativeAccess.pageList(page);
        if (list == host.pages) return "preset";
        if (list == host.devicePages) return "device";
        Object owner = nativeAccess.pageOwner(page);
        if (values.effectiveModuleName(owner) != null) return "module";
        return "other";
    }

    /** Stored name, or the owning module's effective name for a Grid module page (as the selector shows it). */
    private String displayName(Host host, Object page, String kind) {
        if (kind.equals("module")) return values.effectiveModuleName(nativeAccess.pageOwner(page));
        String name = nativeAccess.pageName(page);
        if (name != null && !name.isEmpty()) return name;
        if (!kind.equals("preset") && !kind.equals("device")) return "";
        // An unnamed page shows riz's fallback "Page <position+1>"; sZK names its first page "Perform".
        int position = nativeAccess
                .pages(kind.equals("preset") ? host.pages : host.devicePages)
                .indexOf(page);
        return kind.equals("preset") && position == 0 ? "Perform" : "Page " + (position + 1);
    }

    private JsonArray visibleNames(Host host) {
        JsonArray names = new JsonArray();
        for (Object page : host.shown()) names.add(displayName(host, page, kind(host, page)));
        return names;
    }

    private JsonObject pageJson(Host host, Object page) {
        JsonObject result = new JsonObject();
        result.addProperty("name", nativeAccess.pageName(page));
        result.addProperty("kind", "preset");
        int index = host.shown().indexOf(page);
        result.addProperty("visible", index >= 0);
        if (index >= 0) result.addProperty("pageIndex", index);
        else result.add("pageIndex", JsonNull.INSTANCE);
        return result;
    }

    private void verify(Host host, Object page, Request request, Slot[] wanted) {
        if (nativeAccess.pageList(page) != host.pages
                || !nativeAccess.pages(host.pages).contains(page))
            throw Errors.notApplied(Reason.READBACK_MISMATCH, "The defined page is no longer in the preset-page list.");
        if (!request.pageName.equals(displayName(host, page, "preset")))
            throw Errors.notApplied(
                    Reason.READBACK_MISMATCH, "Native page name readback differs from the requested pageName.");
        if (!host.shown().contains(page))
            throw Errors.notApplied(
                    Reason.READBACK_MISMATCH, "The defined page is not in the device's visible page list.");
        for (int index = 0; index < SLOTS; index++) {
            Object slot = nativeAccess.slot(page, index);
            Slot want = wanted[index];
            if (want == null
                    ? slot != null
                    : slot == null
                            || nativeAccess.slotTarget(slot) != want.parameter
                            || !want.spec.labelMatches(nativeAccess.slotLabel(slot)))
                throw Errors.notApplied(
                        Reason.READBACK_MISMATCH, "Native slot " + index + " readback differs from the request.");
        }
    }

    // ---- slot resolution -------------------------------------------------------------------------------------

    private Slot[] resolve(Owner target, Request request, Runnable check) {
        Slot[] wanted = new Slot[SLOTS];
        IdentityHashMap<Object, Integer> seen = new IdentityHashMap<>();
        for (int index = 0; index < request.slots.size(); index++) {
            SlotSpec spec = request.slots.get(index);
            if (spec == null) continue;
            Slot slot = target.slot(index, spec, check);
            Integer previous = seen.put(slot.parameter, index);
            if (previous != null)
                throw Errors.notApplied(
                        Reason.INVALID_PARAMS, "slots " + previous + " and " + index + " name the same parameter.");
            wanted[index] = slot;
        }
        return wanted;
    }

    /** A Grid module's scalar parameter, bound in the device's graph. */
    private Slot module(int index, SlotSpec spec, DeviceSources.Source source, Runnable check) {
        GridSnapshotReader.ParameterBinding binding =
                values.bindParameter(source, spec.moduleId, spec.parameterId, check);
        Slot slot = new Slot(index, spec, binding.parameter, () -> values.guardParameter(binding));
        if (!SCALARS.contains(binding.kind))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    slot.describe() + " is a " + binding.kind.name().toLowerCase(Locale.ROOT)
                            + " control; only scalar Grid parameters map to Remote Controls.");
        return slot;
    }

    /** One of the device's own parameters, by its parameters.list ref (id, and name when the ref carries one). */
    private Slot direct(int index, SlotSpec spec, Object device, JsonObject deviceRef) {
        Object parameter = DirectParameters.resolve(nativeAccess.direct(), device, deviceRef, spec.ref);
        return new Slot(index, spec, parameter, () -> {
            if (DirectParameters.resolve(nativeAccess.direct(), device, deviceRef, spec.ref) != parameter)
                throw Errors.notApplied(Reason.TARGET_CHANGED, "The device parameter changed during the operation.");
        });
    }

    private static final class Slot {
        final int index;
        final SlotSpec spec;
        final Object parameter;
        /** Throws when the parameter is no longer the one bound. */
        final Runnable guard;

        Slot(int index, SlotSpec spec, Object parameter, Runnable guard) {
            this.index = index;
            this.spec = spec;
            this.parameter = parameter;
            this.guard = guard;
        }

        String describe() {
            return "slot " + index + " (" + (spec.moduleId == null ? "" : spec.moduleId + "/") + quote(spec.parameterId)
                    + ")";
        }

        /** The slot as read back: its parameter and the label it now has, empty meaning Bitwig's default. */
        JsonObject json(String label) {
            JsonObject result = new JsonObject();
            result.add("parameter", spec.ref);
            if (label != null && !label.isEmpty()) result.addProperty("label", label);
            return result;
        }
    }

    private static JsonObject operation(String op, int slot) {
        JsonObject result = new JsonObject();
        result.addProperty("op", op);
        if (slot >= 0) result.addProperty("slot", slot);
        return result;
    }

    private static JsonObject finish(JsonObject result, boolean dispatched) {
        result.addProperty("mutationDispatched", dispatched);
        result.addProperty("nativeMutation", dispatched);
        result.addProperty("nativeUndo", dispatched);
        result.addProperty(
                "nativeUndoScope",
                dispatched ? "one_native_undo_step_per_operation_not_grouped" : "no_native_operation");
        result.addProperty("undoGroupingVerified", false);
        result.addProperty("engineAcknowledgement", false);
        return result;
    }

    private static String quote(String text) {
        return "\"" + text + "\"";
    }

    // ---- requests --------------------------------------------------------------------------------------------

    /**
     * One slot: the parameter ref, and the module (null for the device's own parameter) and parameter it names. On a
     * Track Controls page also where it is: the root device it is on or below, or the track whose volume or pan it is.
     */
    public static final class SlotSpec {
        final JsonObject ref, device;
        final UUID moduleId;
        final String parameterId, label;
        DeviceSources.Source root;
        DeviceSources.TrackState track;

        /** {@code label} is null when the request leaves it out: Bitwig's default, and an existing label is kept. */
        SlotSpec(JsonObject ref, String label) {
            this.ref = ref;
            this.label = label;
            JsonObject owner = ref.getAsJsonObject("owner");
            boolean module = "gridModule".equals(Refs.kind(owner));
            this.device = module ? owner.getAsJsonObject("device") : owner;
            this.moduleId = module ? UUID.fromString(owner.get("id").getAsString()) : null;
            this.parameterId = ref.get("id").getAsString();
        }

        boolean labelMatches(String actual) {
            return label == null || label.equals(actual);
        }
    }

    /** devices.remote.define: the page name and its slots (1..SLOTS, slot k = entry k, null = empty). */
    public static final class Request {
        final JsonObject device;
        final String pageName;
        final List<SlotSpec> slots;

        private Request(JsonObject device, String pageName, List<SlotSpec> slots) {
            this.device = device;
            this.pageName = pageName;
            this.slots = slots;
        }

        static Request parse(JsonObject p) {
            List<SlotSpec> slots = new ArrayList<>();
            Set<String> pairs = new HashSet<>();
            for (JsonElement element : p.getAsJsonArray("slots")) {
                if (element.isJsonNull()) {
                    slots.add(null);
                    continue;
                }
                JsonObject entry = element.getAsJsonObject(), ref = entry.getAsJsonObject("parameter");
                if (!Set.of("gridModule", "device", "track").contains(Refs.kind(ref.getAsJsonObject("owner"))))
                    throw Errors.notApplied(
                            Reason.UNSUPPORTED_SCOPE,
                            "A page slot takes a parameter of a device, a Grid module or a track's volume or pan.");
                SlotSpec slot = new SlotSpec(
                        ref, entry.has("label") ? entry.get("label").getAsString() : null);
                if (!pairs.add(slot.moduleId + "\n" + slot.device + "\n" + slot.parameterId))
                    throw Errors.notApplied(Reason.INVALID_PARAMS, "slots must not repeat a parameter.");
                slots.add(slot);
            }
            return new Request(p.getAsJsonObject("target"), p.get("name").getAsString(), slots);
        }

        /**
         * For a Track Controls page, on the controller thread: where each slot's parameter is. Grid module controls
         * are not slots there.
         */
        public void place(DeviceSources sources) {
            for (SlotSpec slot : slots) {
                if (slot == null) continue;
                TrackParameters.Place place = TrackParameters.Place.of(sources, slot.ref);
                slot.root = place.root;
                slot.track = place.track;
            }
        }

        /** devices.remote.delete: the remotePage ref of the page to delete. */
        static JsonObject page(JsonObject p) {
            JsonObject ref = p.getAsJsonObject("target");
            if (!"remotePage".equals(Refs.kind(ref))) throw Errors.invalid("target must be a remotePage ref.");
            return ref;
        }
    }
}
