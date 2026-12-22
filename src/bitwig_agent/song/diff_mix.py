"""song.diff level 3: the intent's `mix` against the view's mix records, track by track.

`devices` is an ordered subsequence of the root chain (extra devices are allowed); `sidechain` says which track feeds
a named device; `automation` says how a device parameter's lane moves over some bars: its `direction` (the value
arriving at the end of the bars against the value at their start, within `tolerance.parameter`) and its `range` (the
lane's lowest and highest value there, each within `tolerance.parameter`, at the metric's four decimals). An absent
lane or a lane without points is `missing`; a lane the view could not read is `unknown`.

Suggestions are built from refs read in this call (the chain, the lane, and, for what the view does not hold, the
lookups the handler read for the findings that asked: `devices.catalog` by name, `parameters.list` of a device) and
are withheld, with the reason, when they might change data they do not name or cannot take effect: a device inserted
after one that is itself missing, a full device window, a lane with automation clips (they play instead of the
lane's content), a sidechain component that is not writable or a track that would feed itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bitwig_agent.project_analysis.metrics.automation import movement
from bitwig_agent.protocol.limits import DEVICE_WINDOW, POINT_BEAT_DIVISOR
from bitwig_agent.song import suggest
from bitwig_agent.song.diff_notes import withhold
from bitwig_agent.song.findings import Context, finding, span, within
from bitwig_agent.song.mix import ref_key, source_name

POINT_TICK = 1 / POINT_BEAT_DIVISOR
PARAMETER_DECIMALS = 4  # the automation metric's precision: an intent value is compared at the same one
SOURCE_KINDS = ("post_fader", "pre_fader", "track_notes")


@dataclass(frozen=True)
class At:
    """One track of the intent's mix: its name, its tracks.list row, its mix record and the target's source."""

    name: str
    row: dict[str, Any]
    record: dict[str, Any]
    source: Any


def lookup(c: Context, key: str) -> Any:
    """What the handler read for a suggestion, or None (and the key is asked for) when it has not yet."""
    if key not in c.lookups:
        c.wanted.add(key)
    return c.lookups.get(key)


def intersects(c: Context, bars: str) -> bool:
    first, last = span(bars)
    return c.scope.bars is None or (first <= c.scope.bars[1] and last >= c.scope.bars[0])


def mix_findings(c: Context) -> None:
    by_id = {m["ref"]["id"]: m for m in c.view.get("mix", [])}
    for name, want in c.intent.get("mix", {}).items():
        if name in c.skip or not c.scope.track(name):
            continue
        row = c.track_rows(name)[0]
        record = by_id.get(row["ref"]["id"])
        if record is None:
            c.add(
                finding(
                    f"L3.{name}.mix",
                    3,
                    "unknown",
                    path=f"mix.{name}",
                    reason="not_in_file",
                    source=want.get("source"),
                    refs={"track": row["ref"]},
                )
            )
            continue
        at = At(name, row, record, want.get("source"))
        if "devices" in want:
            device_findings(c, at, want["devices"])
        if "sidechain" in want:
            sidechain_findings(c, at, want["sidechain"])
        for automation in want.get("automation", []):
            if intersects(c, automation["bars"]):
                automation_findings(c, at, automation)


# --- devices ---------------------------------------------------------------------------------------------------


def device_findings(c: Context, at: At, want: list[dict[str, Any]]) -> None:
    track, row, source = at.name, at.row, at.source
    chain = at.record["devices"]
    names = [d["name"] for d in want]
    id0, path = f"L3.{track}.devices", f"mix.{track}.devices"
    if isinstance(chain, dict):
        c.add(finding(id0, 3, "unknown", path=path, expected=names, reason=chain["unknown"], source=source))
        return
    actual = [d["name"] for d in chain]
    matched: list[dict[str, Any] | None] = []
    after = 0
    taken: set[int] = set()
    for i, name in enumerate(names):
        found = next((j for j in range(after, len(chain)) if chain[j]["name"] == name), None)
        matched.append(None if found is None else chain[found])
        if found is not None:
            after = found + 1
            taken.add(found)
            continue
        base = {"path": f"{path}[{i}]", "expected": {"name": name, "position": i}, "actual": actual, "source": source}
        if any(chain[j]["name"] == name for j in range(len(chain)) if j not in taken):  # there, but before: the order
            found_out = finding(f"{id0}[{i}]", 3, "different", **base, refs={"track": row["ref"]})
            withhold(found_out, "the order differs: move the device with devices.move")
        else:
            found_out = finding(f"{id0}[{i}]", 3, "missing", **base, refs={"track": row["ref"]})
            insert_suggestion(c, found_out, at, i, matched)
        c.add(found_out)


def insert_suggestion(
    c: Context, found: dict[str, Any], at: At, index: int, matched: list[dict[str, Any] | None]
) -> None:
    chain, name = at.record["devices"], found["expected"]["name"]
    if len(chain) >= DEVICE_WINDOW:
        return withhold(found, f"the track's device window is full ({DEVICE_WINDOW}); insertion needs it whole")
    if index and matched[index - 1] is None:
        return withhold(found, "the device before it in the intent is missing too: insert that one first, diff again")
    position: Any = {"after": matched[index - 1]["ref"]} if index else "start"  # type: ignore[index]
    rows = lookup(c, f"catalog:{name}")
    if rows is None:
        return None
    if isinstance(rows, dict):
        return withhold(found, f"devices.catalog could not be read: {rows['unknown']}")
    exact = [r for r in rows if r.get("name") == name and "insert" in r]
    if len(exact) != 1:
        return withhold(found, f"devices.catalog lists {len(exact)} installed devices named {name!r}: choose one")
    suggest.offer(
        found,
        [suggest.call("devices.insert", to=at.row["ref"], position=position, insert=exact[0]["insert"])],
        "song.diff again",
    )
    return None


# --- sidechain -------------------------------------------------------------------------------------------------


def feeds(component: dict[str, Any], track_id: str) -> bool:
    return bool(((component.get("source") or {}).get("track") or {}).get("id") == track_id)


def is_set(component: dict[str, Any]) -> bool:
    return bool((component.get("source") or {}).get("kind", "none") != "none")


def sidechain_findings(c: Context, at: At, want: dict[str, Any]) -> None:
    track, row, source = at.name, at.row, at.source
    chain = at.record["devices"]
    id0, path = f"L3.{track}.sidechain", f"mix.{track}.sidechain"
    base = {"path": path, "expected": {"device": want["device"], "from": want["from"]}, "source": source}
    if isinstance(chain, dict):
        c.add(finding(id0, 3, "unknown", **base, reason=chain["unknown"]))
        return
    if c.name_problem(want["from"]):  # over every track, whatever the call's `tracks` narrows to
        return
    feeder = c.track_rows(want["from"])[0]
    candidates = [d for d in chain if d["name"] == want["device"]]
    if not candidates:
        c.add(finding(id0, 3, "missing", **base, actual=[d["name"] for d in chain], refs={"track": row["ref"]}))
        return
    readable = [d for d in candidates if not isinstance(d["sidechains"], dict)]
    if any(feeds(comp, feeder["ref"]["id"]) for d in readable for comp in d["sidechains"]):
        return
    if len(readable) != len(candidates):  # an unreadable candidate may be the one that is fed
        lost = next(d for d in candidates if isinstance(d["sidechains"], dict))
        c.add(finding(id0, 3, "unknown", **base, reason=lost["sidechains"]["unknown"]))
        return
    actual = [
        {"device": d["index"], "sources": [source_name(comp) for comp in d["sidechains"] if is_set(comp)]}
        for d in readable
    ]
    kind = "different" if any(a["sources"] for a in actual) else "missing"
    found = finding(
        id0,
        3,
        kind,
        **base,
        actual=actual,
        refs={"track": row["ref"], "devices": [d["ref"] for d in readable], "from": feeder["ref"]},
    )
    sidechain_suggestion(found, row, feeder, candidates, readable)
    c.add(found)


def source_kind(component: dict[str, Any]) -> str | None:
    """The kind the new source takes: the current one if the component accepts it, else the first track kind it does."""
    accepted = component.get("kinds") or []
    current = (component.get("source") or {}).get("kind")
    return (
        current
        if current in SOURCE_KINDS and current in accepted
        else next((k for k in SOURCE_KINDS if k in accepted), None)
    )


def sidechain_suggestion(
    found: dict[str, Any],
    row: dict[str, Any],
    feeder: dict[str, Any],
    candidates: list[dict[str, Any]],
    readable: list[dict[str, Any]],
) -> None:
    if len(candidates) != 1 or len(readable[0]["sidechains"]) != 1:
        return withhold(
            found, "more than one sidechain component could be meant: choose it, then devices.sidechain.set"
        )
    (component,) = readable[0]["sidechains"]
    if not component.get("writable", False) or (kind := source_kind(component)) is None:
        return withhold(found, "the component's source cannot be set from here (not writable, or no track source kind)")
    if feeder["ref"]["id"] == row["ref"]["id"]:
        return withhold(found, "a track cannot feed its own sidechain")
    current = component.get("source")
    expect = {"expect": {"source": current}} if current else {}
    suggest.offer(
        found,
        [
            suggest.call(
                "devices.sidechain.set",
                target=component["ref"],
                source={"kind": kind, "track": feeder["ref"]},
                **expect,
            )
        ],
        "song.diff again",
    )
    return None


# --- automation ------------------------------------------------------------------------------------------------


def label(parameter: dict[str, Any]) -> str:
    return f"{parameter['device']}.{parameter.get('name') or parameter.get('id')}"


def device_of(c: Context, at: At, want: dict[str, Any], id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    """The device the intent's parameter names (by chain position or name), or None once a finding says why not."""
    named = want["parameter"]["device"]
    chain = at.record["devices"]
    found = [d for d in chain if (d["index"] == named if isinstance(named, int) else d["name"] == named)]
    if len(found) == 1:
        device: dict[str, Any] = found[0]
        return device
    refs = {"track": at.row["ref"], "devices": [d["ref"] for d in found]}
    extra = {"candidates": refs["devices"]} if found else {}
    kind = "ambiguous" if found else "missing"
    c.add(finding(id, 3, kind, **fields, actual=[d["name"] for d in chain], refs=refs, **extra))
    return None


