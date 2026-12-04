"""Reading a song into the neutral model: from the host (bridge read methods only) or from a Standard MIDI File.

From the host: tracks.list (names, mute), arranger.list (clips, cue markers, tempo, time signature), notes.get of each
arranger instrument clip (native, exact onsets) and devices.list of each track with notes (a Drum Machine marks drum
hits). Only the arrangement is read: launcher clips are not part of the timeline. A muted track is left out and listed
under source.excluded. The host path assumes one meter and tempo (the time-signature and tempo lanes are not read yet);
a MIDI file keeps its tempo events (a piecewise tempo map) and reports meter changes it does not follow.
"""

from __future__ import annotations

from typing import Any

from bitwig_agent import midi_file
from bitwig_agent.analysis.sections import ConstantMeter, ConstantTempo, PiecewiseTempo, TempoMap
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis.model import (
    Channel,
    Control,
    Device,
    Lane,
    Note,
    Point,
    Region,
    Send,
    Song,
    Track,
    TrackChain,
    TrackKind,
    song_end,
)

DRUM_DEVICE = "Drum Machine"
MIDI_DRUM_CHANNEL = 9  # General MIDI channel 10, zero-based
DEFAULT_TIME_SIGNATURE = "4/4"


def meter_of(signature: str | None) -> ConstantMeter:
    numerator, denominator = (signature or DEFAULT_TIME_SIGNATURE).split("/")
    return ConstantMeter(int(numerator) * 4 / int(denominator))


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


def control(read: dict[str, Any] | None) -> Control:
    read = read or {}
    return Control(read.get("ref"), read.get("value"), read.get("display"))


async def channels(client: Any, rows: list[dict[str, Any]], timeout_ms: int) -> tuple[Channel, ...]:
    """Every track's mixer strip: tracks.get of each tracks.list row, for the parameter and send refs."""
    out = []
    for row in rows:
        read = await client.call("tracks.get", {"target": row["ref"]}, timeout_ms)
        sends = tuple(
            Send(
                Control(s.get("ref"), (s.get("value") or {}).get("value"), (s.get("value") or {}).get("display")),
                s["ref"]["name"],  # tracks.get names a send in its ref
                s.get("enabled"),
                s.get("preFader"),
                s.get("effectTrack"),
            )
            for s in read.get("sends") or []
        )
        volume, pan = control(read.get("volume")), control(read.get("pan"))
        out.append(
            Channel(
                row["ref"],
                row.get("type", ""),
                row.get("parent"),
                volume,
                pan,
                read.get("mute"),
                read.get("solo"),
                sends,
            )
        )
    return tuple(out)


async def optional(
    client: Any, method: str, params: dict[str, Any], timeout_ms: int, unread: list[dict[str, Any]]
) -> Any:
    """A read whose failure leaves its element unknown (recorded in unread), not the whole call."""
    try:
        return await client.call(method, params, timeout_ms)
    except BridgeError as exc:
        unread.append({"method": method, "reason": exc.error.get("reason"), "message": exc.error.get("message")})
        return None


async def device(client: Any, row: dict[str, Any], timeout_ms: int) -> Device:
    unread: list[dict[str, Any]] = []
    target = {"target": row["ref"]}
    modulators = await optional(client, "modulators.list", target, timeout_ms, unread)
    sidechains = await optional(client, "devices.sidechain.get", target, timeout_ms, unread)
    return Device(
        row["ref"],
        row.get("name", ""),
        row.get("type", ""),
        None if modulators is None else tuple(modulators.get("modulators", [])),
        None if sidechains is None else tuple(sidechains.get("components", [])),
        tuple(unread),
    )


async def chains(client: Any, rows: list[dict[str, Any]], timeout_ms: int) -> tuple[TrackChain, ...]:
    """Every track's routing output and root devices with their modulators and sidechain sources."""
    out = []
    for row in rows:
        unread: list[dict[str, Any]] = []
        routing = await optional(client, "tracks.routing.get", {"target": row["ref"]}, timeout_ms, unread)
        listed = await optional(client, "devices.list", {"target": row["ref"]}, timeout_ms, unread)
        devices = [await device(client, d, timeout_ms) for d in (listed or {}).get("devices", [])]
        output = None if routing is None else routing.get("output")
        out.append(
            TrackChain(row["ref"], row.get("type", ""), row.get("parent"), output, tuple(devices), tuple(unread))
        )
    return tuple(out)


def point(row: dict[str, Any]) -> Point:
    return Point(float(row["beat"]), float(row["value"]), row.get("interpolation") == "hold")


