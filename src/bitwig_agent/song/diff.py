"""song.diff levels 0-2: the intent against the view, as typed findings with refs and validated suggestions.

`diff(intent, view)` is a pure function over the records `song.view` returns (the handler in `diff_handler` acquires
them); each comparator is one row of the table in decision 0010 / the design (section 5.3): an intent field, the
view field it is read from, and its rule. Nothing is measured here. The document's tolerances are the only ones: with
none, a comparison is exact (bpm excepted, 0.01), because the code holds no defaults. A field that is absent from
the intent is no expectation; an unreadable actual is an `unknown` finding, never a pass or a failure.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import suppress
from typing import Any

from bitwig_agent.analysis.pitch import FLAT_NAMES, MODES, parse_key, pitch_class
from bitwig_agent.song import chords, diff_energy, diff_mix, diff_notes, suggest
from bitwig_agent.song.constants import GRID_LEVEL, MIX_LEVEL, NOTES_LEVEL, SONG_LEVEL
from bitwig_agent.song.findings import Context, Reads, Scope, bars_of, finding, narrowest, within

BPM_TOLERANCE = 0.01
Check = Callable[[Any, Any], bool]


def unreadable(actual: Any) -> str | None:
    """The reason an actual is unknown: an `{unknown: reason}` record, or nothing read at all."""
    if isinstance(actual, dict) and "unknown" in actual:
        return str(actual["unknown"])
    return "not_read" if actual is None else None


def compare(id: str, path: str, values: tuple[Any, Any], same: Check, **fields: Any) -> dict[str, Any] | None:
    """One field, (expected, actual): different when outside its rule, unknown when the actual is unreadable, else
    nothing. The level is the one in the id (L0.bpm)."""
    (expected, actual), level = values, int(id[1])
    base = {"path": path, "expected": expected, "actual": actual}
    if (why := unreadable(actual)) is not None:
        return finding(id, level, "unknown", **base | {"reason": why} | fields)
    if same(expected, actual):
        return None
    return finding(id, level, "different", **base | fields)


# --- level 0: the song map -------------------------------------------------------------------------------------


def declared_pair(declared: dict[str, Any]) -> Any:
    if "unknown" in declared:
        return declared
    if "spec" in declared:
        return parse_key(declared["spec"])
    root, scale = declared.get("root"), declared.get("scale")
    if root and scale:
        with suppress(ValueError):
            return parse_key(f"{root}:{scale}")
    return {"root": root, "scale": scale}


def key_suggestion(spec: str, actual: Any) -> dict[str, Any] | None:
    if unreadable(actual) is not None:
        return None
    tonic, mode = parse_key(spec)
    mask = sum(1 << pc for pc in MODES[mode])
    return suggest.call("project.key.set", root=tonic, scale=mask)


SCALARS: tuple[tuple[str, Check, dict[str, Any]], ...] = (
    ("bpm", lambda e, a: within(a, e, BPM_TOLERANCE), {"tolerance": BPM_TOLERANCE}),
    ("timeSignature", lambda e, a: e == a, {}),
    ("bars", lambda e, a: e == a, {}),
)
"""The song map's fields that are read as they are: intent key, rule, and what the finding states of it."""


def song_findings(c: Context) -> None:
    want, song = c.intent.get("song"), c.view["song"]
    if not want:
        return
    source = want.get("source")
    for name, same, extra in SCALARS:
        if want.get(name) is not None:
            c.add(compare(f"L0.{name}", f"song.{name}", (want[name], song[name]), same, source=source, **extra))
    if want.get("key") is not None:
        actual = declared_pair(song["key"]["declared"])
        found = compare(
            "L0.key",
            "song.key",
            (want["key"], actual),
            lambda e, a: parse_key(e) == a,
            source=source,
            estimated=song["key"]["estimated"],
        )
        if found and found["kind"] == "different" and (call := key_suggestion(want["key"], actual)):
            suggest.offer(found, [call], "project.key.get")
        c.add(found)


