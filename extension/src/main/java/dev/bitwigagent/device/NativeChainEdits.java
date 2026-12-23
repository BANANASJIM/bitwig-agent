package dev.bitwigagent.device;

import com.google.gson.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.HostOperation;
import dev.bitwigagent.core.Outcome;
import dev.bitwigagent.core.Params;
import dev.bitwigagent.core.Positions;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.Refs;
import dev.bitwigagent.core.Results;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.core.Verification;
import java.util.ArrayList;
import java.util.IdentityHashMap;
import java.util.List;
import java.util.Map;
import java.util.function.Function;

/**
 * chains.list and the edits of a chain's devices (insert, copy, replace, delete, move), done and verified through the native document
 * model: an edit is proven by the chain's device objects before and after it, so devices with the same name and type
 * are told apart and no window limits the chain.
 */
final class NativeChainEdits {
    private static final int MIDI_PITCHES = 128;
    private final NativeChains chains;

    NativeChainEdits(NativeChains chains) {
        this.chains = chains;
    }

    /**
     * chains.list: every chain of the device with its ref, name, channel index, device count and mixer strip. The
     * strips use keys added after the shipped tables, so a host without them still lists chains and says why the
     * strips are missing.
     */
    void list(HostOperation op, JsonObject parent) {
        chains.run(op, parent, walk -> {
            List<NativeChains.Chain> found = walk.chains(parent);
            JsonArray rows = new JsonArray();
            JsonObject parentRef = null;
            String stripsUnavailable = null;
            Integer active = null;
            Map<Object, Integer> pads = new IdentityHashMap<>();
            try {
                if (!found.isEmpty()) {
                    active = walk.a.activeChain(found.get(0).owner);
                    pads = pads(walk.a, found.get(0).owner);
                }
            } catch (RpcException error) {
                if (!error.is(Reason.NATIVE_UNAVAILABLE)) throw error;
                stripsUnavailable = error.getMessage();
            }
            for (int i = 0; i < Math.min(found.size(), NativeChains.MAX_ITEMS); i++) {
                NativeChains.Chain chain = found.get(i);
                parentRef = chain.ref.getAsJsonObject("device");
                JsonObject row = new JsonObject();
                row.add("ref", chain.ref);
                row.addProperty("name", chain.ref.get("name").getAsString());
                row.addProperty("channelIndex", walk.a.chainIndex(chain.chain));
                if (pads.containsKey(chain.chain)) row.addProperty("pad", pads.get(chain.chain));
                row.addProperty("readiness", "ready");
                row.addProperty("deviceCount", chain.devices.size());
                row.addProperty("devicesAvailable", true);
                row.add("window", DeviceListModule.nativeWindow(chain.devices.size()));
                if (stripsUnavailable == null)
                    ChainStrip.read(walk.a, chain, active).addTo(row);
                rows.add(row);
            }
            JsonObject result = new JsonObject();
            if (stripsUnavailable != null) result.addProperty("stripsUnavailable", stripsUnavailable);
            result.add("target", parentRef != null ? parentRef : current(walk, parent));
            result.addProperty("scope", "one_chain_hop");
            result.add("window", DeviceListModule.nativeWindow(found.size()));
            result.add("chains", rows);
            return result;
        });
    }

    /** A Drum Machine's pad chains by the MIDI pitch of their pad; empty for any other device. */
    private static Map<Object, Integer> pads(NativeChains.Access a, Object device) {
        Map<Object, Integer> pads = new IdentityHashMap<>();
        if (a.container(device) != NativeChains.Container.PADS) return pads;
        for (int pitch = 0; pitch < MIDI_PITCHES; pitch++) {
            Object chain = a.padChain(device, pitch);
            if (chain != null) pads.put(chain, pitch);
        }
        return pads;
    }

    /** The parent device's ref as read now, for a device without chains to list. */
    static JsonObject current(NativeChains.Walk walk, JsonObject device) {
        return NativeChains.nested(device) ? walk.device(device, false).ref : device;
    }

    // ---------------------------------------------------------------- insert, copy and replace

