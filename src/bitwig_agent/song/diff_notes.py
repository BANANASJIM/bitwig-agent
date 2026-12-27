"""song.diff level 2: the exact notes and the rules of the intent against the view's notes, bar by bar.

An `exact` block is the complete note list of a track in a bar: a note matches on (channel, pitch) and an onset
within the document's `onsetBeats` (an optimal assignment, so a complete matching is always found), then its duration
and its velocity (only when the intent gives one) are compared; an expected note with no match is `missing`, a note
nobody expected is `extra`. `rules` say what a generative build must satisfy (`scale`, `range`, `onsetsPerBar`,
`grid`, `operators`); a rule finding names the offending notes. Where entries overlap, a named track beats `"*"` and
then the narrower bar key wins, for both kinds.

Suggestions address a note by the clip ref and the content beat (what notes.set takes). A note that is not there yet
is placed through the clip's passes (`placement`), or by a new clip where none lies under the bar. A suggestion that
could change notes it does not name is withheld and the finding says why: an edit to a clip whose content equals
another's (possible aliases), a delete that would rewrite another channel's note at the same onset and pitch, a read
that was incomplete (that bar is `unknown`).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from bitwig_agent.analysis.pitch import note_name, parse_key, pitch_class
from bitwig_agent.core.serialize import canonical_key
from bitwig_agent.project_analysis.model import Region
from bitwig_agent.protocol.base import InputError
from bitwig_agent.protocol.clips import canonical
from bitwig_agent.song import suggest
from bitwig_agent.song.constants import DEFAULT_VELOCITY
from bitwig_agent.song.findings import EPS, Context, bars_of, finding, span, within
from bitwig_agent.song.placement import NO_CLIP, Placement
from bitwig_agent.song.suggest import NOTE_TICK

NAME = re.compile(r"([A-G][#b]?)(-?\d)")
GRID_STEP = re.compile(r"1/(\d+)")
Edit = tuple[Region | None, float]
"""A clip and the content beat an edit touches."""


class NoteError(InputError):
    """An invalid note or note-rule specification in a song.diff intent."""


def midi_of(pitch: int | str) -> int:
    """A MIDI number, or a scientific name where 60 is C4: "Bb3" -> 58."""
    if isinstance(pitch, int) and not isinstance(pitch, bool):
        return pitch
    match = NAME.fullmatch(pitch) if isinstance(pitch, str) else None
    if match is None:
        raise NoteError(f"invalid pitch: {pitch!r}")
    name, octave = match.groups()
    natural = pitch_class(name[0]) + {"#": 1, "b": -1}.get(name[1:], 0)
    return (int(octave) + 1) * 12 + natural


def grid_step(spec: Any, path: str = "grid") -> float:
    """Beat spacing for a grid rule such as '1/16'; rejects zero or non-positive denominators."""
    match = GRID_STEP.fullmatch(spec) if isinstance(spec, str) else None
    denom = int(match.group(1)) if match is not None else 0
    if denom <= 0:
        raise NoteError(f"{path} ({spec!r}) must have a positive denominator, such as '1/16'")
    return 4 / denom


def normalize_note(note: dict[str, Any], path: str, beats_per_bar: float, bar_start: float) -> dict[str, Any]:
    """Validate an exact-note onset against [0, beatsPerBar) under Bitwig tick canonicalization and drop null optionals."""
    beat = note["beat"]
    if (
        isinstance(beat, bool)
        or not isinstance(beat, (int, float))
        or not math.isfinite(beat)
        or not (0 <= beat < beats_per_bar)
        or not (Decimal(0) <= canonical(beat) < Decimal(beats_per_bar))
        or not (canonical(bar_start) <= canonical(bar_start + beat) < canonical(bar_start + beats_per_bar))
    ):
        raise NoteError(f"{path}.beat ({beat!r}) must satisfy 0 <= beat < beatsPerBar ({beats_per_bar:g})")
    cleaned = {k: v for k, v in note.items() if v is not None}
    cleaned["pitch"] = midi_of(cleaned["pitch"])
    return cleaned


def normalize_rule(rule: dict[str, Any], path: str) -> dict[str, Any]:
    """Drop explicit null optional fields from a note rule and validate non-null grid/scale specs."""
    cleaned = {k: v for k, v in rule.items() if v is not None}
    if "grid" in cleaned:
        grid_step(cleaned["grid"], f"{path}.grid")
    if "scale" in cleaned:
        parse_key(cleaned["scale"])
    return cleaned


class Index:
    """The view's notes by (track, bar), the bars the view cut off, and where the clips put the notes."""

    def __init__(self, c: Context) -> None:
        self.c = c
        self.place = Placement(c)
        self.by: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.tracks: list[str] = []
        self.all: list[tuple[str, int, dict[str, Any]]] = []
        for entry in c.view.get("notes", []):
            self.tracks.append(entry["track"])
            for row in entry["bars"]:
                self.by[entry["track"], row["bar"]] = row["notes"]
                self.all += [(canonical_key(n["clip"]), row["bar"], n) for n in row["notes"] if "clip" in n]
        cut = c.view.get("truncated")
        self.cut: int | None = span(cut["nextBars"])[0] if cut else None

    def at(self, track: str, bar: int) -> list[dict[str, Any]]:
        return self.by.get((track, bar), [])

    def unknown(self, track: str, bar: int) -> str | None:
        """Why a track's notes in a bar are not known: excluded by trackFilter, an unreadable clip, or the view's cut."""
        if not self.c.track_included(track):
            return "not_in_file"
        if self.c.unreadable(track, bar):
            return "notes"
        return "truncated" if self.cut is not None and bar >= self.cut else None

    def shares_slot(self, track: str, note: dict[str, Any]) -> bool:
        """Whether the clip holds another note (any channel, muted ones included) at this note's beat and pitch: a
        range delete of the slot would take it too."""
        region = self.place.region(track, note["clip"])
        return region is not None and (
            sum(1 for beat, pitch in region.slots if pitch == note["pitch"] and within(beat, note["contentBeat"], 0))
            > 1
        )


