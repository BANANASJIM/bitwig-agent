"""song.diff level 2: the exact notes and the rules of the intent against the view's notes, bar by bar.

An `exact` block is the complete note list of a track in a bar: a note matches on (channel, pitch) and an onset
within the document's `onsetBeats`, then its duration and its velocity (only when the intent gives one) are compared;
an expected note with no match is `missing`, a note nobody expected is `extra`. `rules` say what a generative build
must satisfy (`scale`, `range`, `onsetsPerBar`, `grid`, `operators`); a rule finding names the offending notes.

Suggestions address a note by the clip ref and the content beat the view recorded for it (what notes.set takes); a
note that is not there yet is placed by the bar's content shift, or, where no clip lies under the bar, by a new clip.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from bitwig_agent.analysis.pitch import note_name, parse_key, pitch_class
from bitwig_agent.song import suggest
from bitwig_agent.song.findings import Context, bars_of, finding, narrowest, within
from bitwig_agent.song.suggest import NOTE_TICK
from bitwig_agent.song.view import clip_key

DEFAULT_VELOCITY = 100  # Bitwig's default note velocity, what the view omits as `!vel`; a new note needs one
NAME = re.compile(r"([A-G][#b]?)(-?\d)")
GRID_STEP = re.compile(r"1/(\d+)")


def midi_of(pitch: int | str) -> int:
    """A MIDI number, or a scientific name where 60 is C4: "Bb3" -> 58."""
    if isinstance(pitch, int):
        return pitch
    name, octave = NAME.fullmatch(pitch).groups()  # type: ignore[union-attr]  # schema-checked
    natural = pitch_class(name[0]) + {"#": 1, "b": -1}.get(name[1:], 0)
    return (int(octave) + 1) * 12 + natural


class Index:
    """The view's notes by (track, bar), the notes that could not be read, and the bars the view cut off."""

    def __init__(self, c: Context) -> None:
        self.c = c
        self.by: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.lost: dict[str, list[dict[str, Any]]] = {}
        self.tracks: list[str] = []
        self.all: list[tuple[str, int, dict[str, Any]]] = []
        for entry in c.view.get("notes", []):
            self.tracks.append(entry["track"])
            self.lost[entry["track"]] = entry.get("unknown", [])
            for row in entry["bars"]:
                self.by[entry["track"], row["bar"]] = row["notes"]
                self.all += [(clip_key(n["clip"]), row["bar"], n) for n in row["notes"] if "clip" in n]
        cut = c.view.get("truncated")
        self.cut: int | None = int(cut["nextBars"].split("-")[0]) if cut else None

    def at(self, track: str, bar: int) -> list[dict[str, Any]]:
        return self.by.get((track, bar), [])

    def unknown(self, track: str, bar: int) -> str | None:
        """Why a track's notes in a bar are not known: a clip that could not be read there, or the view's cut."""
        start = self.c.bar_start(bar)
        end = start + self.c.beats_per_bar
        if any(g["startBeat"] < end and g["endBeat"] > start for g in self.lost.get(track, [])):
            return "notes"
        return "truncated" if self.cut is not None and bar >= self.cut else None

    def bars_playing(self, clip: str, low: float, high: float) -> list[str]:
        """The bars where the clip's content in [low, high) sounds: what editing it there changes."""
        return [f"bar {b}" for b in sorted({b for k, b, n in self.all if k == clip and low <= n["contentBeat"] < high})]


def want_tracks(c: Context, ix: Index, name: str) -> list[str]:
    if name == "*":
        return [t for t in dict.fromkeys(ix.tracks) if t not in c.skip and c.scope.track(t)]
    return [] if name in c.skip or not c.scope.track(name) else [name]


