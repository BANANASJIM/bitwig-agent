"""Reading a song into the neutral model: from the host (bridge read methods only) or from a Standard MIDI File.

From the host: tracks.list (names, mute), arranger.list (clips, cue markers, tempo, time signature), notes.get of each
arranger instrument clip (native, exact onsets) and devices.list of each track with notes (a Drum Machine marks drum
hits). Only the arrangement is read: launcher clips are not part of the timeline. A muted track is left out and listed
under source.excluded. One constant meter and tempo are assumed (time-signature and tempo automation are not read).
"""

from __future__ import annotations

from typing import Any

from bitwig_agent import midi_file
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis.model import Note, Region, Section, Song, Track, sections_from_markers, song_end

DRUM_DEVICE = "Drum Machine"
MIDI_DRUM_CHANNEL = 9  # General MIDI channel 10, zero-based
DEFAULT_TIME_SIGNATURE = "4/4"


def beats_per_bar(signature: str | None) -> float:
    numerator, denominator = (signature or DEFAULT_TIME_SIGNATURE).split("/")
    return int(numerator) * 4 / int(denominator)


def placed(clip: dict[str, Any], notes: list[dict[str, Any]]) -> list[Note]:
    """The notes of an arranger clip on the timeline: content from playStart, wrapping at the loop end when the loop is
    on; a note keeps its onset only where the clip plays it and is cut where the clip or the loop pass ends."""
    start, length = float(clip["start"]), float(clip["length"])
    play = float(clip.get("playStart") or 0.0)
    segments: list[tuple[float, float, float]] = []  # timeline offset, content start, content end
    loop = clip.get("loop") or {}
    loop_start, loop_length = float(loop.get("start", 0.0)), float(loop.get("length", 0.0))
    if clip.get("loopEnabled") and loop_length > 0:
        loop_end = loop_start + loop_length
        offset = 0.0
        if play < loop_end:
            segments.append((0.0, play, min(loop_end, play + length)))
            offset = loop_end - play
        while offset < length:
            segments.append((offset, loop_start, loop_start + min(loop_length, length - offset)))
            offset += loop_length
    else:
        segments.append((0.0, play, play + length))
    out = []
    for offset, content_start, content_end in segments:
        for note in notes:
            beat = float(note["beat"])
            if note.get("muted") or not content_start <= beat < content_end:
                continue
            duration = min(float(note["duration"]), content_end - beat)
            out.append(
                Note(
                    start + offset + beat - content_start,
                    duration,
                    int(note["pitch"]),
                    int(note["velocity"]),
                    int(note.get("channel", 0)),
                    note.get("chance"),
                    note.get("velocitySpread"),
                )
            )
    return out


async def from_host(client: Any, timeout_ms: int) -> Song:
    tracks_listed = await client.call("tracks.list", {}, timeout_ms)
    arranger = await client.call("arranger.list", {}, timeout_ms)
    rows = {row["ref"]["id"]: row for row in tracks_listed["tracks"]}
    by_track: dict[str, list[dict[str, Any]]] = {}
    for clip in arranger["clips"]:
        by_track.setdefault(clip["ref"]["track"]["id"], []).append(clip)
    tracks, excluded, partial = [], [], []
    for track_id, clips in by_track.items():
        row = rows.get(track_id, {})
        ref = clips[0]["ref"]["track"]
        name = row.get("name") or ref.get("name") or track_id
        if row.get("mute"):
            excluded.append({"track": name, "reason": "muted"})
            continue
        notes: list[Note] = []
        for clip in clips:
            if clip.get("kind") != "instrument":
                continue
            read = await client.call("notes.get", {"target": clip["ref"]}, timeout_ms)
            if read.get("complete") is False:
                partial.append({"track": name, "clip": clip.get("name"), "start": clip["start"]})
            notes += placed(clip, read.get("notes", []))
        drums = False
        if notes:
            devices = await client.call("devices.list", {"target": row.get("ref", ref)}, timeout_ms)
            drums = any(d.get("name") == DRUM_DEVICE for d in devices.get("devices", []))
        kinds = {c.get("kind") for c in clips}
        kind = "instrument" if "instrument" in kinds else "audio" if "audio" in kinds else "other"
        regions = tuple(Region(float(c["start"]), float(c["start"]) + float(c["length"])) for c in clips)
        tracks.append(Track(track_id, name, kind, tuple(sorted(notes, key=_order)), regions, drums))
    meter = beats_per_bar(arranger.get("timeSignature"))
    end = song_end(tracks, meter)
    markers = [(m["name"], float(m["beat"])) for m in arranger.get("markers", [])]
    source: dict[str, Any] = {
        "kind": "project",
        "timeSignature": arranger.get("timeSignature"),
        "markers": len(markers),
        "complete": bool(
            tracks_listed.get("window", {}).get("complete", True)
            and arranger.get("window", {}).get("complete", True)
            and arranger.get("markersComplete", True)
            and not partial
        ),
    }
    if excluded:
        source["excluded"] = excluded
    if partial:
        source["partialClips"] = partial
    return Song(tuple(tracks), sections_from_markers(markers, end), meter, arranger.get("tempo"), end, source)


def from_midi(path: str) -> Song:
    """A Standard MIDI File: one track per file track with notes; marker meta events are the cue markers."""
    song = midi_file.read(path)
    tracks = []
    for t in song.tracks:
        if not t.notes:
            continue
        notes = tuple(
            Note(n["beat"], n["duration"], n["pitch"], n["velocity"], n.get("channel", 0))
            for n in sorted(t.notes, key=lambda n: (n["beat"], n["pitch"]))
        )
        drums = all(n.channel == MIDI_DRUM_CHANNEL for n in notes)
        name = t.name or f"track {t.index}"
        tracks.append(Track(str(t.index), name, "instrument", notes, (), drums))
    if not tracks:
        raise bridge_error("invalid_file", "The MIDI file has no notes.")
    meter = song.meter[0] * 4 / song.meter[1]
    end = song_end(tracks, meter)
    source = {"kind": "midi", "path": path, "timeSignature": f"{song.meter[0]}/{song.meter[1]}", "markers": len(song.markers)}
    if len(set(song.tempos)) > 1:
        source["tempoChanges"] = len(song.tempos)
    bpm = song.tempos[0] if song.tempos else midi_file.DEFAULT_BPM
    return Song(tuple(tracks), sections_from_markers(song.markers, end), meter, bpm, end, source)


def with_sections(song: Song, sections: list[dict[str, Any]]) -> Song:
    """The song with the caller's sections ({name, startBeat, endBeat?}; a missing end runs to the next start or the song
    end) in place of the marker sections."""
    ordered = sorted(sections, key=lambda s: s["startBeat"])
    out = []
    for index, item in enumerate(ordered):
        following = ordered[index + 1]["startBeat"] if index + 1 < len(ordered) else song.end
        out.append(Section(item["name"], float(item["startBeat"]), float(item.get("endBeat", following))))
    return Song(song.tracks, tuple(out), song.beats_per_bar, song.bpm, song.end, {**song.source, "sections": "given"})


def _order(note: Note) -> tuple[float, int, int]:
    return note.start, note.channel, note.pitch