def lane_of(record: dict[str, Any], device: dict[str, Any], parameter: dict[str, Any]) -> dict[str, Any] | None:
    """The lane of the device's parameter (by name or id) in the track's lanes, mapped or not."""

    def owned(lane: dict[str, Any]) -> bool:
        owner = (lane["target"] or {}).get("owner") or {}
        return owner.get("kind") == "device" and owner.get("index") == device["index"]

    def named(lane: dict[str, Any]) -> bool:
        target = lane["target"] or {}
        return ("id" in parameter and target.get("id") == parameter["id"]) or (
            "name" in parameter and parameter["name"] in (lane["name"], target.get("name"))
        )

    return next((lane for lane in record["automation"] if owned(lane) and named(lane)), None)


def automation_findings(c: Context, at: At, want: dict[str, Any]) -> None:
    track, row, record, source = at.name, at.row, at.record, at.source
    first, last = span(want["bars"])
    key = f"L3.{track}.automation.{label(want['parameter'])}.{want['bars']}"
    fields = {
        "path": f"mix.{track}.automation",
        "bar": first,
        "source": source,
        "expected": {k: want[k] for k in ("parameter", "bars", "direction", "range") if k in want},
        "tolerance": c.tolerance.get("parameter"),
    }
    chain = record["devices"]
    for part in (chain, record["automation"]):
        if isinstance(part, dict):
            c.add(finding(key, 3, "unknown", **fields, reason=part["unknown"], refs={"track": row["ref"]}))
            return
    device = device_of(c, at, want, key, fields)
    if device is None:
        return
    refs = {"track": row["ref"], "device": device["ref"]}
    lane = lane_of(record, device, want["parameter"])
    if lane is None:
        absent = finding(key, 3, "missing", **fields, refs=refs)
        build_suggestion(c, absent, want, device, None)
        c.add(absent)
        return
    refs["lane"] = lane["target"]
    if "unknown" in lane:
        c.add(finding(key, 3, "unknown", **fields, reason=lane["unknown"], refs=refs))
        return
    points = c.lanes.get(ref_key(lane["target"]))
    if points is None:
        c.add(finding(key, 3, "unknown", **fields, reason="not_in_file", refs=refs))
        return
    if not points.points:
        empty = finding(key, 3, "missing", **fields, refs=refs)
        build_suggestion(c, empty, want, device, lane)
        c.add(empty)
        return
    shape = movement(points, c.bar_start(first), c.bar_start(last + 1))
    issues = shape_issues(c, want, shape)
    if issues:
        found = finding(key, 3, "different", **fields, actual=shape, refs=refs, rule=issues)
        build_suggestion(c, found, want, device, lane)
        c.add(found)


