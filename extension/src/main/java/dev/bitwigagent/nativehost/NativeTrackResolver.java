package dev.bitwigagent.nativehost;

import com.google.gson.JsonObject;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;
import dev.bitwigagent.core.RpcException;
import dev.bitwigagent.host.TrackWindow;
import java.lang.reflect.Method;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.StringJoiner;
import java.util.UUID;

/**
 * The one owner of the native track model descriptors: it resolves a public track proxy or a launcher slot to
 * its native track and checks attachment, kind and public identity with one wording for every caller.
 */
final class NativeTrackResolver {
    /** Concrete tracks are mixer channels, groups and the transport track. */
    enum Kind {
        CHANNEL("audio/instrument/hybrid/effect/master"),
        GROUP("group"),
        OTHER("transport");

        final String label;

        Kind(String label) {
            this.label = label;
        }
    }

    private final NativeHost.Access a;
    private final Class<?> track, channel, group, alias, projectType;
    private final Method target, uuid, aliasOf, aliasUuid, parent, owner, slotTrack, rootTrack;

    NativeTrackResolver(NativeHost.Access a) throws ReflectiveOperationException {
        this.a = a;
        Class<?> identity = a.type("document.channel");
        track = a.type("track");
        channel = a.type("track.channel");
        group = a.type("track.group");
        alias = a.type("track.alias");
        projectType = a.type("project");
        for (Class<?>[] pair : new Class<?>[][] {{track, identity}, {channel, track}, {group, track}})
            if (!pair[1].isAssignableFrom(pair[0]))
                throw new NoSuchMethodException(
                        "Inspected ancestry differs: " + pair[0].getName() + " is not a " + pair[1].getName());
        target = a.exactMethod("proxy.controlSurface.deepestTarget", Object.class, false);
        uuid = a.exactMethod("document.channel.uuid", UUID.class, false);
        aliasOf = a.exactMethod("track.group.alias", alias, false);
        aliasUuid = a.exactMethod("track.alias.uuid", UUID.class, false);
        parent = a.exactMethod("document.channel.parent", group, false);
        owner = a.exactMethod("model.object.ancestor", Object.class, false, Class.class);
        slotTrack = a.exactMethod("launcher.trackSlot.track", track, false);
        rootTrack = a.exactMethod("project.rootTrack", a.type("track.root"), false);
    }

    /** The native track behind a bank track proxy, required to be of an allowed kind and to carry trackId. */
    Object resolve(Object proxy, String trackId, Kind... allowed) {
        return require(target(proxy), trackId, allowed);
    }

    /** {@code model} as the attached native track of an allowed kind whose public identity is trackId. */
    Object require(Object model, String trackId, Kind... allowed) {
        Kind kind = kind(model);
        if (kind == null) throw stale(trackId, null);
        a.requireModelThread(model);
        requireKind(trackId, kind, allowed);
        requireIdentity(trackId, identity(model));
        return model;
    }

    static void requireKind(String trackId, Kind kind, Kind... allowed) {
        if (Arrays.asList(allowed).contains(kind)) return;
        StringJoiner supported = new StringJoiner("/");
        for (Kind k : allowed) supported.add(k.label);
        throw Errors.notApplied(
                Reason.UNSUPPORTED_SCOPE,
                "Track " + trackId + " is a " + kind.label + " track; this method supports " + supported
                        + " tracks only.");
    }

    static void requireIdentity(String trackId, UUID identity) {
        if (!UUID.fromString(trackId).equals(identity)) throw stale(trackId, identity);
    }

    /** The proxy points at another track (or at none) than the one the id names. */
    static RpcException stale(String trackId, UUID identity) {
        String message = "Track " + trackId + " no longer resolves to its native track; re-read tracks.list.";
        return Errors.notApplied(
                identity == null ? Reason.TARGET_NOT_FOUND : Reason.TARGET_CHANGED, message, "tracks.list");
    }

    /** The kind of a native track, or null when {@code model} is not one. */
    Kind kind(Object model) {
        if (!track.isInstance(model)) return null;
        if (group.isInstance(model)) return Kind.GROUP;
        return channel.isInstance(model) ? Kind.CHANNEL : Kind.OTHER;
    }

    Object target(Object proxy) {
        return a.invoke(target, proxy);
    }

    boolean same(Object proxy, Object model) {
        return target(proxy) == model;
    }

    /** The native track that owns a launcher clip slot. */
    Object slotTrack(Object slot) {
        return a.invoke(slotTrack, slot);
    }

    /** The public trackId of a native track: a group's channel-alias UUID, otherwise the track's own UUID. */
    UUID identity(Object model) {
        return group.isInstance(model) ? aliasUuid(alias(model)) : uuid(model);
    }

    /**
     * The mixer channel that carries a track's mixer and automation lanes: the track itself, or a group's channel alias
     * (the group's own master channel).
     */
    Object channel(Object model) {
        if (kind(model) != Kind.GROUP) return model;
        Object found = alias(model);
        if (!channel.isInstance(found))
            throw Errors.notApplied(Reason.NATIVE_UNAVAILABLE, "The group's channel alias is not a mixer channel.");
        a.requireModelThread(found);
        return found;
    }

    UUID uuid(Object model) {
        return (UUID) a.invoke(uuid, model);
    }

    /** A group's channel alias: its own master channel, which carries the group's public trackId. */
    Object alias(Object groupModel) {
        return a.invoke(aliasOf, groupModel);
    }

    UUID aliasUuid(Object channelAlias) {
        return (UUID) a.invoke(aliasUuid, channelAlias);
    }

    /** The native groups behind bank proxies, by id; resolved before an edit that moves the proxies. */
    Map<String, Object> groups(List<Object> proxies, List<String> ids) {
        Map<String, Object> out = new LinkedHashMap<>();
        for (int i = 0; i < proxies.size(); i++) out.put(ids.get(i), resolve(proxies.get(i), ids.get(i), Kind.GROUP));
        return out;
    }

    /** The public parent ids of resolved groups, by group id, as the native model has them now. */
    JsonObject parentIds(Map<String, Object> groups) {
        JsonObject out = new JsonObject();
        groups.forEach((id, group) -> out.addProperty(id, parentId(parent(group))));
        return out;
    }

    String parentId(Object parent) {
        if (parent == null) throw Errors.notApplied(Reason.TARGET_CHANGED, "Track no longer has a parent.");
        Object project = owner(parent, projectType);
        if (project == null) throw Errors.notApplied(Reason.TARGET_CHANGED, "Parent no longer belongs to a project.");
        return parent == a.invoke(rootTrack, project)
                ? TrackWindow.ROOT_PARENT
                : identity(parent).toString();
    }

    Object parent(Object model) {
        return a.invoke(parent, model);
    }

    Object owner(Object model, Class<?> type) {
        return a.invoke(owner, model, type);
    }

    Class<?> trackType() {
        return track;
    }

    Class<?> channelType() {
        return channel;
    }

    Class<?> groupType() {
        return group;
    }

    Class<?> aliasType() {
        return alias;
    }
}