def section_findings(c: Context) -> None:
    sections = c.view["sections"]
    for want in c.intent.get("sections", []):
        name, first = want["name"], bars_of(want["bars"]).start
        same = [s for s in sections if s["name"] == want["name"]]
        id = f"L0.section.{name}@{first}"
        base = {"path": "sections", "expected": {"name": name, "startBar": first}, "source": want.get("source")}
        if any(s["startBar"] == first for s in same):
            continue
        beat = c.bar_start(first)
        taken = any(m["startBeat"] == beat for m in c.view["markers"])  # the host refuses an insert there
        calls = [suggest.call("markers.insert", beat=beat, name=name)]
        if (
            beat >= c.view["song"]["endBeat"]
        ):  # the view lists the sections inside the song: a marker after it is not seen
            found = finding(id, 0, "unknown", **base, reason="beyond_song_end")
        elif not same:
            found = finding(id, 0, "missing", **base)
        else:
            found = finding(id, 0, "different", **base, actual=[s["startBar"] for s in same])
            ref = same[0]["marker"]
            calls = [suggest.call("markers.delete", target=ref), *calls] if len(same) == 1 and ref is not None else []
        if found["kind"] != "unknown" and calls and not taken:
            suggest.offer(found, calls, "markers.list")
        c.add(found)


def track_findings(c: Context) -> None:
    for name, want in c.intent.get("tracks", {}).items():
        if name in c.skip or not c.scope.track(name):
            continue
        row = c.track_rows(name)[0]
        base = {"source": want.get("source"), "refs": {"track": row["ref"]}}
        if want.get("kind") is not None:
            same = lambda e, a: e.lower() == str(a).lower()  # noqa: E731
            c.add(compare(f"L0.track.{name}.kind", f"tracks.{name}.kind", (want["kind"], row["type"]), same, **base))
        if want.get("drums") is not None:
            same = lambda e, a: e == a  # noqa: E731
            c.add(
                compare(
                    f"L0.track.{name}.drums", f"tracks.{name}.drums", (want["drums"], row.get("drums")), same, **base
                )
            )


def used_names(c: Context) -> list[str]:
    """Every track name the in-scope parts of the intent refer to, in document order, once."""
    names: dict[str, None] = {}
    if SONG_LEVEL in c.scope.levels:
        names |= dict.fromkeys(c.intent.get("tracks", {}))
    if GRID_LEVEL in c.scope.levels:
        names |= dict.fromkeys(n for bar in c.intent.get("bars", {}).values() for n in bar.get("layers", []))
    if NOTES_LEVEL in c.scope.levels:
        notes = c.intent.get("notes", {})
        names |= dict.fromkeys(n for n in notes if n != "*")
        if "*" in notes:
            names |= dict.fromkeys(t["track"] for t in c.view.get("notes", []))
            names |= dict.fromkeys(c.filtered_out_tracks(note_only=True))
    if MIX_LEVEL in c.scope.levels:
        mix = c.intent.get("mix", {})
        names |= dict.fromkeys(mix)
    return [n for n in names if c.scope.track(n)]


def name_findings(c: Context) -> None:
    """A name no track has is missing and a name two tracks share is ambiguous, each once; neither is compared."""
    for name in used_names(c):
        c.name_problem(name)


# --- level 1: the bar grid -------------------------------------------------------------------------------------


def bar_rows(c: Context) -> dict[int, dict[str, Any]]:
    out: dict[int, dict[str, Any]] = {}
    for item in c.view.get("bars", []):
        per_bar = {row["bar"]: row for row in item["perBar"]}
        for bar in range(item["from"], item["to"] + 1):
            out[bar] = {"layers": item["layers"], "chord": per_bar[bar]["chord"]}
    return out


def layer_finding(
    c: Context, bar: int, want: list[str], layers: list[dict[str, Any]], source: Any
) -> dict[str, Any] | None:
    id, path = f"L1.{bar}.layers", f"bars.{bar}.layers"
    sounding = [la for la in layers if not la.get("mute") and c.scope.track(la["track"]) and la["track"] not in c.skip]
    expected = [n for n in want if n not in c.skip and c.scope.track(n)]
    if omitted := [n for n in c.filtered_out_tracks(include=expected) if c.scope.track(n) and n not in c.skip]:
        return finding(
            id, 1, "unknown", path=path, bar=bar, expected=expected, actual=omitted, reason="not_in_file", source=source
        )
    if lost := [n for n in c.unreadable_tracks(bar) if c.scope.track(n) and n not in c.skip and c.track_included(n)]:
        return finding(
            id, 1, "unknown", path=path, bar=bar, expected=expected, actual=lost, reason="notes", source=source
        )
    actual = [la["track"] for la in sounding]
    missing, extra = [n for n in expected if n not in actual], [n for n in actual if n not in expected]
    if not missing and not extra:
        return None
    kind = "different" if missing and extra else "missing" if missing else "extra"
    refs = {la["track"]: la["ref"] for la in sounding if la["track"] in extra}
    refs |= {t["name"]: t["ref"] for n in missing for t in c.track_rows(n)}
    return finding(
        id,
        1,
        kind,
        path=path,
        bar=bar,
        expected=expected,
        actual=actual,
        source=source,
        missing=missing,
        extra=extra,
        refs={"tracks": refs},
    )