    void insert(HostOperation op, JsonObject p, Runnable safety) {
        JsonObject parent = p.getAsJsonObject("to");
        JsonObject insert = p.getAsJsonObject("insert");
        place(op, parent, null, safety, walk -> {
            NativeChains.Chain chain = walk.chain(parent, false);
            int index =
                    Positions.index(p.get("position"), chain.devices.size(), anchor -> anchorIn(walk, chain, anchor));
            Placement at = new Placement(chain, index, insertion(walk, insert), null);
            at.extra.addProperty("requestedIdentifierVerified", false);
            return at;
        });
    }

    /**
     * devices.duplicate of a device inside a chain, or of any device into a chain: a copy of the device (root or
     * nested, under any root device) inserted into the destination chain, by default right after the source.
     */
    void copy(HostOperation op, JsonObject p, Runnable safety) {
        JsonObject source = p.getAsJsonObject("target");
        JsonObject to = p.has("to") ? p.getAsJsonObject("to") : null;
        if (to != null && !"chain".equals(Refs.kind(to)))
            throw Errors.notApplied(
                    Reason.UNSUPPORTED_SCOPE,
                    "A device inside a chain cannot be copied onto a track's own chain yet; copy it into a chain.");
        JsonObject parent = to != null ? to : source.getAsJsonObject("chain");
        place(op, parent, source, safety, walk -> {
            NativeChains.Chain chain = walk.chain(parent, false);
            NativeChains.Finder finder = walk.finder(source);
            Object device = finder.owner(source);
            int index = to == null && !p.has("position")
                    ? finder.device(source, true).index + 1
                    : Positions.index(p.get("position"), chain.devices.size(), anchor -> anchorIn(walk, chain, anchor));
            Placement at = new Placement(chain, index, walk.a.payload(device), null);
            at.extra.add(
                    "source",
                    DeviceChainEdit.summary(
                            source.get("index").getAsInt(), walk.a.deviceName(device), walk.a.deviceType(device)));
            return at;
        });
    }

    /**
     * devices.replace of a device inside a chain: Bitwig's replace at the device's index. A preset of the device itself
     * loads into the same device object (observed on 6.1.7), which then shows the preset's name.
     */
    void replace(HostOperation op, JsonObject p, Runnable safety) {
        JsonObject target = p.getAsJsonObject("target");
        JsonObject insert = p.getAsJsonObject("insert");
        String path = insert.has("path") ? insert.get("path").getAsString() : null;
        place(op, target, null, safety, walk -> {
            NativeChains.Device device = walk.device(target, true);
            Placement at = new Placement(device.chain, device.index, insertion(walk, insert), device.device);
            if (path != null && Params.namesItsDevice(path)) {
                at.preset = Params.stem(path);
                at.presetBefore = walk.a.presetName(device.device);
            }
            at.extra.add(
                    "replaced", DeviceChainEdit.summary(device.index, device.name, walk.a.deviceType(device.device)));
            at.extra.addProperty("requestedIdentifierVerified", false);
            return at;
        });
    }

    /** What the host inserts for an insert object; a device, plug-in or file it does not know is refused. */
    private static Object insertion(NativeChains.Walk walk, JsonObject insert) {
        String kind = insert.get("kind").getAsString();
        Object insertion = walk.a.insertion(
                kind, insert.get(kind.equals("file") ? "path" : "id").getAsString());
        if (insertion == null)
            throw Errors.notApplied(
                    Reason.INVALID_TARGET, "The host knows no device, plug-in or file for this " + kind + ".");
        return insertion;
    }

    /** One device put into a chain at index; replacing the device there when {@code replaced} is not null. */
    private static final class Placement {
        final NativeChains.Chain chain;
        final int index;
        final Object insertion, replaced;
        final JsonObject extra = new JsonObject();
        /** A replacement's expected preset name (the file's name without extension) and the one before it, or null. */
        String preset, presetBefore;

        Placement(NativeChains.Chain chain, int index, Object insertion, Object replaced) {
            this.chain = chain;
            this.index = index;
            this.insertion = insertion;
            this.replaced = replaced;
        }
    }

