"""song.view format=text: the read-only text form of the view's records (a pure function of the result).

Bars count from the song's bar 1 (originBeat). The refs are in the JSON, never in this text.
"""

from __future__ import annotations

from typing import Any

from bitwig_agent.analysis.pitch import note_name
from bitwig_agent.core import text_cells as cells

GUIDANCE = (
    "read-only: write with notes.set, clips.insert, automation.points.set, markers.insert and the refs in the JSON; "
    "never with this text"
)
HASH_CHARS = 12


def render(view: dict[str, Any]) -> str:
    source = view["source"]
    header = f"# L0  song.view level={view['level']} originBeat={number(view['song']['originBeat'])}"
    header += f"  viewHash {source['viewHash'][:HASH_CHARS]}  {'complete' if source['complete'] else 'incomplete'}"
    lines = [
        header,
        song_line(view["song"]),
        "sections: " + (" · ".join(section(s) for s in view["sections"]) or "none"),
    ]
    lines.append("tracks: " + (" · ".join(track(t) for t in view["tracks"]) or "none"))
    if "bars" in view:
        lines.append("# L1  bars | section | chords (bar by bar) | layers | onsets/beat")
        lines += [grid_line(r) for r in view["bars"]] or ["(no whole bar)"]
    if "notes" in view:
        lines += notes_lines(view)
    lines += [unknown_line(u) for u in source["unknown"]]
    lines.append(GUIDANCE)
    return "\n".join(lines) + "\n"


def number(value: float | None) -> str:
    return "?" if value is None else str(cells.number(value))


def key_text(label: str, key: dict[str, Any] | None) -> str:
    if key is None:
        return f"{label} none"
    if "unknown" in key:
        return f"{label} unknown ({key['unknown']})"
    name = key.get("spec") or key.get("name") or f"{key['root']} {key['scale']}"
    return f"{name} ({label})"


def song_line(song: dict[str, Any]) -> str:
    tempo = f"{number(song['bpm'])} bpm" if song["bpm"] is not None else None
    if "tempoChanges" in song:
        tempo = "tempo " + " ".join(f"{number(b)}@{number(bpm)}" for b, bpm in song["tempoChanges"])
    parts = [tempo or "tempo ?", song["timeSignature"] or "?/?", key_text("declared", song["key"]["declared"])]
    parts.append(key_text("estimated", song["key"]["estimated"]))
    parts.append(f"{number(song['bars'])} bars")
    return "song: " + "  ".join(parts)


def span(first: int | float, last: int | float) -> str:
    return f"{number(first)}" if first == last else f"{number(first)}-{number(last)}"


def section(row: dict[str, Any]) -> str:
    multiple = f", x{row['multipleOf']}" if row["multipleOf"] else ""
    start = row["startBar"]
    return f"{row['name']} {number(start)}-{number(start + row['bars'] - 1)} ({number(row['bars'])} bars{multiple})"


def track(row: dict[str, Any]) -> str:
    flags = [f for f, on in (("drums", row.get("drums")), ("muted", row["mute"])) if on]
    parent = f" in {row['parent']}" if row["parent"] else ""
    return " ".join([row["name"], str(row["type"]), *flags]) + parent


def chord_text(chord: dict[str, Any] | None) -> str:
    if chord is None:
        return "-"
    if "unknown" in chord:
        return "?"
    return f"{chord['name']} ({chord['roman']})" if "roman" in chord else chord["name"]


def layer_text(layer: dict[str, Any]) -> str:
    return f"{layer['track']}{'[muted]' if layer.get('mute') else ''}{'[unknown]' if 'unknown' in layer else ''}"


def grid_line(row: dict[str, Any]) -> str:
    onsets = [bar["onsetsPerBeat"] for bar in row["perBar"]]
    chords = "  ".join(chord_text(bar["chord"]) for bar in row["perBar"])
    layers = " ".join(layer_text(layer) for layer in row["layers"]) or "(silent)"
    return (
        f"{span(row['from'], row['to'])}  {row['section'] or '-'}  {chords}  {layers}  {sum(onsets) / len(onsets):.2f}"
    )


def unknown_line(entry: dict[str, Any]) -> str:
    where = entry.get("track") or entry["element"]
    text = f"unknown: {where} ({entry['method']}): {entry['reason']}"
    return text + (f"; next: {entry['next']}" if "next" in entry else "")


DEFAULT_VELOCITY = 100
NOTES_HEADER = "pitch@beat:duration, beat 1-based in the bar, 60 = C4 (Bitwig's own UI shows it as C3), !velocity unless 100, ?chance, ~spread"


def note_text(note: dict[str, Any]) -> str:
    text = f"{note_name(note['pitch'])}@{number(note['beat'] + 1)}:{number(note['duration'])}"
    if note["velocity"] != DEFAULT_VELOCITY:
        text += f"!{note['velocity']}"
    if "chance" in note:
        text += f"?{number(note['chance'])}"
    if "velocitySpread" in note:
        text += f"~{number(note['velocitySpread'])}"
    return text


def bar_text(entry: dict[str, Any]) -> str:
    passes = sorted({n["pass"] for n in entry["notes"] if "pass" in n})
    marker = f"|{entry['bar']} pass {','.join(map(str, passes))}|" if any(passes) else f"|{entry['bar']}|"
    return marker + " " + " ".join(note_text(n) for n in entry["notes"])


def clips_text(track: dict[str, Any]) -> str:
    clips = {(n["clip"]["name"], n["clip"]["start"]) for e in track["bars"] for n in e["notes"] if "clip" in n}
    return "; ".join(
        f"clip {cells.quoted(name)} at {number(start)}" for name, start in sorted(clips, key=lambda c: c[1])
    )


def notes_lines(view: dict[str, Any]) -> list[str]:
    lines = []
    for track in view["notes"]:
        label = track["track"] + (" (muted)" if track.get("mute") else "")
        lines.append(f"# L2  {label}  ({clips_text(track) or 'no readable clip'}; {NOTES_HEADER})")
        lines += [bar_text(entry) for entry in track["bars"]]
    song = view["song"]
    for spot in view["offGrid"]:
        beat = song["originBeat"] + (spot["bar"] - 1) * song["beatsPerBar"] + spot["beat"]
        lines.append(
            f"off-grid: {spot['track']} bar {spot['bar']} {note_name(spot['pitch'])} at beat {number(spot['beat'] + 1)}"
            f" (song beat {number(beat)})"
        )
    cut = view.get("truncated")
    if cut:
        lines.append(f"truncated: {cut['shown']} of {cut['total']} notes shown; next bars {cut['nextBars']}")
    return lines
