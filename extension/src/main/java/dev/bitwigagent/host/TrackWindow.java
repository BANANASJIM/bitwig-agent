package dev.bitwigagent.host;

import static dev.bitwigagent.core.HostLimits.*;

import com.bitwig.extension.callback.IntegerValueChangedCallback;
import com.bitwig.extension.controller.api.*;
import dev.bitwigagent.core.Errors;
import dev.bitwigagent.core.Reason;

/** The fixed track window with its device banks and parent-track proxies, and slot lookup by track id. */
public final class TrackWindow {
    private final TrackBank bank;
    private final DeviceBank[] devices = new DeviceBank[TRACKS];
    private final Track[] parents = new Track[TRACKS];
    /** The parent id {@link #groupParent} gives for a group in the root list. */
    public static final String ROOT_PARENT = "root";

    private final java.util.Map<String, String> groupParents = new java.util.HashMap<>();
    private SceneBank scenes;
    private int scrollTarget = -1;
    private volatile boolean observed, scenesObserved;
    private volatile int observedSceneOffset;

    public TrackWindow(ControllerHost host) {
        bank = host.createTrackBank(TRACKS, SENDS, SCENES, true);
        bank.setContentFilter(TrackBankContentFilter.ALL_CHANNELS);
        bank.scrollPosition().markInterested();
        bank.itemCount().addValueObserver((IntegerValueChangedCallback) count -> observed = true);
        for (int t = 0; t < TRACKS; t++) {
            Track track = (Track) bank.getItemAt(t);
            track.exists().markInterested();
            track.channelId().markInterested();
            track.name().markInterested();
            track.position().markInterested();
            track.trackType().markInterested();
            track.isGroup().markInterested();
            track.isGroupExpanded().markInterested();
            parents[t] = track.createParentTrack(0, 0);
            parents[t].exists().markInterested();
            parents[t].channelId().markInterested();
            devices[t] = track.createDeviceBank(DEVICES);
            devices[t].scrollPosition().markInterested();
            devices[t].itemCount().markInterested();
            for (int d = 0; d < DEVICES; d++) {
                Device device = (Device) devices[t].getItemAt(d);
                device.exists().markInterested();
                device.name().markInterested();
                device.position().markInterested();
                device.deviceType().markInterested();
                device.isEnabled().markInterested();
            }
        }
    }

    public TrackBank bank() {
        return bank;
    }

    public Track at(int slot) {
        return (Track) bank.getItemAt(slot);
    }

    public DeviceBank devices(int slot) {
        return devices[slot];
    }

    /**
     * The parent the native model reported for a group whose own parent proxy names only itself ({@link #ROOT_PARENT} or
     * a group's id); null when none was read.
     */
    public String groupParent(String groupId) {
        return groupParents.get(groupId);
    }

    public void rememberGroupParents(java.util.Map<String, String> parents) {
        groupParents.putAll(parents);
    }

    public void pruneGroupParents() {
        if (groupParents.isEmpty()) return;
        java.util.Set<String> present = new java.util.HashSet<>();
        for (int i = 0; i < TRACKS; i++) {
            Track track = at(i);
            if (track.exists().get()) {
                String id = track.channelId().get();
                if (id != null && !id.isEmpty()) present.add(id);
            }
        }
        groupParents.keySet().retainAll(present);
    }

    /** Public createParentTrack proxy of a bank slot, for TrackTree. */
    public Track parent(int slot) {
        return parents[slot];
    }

    /** Marks what an addressed launcher slot is compared against (name, content, scene index) so its getters are valid. */
    public void markSlotIdentityInterested(Track track) {
        ClipLauncherSlotBank slots = track.clipLauncherSlotBank();
        slots.itemCount().markInterested();
        for (int j = 0; j < SCENES; j++) {
            ClipLauncherSlot slot = (ClipLauncherSlot) slots.getItemAt(j);
            slot.name().markInterested();
            slot.hasContent().markInterested();
            slot.sceneIndex().markInterested();
        }
    }

    public int offset() {
        return bank.scrollPosition().get();
    }

    public void observeScenes() {
        scenes = bank.sceneBank();
        scenes.scrollPosition().addValueObserver((IntegerValueChangedCallback) value -> observedSceneOffset = value);
        scenes.itemCount().addValueObserver((IntegerValueChangedCallback) count -> scenesObserved = true);
        for (int j = 0; j < SCENES; j++) {
            Scene scene = (Scene) scenes.getItemAt(j);
            scene.exists().markInterested();
            scene.name().markInterested();
            scene.sceneIndex().markInterested();
        }
    }

    public int observedSceneOffset() {
        return observedSceneOffset;
    }

    public Scene scene(int position) {
        return (Scene) scenes.getItemAt(position);
    }

    public boolean scenesObserved() {
        return scenesObserved;
    }

    public int sceneCount() {
        return scenes.itemCount().get();
    }

    public int sceneOffset() {
        return scenes.scrollPosition().get();
    }

    /** Where the window was last asked to scroll; the observed position may still lag behind it. */
    public int scrollTarget() {
        return scrollTarget >= 0 ? scrollTarget : sceneOffset();
    }

    public void scrollScenes(int offset) {
        scrollTarget = offset;
        scenes.scrollPosition().set(offset);
    }

    public void clearScrollTarget() {
        scrollTarget = -1;
    }

    /** The first scene of the window that shows scene {@code index}, kept inside the scene list. */
    public int sceneWindowFor(int index) {
        return Math.min(index - index % SCENES, Math.max(0, sceneCount() - SCENES));
    }

    /** Whether the scroll position, the scene proxies and every existing track's slot proxies show {@code offset}. */
    public boolean scenesShown(int offset) {
        if (sceneOffset() != offset) return false;
        int visible = Math.min(SCENES, sceneCount() - offset);
        for (int j = 0; j < visible; j++) if (scene(j).sceneIndex().get() != offset + j) return false;
        if (visible <= 0) return true;
        for (int t = 0; t < TRACKS; t++) {
            if (!at(t).exists().get()) continue;
            ClipLauncherSlotBank slots = at(t).clipLauncherSlotBank();
            if (slotScene(slots, 0) != offset || slotScene(slots, visible - 1) != offset + visible - 1) return false;
        }
        return true;
    }

    private static int slotScene(ClipLauncherSlotBank slots, int position) {
        return ((ClipLauncherSlot) slots.getItemAt(position)).sceneIndex().get();
    }

    public int total() {
        return bank.itemCount().get();
    }

    public boolean observed() {
        return observed;
    }

    public int trackSlot(String trackId) {
        if (!observed) throw Errors.notApplied(Reason.NOT_READY, "Track bank has not reported its size yet.");
        int slot = find(trackId);
        if (slot >= 0) return slot;
        throw Errors.notApplied(
                Reason.OUTSIDE_WINDOW, "Track UUID is absent from the current " + TRACKS + "-track window.");
    }

    /** The window slot of the track with channel id {@code trackId}; -1 while the window does not show it. */
    public int find(String trackId) {
        for (int i = 0; i < TRACKS; i++) if (trackMatches(trackId, at(i))) return i;
        return -1;
    }

    /** Whether every slot of the window holds a track, so a new one could not be observed. */
    public boolean full() {
        return total() >= TRACKS;
    }

    public boolean trackMatches(String trackId, Track track) {
        return track.exists().get() && trackId.equals(track.channelId().get());
    }
}
