"""Reading a song into the neutral model: from the host (bridge read methods only) or from a Standard MIDI File.

From the host: one project.read job answers every read below (the host runs them in one request; Replay serves each
back as the call it stands for, an error entry as that call's error). tracks.list (names, mute), arranger.list (clips, cue markers, tempo, time signature), notes.get of each
arranger instrument clip (native, exact onsets) and devices.list of each track with notes (a Drum Machine marks drum
hits). Only the arrangement is read: launcher clips are not part of the timeline. A muted track is left out and listed
under source.excluded, unless the caller asks for it (include_muted), when it is kept with mute set. Every track, clip
region, marker and placed note keeps the ref a write call would address it by. The tempo lane and the time-signature lane of the transport are read with automation.points.get
(client side, existing reads): tempo steps make a piecewise tempo map, the first time signature is the one meter; tempo
ramps (held at their start value) and meter changes (not followed) are listed under source.unknown, and a lane that
cannot be read leaves the arranger's current tempo or time signature in place and is listed there too. A MIDI file
keeps its tempo events (a piecewise tempo map) and reports meter changes it does not follow.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from bitwig_agent import midi_file
from bitwig_agent.analysis.sections import ConstantMeter, ConstantTempo, PiecewiseTempo, TempoMap
from bitwig_agent.client import HostClient
from bitwig_agent.core.serialize import canonical_key, is_number, load_json
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis.model import (
    Channel,
    Control,
    Device,
    Lane,
    Note,
    Origin,
    Point,
    Region,
    Send,
    Song,
    Track,
    TrackChain,
    TrackKind,
    song_end,
)
from bitwig_agent.protocol import TOOLS

DRUM_DEVICE = "Drum Machine"
MIDI_DRUM_CHANNEL = 9  # General MIDI channel 10, zero-based
DEFAULT_TIME_SIGNATURE = "4/4"


def _parse_meter(signature: str) -> ConstantMeter:
    base = signature.split(",", 1)[0]
    numerator, denominator = base.split("/")
    groups = [int(n) for n in numerator.split("+")]
    den = int(denominator)
    if any(n <= 0 for n in groups) or den <= 0:
        raise ValueError(f"invalid time signature: {signature!r}")
    return ConstantMeter(sum(groups) * 4 / den)


def meter_of(signature: str | None) -> ConstantMeter:
    """A signature "7/8" or "3+3+2/8" (the groups add up to the bar) as a bar of quarter-note beats."""
    return _parse_meter(signature or DEFAULT_TIME_SIGNATURE)


TRANSPORT = {"kind": "parameter", "owner": {"kind": "transport"}}
BPM = re.compile(r"\s*(\d+(?:\.\d+)?)")
TEMPO_RANGE = (
    20.0,
    666.0,
)  # the bpm the tempo lane's normalized value spans (native 6.1.10: linear, display "128.40 BPM")
BPM_DECIMALS = (
    6  # the lane value has nine decimals (6.1.10: 128.4 bpm reads 0.167801858): six keep the bpm exact to 1e-6
)
DISPLAY_ROUNDING = 0.5 + 1e-9  # the tempo display may round to whole bpm: a value it disagrees with by more is not read


def _truncated(read: dict[str, Any], listed_count: int | None = None) -> bool:
    """We request the entire lane. A short response is incomplete even without the truncation flag."""
    returned = len(read.get("points", []))
    counts = (listed_count, read.get("pointsInRange"), (read.get("lane") or {}).get("count"), read.get("total"))
    return bool(read.get("truncated")) or any(count is not None and returned < count for count in counts)


async def _lane(client: HostClient, lane: str, timeout_ms: int, unknown: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The points of a transport lane; empty (and listed under unknown with the read's reason) when unreadable or cut."""
    try:
        read = await client.call("automation.points.get", {"target": {**TRANSPORT, "id": lane}}, timeout_ms)
    except BridgeError as exc:
        error = exc.error
        entry = {"element": lane + "Lane", "method": "automation.points.get", "reason": error["reason"]}
        unknown.append(entry | ({"next": error["next"]} if "next" in error else {}))
        return []
    if _truncated(read):
        unknown.append({"element": lane + "Lane", "method": "automation.points.get", "reason": "truncated"})
        return []
    return list(read.get("points", []))


