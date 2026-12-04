"""A Standard MIDI File as clips.import writes it: one track's notes in the clips.insert record, the meter and tempos.

Read with mido. A note runs from its note-on to the first note-off (or zero-velocity note-on) of its channel and pitch,
or to the end of its track. Bitwig allows no two notes on one channel, pitch and beat and no overlap on one channel and
pitch, so of notes starting together the longest stays and an earlier note ends where the next one starts.
"""

from __future__ import annotations

import dataclasses
import math
from collections import defaultdict
from typing import Any

import mido
from mido.midifiles.meta import KeySignatureError

from bitwig_agent.errors import bridge_error
from bitwig_agent.protocol.limits import MAX_CLIP_BEATS

DEFAULT_BPM = 120.0
"""The tempo of a file without a tempo event (the SMF default)."""
DEFAULT_METER = (4, 4)


@dataclasses.dataclass(frozen=True)
class Track:
    """One track of the file: its index in the file, its name, its notes and the notes the note rules changed."""

    index: int
    name: str | None
    notes: list[dict[str, Any]]
    dropped: int
    shortened: int

    def summary(self) -> dict[str, Any]:
        return {"index": self.index, "name": self.name, "notes": len(self.notes)}


@dataclasses.dataclass(frozen=True)
class Song:
    tracks: list[Track]
    tempos: list[float]
    """Every tempo event in BPM, in time order; empty without one."""
    meter: tuple[int, int]
    markers: list[tuple[str, float]] = dataclasses.field(default_factory=list)
    """Every marker meta event as (text, beat), in file order."""
    tempo_changes: list[tuple[float, float]] = dataclasses.field(default_factory=list)
    """Every tempo event as (beat, bpm), in time order."""
    meters: list[tuple[float, tuple[int, int]]] = dataclasses.field(default_factory=list)
    """Every time signature event as (beat, (numerator, denominator)), in time order; meter is the first."""

    def pick(self, index: int | None) -> Track:
        """The track index names, or the one track with notes."""
        with_notes = [track for track in self.tracks if track.notes]
        listed = [track.summary() for track in with_notes]
        if index is None:
            if len(with_notes) == 1:
                return with_notes[0]
            if not with_notes:
                raise bridge_error(
                    "invalid_file", "The MIDI file has no notes.", next="Use clips.insert for an empty clip."
                )
            raise bridge_error(
                "invalid_params",
                f"The MIDI file has {len(with_notes)} tracks with notes: name one with track.",
                tracks=listed,
            )
        chosen = next((track for track in with_notes if track.index == index), None)
        if chosen is None:
            raise bridge_error("invalid_params", f"The MIDI file has no track {index} with notes.", tracks=listed)
        return chosen

    def length(self, track: Track) -> int:
        """Whole bars of the file's meter that hold every note, in whole beats; at least one bar."""
        bar = self.meter[0] * 4 / self.meter[1]
        end: float = max(note["beat"] + note["duration"] for note in track.notes)
        beats = math.ceil(max(1, math.ceil(end / bar)) * bar)
        if beats > MAX_CLIP_BEATS:
            raise bridge_error(
                "limit_reached", f"The track's notes need {beats} beats; a clip holds at most {MAX_CLIP_BEATS}."
            )
        return beats


def read(path: str) -> Song:
    try:
        song = mido.MidiFile(path)
    except (OSError, EOFError, ValueError, KeySignatureError) as exc:
        raise bridge_error("invalid_file", f"Not a readable Standard MIDI File: {exc}") from exc
    tempos: list[tuple[int, float]] = []
    meters: list[tuple[int, tuple[int, int]]] = []
    markers: list[tuple[str, float]] = []
    tracks = []
    for index, events in enumerate(song.tracks):
        tick = 0
        name = None
        held: dict[tuple[int, int], list[tuple[int, int]]] = defaultdict(list)
        spans: list[tuple[int, int, int, int, int]] = []  # start, end, channel, pitch, velocity
        for message in events:
            tick += message.time
            if message.type == "set_tempo":
                tempos.append((tick, mido.tempo2bpm(message.tempo)))
            elif message.type == "time_signature":
                meters.append((tick, (message.numerator, message.denominator)))
            elif message.type == "marker":
                markers.append((message.text, tick / song.ticks_per_beat))
            elif message.type == "track_name" and name is None:
                name = message.name
            elif message.type == "note_on" and message.velocity > 0:
                held[message.channel, message.note].append((tick, message.velocity))
            elif message.type in {"note_on", "note_off"} and held[message.channel, message.note]:
                start, velocity = held[message.channel, message.note].pop(0)
                spans.append((start, tick, message.channel, message.note, velocity))
        spans += [(start, tick, ch, pitch, vel) for (ch, pitch), open_ in held.items() for start, vel in open_]
        tracks.append(track(index, name, spans, song.ticks_per_beat))
    meter = min(meters)[1] if meters else DEFAULT_METER
    timed = sorted(tempos, key=lambda event: event[0])
    beat = song.ticks_per_beat
    return Song(
        tracks,
        [bpm for _, bpm in timed],
        meter,
        markers,
        [(tick / beat, bpm) for tick, bpm in timed],
        [(tick / beat, sig) for tick, sig in sorted(meters, key=lambda event: event[0])],
    )


def track(index: int, name: str | None, spans: list[tuple[int, int, int, int, int]], ticks: int) -> Track:
    """The notes of one track under the note rules, sorted by beat, then channel and pitch."""
    rows: dict[tuple[int, int], list[list[int]]] = defaultdict(list)
    for start, end, channel, pitch, velocity in sorted(spans, key=lambda s: (s[0], -s[1])):
        rows[channel, pitch].append([start, end, velocity])
    notes, dropped, shortened = [], 0, 0
    for (channel, pitch), row in rows.items():
        kept: list[list[int]] = []
        for span in row:
            if (kept and kept[-1][0] == span[0]) or span[1] <= span[0]:  # the longer note at this start stays
                dropped += 1
                continue
            if kept and kept[-1][1] > span[0]:
                kept[-1][1] = span[0]
                shortened += 1
            kept.append(span)
        for start, end, velocity in kept:
            note = {"beat": start / ticks, "pitch": pitch, "velocity": velocity, "duration": (end - start) / ticks}
            notes.append(note if channel == 0 else {**note, "channel": channel})
    notes.sort(key=lambda n: (n["beat"], n.get("channel", 0), n["pitch"]))
    return Track(index, name, notes, dropped, shortened)