def chord_finding(
    c: Context, bar: int, symbol: str, chord: dict[str, Any] | None, source: Any
) -> dict[str, Any] | None:
    """The bar's chord against the symbol: its tones contained in the sounding tones (the bass too) and the same bass."""
    id, path = f"L1.{bar}.chord", f"bars.{bar}.chord"
    base = {"path": path, "bar": bar, "source": source, "provenance": {"metric": "project.harmony"}}
    if lost := c.unreadable_tracks(bar):  # a clip that could not be read whole may hold the chord's notes
        return finding(id, 1, "unknown", **base, expected={"symbol": symbol}, actual=lost, reason="notes")
    if chord is not None and (why := unreadable(chord)) is not None:
        return finding(id, 1, "unknown", **base, expected={"symbol": symbol}, actual=chord, reason=why)
    pcs, bass = chords.parse(symbol)
    expected = {"symbol": symbol, "tones": [FLAT_NAMES[p] for p in sorted(pcs)], "bass": FLAT_NAMES[bass]}
    if chord is None:
        return finding(id, 1, "missing", **base, expected=expected)
    sounding = {pitch_class(t) for t in [*chord["tones"], chord["bass"]]}  # the bass may not be among the tones
    if pcs <= sounding and bass == pitch_class(chord["bass"]):
        return None
    return finding(id, 1, "different", **base, expected=expected, actual=chord)


def bar_findings(c: Context) -> None:
    rows = bar_rows(c)
    wants = c.intent.get("bars", {})
    for name in ("layers", "chord"):
        entries = [(key, bar[name]) for key, bar in wants.items() if bar.get(name) is not None]
        for bar, (key, value) in sorted(narrowest(entries).items()):
            if not c.scope.bar(bar):
                continue
            row, source = rows.get(bar), wants[key].get("source")
            if name == "layers":
                c.add(layer_finding(c, bar, value, row["layers"] if row else [], source))
            else:
                c.add(chord_finding(c, bar, value, row["chord"] if row else None, source))


def levels_of(c: Context) -> None:
    if SONG_LEVEL in c.scope.levels:
        song_findings(c)
        section_findings(c)
        track_findings(c)
    if GRID_LEVEL in c.scope.levels:
        bar_findings(c)
    if NOTES_LEVEL in c.scope.levels:
        diff_notes.note_findings(c)
    if MIX_LEVEL in c.scope.levels:
        diff_mix.mix_findings(c)
    if "energy" in c.intent and c.scope.tracks is None and c.reads.energy is not None:
        diff_energy.energy_findings(c)


def summarize(found: list[dict[str, Any]], view: dict[str, Any], skipped: list[str]) -> dict[str, Any]:
    by_level: dict[str, dict[str, int]] = {}
    for f in found:
        label = diff_energy.LABEL if f["level"] == diff_energy.LEVEL else f"L{f['level']}"
        row = by_level.setdefault(label, {})
        row[f["kind"]] = row.get(f["kind"], 0) + 1
    kinds = Counter(f["kind"] for f in found)
    return {
        "total": len(found),
        "byLevel": by_level,
        "differences": len(found) - kinds["unknown"],
        "unknown": kinds["unknown"],
        "viewHash": view["source"]["viewHash"],
        "complete": bool(view["source"]["complete"]) and kinds["unknown"] == 0,
        **({"notCompared": skipped} if skipped else {}),
    }


def diff(
    intent: dict[str, Any],
    view: dict[str, Any],
    scope: Scope | None = None,
    reads: Reads | None = None,
) -> tuple[dict[str, Any], set[str]]:
    """The findings of the intent against the view, in a stable order, with the summary, and the lookups (see
    `Reads.lookups`) the suggestions asked for that `reads` did not hold. Pure."""
    active_scope = scope or Scope()
    active_reads = reads or Reads()
    c = Context(intent, view, active_scope, active_reads)
    name_findings(c)
    levels_of(c)
    found = sorted(c.found.values(), key=lambda f: (f["level"], -(2**31) if f["bar"] is None else f["bar"], f["id"]))
    left_out: list[str] = [
        k
        for k in ("mix", "energy")
        if k in intent
        and (
            (active_scope.tracks is not None or active_reads.energy is None)
            if k == "energy"
            else MIX_LEVEL not in active_scope.levels
        )
    ]
    return {"summary": summarize(found, view, left_out), "findings": found}, c.wanted