    /**
     * Dispatches a placement and proves it by the chain's device objects: one object that was not there before stands
     * at the index and every other device kept its order (without the replaced one).
     */
    private void place(
            HostOperation op,
            JsonObject parent,
            JsonObject also,
            Runnable safety,
            Function<NativeChains.Walk, Placement> plan) {
        chains.editUntilDeadline(op, parent, also, walk -> {
            Placement at = plan.apply(walk);
            List<Object> before = at.chain.devices;
            List<Object> kept = at.replaced == null ? before : without(before, at.replaced);
            JsonArray listed = summaries(walk, before);
            JsonObject chainRef = at.chain.ref;
            walk.dispatch(safety);
            if (at.replaced == null) walk.a.insert(at.chain.chain, at.index, at.insertion);
            else walk.a.replace(at.chain.chain, at.index, at.insertion);
            return new NativeChains.Verify() {
                @Override
                public JsonObject done(NativeChains.Walk now) {
                    NativeChains.Chain found = now.chain(chainRef, false);
                    List<Object> after = now.now(found);
                    if (sameOrder(after, before) && reloaded(now.a, at))
                        return placed(now, found, at, listed, after, true, true);
                    if (sameOrder(after, before)) return null;
                    Object placed = at.index < after.size() ? after.get(at.index) : null;
                    boolean ok = after.size() == kept.size() + 1
                            && without(before, placed).size() == before.size()
                            && sameOrder(without(after, placed), kept);
                    return placed(now, found, at, listed, after, ok, true);
                }

                @Override
                public JsonObject timeout(NativeChains.Walk now) {
                    NativeChains.Chain found = now.chain(chainRef, false);
                    List<Object> after = now.now(found);
                    return placed(now, found, at, listed, after, false, !sameOrder(after, before));
                }
            };
        });
    }

    /** The replaced device itself shows the requested preset now, which it did not show before. */
    private static boolean reloaded(NativeChains.Access a, Placement at) {
        return at.preset != null && !at.preset.equals(at.presetBefore) && at.preset.equals(a.presetName(at.replaced));
    }

    private static JsonObject placed(
            NativeChains.Walk walk,
            NativeChains.Chain chain,
            Placement at,
            JsonArray before,
            List<Object> after,
            boolean ok,
            boolean changed) {
        JsonObject result = conclusion(walk, ok ? Outcome.APPLIED : null, changed, before, after);
        for (String key : at.extra.keySet()) result.add(key, at.extra.get(key));
        result.add("parent", chain.ref);
        if (ok) {
            NativeChains.Device inserted = walk.at(new NativeChains.Chain(chain.chain, chain.ref, after), at.index);
            result.add("ref", inserted.ref);
            result.add(
                    "inserted", DeviceChainEdit.summary(at.index, inserted.name, walk.a.deviceType(inserted.device)));
        } else result.add("inserted", JsonNull.INSTANCE);
        return result;
    }

    // ---------------------------------------------------------------- delete

    void delete(HostOperation op, JsonObject target, Runnable safety) {
        chains.edit(op, target, walk -> {
            NativeChains.Device device = walk.device(target, true);
            List<Object> before = device.chain.devices;
            JsonArray listed = summaries(walk, before);
            JsonObject deleted = listed.get(device.index).getAsJsonObject();
            JsonObject parent = device.chain.ref;
            walk.dispatch(safety);
            walk.a.delete(device.device);
            return new NativeChains.Verify() {
                @Override
                public JsonObject done(NativeChains.Walk now) {
                    List<Object> after = now.now(now.chain(parent, false));
                    if (sameOrder(after, before)) return null;
                    boolean removed = sameOrder(after, without(before, device.device));
                    JsonObject result = conclusion(now, removed ? Outcome.APPLIED : null, true, listed, after);
                    result.add("deleted", deleted);
                    return result;
                }

                @Override
                public JsonObject timeout(NativeChains.Walk now) {
                    JsonObject result = conclusion(now, null, false, listed, now.now(now.chain(parent, false)));
                    result.add("deleted", deleted);
                    return result;
                }
            };
        });
    }

    // ---------------------------------------------------------------- move