def want_tracks(c: Context, ix: Index, name: str) -> list[str]:
    if name == "*":
        tracks = list(dict.fromkeys([*ix.tracks, *c.filtered_out_tracks(note_only=True)]))
        return [t for t in tracks if t not in c.skip and c.scope.track(t)]
    return [] if name in c.skip or not c.scope.track(name) else [name]


def winners(c: Context, ix: Index, kind: str) -> dict[tuple[str, int], tuple[str, Any]]:
    """Per (track, bar) the one `exact` or `rules` entry that applies: a named track beats "*", then the narrower bar
    key, then the later in the document."""
    ranked = []
    for index, (name, block) in enumerate(c.intent.get("notes", {}).items()):
        for track in want_tracks(c, ix, name):
            ranked += [
                ((name != "*", -len(bars_of(key)), index), track, key, value)
                for key, value in block.get(kind, {}).items()
            ]
    out: dict[tuple[str, int], tuple[str, Any]] = {}
    for _, track, key, value in sorted(ranked, key=lambda e: e[0]):
        for bar in bars_of(key):
            out[track, bar] = (key, value)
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


def withhold(found: dict[str, Any], why: str, **extra: Any) -> None:
    found["suggestionNote"] = why
    found.update(extra)


def offer_edit(ix: Index, found: dict[str, Any], calls: list[dict[str, Any]], edits: list[Edit]) -> None:
    """The suggestion for an edit of clip content, with `affects` the bars where that content sounds (loop passes),
    unless the scope cannot be resolved: a clip that is not known, or other clips with equal content (aliases)."""
    regions = [(r, content) for r, content in edits if r is not None]
    if len(regions) != len(edits):
        return withhold(found, "scope unresolved: the clip's placement was not read")
    twins = [t for r, _ in regions for t in ix.place.twins(r)]
    if twins:
        return withhold(
            found,
            f"scope unresolved: {len(twins)} other clip(s) hold identical content (aliasCandidates) and may be linked "
            "to this one, so the edit may change them too. If they are not meant to be linked, make this clip "
            'unique (clips.transform {targets: [<this clip ref>], op: "makeUnique"}) and diff again',
            aliasCandidates=twins,
        )
    bars = sorted({b for r, content in regions for b in ix.place.bars(r, content)})
    return suggest.offer(found, calls, "song.diff again", [f"bar {b}" for b in bars])