def _gap(reason: str, **detail: Any) -> dict[str, Any]:
    return {"element": "tempoLane", "method": "automation.points.get", "reason": reason, **detail}


def _tempo_points(
    points: list[dict[str, Any]], current: float | None, unknown: list[dict[str, Any]]
) -> list[tuple[float, float, str]] | None:
    """(beat, bpm, interpolation) of each tempo point, or None (listed under unknown) when one cannot be trusted: the
    bpm is the point's normalized value on the lane's 20-666 range, confirmed by the point's own display text within
    its rounding, and an interpolation other than linear or hold is not read. A lane that starts after beat 0 gets the
    current transport tempo at beat 0."""
    low, high = TEMPO_RANGE
    out: list[tuple[float, float, str]] = []
    for point in points:
        bpm = round(low + float(point["value"]) * (high - low), BPM_DECIMALS)
        shown = BPM.match(str(point.get("display", "")))
        if not shown or abs(float(shown.group(1)) - bpm) > DISPLAY_ROUNDING:
            unknown.append(
                _gap("unreadable_bpm", beat=float(point["beat"]), value=point["value"], display=point.get("display"))
            )
            return None
        if point.get("interpolation") not in ("linear", "hold"):
            unknown.append(
                _gap("unknown_interpolation", beat=float(point["beat"]), interpolation=point.get("interpolation"))
            )
            return None
        out.append((float(point["beat"]), bpm, point["interpolation"]))
    if out[0][0] > 0:
        if current is None:
            unknown.append(_gap("no_tempo_at_start", firstBeat=out[0][0]))
            return None
        out.insert(0, (0.0, current, "hold"))
    return out


def tempo_of(points: list[dict[str, Any]], current: float | None, unknown: list[dict[str, Any]]) -> TempoMap | None:
    """The tempo lane as a piecewise tempo map: each point's bpm holds to the next (a step is two points at one beat,
    the later one wins). A linear ramp between two bpm values is held at its start value and listed under unknown."""
    values = _tempo_points(points, current, unknown) if points else None
    if values is None:
        return None
    changes: list[tuple[float, float]] = []
    ramps = []
    for i, (beat, bpm, interpolation) in enumerate(values):
        following = values[i + 1] if i + 1 < len(values) else None
        if following and following[0] == beat:
            continue  # superseded at the same beat
        if following and interpolation == "linear" and following[1] != bpm:
            ramps.append({"beat": beat, "endBeat": following[0], "from": bpm, "to": following[1]})
        if not changes or changes[-1][1] != bpm:
            changes.append((beat, bpm))
    if ramps:
        unknown.append(_gap("ramps_not_followed", ramps=ramps))
    return PiecewiseTempo(tuple(changes)) if len(changes) > 1 else ConstantTempo(changes[0][1])


def signature_of(points: list[dict[str, Any]], unknown: list[dict[str, Any]]) -> str | None:
    """The first time signature of the lane, the one meter; the changes after it are listed under unknown."""
    shown = [(float(p["beat"]), str(p.get("display", ""))) for p in points]
    if not shown:
        return None
    first = shown[0][1]
    try:
        _parse_meter(first)
    except ValueError:
        unknown.append(
            {
                "element": "timeSignatureLane",
                "method": "automation.points.get",
                "reason": "unreadable_time_signature",
                "beat": shown[0][0],
                "display": first,
            }
        )
        return None
    later = [{"beat": beat, "timeSignature": sig} for beat, sig in shown[1:] if sig != first]
    if later:
        unknown.append(
            {
                "element": "timeSignatureLane",
                "method": "automation.points.get",
                "reason": "meter_changes_not_followed",
                "changes": later,
            }
        )
    return first