CHANGED_BETWEEN = "the lane changed between automation.lanes.list and automation.points.get; read again"


async def lanes(
    client: Any, rows: list[dict[str, Any]], timeout_ms: int
) -> tuple[tuple[Lane, ...], tuple[dict[str, Any], ...]]:
    """Every track's arranger automation lanes (automation.lanes.list) with the points of each lane that maps to a
    ref (automation.points.get, kept only when its pointsHash is the listed one); per track its lane count, or null
    with the failed read when its list could not be read (unknown, not an empty list)."""
    out: list[Lane] = []
    tracks: list[dict[str, Any]] = []
    for row in rows:
        failed: list[dict[str, Any]] = []
        listed = await optional(client, "automation.lanes.list", {"target": row["ref"]}, timeout_ms, failed)
        if listed is None:
            tracks.append({"track": row["ref"], "lanes": None, **failed[0]})
            continue
        tracks.append({"track": row["ref"], "lanes": len(listed["lanes"])})
        for lane in listed["lanes"]:
            points, reason = None, lane.get("reason")
            if lane.get("target") is not None:
                lost: list[dict[str, Any]] = []
                read = await optional(client, "automation.points.get", {"target": lane["target"]}, timeout_ms, lost)
                if read is not None and read["lane"]["pointsHash"] != lane["pointsHash"]:
                    read, lost = None, [{"message": CHANGED_BETWEEN}]
                points = None if read is None else tuple(point(p) for p in read.get("points", []))
                reason = lost[0]["message"] if lost else None
            out.append(
                Lane(
                    row["ref"],
                    lane.get("target"),
                    lane.get("name"),
                    lane.get("count"),
                    lane.get("pointsHash"),
                    lane.get("automationClips"),
                    points,
                    reason,
                )
            )
    return tuple(out), tuple(tracks)


async def from_host(client: Any, timeout_ms: int, inputs: frozenset[str] = frozenset()) -> Song:
    """The arrangement; with "mixer" in inputs also every track's mixer strip, with "devices" every track's devices
    and routing."""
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
        kind: TrackKind = "instrument" if "instrument" in kinds else "audio" if "audio" in kinds else "other"
        regions = tuple(Region(float(c["start"]), float(c["start"]) + float(c["length"])) for c in clips)
        tracks.append(Track(track_id, name, kind, tuple(sorted(notes, key=_order)), regions, drums))
    meter = meter_of(arranger.get("timeSignature"))
    end = song_end(tracks, meter)
    markers = tuple((m["name"], float(m["beat"])) for m in arranger.get("markers", []))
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
    bpm = arranger.get("tempo")
    tempo = None if bpm is None else ConstantTempo(float(bpm))
    mixer = await channels(client, tracks_listed["tracks"], timeout_ms) if "mixer" in inputs else None
    rigs = await chains(client, tracks_listed["tracks"], timeout_ms) if "devices" in inputs else None
    automation, lane_tracks = (
        await lanes(client, tracks_listed["tracks"], timeout_ms) if "automation" in inputs else (None, ())
    )
    return Song(
        tuple(tracks),
        markers,
        meter,
        tempo,
        end,
        source,
        channels=mixer,
        chains=rigs,
        lanes=automation,
        lane_tracks=lane_tracks,
    )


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
    meter = ConstantMeter(song.meter[0] * 4 / song.meter[1])
    end = song_end(tracks, meter)
    source: dict[str, Any] = {
        "kind": "midi",
        "path": path,
        "timeSignature": f"{song.meter[0]}/{song.meter[1]}",
        "markers": len(song.markers),
    }
    events = list(song.tempo_changes)
    if not events or events[0][0] > 0:  # the SMF default holds until the first tempo event
        events.insert(0, (0.0, midi_file.DEFAULT_BPM))
    changes = [(beat, bpm) for i, (beat, bpm) in enumerate(events) if i == 0 or bpm != events[i - 1][1]]
    tempo: TempoMap = ConstantTempo(changes[0][1])
    if len(changes) > 1:
        tempo = PiecewiseTempo(tuple(changes))
        source["tempoChanges"] = len(changes)
    ignored = [beat for beat, sig in song.meters if sig != song.meter]
    if ignored:
        source["meterChangesIgnored"] = {"beats": ignored, "note": f"bars follow {source['timeSignature']} throughout"}
    return Song(tuple(tracks), tuple(song.markers), meter, tempo, end, source)


def _order(note: Note) -> tuple[float, int, int]:
    return note.start, note.channel, note.pitch