def new_note(want: dict[str, Any], beat: float, matched: dict[str, Any] | None = None) -> dict[str, Any]:
    velocity = want.get("velocity")
    if velocity is None:
        velocity = matched["velocity"] if matched else DEFAULT_VELOCITY
    out: dict[str, Any] = {"beat": beat, "pitch": want["pitch"], "duration": want["duration"], "velocity": velocity}
    return out | ({"channel": want["channel"]} if want.get("channel") else {})


# --- exact notes -----------------------------------------------------------------------------------------------


def pair_notes(
    c: Context, want: list[dict[str, Any]], actual: list[dict[str, Any]]
) -> tuple[dict[int, int], list[int]]:
    """The largest matching of expected notes to actual ones of the same pitch whose onsets differ by at most the
    tolerance and whose channels agree (an expected note without a channel takes any), the closest onset first:
    ({expected index: actual index}, the expected indexes left without one). Per pitch, augmenting paths."""
    tolerance = c.tol("onsetBeats") + EPS
    matched: dict[int, int] = {}
    for pitch in sorted({e["pitch"] for e in want}):
        wants = [i for i, e in enumerate(want) if e["pitch"] == pitch]
        pool = [j for j, a in enumerate(actual) if a["pitch"] == pitch]
        reach = {
            i: sorted(
                (
                    j
                    for j in pool
                    if abs(actual[j]["beat"] - want[i]["beat"]) <= tolerance
                    and (want[i].get("channel") is None or want[i]["channel"] == actual[j]["channel"])
                ),
                key=lambda j: (abs(actual[j]["beat"] - want[i]["beat"]), j),
            )
            for i in wants
        }
        owner: dict[int, int] = {}

        def augment(i: int, seen: set[int], reach: dict[int, list[int]] = reach, owner: dict[int, int] = owner) -> bool:
            for j in reach[i]:
                if j not in seen:
                    seen.add(j)
                    if j not in owner or augment(owner[j], seen):
                        owner[j] = i
                        return True
            return False

        for i in sorted(wants, key=lambda i: want[i]["beat"]):
            augment(i, set())
        matched |= {i: j for j, i in owner.items()}
    return matched, [i for i in range(len(want)) if i not in matched]


def track_refs(c: Context, track: str) -> dict[str, Any]:
    rows = c.track_rows(track)
    return {"track": rows[0]["ref"]} if len(rows) == 1 else {"tracks": [r["ref"] for r in rows]}


def scope_span(c: Context, key: str) -> tuple[int, int] | None:
    first, last = span(key)
    if c.scope.bars is not None:
        first = max(first, c.scope.bars[0])
        last = min(last, c.scope.bars[1])
    return (first, last) if first <= last else None