def segments(clip: dict[str, Any]) -> list[tuple[float, float, float]]:
    """The passes of an arranger clip: timeline offset, content start and content end; the content plays from
    playStart and wraps at the loop end when the loop is on."""
    length = float(clip["length"])
    play = float(clip.get("playStart") or 0.0)
    out: list[tuple[float, float, float]] = []
    loop = clip.get("loop") or {}
    loop_start, loop_length = float(loop.get("start", 0.0)), float(loop.get("length", 0.0))
    if clip.get("loopEnabled") and loop_length > 0:
        loop_end = loop_start + loop_length
        offset = 0.0
        if play < loop_end:
            out.append((0.0, play, min(loop_end, play + length)))
            offset = loop_end - play
        while offset < length:
            out.append((offset, loop_start, loop_start + min(loop_length, length - offset)))
            offset += loop_length
    else:
        out.append((0.0, play, play + length))
    return out


def placed(clip: dict[str, Any], notes: list[dict[str, Any]]) -> list[Note]:
    """The notes of an arranger clip on the timeline: content from playStart, wrapping at the loop end when the loop is
    on; a note keeps its onset only where the clip plays it and is cut where the clip or the loop pass ends."""
    if clip.get("muted"):
        return []
    start = float(clip["start"])
    out = []
    for loop_pass, (offset, content_start, content_end) in enumerate(segments(clip)):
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
                    Origin(clip["ref"], beat, loop_pass),
                )
            )
    return out


def control(read: dict[str, Any] | None) -> Control:
    read = read or {}
    return Control(read.get("ref"), read.get("value"), read.get("display"))


async def channels(client: HostClient, rows: list[dict[str, Any]], timeout_ms: int) -> tuple[Channel, ...]:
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
    client: HostClient, method: str, params: dict[str, Any], timeout_ms: int, unread: list[dict[str, Any]]
) -> Any:
    """A read whose failure leaves its element unknown (recorded in unread), not the whole call."""
    try:
        return await client.call(method, params, timeout_ms)
    except BridgeError as exc:
        unread.append({"method": method, "reason": exc.error.get("reason"), "message": exc.error.get("message")})
        return None


async def device(client: HostClient, row: dict[str, Any], timeout_ms: int) -> Device:
    unread: list[dict[str, Any]] = []
    target = {"target": row["ref"]}
    modulators = await optional(client, "modulators.list", target, timeout_ms, unread)
    sidechains = await optional(client, "devices.sidechain.get", target, timeout_ms, unread)
    enabled = row["enabled"] if isinstance(row.get("enabled"), bool) else None
    return Device(
        row["ref"],
        row.get("name", ""),
        row.get("type", ""),
        None if modulators is None else tuple(modulators.get("modulators", [])),
        None if sidechains is None else tuple(sidechains.get("components", [])),
        tuple(unread),
        enabled,
    )


async def chains(client: HostClient, rows: list[dict[str, Any]], timeout_ms: int) -> tuple[TrackChain, ...]:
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
    client: HostClient, rows: list[dict[str, Any]], timeout_ms: int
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
                if read is None:
                    reason = lost[0]["message"]
                elif _truncated(read):
                    reason = "truncated"
                elif read["lane"]["pointsHash"] != lane["pointsHash"]:
                    reason = CHANGED_BETWEEN
                elif _truncated(read, lane.get("count")):
                    reason = "truncated"
                else:
                    points = tuple(point(p) for p in read.get("points", []))
                    reason = None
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


@dataclass
class _Tally:
    """What one acquisition set aside: unreadable elements, cut note lists and left-out tracks."""

    keep_unreadable: bool
    unknown: list[dict[str, Any]] = field(default_factory=list)
    partial: list[dict[str, Any]] = field(default_factory=list)
    excluded: list[dict[str, Any]] = field(default_factory=list)

    async def read(self, client: HostClient, method: str, params: dict[str, Any], timeout_ms: int, **where: Any) -> Any:
        """The read's result, or None when keep_unreadable lists it under unknown (with where, the reason and next)."""
        try:
            return await client.call(method, params, timeout_ms)
        except BridgeError as exc:
            if not self.keep_unreadable:
                raise
            refusal = exc.error
            self.unknown.append(
                {**where, "method": method, "reason": refusal["reason"]}
                | ({"next": refusal["next"]} if "next" in refusal else {})
            )
            return None