    void move(HostOperation op, JsonObject p, Runnable safety) {
        JsonObject target = p.getAsJsonObject("target");
        chains.edit(op, target, walk -> {
            NativeChains.Device device = walk.device(target, true);
            NativeChains.Chain chain = device.chain;
            if (p.has("to") && !Refs.matches(p.getAsJsonObject("to"), chain.ref, false))
                throw Errors.notApplied(
                        Reason.UNSUPPORTED_SCOPE, "Moving a device to another chain or track is not supported yet.");
            List<Object> before = chain.devices;
            int from = device.index;
            int insertion = Positions.index(p.get("position"), before.size(), anchor -> anchorIn(walk, chain, anchor));
            int dest = insertion > from ? insertion - 1 : insertion;
            if (dest == from) {
                JsonObject result = Results.alreadyMatched();
                result.add("ref", device.ref);
                return already(result);
            }
            JsonArray listed = summaries(walk, before);
            JsonObject moved = listed.get(from).getAsJsonObject().deepCopy();
            moved.addProperty("toIndex", dest);
            walk.dispatch(safety);
            walk.a.move(device.device, chain.chain, insertion);
            return new NativeChains.Verify() {
                @Override
                public JsonObject done(NativeChains.Walk now) {
                    NativeChains.Chain found = now.chain(chain.ref, false);
                    List<Object> after = now.now(found);
                    if (sameOrder(after, before)) return null;
                    boolean arranged = after.size() == before.size()
                            && after.get(dest) == device.device
                            && sameOrder(without(after, device.device), without(before, device.device));
                    JsonObject result = conclusion(now, arranged ? Outcome.APPLIED : null, true, listed, after);
                    result.add("moved", moved);
                    if (arranged)
                        result.add("ref", now.at(new NativeChains.Chain(found.chain, found.ref, after), dest).ref);
                    return result;
                }

                @Override
                public JsonObject timeout(NativeChains.Walk now) {
                    JsonObject result = conclusion(now, null, false, listed, now.now(now.chain(chain.ref, false)));
                    result.add("moved", moved);
                    return result;
                }
            };
        });
    }

    /** A verification that concludes at once with {@code result}: nothing was dispatched. */
    static NativeChains.Verify already(JsonObject result) {
        return new NativeChains.Verify() {
            @Override
            public JsonObject done(NativeChains.Walk walk) {
                return result;
            }

            @Override
            public JsonObject timeout(NativeChains.Walk walk) {
                return result;
            }
        };
    }

    // ---------------------------------------------------------------- helpers

    /** The index of an anchor device, which must be a device of {@code chain}. */
    private static int anchorIn(NativeChains.Walk walk, NativeChains.Chain chain, JsonObject anchor) {
        if (!NativeChains.nested(anchor)) throw Errors.invalid("The anchor device is not in this parent.");
        NativeChains.Device found;
        try {
            found = walk.device(anchor, false);
        } catch (RpcException error) {
            if (error.is(Reason.INVALID_PARAMS)) throw Errors.invalid("The anchor device is not in this parent.");
            throw error;
        }
        if (found.chain.chain != chain.chain) throw Errors.invalid("The anchor device is not in this parent.");
        return found.index;
    }

    /**
     * The result of a dispatched edit: applied with the native verification when {@code ok}; otherwise unknown, as
     * readback_mismatch when the chain changed in another way and not_observed when it did not change in time.
     */
    private static JsonObject conclusion(
            NativeChains.Walk walk, Outcome ok, boolean changed, JsonArray before, List<Object> after) {
        JsonObject result = Results.outcome(ok != null ? ok : Outcome.UNKNOWN, Verification.NATIVE_READBACK);
        if (ok == null) result.addProperty("reason", (changed ? Reason.READBACK_MISMATCH : Reason.NOT_OBSERVED).wire());
        else walk.a.provenance(result);
        result.addProperty("beforeCount", before.size());
        result.addProperty("afterCount", after.size());
        result.add("before", before);
        result.add("after", summaries(walk, after));
        return result;
    }

    private static JsonArray summaries(NativeChains.Walk walk, List<Object> devices) {
        JsonArray result = new JsonArray();
        for (int i = 0; i < devices.size(); i++) {
            Object device = devices.get(i);
            result.add(DeviceChainEdit.summary(i, walk.a.deviceName(device), walk.a.deviceType(device)));
        }
        return result;
    }

    /** The same objects in the same order. */
    static boolean sameOrder(List<Object> left, List<Object> right) {
        if (left.size() != right.size()) return false;
        for (int i = 0; i < left.size(); i++) if (left.get(i) != right.get(i)) return false;
        return true;
    }

    static List<Object> without(List<Object> devices, Object device) {
        List<Object> result = new ArrayList<>(devices.size());
        for (Object each : devices) if (each != device) result.add(each);
        return result;
    }
}