def exact_bar(c: Context, ix: Index, at: tuple[str, int, str], notes: list[dict[str, Any]]) -> None:
    track, bar, key = at
    id0, path = f"L2.{track}.{bar}", f"notes.{track}.exact.{key}"
    want = [normalize_note(n, f"{path}[{i}]", c.beats_per_bar, c.bar_start(bar)) for i, n in enumerate(notes)]
    refs = track_refs(c, track)
    if (why := ix.unknown(track, bar)) is not None:
        c.add(finding(f"{id0}.notes", 2, "unknown", path=path, bar=bar, reason=why, refs=refs))
        return
    actual = ix.at(track, bar)
    matched, left = pair_notes(c, want, actual)
    for i, j in matched.items():
        compare_note(c, ix, (track, bar, key, i), want[i], actual[j])
    for j in sorted(set(range(len(actual))) - set(matched.values())):
        extra_note(c, ix, (track, bar, key, j), actual[j])
    missing_notes(c, ix, (track, bar, key), want, left)


def brief(note: dict[str, Any]) -> dict[str, Any]:
    return {k: note[k] for k in ("beat", "pitch", "duration", "velocity", "channel")}


def clip_ref(note: dict[str, Any]) -> dict[str, Any]:
    return {"clip": note["clip"]} if "clip" in note else {}


def extra_note(c: Context, ix: Index, at: tuple[str, int, str, int], note: dict[str, Any]) -> None:
    track, bar, key, j = at
    refs = {"track": c.track_rows(track)[0]["ref"]} | clip_ref(note)
    found = finding(
        f"L2.{track}.{bar}.extra[{j}]",
        2,
        "extra",
        path=f"notes.{track}.exact.{key}",
        bar=bar,
        actual=brief(note),
        refs=refs,
    )
    if ix.shares_slot(track, note):
        withhold(
            found,
            "the clip holds another note (another channel, or muted) at this beat and pitch, which deleting this one would take too",
        )
    else:
        offer_edit(ix, found, [delete_call(note)], [(ix.place.region(track, note["clip"]), note["contentBeat"])])
    c.add(found)


def compare_note(
    c: Context, ix: Index, at: tuple[str, int, str, int], want: dict[str, Any], note: dict[str, Any]
) -> None:
    track, bar, key, i = at
    for name, tolerance in (("duration", c.tol("durationBeats")), ("velocity", c.tol("velocity"))):
        expected = want.get(name)
        if expected is None or within(note[name], expected, tolerance):
            continue
        found = finding(
            f"L2.{track}.{bar}[{i}].{name}",
            2,
            "different",
            path=f"notes.{track}.exact.{key}[{i}].{name}",
            bar=bar,
            expected=want[name],
            actual=note[name],
            tolerance=tolerance,
            refs=clip_ref(note),
        )
        call = suggest.call("notes.set", target=note["clip"], notes=[patch(note, **{name: want[name]})])
        region = ix.place.region(track, note["clip"])
        room = ix.place.room(region, note) if region is not None and name == "duration" else None
        if room is not None and want[name] > room + EPS:
            withhold(
                found,
                f"crosses_pass_end: the clip's pass ends {room:g} beats after this note, so it cannot last longer",
            )
        else:
            offer_edit(ix, found, [call], [(region, note["contentBeat"])])
        c.add(found)


def missing_notes(
    c: Context, ix: Index, where: tuple[str, int, str], want: list[dict[str, Any]], left: list[int]
) -> None:
    track, bar, key = where
    bar_free = c.clips_known and not ix.place.covering(track, c.bar_start(bar), c.bar_start(bar) + c.beats_per_bar)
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
        if not c.clips_known:
            withhold(found, "scope unresolved: the clip's placement was not read")
        else:
            placed = ix.place.locate(track, c.bar_start(bar) + want[i]["beat"], want[i]["duration"])
            if isinstance(placed, tuple):
                region, content = placed
                call = suggest.call("notes.set", target=region.ref, notes=[new_note(want[i], round(content, 9))])
                offer_edit(ix, found, [call], [(region, content)])
            elif placed == NO_CLIP and bar_free and first is not None:
                found["suggestedBy"] = first["id"]
            elif placed == NO_CLIP and bar_free:
                first = found
            else:
                withhold(
                    found,
                    f"not placed: {'a clip covers part of the bar but not this beat' if placed == NO_CLIP else placed}",
                )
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
    step = grid_step(spec)
    return [n for n in notes if not within(n["beat"], round(n["beat"] / step) * step, c.tol("onsetBeats"))]


