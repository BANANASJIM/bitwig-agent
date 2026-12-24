from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any, Literal

class _SyncDevicesSamplerSlicesNamespace:
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        index: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        index: int = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesSamplerSlicingNamespace:
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beat: Literal['1/1', '1/2', '1/4', '1/4T', '1/8', '1/8T', '1/16', '1/16T', '1/32', '1/32T'] = ...,
        divisions: int = ...,
        mode: Literal['divisions', 'beats', 'onsets', 'pitch', 'manual'] = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesSamplerZonesNamespace:
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        end: float = ...,
        expect: Mapping[str, Any] = ...,
        highKey: int = ...,
        highVelocity: int = ...,
        index: int = ...,
        keyTracking: bool = ...,
        lowKey: int = ...,
        lowVelocity: int = ...,
        rootKey: int = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncArrangerSelectionNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        clips: Sequence[Mapping[str, Any]] = ...,
        time: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncAutomationClipsNamespace:
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        scope: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncAutomationLanesNamespace:
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncAutomationPointsNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        range: Mapping[str, Any] = ...,
        scope: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        points: Sequence[Mapping[str, Any]] = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        scope: Mapping[str, Any] = ...,
        shift: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncClipsFadesNamespace:
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        in_: Mapping[str, Any] = ...,
        out: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesRemoteNamespace:
    def define(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        slots: Sequence[Mapping[str, Any] | None] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        page: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesSamplerNamespace:
    slices: _SyncDevicesSamplerSlicesNamespace
    slicing: _SyncDevicesSamplerSlicingNamespace
    zones: _SyncDevicesSamplerZonesNamespace
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def load(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        file: str = ...,
        keyTracking: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        keyTracking: bool = ...,
        rootKey: int = ...,
        sliceTrigger: Literal['key_chromatic', 'key_white', 'key_black', 'select', 'velocity'] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesSidechainNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeChoices: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncModulatorsStepsNamespace:
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        values: Sequence[float] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncProjectKeyNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        root: int | str = ...,
        scale: int | str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncTracksRoutingNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeChoices: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        input: Mapping[str, Any] = ...,
        output: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncTracksSendsNamespace:
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        enabled: bool = ...,
        expect: Mapping[str, Any] = ...,
        mode: str = ...,
        target: Mapping[str, Any] = ...,
        value: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncActionsNamespace:
    def invoke(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        actionId: str = ...,
        discardUnsavedChanges: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        limit: int = ...,
        offset: int = ...,
        query: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncArrangerNamespace:
    selection: _SyncArrangerSelectionNamespace
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def time(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        op: Literal['insertSilence', 'remove', 'duplicate'] = ...,
        range: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncAudioNamespace:
    def ab(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        a: str = ...,
        aOffsetSeconds: float = ...,
        b: str = ...,
        bOffsetSeconds: float = ...,
        beatsPerBar: float = ...,
        blind: Literal[True] = ...,
        bpm: float = ...,
        crossfade: Literal['linear', 'equal_power'] = ...,
        endBar: float = ...,
        endSeconds: float = ...,
        fadeMs: float = ...,
        gain: Literal['fixed', 'segment'] = ...,
        mode: Literal['alternate', 'replay'] = ...,
        monitor: Mapping[str, Any] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        seed: int = ...,
        segmentBars: float = ...,
        segmentSeconds: float = ...,
        startBar: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def analyze(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bands: Sequence[Sequence[float]] = ...,
        bars: Literal[True] = ...,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        clashThreshold: float = ...,
        cleanMarginDb: float = ...,
        decayDb: float = ...,
        dipWindowMs: float = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hfBand: Sequence[float] = ...,
        hitOffset: int = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        key: str = ...,
        maxHits: int = ...,
        maxSpikes: int = ...,
        maxWindowMs: float = ...,
        method: Literal['flux', 'envelope'] = ...,
        mode: Literal['level', 'onsets', 'mono_pitch', 'probe', 'loudness', 'bands', 'stereo', 'pump', 'dynamics', 'spectrum', 'hits', 'key_fit'] = ...,
        nearPeakDb: float = ...,
        offsetBeats: float = ...,
        path: str = ...,
        presenceDb: float = ...,
        recoveryDb: float = ...,
        reference: str = ...,
        referenceLevel: Literal['pre', 'settled'] = ...,
        refineMs: float = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        skipSeconds: float = ...,
        spectrogramPath: str = ...,
        spikeDb: float = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        stepBeats: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        threshold: float = ...,
        windowBeats: float = ...,
        windowSeconds: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def capture(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAudible: bool = ...,
        fromStart: bool = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        seconds: float = ...,
        soloTrack: Mapping[str, Any] = ...,
        stopOthers: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def compare(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        a: str = ...,
        b: str = ...,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        level: str = ...,
        limit: int = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum', 'hits']] = ...,
        offsetBeats: float = ...,
        reference: str = ...,
        repeat: str = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        targets: Mapping[str, Any] = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def excerpt(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['stereo', 'left', 'right', 'mid', 'side'] = ...,
        endBar: float = ...,
        endSeconds: float = ...,
        fadeMs: float = ...,
        monitor: Mapping[str, Any] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        path: str = ...,
        startBar: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def exportReference(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        level: str = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum', 'hits']] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        paths: Sequence[str] = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def route(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        mode: Literal['silent', 'restore', 'status'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncAutomationNamespace:
    clips: _SyncAutomationClipsNamespace
    lanes: _SyncAutomationLanesNamespace
    points: _SyncAutomationPointsNamespace

class _SyncChainsNamespace:
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        pad: int = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        active: Literal[True] = ...,
        expect: Mapping[str, Any] = ...,
        mute: bool = ...,
        pan: float | Mapping[str, Any] = ...,
        solo: bool = ...,
        target: Mapping[str, Any] = ...,
        volume: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncClipsNamespace:
    fades: _SyncClipsFadesNamespace
    def consolidate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def copy(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        alias: bool = ...,
        from_: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        alias: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def gain(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        deltaDb: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def import_(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        stretch: Literal['sync', 'neutral', 'raw'] = ...,
        tempo: bool = ...,
        to: Mapping[str, Any] = ...,
        track: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        length: float = ...,
        loop: Mapping[str, Any] = ...,
        name: str = ...,
        notes: Sequence[Mapping[str, Any]] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def launch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def pitch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        cents: int = ...,
        semitones: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def quantize(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        amount: float = ...,
        grid: Literal['1/2', '1/4', '1/8', '1/16', '1/32'] = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def record(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        accent: float = ...,
        color: str = ...,
        expect: Mapping[str, Any] = ...,
        launchMode: str = ...,
        launchQuantization: str = ...,
        length: float = ...,
        loop: Mapping[str, Any] = ...,
        loopEnabled: bool = ...,
        muted: bool = ...,
        name: str = ...,
        nextAction: Literal['stop', 'return_to_arrangement', 'return_to_previous_clip', 'play_next', 'play_previous', 'play_first', 'play_last', 'play_random', 'play_other', 'round_robin', 'play_first_in_block', 'play_last_in_block', 'play_random_in_block', 'play_other_in_block', 'round_robin_in_block', 'play_first_in_previous_block', 'play_random_in_previous_block', 'play_first_in_next_block', 'play_random_in_next_block', 'play_first_in_other_block', 'play_random_in_other_block'] = ...,
        nextActionDelay: float = ...,
        nextActionEnabled: bool = ...,
        nextActionLinkToLoop: bool = ...,
        nextActionLoopCount: int = ...,
        seed: int | None = ...,
        shuffle: bool = ...,
        target: Mapping[str, Any] = ...,
        useLoopStartAsQuantizationReference: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def slice(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        by: Literal['onset', 'bar', '1/2', '1/4', '1/8', '1/16', '1/32'] = ...,
        divisions: int = ...,
        maxSlices: int = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        to: Literal['drumMachine', 'multisample', 'slicedSampler', 'inPlace'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def split(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: Sequence[float] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def stretch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        keepEnd: bool = ...,
        target: Mapping[str, Any] = ...,
        tempo: Literal['detected', 'project'] | float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def transform(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        op: Literal['doubleContent', 'setProjectTempo', 'reverse', 'reversePattern', 'legato', 'quantizeToKey', 'makeUnique', 'mergeDuplicatePatterns', 'normalize', 'autoFade', 'resetFades'] = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def transpose(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        semitones: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncContextNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDevicesNamespace:
    remote: _SyncDevicesRemoteNamespace
    sampler: _SyncDevicesSamplerNamespace
    sidechain: _SyncDevicesSidechainNamespace
    def catalog(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        parameters: bool = ...,
        query: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        params: Mapping[str, Any] = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        presetNames: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def replace(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def select(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        enabled: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDiagnosticsNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        maxEvents: int = ...,
        sinceMarker: str = ...,
        sinceSeconds: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncDialogNamespace:
    def answer(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        button: Literal['yes', 'no', 'ok', 'cancel'] = ...,
        expect: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncExportNamespace:
    def audio(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        baseName: str = ...,
        bitDepth: Literal[16, 24, 32] = ...,
        directory: str = ...,
        dither: bool = ...,
        end: float = ...,
        fileType: Literal['wav', 'flac', 'mp3', 'ogg', 'opus'] | Sequence[Literal['wav', 'flac', 'mp3', 'ogg', 'opus']] = ...,
        overwrite: bool = ...,
        sampleRate: Literal[44100, 48000] = ...,
        sources: Sequence[Mapping[str, Any] | Literal['master']] = ...,
        start: float = ...,
        tap: Literal['post_fader', 'pre_fader'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def midi(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncGridNamespace:
    def apply(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowOutsideDisconnect: bool = ...,
        blocks: Mapping[str, Any] = ...,
        connections: Sequence[Mapping[str, Any]] = ...,
        dryRun: bool = ...,
        external: Sequence[str] = ...,
        instances: Sequence[Mapping[str, Any]] = ...,
        modules: Sequence[Mapping[str, Any]] = ...,
        namespace: str = ...,
        prune: bool = ...,
        pruneAll: bool = ...,
        replace: bool = ...,
        target: Mapping[str, Any] = ...,
        voicing: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def describe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        installationRoot: str = ...,
        lang: Literal['en', 'de', 'es', 'fr', 'ja', 'ko', 'zh'] = ...,
        limit: int = ...,
        query: str = ...,
        type: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def export(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeParams: Literal['changed', 'all', 'none'] = ...,
        namespace: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def probe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAudible: bool = ...,
        bpm: float = ...,
        key: str = ...,
        method: Literal['flux', 'envelope'] = ...,
        mode: Literal['probe', 'mono_pitch', 'onsets', 'level', 'bands'] = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        port: str = ...,
        seconds: float = ...,
        skipSeconds: float = ...,
        target: Mapping[str, Any] = ...,
        threshold: float = ...,
        windowSeconds: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def render(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        fileType: Literal['svg', 'png'] = ...,
        namespace: str = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        scale: float = ...,
        showConnections: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncJobsNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        id: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncLauncherNamespace:
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        sceneOffset: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def returnToArrangement(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] | Literal['all'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def stop(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] | Literal['all'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncMarkersNamespace:
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beat: float = ...,
        name: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncMetersNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        targets: Literal['all'] | Sequence[Mapping[str, Any]] = ...,
        windowMs: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncModulatorsNamespace:
    steps: _SyncModulatorsStepsNamespace
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def describe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        installationRoot: str = ...,
        lang: Literal['en', 'de', 'es', 'fr', 'ja', 'ko', 'zh'] = ...,
        query: str = ...,
        type: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        map: Sequence[Mapping[str, Any]] = ...,
        params: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        typeId: str = ...,
        typeName: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        limit: int = ...,
        offset: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def map(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        amount: float = ...,
        depth: float = ...,
        enabled: bool = ...,
        expect: Mapping[str, Any] = ...,
        outputId: str = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        transfer: Literal['linear', 'rectify_pos', 'rectify_neg', 'abs_linear', 'inv_abs_linear', 'cubic', 'inv_cubic'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def unmap(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        outputId: str = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncNotesNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        chordTolerance: float = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        target: Mapping[str, Any] = ...,
        voice: Literal['top', 'bottom'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        notes: Sequence[Mapping[str, Any]] = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        target: Mapping[str, Any] = ...,
        update: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncParametersNamespace:
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        value: bool | int | float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncPlaybackNamespace:
    def check(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        compareTo: str = ...,
        sinceSeconds: int = ...,
        windowMs: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncPresetsNamespace:
    def audition(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        automation: Literal['static', 'keep'] = ...,
        blind: bool = ...,
        directory: str = ...,
        items: Sequence[Mapping[str, Any]] = ...,
        keep: bool = ...,
        limit: int = ...,
        match: bool = ...,
        offset: int = ...,
        phrase: Sequence[Mapping[str, Any]] | Mapping[str, Any] = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        preRollBeats: float = ...,
        reveal: bool = ...,
        run: str = ...,
        scan: Mapping[str, Any] | Literal[False] = ...,
        tailBeats: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def save(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        creator: str = ...,
        description: str = ...,
        path: str = ...,
        tags: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def search(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        deviceName: str = ...,
        deviceType: Literal['instrument', 'audio-effect', 'note-effect'] = ...,
        limit: int = ...,
        offset: int = ...,
        query: str = ...,
        tags: Sequence[str] | str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncProjectNamespace:
    key: _SyncProjectKeyNamespace
    def activateEngine(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def analyze(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        endBeat: float = ...,
        endSeconds: float = ...,
        file: str = ...,
        melodyTracks: Sequence[str] = ...,
        metrics: Sequence[Literal['density', 'phrases', 'peak', 'harmony', 'melody', 'velocity', 'mixer', 'devices', 'roles', 'automation']] = ...,
        midiPath: str = ...,
        offsetBeats: float = ...,
        originBeat: float = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def analyzeTree(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        cacheDir: str = ...,
        calibrate: bool = ...,
        end: float = ...,
        includeReturns: bool = ...,
        limit: int = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum']] = ...,
        nodeLimit: int = ...,
        nodeOffset: int = ...,
        offset: int = ...,
        overrides: Sequence[Mapping[str, Any]] = ...,
        prerollBeats: float = ...,
        reference: str = ...,
        run: str = ...,
        sections: Literal['markers'] | Sequence[Mapping[str, Any]] = ...,
        since: str = ...,
        start: float = ...,
        tailBeats: float = ...,
        tap: Literal['post_fader', 'pre_fader'] = ...,
        targets: Mapping[str, Any] = ...,
        tracks: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def open(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def read(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        include: Sequence[Literal['mixer', 'devices', 'parameters', 'automation']] = ...,
        includeMuted: bool = ...,
        limit: int = ...,
        offset: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def save(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        collect: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def saveAs(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAnyPath: bool = ...,
        overwrite: bool = ...,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncScenesNamespace:
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        count: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def launch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        sceneOffset: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncSongNamespace:
    def beatRelay(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bars: str | Mapping[str, Any] = ...,
        event: str = ...,
        file: str = ...,
        grid: Literal['1/4', '1/8', '1/12', '1/16', '1/24'] = ...,
        limit: int = ...,
        lookbackBars: int = ...,
        minRun: int = ...,
        minVelocity: int = ...,
        offset: int = ...,
        originBeat: float = ...,
        positionLimit: int = ...,
        positionOffset: int = ...,
        steadyShare: float = ...,
        stems: Mapping[str, Any] = ...,
        toleranceBeats: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def diff(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        analyzeTreeRun: str = ...,
        audioPath: str = ...,
        bars: str | Mapping[str, Any] = ...,
        cacheDir: str = ...,
        file: str = ...,
        intent: Mapping[str, Any] = ...,
        levels: Sequence[Literal[0, 1, 2, 3]] = ...,
        limit: int = ...,
        offset: int = ...,
        offsetBeats: float = ...,
        originBeat: float = ...,
        tracks: Sequence[str] = ...,
        viewFile: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def view(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bars: str | Mapping[str, Any] = ...,
        file: str = ...,
        level: Literal[0, 1, 2, 3] = ...,
        maxNotes: int = ...,
        originBeat: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncTracksNamespace:
    routing: _SyncTracksRoutingNamespace
    sends: _SyncTracksSendsNamespace
    def bounce(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        end: float = ...,
        inPlace: bool = ...,
        start: float = ...,
        tap: Literal['pre_fx', 'pre_fader', 'post_fader'] = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def convert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        to: Literal['hybrid', 'audio', 'instrument'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def group(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        file: str = ...,
        name: str = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        type: Literal['audio', 'instrument', 'effect'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def select(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        activated: bool = ...,
        arm: bool = ...,
        color: str = ...,
        crossFadeMode: str = ...,
        expect: Mapping[str, Any] = ...,
        groupExpanded: bool = ...,
        monitorMode: str = ...,
        mute: bool = ...,
        name: str = ...,
        pan: float | Mapping[str, Any] = ...,
        solo: bool = ...,
        target: Mapping[str, Any] = ...,
        volume: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def ungroup(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncTransportNamespace:
    def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        arrangerAutomationWriteEnabled: bool = ...,
        arrangerOverdubEnabled: bool = ...,
        arrangerRecordEnabled: bool = ...,
        automationWriteMode: str = ...,
        clipLauncherOverdubEnabled: bool = ...,
        defaultLaunchQuantization: str = ...,
        groove: Mapping[str, Any] = ...,
        loop: Mapping[str, Any] = ...,
        loopEnabled: bool = ...,
        metronome: bool = ...,
        metronomeVolume: float | Mapping[str, Any] = ...,
        playing: bool = ...,
        position: float = ...,
        preRoll: str = ...,
        punchInEnabled: bool = ...,
        punchOutEnabled: bool = ...,
        recordQuantizationGrid: str = ...,
        resetAutomationOverrides: Literal[True] = ...,
        tempo: float = ...,
        timeSignature: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _SyncNamespaces:
    actions: _SyncActionsNamespace
    arranger: _SyncArrangerNamespace
    audio: _SyncAudioNamespace
    automation: _SyncAutomationNamespace
    chains: _SyncChainsNamespace
    clips: _SyncClipsNamespace
    context: _SyncContextNamespace
    devices: _SyncDevicesNamespace
    diagnostics: _SyncDiagnosticsNamespace
    dialog: _SyncDialogNamespace
    export: _SyncExportNamespace
    grid: _SyncGridNamespace
    jobs: _SyncJobsNamespace
    launcher: _SyncLauncherNamespace
    markers: _SyncMarkersNamespace
    meters: _SyncMetersNamespace
    modulators: _SyncModulatorsNamespace
    notes: _SyncNotesNamespace
    parameters: _SyncParametersNamespace
    playback: _SyncPlaybackNamespace
    presets: _SyncPresetsNamespace
    project: _SyncProjectNamespace
    scenes: _SyncScenesNamespace
    song: _SyncSongNamespace
    tracks: _SyncTracksNamespace
    transport: _SyncTransportNamespace
    def ack(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        id: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def batch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        calls: Sequence[Mapping[str, Any]] = ...,
        expectViewHash: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    def status(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        detail: Literal['full'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesSamplerSlicesNamespace:
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        index: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        index: int = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesSamplerSlicingNamespace:
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beat: Literal['1/1', '1/2', '1/4', '1/4T', '1/8', '1/8T', '1/16', '1/16T', '1/32', '1/32T'] = ...,
        divisions: int = ...,
        mode: Literal['divisions', 'beats', 'onsets', 'pitch', 'manual'] = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesSamplerZonesNamespace:
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        end: float = ...,
        expect: Mapping[str, Any] = ...,
        highKey: int = ...,
        highVelocity: int = ...,
        index: int = ...,
        keyTracking: bool = ...,
        lowKey: int = ...,
        lowVelocity: int = ...,
        rootKey: int = ...,
        start: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncArrangerSelectionNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        clips: Sequence[Mapping[str, Any]] = ...,
        time: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncAutomationClipsNamespace:
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        scope: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncAutomationLanesNamespace:
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncAutomationPointsNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        range: Mapping[str, Any] = ...,
        scope: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        points: Sequence[Mapping[str, Any]] = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        scope: Mapping[str, Any] = ...,
        shift: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncClipsFadesNamespace:
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        in_: Mapping[str, Any] = ...,
        out: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesRemoteNamespace:
    async def define(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        slots: Sequence[Mapping[str, Any] | None] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        page: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesSamplerNamespace:
    slices: _AsyncDevicesSamplerSlicesNamespace
    slicing: _AsyncDevicesSamplerSlicingNamespace
    zones: _AsyncDevicesSamplerZonesNamespace
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def load(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        file: str = ...,
        keyTracking: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        keyTracking: bool = ...,
        rootKey: int = ...,
        sliceTrigger: Literal['key_chromatic', 'key_white', 'key_black', 'select', 'velocity'] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesSidechainNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeChoices: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncModulatorsStepsNamespace:
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        values: Sequence[float] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncProjectKeyNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        root: int | str = ...,
        scale: int | str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncTracksRoutingNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeChoices: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        input: Mapping[str, Any] = ...,
        output: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncTracksSendsNamespace:
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        enabled: bool = ...,
        expect: Mapping[str, Any] = ...,
        mode: str = ...,
        target: Mapping[str, Any] = ...,
        value: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncActionsNamespace:
    async def invoke(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        actionId: str = ...,
        discardUnsavedChanges: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        limit: int = ...,
        offset: int = ...,
        query: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncArrangerNamespace:
    selection: _AsyncArrangerSelectionNamespace
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def time(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        op: Literal['insertSilence', 'remove', 'duplicate'] = ...,
        range: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncAudioNamespace:
    async def ab(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        a: str = ...,
        aOffsetSeconds: float = ...,
        b: str = ...,
        bOffsetSeconds: float = ...,
        beatsPerBar: float = ...,
        blind: Literal[True] = ...,
        bpm: float = ...,
        crossfade: Literal['linear', 'equal_power'] = ...,
        endBar: float = ...,
        endSeconds: float = ...,
        fadeMs: float = ...,
        gain: Literal['fixed', 'segment'] = ...,
        mode: Literal['alternate', 'replay'] = ...,
        monitor: Mapping[str, Any] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        seed: int = ...,
        segmentBars: float = ...,
        segmentSeconds: float = ...,
        startBar: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def analyze(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bands: Sequence[Sequence[float]] = ...,
        bars: Literal[True] = ...,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        clashThreshold: float = ...,
        cleanMarginDb: float = ...,
        decayDb: float = ...,
        dipWindowMs: float = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hfBand: Sequence[float] = ...,
        hitOffset: int = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        key: str = ...,
        maxHits: int = ...,
        maxSpikes: int = ...,
        maxWindowMs: float = ...,
        method: Literal['flux', 'envelope'] = ...,
        mode: Literal['level', 'onsets', 'mono_pitch', 'probe', 'loudness', 'bands', 'stereo', 'pump', 'dynamics', 'spectrum', 'hits', 'key_fit'] = ...,
        nearPeakDb: float = ...,
        offsetBeats: float = ...,
        path: str = ...,
        presenceDb: float = ...,
        recoveryDb: float = ...,
        reference: str = ...,
        referenceLevel: Literal['pre', 'settled'] = ...,
        refineMs: float = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        skipSeconds: float = ...,
        spectrogramPath: str = ...,
        spikeDb: float = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        stepBeats: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        threshold: float = ...,
        windowBeats: float = ...,
        windowSeconds: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def capture(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAudible: bool = ...,
        fromStart: bool = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        seconds: float = ...,
        soloTrack: Mapping[str, Any] = ...,
        stopOthers: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def compare(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        a: str = ...,
        b: str = ...,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        level: str = ...,
        limit: int = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum', 'hits']] = ...,
        offsetBeats: float = ...,
        reference: str = ...,
        repeat: str = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        targets: Mapping[str, Any] = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def excerpt(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['stereo', 'left', 'right', 'mid', 'side'] = ...,
        endBar: float = ...,
        endSeconds: float = ...,
        fadeMs: float = ...,
        monitor: Mapping[str, Any] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        path: str = ...,
        startBar: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def exportReference(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beatsPerBar: float = ...,
        bpm: float = ...,
        channel: Literal['mid', 'left', 'right', 'side'] = ...,
        endBeat: float = ...,
        endSeconds: float = ...,
        hits: Sequence[Mapping[str, Any]] = ...,
        level: str = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum', 'hits']] = ...,
        offsetBeats: float = ...,
        outPath: str = ...,
        overwrite: Literal[True] = ...,
        paths: Sequence[str] = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        tempoChanges: Sequence[Sequence[float]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def route(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        mode: Literal['silent', 'restore', 'status'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncAutomationNamespace:
    clips: _AsyncAutomationClipsNamespace
    lanes: _AsyncAutomationLanesNamespace
    points: _AsyncAutomationPointsNamespace

class _AsyncChainsNamespace:
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        pad: int = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        active: Literal[True] = ...,
        expect: Mapping[str, Any] = ...,
        mute: bool = ...,
        pan: float | Mapping[str, Any] = ...,
        solo: bool = ...,
        target: Mapping[str, Any] = ...,
        volume: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncClipsNamespace:
    fades: _AsyncClipsFadesNamespace
    async def consolidate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def copy(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        alias: bool = ...,
        from_: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        alias: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def gain(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        deltaDb: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def import_(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        stretch: Literal['sync', 'neutral', 'raw'] = ...,
        tempo: bool = ...,
        to: Mapping[str, Any] = ...,
        track: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        length: float = ...,
        loop: Mapping[str, Any] = ...,
        name: str = ...,
        notes: Sequence[Mapping[str, Any]] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def launch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def pitch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        cents: int = ...,
        semitones: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def quantize(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        amount: float = ...,
        grid: Literal['1/2', '1/4', '1/8', '1/16', '1/32'] = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def record(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        accent: float = ...,
        color: str = ...,
        expect: Mapping[str, Any] = ...,
        launchMode: str = ...,
        launchQuantization: str = ...,
        length: float = ...,
        loop: Mapping[str, Any] = ...,
        loopEnabled: bool = ...,
        muted: bool = ...,
        name: str = ...,
        nextAction: Literal['stop', 'return_to_arrangement', 'return_to_previous_clip', 'play_next', 'play_previous', 'play_first', 'play_last', 'play_random', 'play_other', 'round_robin', 'play_first_in_block', 'play_last_in_block', 'play_random_in_block', 'play_other_in_block', 'round_robin_in_block', 'play_first_in_previous_block', 'play_random_in_previous_block', 'play_first_in_next_block', 'play_random_in_next_block', 'play_first_in_other_block', 'play_random_in_other_block'] = ...,
        nextActionDelay: float = ...,
        nextActionEnabled: bool = ...,
        nextActionLinkToLoop: bool = ...,
        nextActionLoopCount: int = ...,
        seed: int | None = ...,
        shuffle: bool = ...,
        target: Mapping[str, Any] = ...,
        useLoopStartAsQuantizationReference: bool = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def slice(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        by: Literal['onset', 'bar', '1/2', '1/4', '1/8', '1/16', '1/32'] = ...,
        divisions: int = ...,
        maxSlices: int = ...,
        sensitivity: float = ...,
        target: Mapping[str, Any] = ...,
        to: Literal['drumMachine', 'multisample', 'slicedSampler', 'inPlace'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def split(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: Sequence[float] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def stretch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        keepEnd: bool = ...,
        target: Mapping[str, Any] = ...,
        tempo: Literal['detected', 'project'] | float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def transform(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        op: Literal['doubleContent', 'setProjectTempo', 'reverse', 'reversePattern', 'legato', 'quantizeToKey', 'makeUnique', 'mergeDuplicatePatterns', 'normalize', 'autoFade', 'resetFades'] = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def transpose(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        semitones: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncContextNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDevicesNamespace:
    remote: _AsyncDevicesRemoteNamespace
    sampler: _AsyncDevicesSamplerNamespace
    sidechain: _AsyncDevicesSidechainNamespace
    async def catalog(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        parameters: bool = ...,
        query: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        params: Mapping[str, Any] = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        presetNames: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def move(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def replace(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        insert: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def select(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        enabled: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDiagnosticsNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        maxEvents: int = ...,
        sinceMarker: str = ...,
        sinceSeconds: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncDialogNamespace:
    async def answer(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        button: Literal['yes', 'no', 'ok', 'cancel'] = ...,
        expect: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncExportNamespace:
    async def audio(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        baseName: str = ...,
        bitDepth: Literal[16, 24, 32] = ...,
        directory: str = ...,
        dither: bool = ...,
        end: float = ...,
        fileType: Literal['wav', 'flac', 'mp3', 'ogg', 'opus'] | Sequence[Literal['wav', 'flac', 'mp3', 'ogg', 'opus']] = ...,
        overwrite: bool = ...,
        sampleRate: Literal[44100, 48000] = ...,
        sources: Sequence[Mapping[str, Any] | Literal['master']] = ...,
        start: float = ...,
        tap: Literal['post_fader', 'pre_fader'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def midi(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncGridNamespace:
    async def apply(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowOutsideDisconnect: bool = ...,
        blocks: Mapping[str, Any] = ...,
        connections: Sequence[Mapping[str, Any]] = ...,
        dryRun: bool = ...,
        external: Sequence[str] = ...,
        instances: Sequence[Mapping[str, Any]] = ...,
        modules: Sequence[Mapping[str, Any]] = ...,
        namespace: str = ...,
        prune: bool = ...,
        pruneAll: bool = ...,
        replace: bool = ...,
        target: Mapping[str, Any] = ...,
        voicing: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def describe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        installationRoot: str = ...,
        lang: Literal['en', 'de', 'es', 'fr', 'ja', 'ko', 'zh'] = ...,
        limit: int = ...,
        query: str = ...,
        type: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def export(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        includeParams: Literal['changed', 'all', 'none'] = ...,
        namespace: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def probe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAudible: bool = ...,
        bpm: float = ...,
        key: str = ...,
        method: Literal['flux', 'envelope'] = ...,
        mode: Literal['probe', 'mono_pitch', 'onsets', 'level', 'bands'] = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        port: str = ...,
        seconds: float = ...,
        skipSeconds: float = ...,
        target: Mapping[str, Any] = ...,
        threshold: float = ...,
        windowSeconds: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def render(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        fileType: Literal['svg', 'png'] = ...,
        namespace: str = ...,
        outPath: str = ...,
        overwrite: bool = ...,
        scale: float = ...,
        showConnections: bool = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncJobsNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        id: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncLauncherNamespace:
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        sceneOffset: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def returnToArrangement(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] | Literal['all'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def stop(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] | Literal['all'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncMarkersNamespace:
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        beat: float = ...,
        name: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncMetersNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        targets: Literal['all'] | Sequence[Mapping[str, Any]] = ...,
        windowMs: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncModulatorsNamespace:
    steps: _AsyncModulatorsStepsNamespace
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def describe(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        installationRoot: str = ...,
        lang: Literal['en', 'de', 'es', 'fr', 'ja', 'ko', 'zh'] = ...,
        query: str = ...,
        type: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        map: Sequence[Mapping[str, Any]] = ...,
        params: Mapping[str, Any] = ...,
        to: Mapping[str, Any] = ...,
        typeId: str = ...,
        typeName: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        limit: int = ...,
        offset: int = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def map(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        amount: float = ...,
        depth: float = ...,
        enabled: bool = ...,
        expect: Mapping[str, Any] = ...,
        outputId: str = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        transfer: Literal['linear', 'rectify_pos', 'rectify_neg', 'abs_linear', 'inv_abs_linear', 'cubic', 'inv_cubic'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def unmap(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        outputId: str = ...,
        source: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncNotesNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        chordTolerance: float = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        target: Mapping[str, Any] = ...,
        voice: Literal['top', 'bottom'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        notes: Sequence[Mapping[str, Any]] = ...,
        range: Mapping[str, Any] | Literal['all'] = ...,
        target: Mapping[str, Any] = ...,
        update: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncParametersNamespace:
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        expect: Mapping[str, Any] = ...,
        target: Mapping[str, Any] = ...,
        value: bool | int | float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncPlaybackNamespace:
    async def check(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        compareTo: str = ...,
        sinceSeconds: int = ...,
        windowMs: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncPresetsNamespace:
    async def audition(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        automation: Literal['static', 'keep'] = ...,
        blind: bool = ...,
        directory: str = ...,
        items: Sequence[Mapping[str, Any]] = ...,
        keep: bool = ...,
        limit: int = ...,
        match: bool = ...,
        offset: int = ...,
        phrase: Sequence[Mapping[str, Any]] | Mapping[str, Any] = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        preRollBeats: float = ...,
        reveal: bool = ...,
        run: str = ...,
        scan: Mapping[str, Any] | Literal[False] = ...,
        tailBeats: float = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def save(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        creator: str = ...,
        description: str = ...,
        path: str = ...,
        tags: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def search(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        category: str = ...,
        deviceName: str = ...,
        deviceType: Literal['instrument', 'audio-effect', 'note-effect'] = ...,
        limit: int = ...,
        offset: int = ...,
        query: str = ...,
        tags: Sequence[str] | str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncProjectNamespace:
    key: _AsyncProjectKeyNamespace
    async def activateEngine(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def analyze(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        endBeat: float = ...,
        endSeconds: float = ...,
        file: str = ...,
        melodyTracks: Sequence[str] = ...,
        metrics: Sequence[Literal['density', 'phrases', 'peak', 'harmony', 'melody', 'velocity', 'mixer', 'devices', 'roles', 'automation']] = ...,
        midiPath: str = ...,
        offsetBeats: float = ...,
        originBeat: float = ...,
        sections: Sequence[Mapping[str, Any]] = ...,
        startBeat: float = ...,
        startSeconds: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def analyzeTree(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        cacheDir: str = ...,
        calibrate: bool = ...,
        end: float = ...,
        includeReturns: bool = ...,
        limit: int = ...,
        modes: Sequence[Literal['loudness', 'stereo', 'pump', 'dynamics', 'level', 'spectrum']] = ...,
        nodeLimit: int = ...,
        nodeOffset: int = ...,
        offset: int = ...,
        overrides: Sequence[Mapping[str, Any]] = ...,
        prerollBeats: float = ...,
        reference: str = ...,
        run: str = ...,
        sections: Literal['markers'] | Sequence[Mapping[str, Any]] = ...,
        since: str = ...,
        start: float = ...,
        tailBeats: float = ...,
        tap: Literal['post_fader', 'pre_fader'] = ...,
        targets: Mapping[str, Any] = ...,
        tracks: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def open(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def read(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        include: Sequence[Literal['mixer', 'devices', 'parameters', 'automation']] = ...,
        includeMuted: bool = ...,
        limit: int = ...,
        offset: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def save(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        collect: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def saveAs(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        allowAnyPath: bool = ...,
        overwrite: bool = ...,
        path: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncScenesNamespace:
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        count: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def launch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        at: float = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        sceneOffset: int = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncSongNamespace:
    async def beatRelay(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bars: str | Mapping[str, Any] = ...,
        event: str = ...,
        file: str = ...,
        grid: Literal['1/4', '1/8', '1/12', '1/16', '1/24'] = ...,
        limit: int = ...,
        lookbackBars: int = ...,
        minRun: int = ...,
        minVelocity: int = ...,
        offset: int = ...,
        originBeat: float = ...,
        positionLimit: int = ...,
        positionOffset: int = ...,
        steadyShare: float = ...,
        stems: Mapping[str, Any] = ...,
        toleranceBeats: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def diff(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        analyzeTreeRun: str = ...,
        audioPath: str = ...,
        bars: str | Mapping[str, Any] = ...,
        cacheDir: str = ...,
        file: str = ...,
        intent: Mapping[str, Any] = ...,
        levels: Sequence[Literal[0, 1, 2, 3]] = ...,
        limit: int = ...,
        offset: int = ...,
        offsetBeats: float = ...,
        originBeat: float = ...,
        tracks: Sequence[str] = ...,
        viewFile: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def view(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        bars: str | Mapping[str, Any] = ...,
        file: str = ...,
        level: Literal[0, 1, 2, 3] = ...,
        maxNotes: int = ...,
        originBeat: float = ...,
        tracks: Sequence[str] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncTracksNamespace:
    routing: _AsyncTracksRoutingNamespace
    sends: _AsyncTracksSendsNamespace
    async def bounce(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        end: float = ...,
        inPlace: bool = ...,
        start: float = ...,
        tap: Literal['pre_fx', 'pre_fader', 'post_fader'] = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def convert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        to: Literal['hybrid', 'audio', 'instrument'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def delete(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def duplicate(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def group(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        name: str = ...,
        targets: Sequence[Mapping[str, Any]] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def insert(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        file: str = ...,
        name: str = ...,
        position: Literal['start', 'end'] | Mapping[str, Any] = ...,
        type: Literal['audio', 'instrument', 'effect'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def list(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def select(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        activated: bool = ...,
        arm: bool = ...,
        color: str = ...,
        crossFadeMode: str = ...,
        expect: Mapping[str, Any] = ...,
        groupExpanded: bool = ...,
        monitorMode: str = ...,
        mute: bool = ...,
        name: str = ...,
        pan: float | Mapping[str, Any] = ...,
        solo: bool = ...,
        target: Mapping[str, Any] = ...,
        volume: float | Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def ungroup(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        target: Mapping[str, Any] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncTransportNamespace:
    async def get(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def set(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        arrangerAutomationWriteEnabled: bool = ...,
        arrangerOverdubEnabled: bool = ...,
        arrangerRecordEnabled: bool = ...,
        automationWriteMode: str = ...,
        clipLauncherOverdubEnabled: bool = ...,
        defaultLaunchQuantization: str = ...,
        groove: Mapping[str, Any] = ...,
        loop: Mapping[str, Any] = ...,
        loopEnabled: bool = ...,
        metronome: bool = ...,
        metronomeVolume: float | Mapping[str, Any] = ...,
        playing: bool = ...,
        position: float = ...,
        preRoll: str = ...,
        punchInEnabled: bool = ...,
        punchOutEnabled: bool = ...,
        recordQuantizationGrid: str = ...,
        resetAutomationOverrides: Literal[True] = ...,
        tempo: float = ...,
        timeSignature: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...

class _AsyncNamespaces:
    actions: _AsyncActionsNamespace
    arranger: _AsyncArrangerNamespace
    audio: _AsyncAudioNamespace
    automation: _AsyncAutomationNamespace
    chains: _AsyncChainsNamespace
    clips: _AsyncClipsNamespace
    context: _AsyncContextNamespace
    devices: _AsyncDevicesNamespace
    diagnostics: _AsyncDiagnosticsNamespace
    dialog: _AsyncDialogNamespace
    export: _AsyncExportNamespace
    grid: _AsyncGridNamespace
    jobs: _AsyncJobsNamespace
    launcher: _AsyncLauncherNamespace
    markers: _AsyncMarkersNamespace
    meters: _AsyncMetersNamespace
    modulators: _AsyncModulatorsNamespace
    notes: _AsyncNotesNamespace
    parameters: _AsyncParametersNamespace
    playback: _AsyncPlaybackNamespace
    presets: _AsyncPresetsNamespace
    project: _AsyncProjectNamespace
    scenes: _AsyncScenesNamespace
    song: _AsyncSongNamespace
    tracks: _AsyncTracksNamespace
    transport: _AsyncTransportNamespace
    async def ack(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        id: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def batch(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        calls: Sequence[Mapping[str, Any]] = ...,
        expectViewHash: str = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
    async def status(
        self,
        _params: Mapping[str, Any] | None = None,
        /,
        *,
        detail: Literal['full'] = ...,
        timeoutMs: int = ...,
    ) -> dict[str, Any]: ...