def direction_of(shape: dict[str, Any], tolerance: float) -> str:
    delta = shape["end"] - shape["start"]
    return "rise" if delta > tolerance + 1e-9 else "fall" if delta < -tolerance - 1e-9 else "flat"


def shape_issues(c: Context, want: dict[str, Any], shape: dict[str, Any]) -> list[str]:
    tolerance = c.tol("parameter")
    issues = []
    if "direction" in want and direction_of(shape, tolerance) != want["direction"]:
        issues.append("direction")
    if "range" in want:
        low, high = (round(v, PARAMETER_DECIMALS) for v in want["range"])
        if not (within(shape["min"], low, tolerance) and within(shape["max"], high, tolerance)):
            issues.append("range")
    return issues


def ends(want: dict[str, Any]) -> tuple[float, float] | None:
    """The values the lane starts and ends the bars at, from the intent's range and direction; None when they do not
    say (no range, or a flat direction over a range that spans values)."""
    if "range" not in want:
        return None
    low, high = want["range"]
    direction = want.get("direction", "rise")
    if direction == "flat":
        return (low, low) if low == high else None
    return (low, high) if direction == "rise" else (high, low)


def parameter_target(c: Context, found: dict[str, Any], want: dict[str, Any], device: dict[str, Any]) -> Any:
    """The parameter ref of a lane that does not exist yet, from parameters.list of its device."""
    rows = lookup(c, f"parameters:{ref_key(device['ref'])}")
    if rows is None:
        return None
    if isinstance(rows, dict):
        return withhold(found, f"parameters.list could not be read: {rows['unknown']}")
    parameter = want["parameter"]
    same = [
        r
        for r in rows
        if "ref" in r
        and (
            ("id" in parameter and r["ref"].get("id") == parameter["id"])
            or ("name" in parameter and r.get("name") == parameter["name"])
        )
    ]
    if len(same) != 1:
        return withhold(found, f"parameters.list names {len(same)} parameters matching the intent's: give the id")
    return same[0]["ref"]