def off_operators(_: str, notes: list[dict[str, Any]], __: Context) -> list[dict[str, Any]]:
    return [n for n in notes if "chance" in n or "velocitySpread" in n]


OFFENDERS: dict[str, Callable[[Any, list[dict[str, Any]], Context], list[dict[str, Any]]]] = {
    "scale": off_scale,
    "range": off_range,
    "grid": off_grid,
    "operators": off_operators,
}
RULE_KEYS = frozenset((*OFFENDERS, "onsetsPerBar"))


def rule_findings(c: Context, ix: Index, at: tuple[str, int, str], rule: dict[str, Any]) -> None:
    track, bar, key = at
    id0, path = f"L2.{track}.{bar}", f"notes.{track}.rules.{key}"
    active = normalize_rule(rule, path)
    if not (RULE_KEYS & active.keys()):
        return
    source, refs = active.get("source"), track_refs(c, track)
    if (why := ix.unknown(track, bar)) is not None:
        c.add(finding(f"{id0}.rules", 2, "unknown", path=path, bar=bar, reason=why, refs=refs, source=source))
        return
    actual = ix.at(track, bar)
    for name, check in OFFENDERS.items():
        if name in active and (bad := check(active[name], actual, c)):
            found = finding(
                f"{id0}.{name}",
                2,
                "different",
                path=f"{path}.{name}",
                bar=bar,
                rule=name,
                expected=active[name],
                actual=[offender(bar, n) for n in bad],
                source=source,
                refs=refs,
            )
            if name == "operators":
                by_clip: dict[str, list[dict[str, Any]]] = {}
                for note in bad:
                    by_clip.setdefault(canonical_key(note["clip"]), []).append(note)
                calls = [
                    suggest.call(
                        "notes.set",
                        target=group[0]["clip"],
                        notes=[patch(n, **{k: None for k in ("chance", "velocitySpread") if k in n}) for n in group],
                    )
                    for group in by_clip.values()
                ]
                offer_edit(ix, found, calls, [(ix.place.region(track, n["clip"]), n["contentBeat"]) for n in bad])
            c.add(found)
    if "onsetsPerBar" in active and not active["onsetsPerBar"][0] <= len(actual) <= active["onsetsPerBar"][1]:
        c.add(
            finding(
                f"{id0}.onsetsPerBar",
                2,
                "different",
                path=f"{path}.onsetsPerBar",
                bar=bar,
                rule="onsetsPerBar",
                expected=active["onsetsPerBar"],
                actual=len(actual),
                source=source,
                refs=refs,
            )
        )


def validate_notes(c: Context) -> None:
    for name, block in c.intent.get("notes", {}).items():
        if name != "*" and not c.scope.track(name):
            continue
        for key, notes in block.get("exact", {}).items():
            if notes and (bounds := scope_span(c, key)) is not None:
                for bar in dict.fromkeys(bounds):
                    bar_start = c.bar_start(bar)
                    for i, note in enumerate(notes):
                        normalize_note(note, f"notes.{name}.exact.{key}[{i}]", c.beats_per_bar, bar_start)
        for key, rule in block.get("rules", {}).items():
            if scope_span(c, key) is not None:
                normalize_rule(rule, f"notes.{name}.rules.{key}")


def note_findings(c: Context) -> None:
    validate_notes(c)
    ix = Index(c)
    for (track, bar), (key, notes) in sorted(winners(c, ix, "exact").items()):
        if c.scope.bar(bar):
            exact_bar(c, ix, (track, bar, key), notes)
    for (track, bar), (key, rule) in sorted(winners(c, ix, "rules").items()):
        if c.scope.bar(bar):
            rule_findings(c, ix, (track, bar, key), rule)