def blocks(c: Context, ix: Index, kind: str) -> list[tuple[str, str, Any]]:
    """(track, bar key, value) of each `exact` or `rules` entry, "*" expanded to the tracks that have notes."""
    out = []
    for name in sorted(c.intent.get("notes", {}), key=lambda n: n != "*"):  # "*" first: a named track overrides it
        for track in want_tracks(c, ix, name):
            out += [(track, key, value) for key, value in c.intent["notes"][name].get(kind, {}).items()]
    return out


# --- suggestions -----------------------------------------------------------------------------------------------


def patch(note: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """A notes.set entry addressing an actual note by its content beat (and channel when not the default)."""
    channel = {"channel": note["channel"]} if note["channel"] else {}
    return {"beat": note["contentBeat"], "pitch": note["pitch"], **channel, **fields}


def delete_call(note: dict[str, Any]) -> dict[str, Any]:
    start = note["contentBeat"]
    return suggest.call(
        "notes.set",
        target=note["clip"],
        range={"start": start, "end": start + NOTE_TICK, "pitches": [note["pitch"], note["pitch"]]},
        notes=[],
    )


def attach(found: dict[str, Any], calls: list[dict[str, Any]], notes: list[dict[str, Any]], ix: Index) -> None:
    """The finding's suggestion; `affects` lists every bar the edited content sounds in (loop passes, aliases)."""
    affects = {
        b
        for note in notes
        for b in ix.bars_playing(clip_key(note["clip"]), note["contentBeat"], note["contentBeat"] + NOTE_TICK)
    }
    suggest.offer(found, calls, "song.diff again", sorted(affects, key=lambda s: int(s.split()[1])))


def shift_of(ix: Index, track: str, bar: int) -> tuple[dict[str, Any], float] | None:
    """The clip and the content beat of the bar's start, when the notes in the bar agree on one."""
    places = {
        (clip_key(n["clip"]), round(n["contentBeat"] - n["beat"], 9)): n["clip"]
        for n in ix.at(track, bar)
        if "clip" in n
    }
    return None if len(places) != 1 else (next(iter(places.values())), next(iter(places))[1])


def new_note(want: dict[str, Any], beat: float, matched: dict[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"beat": beat, "pitch": want["pitch"], "duration": want["duration"]}
    out["velocity"] = want.get("velocity", matched["velocity"] if matched else DEFAULT_VELOCITY)
    return out | ({"channel": want["channel"]} if want.get("channel") else {})


# --- exact notes -----------------------------------------------------------------------------------------------


def pair_notes(
    c: Context, want: list[dict[str, Any]], actual: list[dict[str, Any]]
) -> tuple[dict[int, int], list[int]]:
    """Each expected note with the nearest unmatched actual one of the same pitch (and channel, when given) whose
    onset is within the tolerance: ({expected index: actual index}, the expected indexes left without one)."""
    free, matched, left = list(range(len(actual))), {}, []
    for i, e in enumerate(want):
        near = [
            j
            for j in free
            if actual[j]["pitch"] == e["pitch"]
            and e.get("channel", actual[j]["channel"]) == actual[j]["channel"]
            and within(actual[j]["beat"], e["beat"], c.tol("onsetBeats"))
        ]
        if near:
            j = min(near, key=lambda j: abs(actual[j]["beat"] - e["beat"]))
            matched[i] = j
            free.remove(j)
        else:
            left.append(i)
    return matched, left


def exact_bar(c: Context, ix: Index, at: tuple[str, int, str], notes: list[dict[str, Any]]) -> None:
    track, bar, key = at
    id0, path = f"L2.{track}.{bar}", f"notes.{track}.exact.{key}"
    refs = {"track": c.track_rows(track)[0]["ref"]}
    if (why := ix.unknown(track, bar)) is not None:
        c.add(finding(f"{id0}.notes", 2, "unknown", path=path, bar=bar, reason=why, refs=refs))
        return
    want = [{**n, "pitch": midi_of(n["pitch"])} for n in notes]
    actual = ix.at(track, bar)
    matched, left = pair_notes(c, want, actual)
    for i, j in matched.items():
        compare_note(c, ix, (f"{id0}[{i}]", f"{path}[{i}]", bar), want[i], actual[j])
    for j in sorted(set(range(len(actual))) - set(matched.values())):
        extra = finding(
            f"{id0}.extra[{j}]",
            2,
            "extra",
            path=path,
            bar=bar,
            actual=brief(actual[j]),
            refs=refs | clip_ref(actual[j]),
        )
        attach(extra, [delete_call(actual[j])], [actual[j]], ix)
        c.add(extra)
    missing_notes(c, ix, (track, bar, key), want, left)


def brief(note: dict[str, Any]) -> dict[str, Any]:
    return {k: note[k] for k in ("beat", "pitch", "duration", "velocity", "channel")}


def clip_ref(note: dict[str, Any]) -> dict[str, Any]:
    return {"clip": note["clip"]} if "clip" in note else {}


def compare_note(c: Context, ix: Index, at: tuple[str, str, int], want: dict[str, Any], note: dict[str, Any]) -> None:
    id, path, bar = at
    for name, tolerance in (("duration", c.tol("durationBeats")), ("velocity", c.tol("velocity"))):
        if name not in want or within(note[name], want[name], tolerance):
            continue
        found = finding(
            f"{id}.{name}",
            2,
            "different",
            path=f"{path}.{name}",
            bar=bar,
            expected=want[name],
            actual=note[name],
            tolerance=tolerance,
            refs=clip_ref(note),
        )
        attach(
            found,
            [suggest.call("notes.set", target=note["clip"], notes=[patch(note, **{name: want[name]})])],
            [note],
            ix,
        )
        c.add(found)


def missing_notes(
    c: Context, ix: Index, where: tuple[str, int, str], want: list[dict[str, Any]], left: list[int]
) -> None:
    """Each expected note with no match: placed by the bar's content shift when the bar has notes, else (no clip under
    the bar) by one new clip that holds the whole list, the call carried by the first finding."""
    track, bar, key = where
    place = shift_of(ix, track, bar)
    new_clip = place is None and clip_under(c, track, bar) is None
    first: dict[str, Any] | None = None
    for i in left:
        found = finding(
            f"L2.{track}.{bar}.missing[{i}]",
            2,
            "missing",
            path=f"notes.{track}.exact.{key}[{i}]",
            bar=bar,
            expected={k: want[i][k] for k in ("beat", "pitch", "duration", "velocity", "channel") if k in want[i]},
            refs={"track": c.track_rows(track)[0]["ref"]},
        )
        if place:
            clip, shift = place
            call = suggest.call("notes.set", target=clip, notes=[new_note(want[i], round(shift + want[i]["beat"], 9))])
            suggest.offer(
                found,
                [call],
                "song.diff again",
                ix.bars_playing(clip_key(clip), shift, shift + c.beats_per_bar) or [f"bar {bar}"],
            )
        elif new_clip and first is not None:
            found["suggestedBy"] = first["id"]
        elif new_clip:
            first = found
        c.add(found)
    if first is not None:
        ref = c.track_rows(track)[0]["ref"]
        call = suggest.call(
            "clips.insert",
            to={"track": ref, "start": c.bar_start(bar)},
            name=track,
            length=c.beats_per_bar,
            notes=[new_note(n, n["beat"]) for n in want],
        )
        suggest.offer(first, [call], "song.diff again", [f"bar {bar}"])


def clip_under(c: Context, track: str, bar: int) -> tuple[float, float] | None:
    start = c.bar_start(bar)
    end = start + c.beats_per_bar
    return next((s for s in c.clips.get(track, []) if s[0] < end and s[1] > start), None)


# --- rules -----------------------------------------------------------------------------------------------------


def offender(bar: int, note: dict[str, Any]) -> dict[str, Any]:
    return {"bar": bar, "beat": note["beat"], "pitch": note["pitch"], "name": note_name(note["pitch"])}


def off_scale(spec: str, notes: list[dict[str, Any]], _: Context) -> list[dict[str, Any]]:
    tonic, mode = parse_key(spec)
    from bitwig_agent.analysis.pitch import MODES  # noqa: PLC0415

    allowed = {(tonic + degree) % 12 for degree in MODES[mode]}
    return [n for n in notes if n["pitch"] % 12 not in allowed]


def off_range(bounds: list[int], notes: list[dict[str, Any]], _: Context) -> list[dict[str, Any]]:
    return [n for n in notes if not bounds[0] <= n["pitch"] <= bounds[1]]


def off_grid(spec: str, notes: list[dict[str, Any]], c: Context) -> list[dict[str, Any]]:
    step = 4 / int(GRID_STEP.fullmatch(spec).group(1))  # type: ignore[union-attr]  # schema-checked
    return [n for n in notes if not within(n["beat"], round(n["beat"] / step) * step, c.tol("onsetBeats"))]


def off_operators(_: str, notes: list[dict[str, Any]], __: Context) -> list[dict[str, Any]]:
    return [n for n in notes if "chance" in n or "velocitySpread" in n]


OFFENDERS: dict[str, Callable[[Any, list[dict[str, Any]], Context], list[dict[str, Any]]]] = {
    "scale": off_scale,
    "range": off_range,
    "grid": off_grid,
    "operators": off_operators,
}


def rule_findings(c: Context, ix: Index, at: tuple[str, int, str], rule: dict[str, Any]) -> None:
    track, bar, key = at
    id0, path = f"L2.{track}.{bar}", f"notes.{track}.rules.{key}"
    source, refs = rule.get("source"), {"track": c.track_rows(track)[0]["ref"]}
    if (why := ix.unknown(track, bar)) is not None:
        c.add(finding(f"{id0}.rules", 2, "unknown", path=path, bar=bar, reason=why, refs=refs, source=source))
        return
    actual = ix.at(track, bar)
    for name, check in OFFENDERS.items():
        if name in rule and (bad := check(rule[name], actual, c)):
            found = finding(
                f"{id0}.{name}",
                2,
                "different",
                path=f"{path}.{name}",
                bar=bar,
                rule=name,
                expected=rule[name],
                actual=[offender(bar, n) for n in bad],
                source=source,
                refs=refs,
            )
            if name == "operators":
                by_clip: dict[str, list[dict[str, Any]]] = {}
                for note in bad:
                    by_clip.setdefault(clip_key(note["clip"]), []).append(note)
                calls = [
                    suggest.call(
                        "notes.set",
                        target=group[0]["clip"],
                        notes=[patch(n, **{k: None for k in ("chance", "velocitySpread") if k in n}) for n in group],
                    )
                    for group in by_clip.values()
                ]
                attach(found, calls, bad, ix)
            c.add(found)
    if "onsetsPerBar" in rule and not rule["onsetsPerBar"][0] <= len(actual) <= rule["onsetsPerBar"][1]:
        c.add(
            finding(
                f"{id0}.onsetsPerBar",
                2,
                "different",
                path=f"{path}.onsetsPerBar",
                bar=bar,
                rule="onsetsPerBar",
                expected=rule["onsetsPerBar"],
                actual=len(actual),
                source=source,
                refs=refs,
            )
        )


def note_findings(c: Context) -> None:
    ix = Index(c)
    exact = blocks(c, ix, "exact")
    for track in dict.fromkeys(t for t, _, _ in exact):
        entries = [(key, value) for t, key, value in exact if t == track]
        for bar, (key, notes) in sorted(narrowest(entries).items()):
            if c.scope.bar(bar):
                exact_bar(c, ix, (track, bar, key), notes)
    for track, key, rule in blocks(c, ix, "rules"):
        for bar in bars_of(key):
            if c.scope.bar(bar):
                rule_findings(c, ix, (track, bar, key), rule)