def build_suggestion(
    c: Context,
    found: dict[str, Any],
    want: dict[str, Any],
    device: dict[str, Any],
    lane: dict[str, Any] | None,
) -> None:
    values = ends(want)
    if values is None:
        return withhold(found, "the intent gives no range (or a flat direction over a range): no values to write")
    if lane is not None and lane.get("automationClips"):
        return withhold(
            found,
            "the lane has automation clips, which play instead of the lane's content: the edit may not take effect",
        )
    target = lane["target"] if lane is not None else parameter_target(c, found, want, device)
    if target is None or "suggestionNote" in found:
        return None
    first, last = span(want["bars"])
    start, end = c.bar_start(first), c.bar_start(last + 1) - POINT_TICK  # the point at the next bar line stays
    expect = {"expect": {"pointsHash": lane["pointsHash"]}} if lane is not None and lane["pointsHash"] else {}
    points_args = [
        {"beat": start, "value": values[0], "interpolation": "linear"},
        {"beat": end, "value": values[1], "interpolation": "hold"},  # the next point's ramp starts after the bars
    ]
    suggest.offer(
        found,
        [
            suggest.call(
                "automation.points.set",
                target=target,
                points=points_args,
                range={"start": start, "end": end},
                **expect,
            )
        ],
        "song.diff again",
        [f"bars {want['bars']}"],
        f"points outside bars {want['bars']} stay, so the lane's segments next to the written points now run to them",
    )
    return None