async def _track(
    client: HostClient, timeout_ms: int, tally: _Tally, clips: list[dict[str, Any]], row: dict[str, Any]
) -> Track:
    ref = clips[0]["ref"]["track"]
    track_id = ref["id"]
    name = row.get("name") or ref.get("name") or track_id
    notes: list[Note] = []
    contents: dict[str, str] = {}
    slots: dict[str, tuple[tuple[float, int], ...]] = {}
    for clip in clips:
        if clip.get("kind") != "instrument":
            continue
        span = {"startBeat": float(clip["start"]), "endBeat": float(clip["start"]) + float(clip["length"])}
        read = await tally.read(
            client,
            "notes.get",
            {"target": clip["ref"]},
            timeout_ms,
            element="clipNotes",
            track=name,
            clip=clip["ref"],
            **span,
        )
        if read is None:
            continue
        if read.get("complete") is False:
            tally.partial.append({"track": name, "clip": clip.get("name"), "start": clip["start"], "ref": clip["ref"]})
        notes += placed(clip, read.get("notes", []))
        key = canonical_key(clip["ref"])
        slots[key] = tuple((float(n["beat"]), int(n["pitch"])) for n in read.get("notes", []))
        contents[key] = hashlib.sha256(
            json.dumps(sorted(canonical_key(n) for n in read.get("notes", []))).encode()
        ).hexdigest()
    drums = False
    if notes:
        devices = await tally.read(
            client, "devices.list", {"target": row.get("ref", ref)}, timeout_ms, element="drums", track=name
        )
        drums = devices is not None and any(d.get("name") == DRUM_DEVICE for d in devices.get("devices", []))
    kinds = {c.get("kind") for c in clips}
    kind: TrackKind = "instrument" if "instrument" in kinds else "audio" if "audio" in kinds else "other"
    regions = tuple(
        Region(
            float(c["start"]),
            float(c["start"]) + float(c["length"]),
            c["ref"],
            tuple(segments(c)) if c.get("kind") == "instrument" else (),
            slots.get(canonical_key(c["ref"]), ()),
            contents.get(canonical_key(c["ref"])),
            kind=c.get("kind"),
            muted=bool(c.get("muted")),
        )
        for c in clips
    )
    ordered = tuple(sorted(notes, key=_order))
    return Track(track_id, name, kind, ordered, regions, drums, row.get("ref", ref), bool(row.get("mute")))


HOST_READS = frozenset({"mixer", "devices", "automation"})  # the inputs project.read reads more for


BACKBONE = ("tracks.list", "arranger.list")
SNAPSHOT_LISTS = {"tracks.list": "tracks", "arranger.list": "clips", "notes.get": "notes"}
NOTE_FIELDS = ("beat", "duration", "pitch", "velocity")


def _key(method: str, params: dict[str, Any]) -> tuple[str, str]:
    return method, canonical_key(params.get("target"))


class _NoHost:
    async def call(self, method: str, _params: dict[str, Any], _timeout_ms: int) -> dict[str, Any]:
        raise bridge_error("limit_reached", f"{method} was left out of the saved page")


def snapshot_defect(method: str, result: Any) -> str | None:
    key = SNAPSHOT_LISTS[method]
    if not isinstance(result, dict) or not isinstance(result.get(key), list):
        return f"result is not an object with a {key} array"
    if method != "notes.get":
        return None
    if not isinstance(result.get("complete", True), bool):
        return "complete is not a boolean"
    if not all(isinstance(n, dict) and all(is_number(n.get(f)) for f in NOTE_FIELDS) for n in result[key]):
        return f"a note lacks a numeric {'/'.join(NOTE_FIELDS)}"
    return None


class Saved:
    def __init__(self, entries: Iterable[dict[str, Any]], required: Iterable[str] = ()):
        self.replay = Replay(entries, _NoHost())
        self.required = frozenset(required)
        self.missing: list[dict[str, Any]] = []

    @property
    def served(self) -> Counter[str]:
        return self.replay.served

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        try:
            result = await self.replay.call(method, params, timeout_ms)
            if method in SNAPSHOT_LISTS and (why := snapshot_defect(method, result)):
                error = {"reason": "invalid_result", "message": f"the file's {method} read is unusable: {why}"}
            else:
                return result
        except KeyError:
            error = {"reason": "not_in_file", "message": f"the file has no {method} read for this target"}
        except BridgeError as exc:
            error = exc.error
        if method in self.required:
            self.missing.append({"method": method, "target": params.get("target"), "reason": error["reason"]})
        raise BridgeError(error)


