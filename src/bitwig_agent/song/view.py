"""song.view levels 0 and 1: the open project as a bar-anchored, deterministic, fail-closed view.

One acquisition (`project_analysis.acquire`, fed by one `project.read` job, keeps the refs and the muted tracks) and the shared metrics
(`project.density`, `project.phrases`, `project.harmony`, run through `project_analysis.analyze`) feed the records;
nothing is measured here. Every read is counted, an element that cannot be read is `{unknown: reason}` and listed
under `source.unknown` (never empty, zero or false), a failing backbone read is the error it answered, and
`source.viewHash` is the SHA-256 of the canonical JSON of everything else, so the same project state gives the same
bytes.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from contextlib import suppress
from dataclasses import replace
from typing import Any, NamedTuple

from bitwig_agent.analysis.pitch import key_spec, parse_key
from bitwig_agent.client import HostClient
from bitwig_agent.core.serialize import canonical_key
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.project_analysis import acquire, analyze
from bitwig_agent.project_analysis.model import Song, Track
from bitwig_agent.protocol import TOOLS
from bitwig_agent.song import mix, notes
from bitwig_agent.song.constants import GRID_LEVEL, MIX_LEVEL, NOTES_LEVEL
from bitwig_agent.song.findings import span

CHORD_METRICS = ("density", "phrases", "harmony")
MIX_METRICS = ("mixer", "automation")
DECIMALS = 9  # beats are multiples of 1/1048576: nine decimals keep every value apart and drop float noise


def summary(counts: Counter[str]) -> dict[str, Any]:
    return {"total": sum(counts.values()), "byMethod": dict(sorted(counts.items()))}


class Reading(NamedTuple):
    """What one acquisition gave: the song, the declared key (and its gap), the read counts and, at level 3, which
    root devices are enabled."""

    song: Song
    declared: dict[str, Any]
    gap: dict[str, Any] | None
    reads: dict[str, Any]
    enabled: dict[str, Any]


async def _read_declared_key(extra: HostClient, timeout_ms: int) -> tuple[dict[str, Any], dict[str, Any] | None]:
    try:
        return declared_key(await extra.call("project.key.get", {}, TOOLS["project.key.get"].bound(timeout_ms))), None
    except BridgeError as exc:
        return {"unknown": exc.error["reason"]}, unread("declaredKey", "project.key.get", exc)


def _base_reads(song: Song) -> Counter[str]:
    counts: Counter[str] = Counter({"tracks.list": 1, "arranger.list": 1, "automation.points.get": 2})
    note_reads = sum(1 for track in song.tracks for region in track.regions if region.segments)
    if note_reads:
        counts["notes.get"] = note_reads
    device_reads = sum(1 for track in song.tracks if track.notes)
    if device_reads:
        counts["devices.list"] = device_reads
    return counts


async def _read_from(
    source: acquire.Replay | acquire.Saved, extra: HostClient, timeout_ms: int, with_mix: bool, inputs: frozenset[str]
) -> Reading:
    song = await acquire.acquire(source, timeout_ms, include_muted=True, keep_unreadable=True, inputs=inputs)
    reads = Counter(source.served)
    enabled = await mix.read_enabled(extra, song, timeout_ms, reads) if with_mix else {}
    reads["project.key.get"] += 1
    declared, gap = await _read_declared_key(extra, timeout_ms)
    return Reading(song, declared, gap, summary(reads), enabled)


async def view_hash_for(
    song: Song,
    client: HostClient,
    timeout_ms: int,
    args: dict[str, Any] | None = None,
) -> str:
    options = {} if args is None else args
    if options.get("level", 1) >= MIX_LEVEL:
        raise ValueError("view_hash_for supports levels below mix")
    if song.source.get("kind") != "project" or song.source.get("excluded"):
        raise ValueError("view_hash_for requires a project Song acquired with include_muted=True")
    reads = _base_reads(song)
    reads["project.key.get"] += 1
    declared, gap = await _read_declared_key(client, timeout_ms)
    reading = Reading(song, declared, gap, summary(reads), {})
    return str(build(reading, options)["source"]["viewHash"])


async def read(client: HostClient, timeout_ms: int, with_mix: bool = False) -> Reading:
    inputs = frozenset(acquire.HOST_READS) if with_mix else frozenset()
    replay = await acquire.read_project(client, include_muted=True, inputs=inputs)
    return await _read_from(replay, client, timeout_ms, with_mix, inputs)


async def read_file(path: str, timeout_ms: int, with_mix: bool = False) -> tuple[Reading, acquire.Saved]:
    inputs = frozenset(acquire.HOST_READS) if with_mix else frozenset()
    required = (*acquire.BACKBONE, *(("tracks.get",) if with_mix else ()))
    saved = await acquire.load_snapshot(path, required=required)
    try:
        reading = await _read_from(saved, saved, timeout_ms, with_mix, inputs)
    except (ValueError, KeyError, TypeError, BridgeError) as exc:
        raise bridge_error(
            "invalid_file", f"file is not a usable project.read result: {exc!r}.", missing=saved.missing
        ) from exc
    return reading, saved


async def handle(client: HostClient, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    with_mix = args.get("level", 1) >= MIX_LEVEL
    reading = (
        (await read_file(args["file"], timeout_ms, with_mix))[0]
        if "file" in args
        else await read(client, timeout_ms, with_mix)
    )
    return build(reading, args)


def unread(element: str, method: str, exc: BridgeError) -> dict[str, Any]:
    refusal = exc.error
    return {
        "element": element,
        "method": method,
        "reason": refusal["reason"],
        **({"next": refusal["next"]} if "next" in refusal else {}),
    }


def declared_key(read: dict[str, Any]) -> dict[str, Any]:
    """The project Key Signature as Bitwig labels it, with the shared key spec when the scale is a mode we name."""
    root, scale = read["root"]["label"], read["scale"]["label"]
    out: dict[str, Any] = {"root": root, "scale": scale, "scaleName": read.get("scaleName")}
    if root and scale:
        with suppress(ValueError):  # a custom or unnamed scale has no spec; root and scale still say what Bitwig holds
            out["spec"] = key_spec(root, parse_key(f"{root}:{scale}")[1])
    return out


def build(reading: Reading, args: dict[str, Any]) -> dict[str, Any]:
    song, declared, gap, reads, enabled = reading
    level = args.get("level", 1)
    song, _, _ = analyze.view(song, {k: args[k] for k in ("originBeat",) if k in args})
    names = [row["ref"]["name"] for row in song.track_rows]
    selected = args.get("tracks")
    unknown_tracks = [n for n in (selected or ()) if n not in names]
    if unknown_tracks:
        raise bridge_error("invalid_params", f"No track named {unknown_tracks}.", tracks=names)
    unknown: list[dict[str, Any]] = list(song.source.get("unknown", ())) + ([gap] if gap else [])
    heard = replace(song, tracks=tuple(t for t in song.tracks if not t.mute))
    metrics, chords_unknown = run_metrics(heard, level >= MIX_LEVEL)
    if chords_unknown:
        unknown.append(chords_unknown)
    summary = metrics["song"]
    sections = section_records(song, metrics["metrics"]["phrases"]["sections"])
    body: dict[str, Any] = {
        "level": level,
        "song": {
            "bpm": summary["bpm"],
            **({"tempoChanges": summary["tempoChanges"]} if "tempoChanges" in summary else {}),
            "timeSignature": song.source.get("timeSignature"),
            "beatsPerBar": summary["beatsPerBar"],
            "originBeat": summary["originBeat"],
            "bars": round(max(0.0, song.bar_of(song.end) - max(1.0, song.bar_of(song.start))), 3),
            "endBeat": summary["endBeat"],
            "endSeconds": summary["endSeconds"],
            "key": {
                "declared": declared,
                "estimated": estimated_key(metrics["metrics"].get("harmony"), chords_unknown),
            },
        },
        "sections": sections,
        "markers": marker_records(song),
        "tracks": track_records(song),
    }
    wanted = set(names if selected is None else selected)
    if level >= GRID_LEVEL and selected is not None:
        body["trackFilter"] = [n for n in dict.fromkeys(names) if n in wanted]
    body.update(deeper_levels(song, metrics["metrics"], sections, args, wanted))
    mix_gaps: list[dict[str, Any]] = []
    if level >= MIX_LEVEL:
        body["mix"], mix_gaps = mix.records(song, metrics["metrics"], enabled, wanted)
        unknown += mix_gaps
    source = {
        "kind": "project",
        "complete": bool(song.source["complete"] and not gap and not chords_unknown and not mix_gaps),
        "unknown": unknown,
        **{k: song.source[k] for k in ("partialClips",) if k in song.source},
        "excluded": [{"track": t.name, "reason": "muted", "from": "metrics"} for t in song.tracks if t.mute],
        "reads": reads,
    }
    body["source"] = source
    source["viewHash"] = hashlib.sha256(canonical(body).encode()).hexdigest()
    return body


def deeper_levels(
    song: Song, metrics: dict[str, Any], sections: list[dict[str, Any]], args: dict[str, Any], wanted: set[str]
) -> dict[str, Any]:
    level = args.get("level", 1)
    out = bar_grid(song, metrics, sections, args, wanted) if level >= GRID_LEVEL else {}
    return out | (note_view(song, args, wanted) if level >= NOTES_LEVEL else {})


def note_view(song: Song, args: dict[str, Any], wanted: set[str]) -> dict[str, Any]:
    window = parse_bars(args["bars"]) if "bars" in args else None
    gaps = [g for g in song.source.get("unknown", ()) if g.get("element") == "clipNotes"]
    return notes.view(song, wanted, window, args.get("maxNotes", notes.MAX_NOTES), gaps)


def run_metrics(heard: Song, with_mix: bool = False) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """The shared metrics over the sounding tracks (and, at level 3, the mixer and automation); harmony is unknown
    without the analysis extra."""
    extra = list(MIX_METRICS) if with_mix else []
    try:
        return analyze.analyze(heard, {"metrics": [*CHORD_METRICS, *extra]}), None
    except BridgeError as exc:
        if exc.error["reason"] != "unsupported_platform":
            raise
        gap = {
            "element": "chords",
            "method": "project.harmony",
            "reason": "unsupported_platform",
            "message": exc.error["message"],
        }
        return analyze.analyze(heard, {"metrics": [*CHORD_METRICS[:2], *extra]}), gap


def estimated_key(harmony: dict[str, Any] | None, gap: dict[str, Any] | None) -> dict[str, Any] | None:
    if gap:
        return {"unknown": gap["reason"]}
    key = (harmony or {}).get("key")
    if key is None:
        return None  # no pitched notes
    return {k: key[k] for k in ("name", "spec", "correlation", "candidates")} | {"metric": "project.harmony"}


def section_records(song: Song, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    refs = dict(zip(song.markers, song.marker_refs, strict=True)) if len(song.markers) == len(song.marker_refs) else {}
    return [
        {
            **{k: row[k] for k in ("name", "startBar", "bars", "multipleOf", "startBeat", "endBeat")},
            "marker": refs.get((row["name"], row["startBeat"])),
        }
        for row in rows
    ]


def marker_records(song: Song) -> list[dict[str, Any]]:
    """Every cue marker, also one that is no section (an End marker, one at or after the song end)."""
    refs = song.marker_refs if len(song.markers) == len(song.marker_refs) else (None,) * len(song.markers)
    return [
        {"name": name, "startBeat": beat, "marker": ref}
        for (name, beat), ref in sorted(zip(song.markers, refs, strict=True), key=lambda row: row[0][1])
    ]


def track_records(song: Song) -> list[dict[str, Any]]:
    by_id = {row["ref"]["id"]: row for row in song.track_rows}
    parsed = {t.id: t for t in song.tracks}
    out = []
    for row in song.track_rows:
        parent = row.get("parent")
        found = parsed.get(row["ref"]["id"])
        out.append(
            {
                "name": row["ref"]["name"],
                "type": row.get("type"),
                "ref": row["ref"],
                "parent": by_id[parent["id"]]["ref"]["name"] if parent and parent.get("id") in by_id else None,
                "mute": bool(row.get("mute")),
                **({"drums": found.drums} if found and found.notes else {}),
            }
        )
    return out


def parse_bars(bars: Any) -> tuple[int, int]:
    if isinstance(bars, dict):
        return int(bars["from"]), int(bars["to"])
    return span(str(bars))


def bar_grid(
    song: Song,
    metrics: dict[str, Any],
    sections: list[dict[str, Any]],
    args: dict[str, Any],
    wanted: set[str],
) -> dict[str, Any]:
    harmony = {row["bar"]: row for row in metrics["harmony"]["bars"]} if "harmony" in metrics else {}
    gaps = [g for g in song.source.get("unknown", ()) if g.get("element") == "clipNotes"]
    cells = [
        (
            row,
            [
                lay
                for t in song.tracks
                if t.name in wanted and (lay := layer_of(t, row["startBeat"], row["endBeat"], gaps))
            ],
        )
        for row in metrics["density"]["bars"]
    ]
    cells = [
        (row, layers) for row, layers in cells if row["bar"] >= 1 or layers or row["onsetsPerBeat"]
    ]  # a silent lead-in is not the song
    song_bars = (cells[0][0]["bar"], cells[-1][0]["bar"]) if cells else None
    first, last = parse_bars(args["bars"]) if "bars" in args else song_bars or (1, 0)
    shown = [(row, layers) for row, layers in cells if first <= row["bar"] <= last]
    if "bars" in args and not shown:
        where = "the song has no whole bar" if song_bars is None else f"the song has bars {song_bars[0]}-{song_bars[1]}"
        raise bridge_error("invalid_params", f"bars {first}-{last} lie outside the song: {where}.")
    ranges: list[dict[str, Any]] = []
    for row, layers in shown:
        section = next((s["name"] for s in sections if s["startBeat"] <= row["startBeat"] < s["endBeat"]), None)
        per_bar = {
            "bar": row["bar"],
            "chord": {"unknown": "unsupported_platform"}
            if "harmony" not in metrics
            else chord_of(harmony.get(row["bar"])),
            "onsetsPerBeat": row["onsetsPerBeat"],
        }
        if (
            ranges
            and row["bar"] == ranges[-1]["to"] + 1
            and ranges[-1]["section"] == section
            and ranges[-1]["layers"] == layers
        ):
            ranges[-1]["to"] = row["bar"]
            ranges[-1]["perBar"].append(per_bar)
        else:
            ranges.append(
                {"from": row["bar"], "to": row["bar"], "section": section, "layers": layers, "perBar": [per_bar]}
            )
    out: dict[str, Any] = {"bars": ranges}
    if song_bars:
        out["barRange"] = {"from": shown[0][0]["bar"], "to": shown[-1][0]["bar"], "songBars": list(song_bars)}
        out["barRange"]["clamped"] = "bars" in args and (first < song_bars[0] or last > song_bars[1])
    return out


def layer_of(track: Track, start: float, end: float, gaps: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A track's layer in [start, end): its ref and the clip refs that sound; None when silent, unknown when a clip of
    it could not be read and nothing else of it sounds."""
    refs = [n.origin.clip for n in track.notes if n.start < end and n.end > start and n.origin] + [
        r.ref
        for r in track.regions
        if not r.muted and (r.kind or track.kind) != "instrument" and r.start < end and r.end > start and r.ref
    ]
    clips = sorted({canonical_key(r): r for r in refs}.values(), key=lambda r: (float(r["start"]), str(r.get("name"))))
    layer: dict[str, Any] = {"track": track.name, "ref": track.ref, "clips": clips}
    if track.mute:
        layer["mute"] = True
    if clips:
        return layer
    if any(notes.gap_matches_track(g, track) and g["startBeat"] < end and g["endBeat"] > start for g in gaps):
        return {**layer, "unknown": "notes"}
    return None


def chord_of(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None or row.get("chord") is None:
        return None  # a bar without pitched notes
    out = {"name": row["chord"], "bass": row["bass"], "tones": list(row["pitchClasses"])}
    return out | {k: row[k] for k in ("roman", "degree", "bassDegree") if k in row}


def canonical(value: Any) -> str:
    """The JSON the hash is taken over: sorted keys, no spaces, floats at nine decimals."""

    def clean(node: Any) -> Any:
        if isinstance(node, float):
            return round(node, DECIMALS)
        if isinstance(node, dict):
            return {k: clean(v) for k, v in node.items()}
        if isinstance(node, list | tuple):
            return [clean(v) for v in node]
        return node

    return json.dumps(clean(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
