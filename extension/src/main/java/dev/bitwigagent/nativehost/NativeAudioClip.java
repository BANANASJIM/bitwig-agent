package dev.bitwigagent.nativehost;

import dev.bitwigagent.launcher.AudioClipWrite;

/** The clip an audio clip write names, launcher or arranger, resolved exactly; no cursor or GUI selection. */
final class NativeAudioClip {
    private final NativeLauncherClip launcher;
    private final NativeArrangerAccess arranger;
    private final Class<?> audioClip;

    NativeAudioClip(NativeHost.Access a) throws ReflectiveOperationException {
        launcher = new NativeLauncherClip(a);
        arranger = new NativeArrangerAccess(a);
        audioClip = a.type("clip.audio");
    }

    /** A located clip, its project and the guard that re-checks it against the request. */
    final class Located {
        final Object clip, project;
        final boolean audio;
        final Runnable guard;

        private Located(Object clip, Object project, Runnable guard) {
            this.clip = clip;
            this.project = project;
            this.guard = guard;
            audio = audioClip.isInstance(clip);
        }
    }

    Located locate(AudioClipWrite.Clip target, Runnable check) {
        if (target.arrangerRef != null) {
            NativeArrangerAccess.Located at = arranger.locate(target.proxy, target.arrangerRef, check);
            return new Located(at.clip, at.lane.project, at::guard);
        }
        NativeLauncherClip.Bound at = launcher.clip(target.proxy, target.trackId, target.name, check);
        return new Located(at.clip, at.project, at::guard);
    }

    NativeLauncherClip launcher() {
        return launcher;
    }
}