def _snapshot_entries(raw: Any) -> list[dict[str, Any]]:
    pages = raw if isinstance(raw, list) else [raw]
    if not pages:
        raise ValueError("snapshot has no pages")
    entries: list[dict[str, Any]] = []
    for page in pages:
        if not isinstance(page, dict) or not isinstance(page.get("reads"), list):
            raise ValueError("each snapshot page must be an object with a reads array")
        for entry in page["reads"]:
            if not isinstance(entry, dict) or not isinstance(entry.get("method"), str):
                raise ValueError("each read entry must be an object with a string method")
            if ("result" in entry) == ("error" in entry):
                raise ValueError("each read entry must have exactly one of result or error")
            if "error" in entry and (
                not isinstance(entry["error"], dict) or not isinstance(entry["error"].get("reason"), str)
            ):
                raise ValueError("a read error entry must carry a reason string")
            entries.append(entry)
    return entries


async def load_json_file(path: str, label: str) -> Any:
    try:
        return load_json(await asyncio.to_thread(Path(path).read_text, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise bridge_error("invalid_file", f"{label} could not be read as JSON: {exc!r}.") from exc


async def load_snapshot(path: str, required: Iterable[str] = ()) -> Saved:
    raw = await load_json_file(path, "file")
    try:
        return Saved(_snapshot_entries(raw), required=required)
    except (ValueError, KeyError, TypeError) as exc:
        raise bridge_error("invalid_file", f"file is not a usable project.read result: {exc!r}.") from exc


async def from_file(
    path: str,
    timeout_ms: int,
    *,
    keep_unreadable: bool = False,
    inputs: frozenset[str] = frozenset(),
    required: Iterable[str] = BACKBONE,
) -> Song:
    saved = await load_snapshot(path, required=required)
    try:
        song = await acquire(saved, timeout_ms, False, keep_unreadable, inputs)
    except (ValueError, KeyError, TypeError, BridgeError) as exc:
        raise bridge_error(
            "invalid_file", f"file is not a usable project.read result: {exc!r}.", missing=saved.missing
        ) from exc
    if saved.missing:
        raise bridge_error("invalid_file", "file lacks required reads.", missing=saved.missing)
    return song


class Replay:
    """The entries of project.read, each answering the read it records: its result, or its error raised as the call's;
    `served` counts the reads answered, by method."""

    def __init__(self, entries: Iterable[dict[str, Any]], client: HostClient | None = None):
        self._client = client
        self._entries: dict[tuple[str, str], dict[str, Any]] = {}
        self.served: Counter[str] = Counter()
        for entry in entries:
            self._entries.setdefault(_key(entry["method"], entry), entry)

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        self.served[method] += 1
        key = _key(method, params)
        if key not in self._entries:
            if self._client is None or isinstance(self._client, _NoHost):
                raise KeyError(key)
            return await self._client.call(method, params, TOOLS[method].bound(timeout_ms))
        entry = self._entries[key]
        if "error" in entry:
            if entry["error"]["reason"] == "limit_reached" and self._client is not None:
                return await self._client.call(method, params, TOOLS[method].bound(timeout_ms))
            raise BridgeError(entry["error"])
        read: dict[str, Any] = entry["result"]
        return read


async def read_project(client: HostClient, include_muted: bool, inputs: frozenset[str]) -> Replay:
    """Every page of one project.read (its per-track reads cover a page of track rows each)."""
    entries: list[dict[str, Any]] = []
    offset = 0
    while True:
        params: dict[str, Any] = {"include": sorted(inputs & HOST_READS), "offset": offset}
        if include_muted:
            params["includeMuted"] = True
        page = await client.call("project.read", params, TOOLS["project.read"].max_timeout_ms)
        for entry in page["reads"]:
            if entry["method"] in BACKBONE and entry.get("error", {}).get("reason") not in (None, "limit_reached"):
                raise BridgeError(entry["error"])
        entries += page["reads"]
        if "truncated" not in page:
            return Replay(entries, client)
        truncated = page["truncated"]
        next_offset = truncated.get("nextOffset") if isinstance(truncated, dict) else None
        if not isinstance(next_offset, int) or isinstance(next_offset, bool) or next_offset <= offset:
            raise bridge_error(
                "internal",
                f"project.read truncated.nextOffset ({next_offset!r}) did not advance past {offset}.",
            )
        offset = next_offset


async def from_host(
    client: HostClient,
    timeout_ms: int,
    include_muted: bool = False,
    keep_unreadable: bool = False,
    inputs: frozenset[str] = frozenset(),
) -> Song:
    """The song of one project.read job, read as the individual host reads it stands for (see acquire)."""
    return await acquire(
        await read_project(client, include_muted, inputs), timeout_ms, include_muted, keep_unreadable, inputs
    )


async def acquire(
    client: HostClient,
    timeout_ms: int,
    include_muted: bool = False,
    keep_unreadable: bool = False,
    inputs: frozenset[str] = frozenset(),
) -> Song:
    """With "mixer" in inputs also every track's mixer strip, with "devices" every track's devices and routing, with
    "automation" every track's automation lanes. include_muted keeps muted tracks (flagged mute) instead of leaving them out. keep_unreadable lists a clip whose
    notes or a track whose devices cannot be read under source.unknown and goes on; otherwise that read's error stands
    (the backbone reads, tracks.list and arranger.list, always do)."""
    tracks_listed = await client.call("tracks.list", {}, timeout_ms)
    arranger = await client.call("arranger.list", {}, timeout_ms)
    rows = {row["ref"]["id"]: row for row in tracks_listed["tracks"]}
    by_track: dict[str, list[dict[str, Any]]] = {}
    for clip in sorted(arranger["clips"], key=lambda c: (float(c["start"]), str(c.get("name")))):
        # Editing views need muted clips' refs and occupied slots, but their notes never sound.
        if clip.get("muted") and not include_muted:
            continue
        by_track.setdefault(clip["ref"]["track"]["id"], []).append(clip)
    order = [i for i in rows if i in by_track] + [i for i in by_track if i not in rows]  # track-window order
    tally = _Tally(keep_unreadable)
    tracks = []
    for track_id in order:
        row = rows.get(track_id, {})
        if row.get("mute") and not include_muted:
            name = row.get("name") or by_track[track_id][0]["ref"]["track"].get("name") or track_id
            tally.excluded.append({"track": name, "reason": "muted"})
            continue
        tracks.append(await _track(client, timeout_ms, tally, by_track[track_id], row))
    current = arranger.get("tempo")
    lane = await _lane(client, "tempo", timeout_ms, tally.unknown)
    tempo_lane = tempo_of(lane, None if current is None else float(current), tally.unknown)
    signature = signature_of(
        await _lane(client, "timeSignature", timeout_ms, tally.unknown), tally.unknown
    ) or arranger.get("timeSignature")
    meter = meter_of(signature)
    markers = tuple((m["name"], float(m["beat"])) for m in arranger.get("markers", []))
    source: dict[str, Any] = {
        "kind": "project",
        "timeSignature": signature,
        "markers": len(markers),
        "complete": bool(
            not tally.unknown
            and tracks_listed.get("window", {}).get("complete", True)
            and arranger.get("window", {}).get("complete", True)
            and arranger.get("markersComplete", True)
            and not tally.partial
        ),
        **{
            k: v
            for k, v in (("excluded", tally.excluded), ("unknown", tally.unknown), ("partialClips", tally.partial))
            if v
        },
    }
    tempo = tempo_lane or (None if current is None else ConstantTempo(float(current)))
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
        song_end(tracks, meter),
        source,
        marker_refs=tuple(m["ref"] for m in arranger.get("markers", [])),
        track_rows=tuple(rows.values()),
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
    changes: list[tuple[float, float]] = []
    for i, (beat, bpm) in enumerate(events):
        if i + 1 < len(events) and events[i + 1][0] == beat:
            continue
        if not changes or changes[-1][1] != bpm:
            changes.append((beat, bpm))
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
