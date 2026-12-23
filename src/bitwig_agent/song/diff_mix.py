"""song.diff level 3: the intent's mix against the view's mix records, track by track."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from bitwig_agent.core.serialize import canonical_key
from bitwig_agent.project_analysis.metrics import mixer
from bitwig_agent.project_analysis.metrics.automation import movement
from bitwig_agent.protocol.limits import DEVICE_WINDOW, POINT_BEAT_DIVISOR
from bitwig_agent.protocol.refs import MIDI_ID
from bitwig_agent.song import suggest
from bitwig_agent.song.diff_notes import withhold
from bitwig_agent.song.findings import Context, finding, span, within
from bitwig_agent.song.mix import source_name

POINT_TICK = 1 / POINT_BEAT_DIVISOR
PARAMETER_DECIMALS = 4
SOURCE_KINDS = ("post_fader", "pre_fader", "track_notes")
MIDI_PATTERN = re.compile(MIDI_ID)
DB_CASE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*dB\s*$", re.IGNORECASE)


@dataclass(frozen=True)
class At:
    name: str
    row: dict[str, Any]
    record: dict[str, Any]
    source: Any


def lookup(c: Context, key: str) -> Any:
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
        if "volume" in want:
            volume_findings(c, at, want["volume"])
        if "pan" in want:
            pan_findings(c, at, want["pan"])
        if "sends" in want:
            send_findings(c, at, want["sends"])
        if "devices" in want:
            device_findings(c, at, want["devices"])
        if "sidechain" in want:
            sidechain_findings(c, at, want["sidechain"])
        for index, item in enumerate(want.get("sidechains", [])):
            sidechain_findings(c, at, item, index=index)
        for automation in want.get("automation", []):
            if intersects(c, automation["bars"]):
                automation_findings(c, at, automation)


class LevelError(ValueError):
    pass


def parse_level(spec: Any) -> tuple[str, float | None]:
    if isinstance(spec, dict):
        if "db" in spec:
            return "db", float(spec["db"])
        return "value", float(spec["value"])
    if isinstance(spec, str):
        if mixer.silent(spec):
            return "db", None
        found = DB_CASE.match(spec)
        if found is None:
            raise LevelError(f"invalid dB level: {spec!r}")
        return "db", float(found.group(1))
    numeric = float(spec)
    return ("value", numeric) if 0.0 <= numeric <= 1.0 else ("db", numeric)


@dataclass(frozen=True)
class LaneTarget:
    device: dict[str, Any] | None = None
    send: dict[str, Any] | None = None
    lane: dict[str, Any] | None = None


def compare_db_level(target: float | None, control: dict[str, Any], tol_db: float) -> tuple[str, Any, float, Any]:
    actual_db = control.get("db")
    display = control.get("display")
    is_silent = mixer.silent(display)
    write_val: Any = {"display": "-inf dB"} if target is None else {"display": f"{target:g} dB"}
    if target is None:
        if is_silent:
            return "ok", display, tol_db, write_val
        status = "unknown" if actual_db is None and display is None else "different"
        return (
            status,
            control if status == "unknown" else (actual_db if actual_db is not None else display),
            tol_db,
            write_val,
        )
    if actual_db is None:
        return ("different", display, tol_db, write_val) if is_silent else ("unknown", control, tol_db, write_val)
    status = "ok" if within(float(actual_db), target, tol_db) else "different"
    return status, float(actual_db), tol_db, write_val


def compare_level(spec: Any, control: dict[str, Any], tol_db: float, tol_value: float) -> tuple[str, Any, float, Any]:
    unit, target = parse_level(spec)
    if unit == "db":
        return compare_db_level(target, control, tol_db)
    assert target is not None
    actual_val = control.get("value")
    if actual_val is None:
        return "unknown", control, tol_value, target
    status = "ok" if within(float(actual_val), target, tol_value) else "different"
    return status, float(actual_val), tol_value, target


def volume_findings(c: Context, at: At, want: Any) -> None:
    id0, path = f"L3.{at.name}.volume", f"mix.{at.name}.volume"
    control = at.record.get("volume")
    if not isinstance(control, dict):
        c.add(
            finding(
                id0,
                3,
                "unknown",
                path=path,
                expected=want,
                reason="not_read",
                source=at.source,
                refs={"track": at.row["ref"]},
            )
        )
        return
    status, actual, tol, write_val = compare_level(want, control, c.tol("levelDb"), c.tol("parameter"))
    if status == "ok":
        return
    if status == "unknown":
        c.add(
            finding(
                id0,
                3,
                "unknown",
                path=path,
                expected=want,
                actual=actual,
                reason="not_read",
                source=at.source,
                refs={"track": at.row["ref"]},
            )
        )
        return
    found = finding(
        id0,
        3,
        "different",
        path=path,
        expected=want,
        actual=actual,
        tolerance=tol or None,
        source=at.source,
        refs={"track": at.row["ref"]},
    )
    expect = {"expect": {"volume": control["value"]}} if control.get("value") is not None else {}
    suggest.offer(
        found, [suggest.call("tracks.set", target=at.row["ref"], volume=write_val, **expect)], "song.diff again"
    )
    c.add(found)


def pan_findings(c: Context, at: At, want: float) -> None:
    id0, path = f"L3.{at.name}.pan", f"mix.{at.name}.pan"
    control = at.record.get("pan")
    actual = control.get("position") if isinstance(control, dict) else None
    if actual is None:
        c.add(
            finding(
                id0,
                3,
                "unknown",
                path=path,
                expected=want,
                actual=control,
                reason="not_read",
                source=at.source,
                refs={"track": at.row["ref"]},
            )
        )
        return
    tol = c.tol("pan")
    if within(float(actual), float(want), tol):
        return
    found = finding(
        id0,
        3,
        "different",
        path=path,
        expected=want,
        actual=float(actual),
        tolerance=tol or None,
        source=at.source,
        refs={"track": at.row["ref"]},
    )
    norm = round((float(want) + 1.0) / 2.0, 6)
    expect = (
        {"expect": {"pan": control["value"]}} if isinstance(control, dict) and control.get("value") is not None else {}
    )
    suggest.offer(found, [suggest.call("tracks.set", target=at.row["ref"], pan=norm, **expect)], "song.diff again")
    c.add(found)


def matching_sends(sends: list[dict[str, Any]], key: str | int) -> list[dict[str, Any]]:
    if isinstance(key, int):
        return [s for s in sends if (s.get("ref") or {}).get("index") == key]
    return [s for s in sends if s.get("name") == key or (s.get("effectTrack") or {}).get("name") == key]


def send_findings(c: Context, at: At, want: dict[str, Any] | list[dict[str, Any]]) -> None:
    sends = at.record.get("sends")
    path = f"mix.{at.name}.sends"
    if not isinstance(sends, list):
        c.add(
            finding(
                f"L3.{at.name}.sends",
                3,
                "unknown",
                path=path,
                expected=want,
                reason="not_read",
                source=at.source,
                refs={"track": at.row["ref"]},
            )
        )
        return
    entries = [{"name": k, "level": v} for k, v in want.items()] if isinstance(want, dict) else list(want)
    for entry in entries:
        raw_key = entry["name"] if entry.get("name") is not None else entry.get("target")
        key: str | int = raw_key if isinstance(raw_key, int) and not isinstance(raw_key, bool) else str(raw_key)
        id0 = f"L3.{at.name}.sends.{key}"
        matches = matching_sends(sends, key)
        if not matches:
            c.add(
                finding(
                    id0,
                    3,
                    "missing",
                    path=path,
                    expected=entry,
                    actual=[s.get("name") for s in sends],
                    source=at.source,
                    refs={"track": at.row["ref"]},
                )
            )
            continue
        if len(matches) > 1:
            refs = [s["ref"] for s in matches if "ref" in s]
            c.add(
                finding(
                    id0,
                    3,
                    "ambiguous",
                    path=path,
                    expected=entry,
                    candidates=refs,
                    source=at.source,
                    refs={"track": at.row["ref"], "sends": refs},
                )
            )
            continue
        compare_send(c, at, id0, entry, matches[0])


def evaluate_send_fields(
    c: Context, entry: dict[str, Any], send: dict[str, Any]
) -> tuple[list[str], list[str], dict[str, Any], dict[str, Any], dict[str, Any], float | None]:
    issues: list[str] = []
    unknown_fields: list[str] = []
    actual_out: dict[str, Any] = {}
    set_params: dict[str, Any] = {}
    expect_params: dict[str, Any] = {}
    tol_out: float | None = None
    if "level" in entry:
        status, actual_lvl, tol, write_val = compare_level(entry["level"], send, c.tol("levelDb"), c.tol("parameter"))
        if status == "unknown":
            unknown_fields.append("level")
        elif status == "different":
            issues.append("level")
            actual_out["level"] = actual_lvl
            set_params["value"] = write_val
            if send.get("value") is not None:
                expect_params["value"] = send["value"]
            tol_out = tol or None
    for field_name, param_key, mapper in (
        ("enabled", "enabled", lambda v: v),
        ("preFader", "mode", lambda v: "PRE" if v else "POST"),
    ):
        if field_name not in entry:
            continue
        if send.get(field_name) is None:
            unknown_fields.append(field_name)
        elif send[field_name] != entry[field_name]:
            issues.append(field_name)
            actual_out[field_name] = send[field_name]
            set_params[param_key] = mapper(entry[field_name])
            if field_name == "enabled":
                expect_params["enabled"] = send[field_name]
    if "value" in set_params and entry.get("enabled") is False and "enabled" not in set_params:
        set_params["enabled"] = False
        if send.get("enabled") is not None:
            expect_params["enabled"] = send["enabled"]
    return issues, unknown_fields, actual_out, set_params, expect_params, tol_out


def compare_send(c: Context, at: At, id0: str, entry: dict[str, Any], send: dict[str, Any]) -> None:
    path = f"mix.{at.name}.sends"
    send_refs: dict[str, Any] = {"track": at.row["ref"]}
    if send.get("ref"):
        send_refs["send"] = send["ref"]
    issues, unknown_fields, actual_out, set_params, expect_params, tol_out = evaluate_send_fields(c, entry, send)
    if unknown_fields:
        c.add(
            finding(
                f"{id0}.unknown" if issues else id0,
                3,
                "unknown",
                path=path,
                expected=entry,
                actual=send,
                reason="not_read",
                source=at.source,
                refs=send_refs,
                rule=unknown_fields if issues else None,
            )
        )
    if not issues:
        return
    found = finding(
        id0,
        3,
        "different",
        path=path,
        expected=entry,
        actual=actual_out,
        tolerance=tol_out,
        source=at.source,
        refs=send_refs,
        rule=issues,
    )
    if send.get("ref") and set_params:
        extra = {"expect": expect_params} if expect_params else {}
        suggest.offer(
            found,
            [suggest.call("tracks.sends.set", target=send["ref"], **set_params, **extra)],
            "song.diff again",
        )
    c.add(found)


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
        if any(chain[j]["name"] == name for j in range(len(chain)) if j not in taken):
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
    prev = matched[index - 1] if index else None
    if index and prev is None:
        return withhold(found, "the device before it in the intent is missing too: insert that one first, diff again")
    position: Any = {"after": prev["ref"]} if prev is not None else "start"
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


def feeds(component: dict[str, Any], track_id: str) -> bool:
    return bool(((component.get("source") or {}).get("track") or {}).get("id") == track_id)


def is_set(component: dict[str, Any]) -> bool:
    return bool((component.get("source") or {}).get("kind", "none") != "none")


def sidechain_findings(c: Context, at: At, want: dict[str, Any], index: int | None = None) -> None:
    track, row, source = at.name, at.row, at.source
    chain = at.record["devices"]
    suffix = "sidechain" if index is None else f"sidechains[{index}]"
    id0, path = f"L3.{track}.{suffix}", f"mix.{track}.{suffix}"
    base = {"path": path, "expected": {"device": want["device"], "from": want["from"]}, "source": source}
    if isinstance(chain, dict):
        c.add(finding(id0, 3, "unknown", **base, reason=chain["unknown"]))
        return
    if c.name_problem(want["from"]):
        return
    feeder = c.track_rows(want["from"])[0]
    candidates = [d for d in chain if d["name"] == want["device"]]
    if not candidates:
        c.add(finding(id0, 3, "missing", **base, actual=[d["name"] for d in chain], refs={"track": row["ref"]}))
        return
    readable = [d for d in candidates if not isinstance(d["sidechains"], dict)]
    if any(feeds(comp, feeder["ref"]["id"]) for d in readable for comp in d["sidechains"]):
        return
    if len(readable) != len(candidates):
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


def label(parameter: dict[str, Any]) -> str:
    if "device" in parameter:
        return f"{parameter['device']}.{parameter.get('name') or parameter.get('id')}"
    if "send" in parameter:
        return f"send.{parameter['send']}.{parameter.get('id') or parameter.get('name') or 'level'}"
    return f"track.{parameter.get('id') or parameter.get('name')}"


def device_of(c: Context, at: At, want: dict[str, Any], id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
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


def send_of(c: Context, at: At, want: dict[str, Any], id: str, fields: dict[str, Any]) -> dict[str, Any] | None:
    named = want["parameter"]["send"]
    sends = at.record.get("sends")
    if not isinstance(sends, list):
        c.add(finding(id, 3, "unknown", **fields, reason="not_read", refs={"track": at.row["ref"]}))
        return None
    found = matching_sends(sends, named)
    if len(found) == 1:
        return found[0]
    refs = {"track": at.row["ref"], "sends": [s["ref"] for s in found if "ref" in s]}
    extra = {"candidates": refs["sends"]} if found else {}
    kind = "ambiguous" if found else "missing"
    c.add(finding(id, 3, kind, **fields, actual=[s.get("name") for s in sends], refs=refs, **extra))
    return None


def lane_of(record: dict[str, Any], device: dict[str, Any], parameter: dict[str, Any]) -> dict[str, Any] | None:
    owned_lanes: list[dict[str, Any]] = [
        lane
        for lane in record["automation"]
        if ((lane["target"] or {}).get("owner") or {}).get("kind") == "device"
        and "chain" not in ((lane["target"] or {}).get("owner") or {})
        and ((lane["target"] or {}).get("owner") or {}).get("index") == device["index"]
    ]
    for lane in owned_lanes:
        target = lane["target"] or {}
        if ("id" in parameter and target.get("id") == parameter["id"]) or (
            "name" in parameter and parameter["name"] in (lane["name"], target.get("name"))
        ):
            return lane
    if "name" in parameter:
        return next(
            (lane for lane in owned_lanes if (lane["target"] or {}).get("id") == parameter["name"]),
            None,
        )
    return None


def track_lane_of(record: dict[str, Any], parameter: dict[str, Any]) -> dict[str, Any] | None:
    lanes: list[dict[str, Any]] = record["automation"]
    for lane in lanes:
        target = lane["target"] or {}
        owner = target.get("owner") or {}
        if owner.get("kind") != "track":
            continue
        if "id" in parameter and target.get("id") == parameter["id"]:
            return lane
        if "name" in parameter:
            wanted = str(parameter["name"]).lower()
            if wanted in {str(lane.get("name") or "").lower(), str(target.get("id") or "").lower()}:
                return lane
    return None


def send_lane_of(record: dict[str, Any], send: dict[str, Any]) -> dict[str, Any] | None:
    lanes: list[dict[str, Any]] = record["automation"]
    send_index = (send.get("ref") or {}).get("index")
    for lane in lanes:
        owner = (lane["target"] or {}).get("owner") or {}
        if owner.get("kind") == "send" and owner.get("index") == send_index:
            return lane
    return None


def resolve_automation_target(
    c: Context, at: At, want: dict[str, Any], key: str, fields: dict[str, Any]
) -> tuple[LaneTarget, dict[str, Any]] | None:
    record = at.record
    parameter = want["parameter"]
    refs: dict[str, Any] = {"track": at.row["ref"]}
    result: tuple[LaneTarget, dict[str, Any]] | None = None
    if isinstance(record["automation"], dict):
        c.add(finding(key, 3, "unknown", **fields, reason=record["automation"]["unknown"], refs=refs))
    elif "device" in parameter:
        if isinstance(record["devices"], dict):
            c.add(finding(key, 3, "unknown", **fields, reason=record["devices"]["unknown"], refs=refs))
        elif (device := device_of(c, at, want, key, fields)) is not None:
            result = (
                LaneTarget(device=device, lane=lane_of(record, device, parameter)),
                refs | {"device": device["ref"]},
            )
    elif "send" in parameter:
        if (send := send_of(c, at, want, key, fields)) is not None:
            send_refs = refs | ({"send": send["ref"]} if send.get("ref") else {})
            result = (LaneTarget(send=send, lane=send_lane_of(record, send)), send_refs)
    else:
        result = (LaneTarget(lane=track_lane_of(record, parameter)), refs)
    return result


def automation_findings(c: Context, at: At, want: dict[str, Any]) -> None:
    first, last = span(want["bars"])
    parameter = want["parameter"]
    key = f"L3.{at.name}.automation.{label(parameter)}.{want['bars']}"
    fields = {
        "path": f"mix.{at.name}.automation",
        "bar": first,
        "source": at.source,
        "expected": {k: want[k] for k in ("parameter", "bars", "direction", "range") if k in want},
        "tolerance": c.tolerance.get("parameter"),
    }
    resolved = resolve_automation_target(c, at, want, key, fields)
    if resolved is None:
        return
    lane_target, refs = resolved
    lane = lane_target.lane
    if lane is None:
        absent = finding(key, 3, "missing", **fields, refs=refs)
        build_suggestion(c, at, absent, want, lane_target)
        c.add(absent)
        return
    refs["lane"] = lane["target"]
    if "unknown" in lane:
        c.add(finding(key, 3, "unknown", **fields, reason=lane["unknown"], refs=refs))
        return
    points = c.lanes.get(canonical_key(lane["target"]))
    if points is None:
        c.add(finding(key, 3, "unknown", **fields, reason="not_in_file", refs=refs))
        return
    if not points.points:
        empty = finding(key, 3, "missing", **fields, refs=refs)
        build_suggestion(c, at, empty, want, lane_target)
        c.add(empty)
        return
    shape = movement(points, c.bar_start(first), c.bar_start(last + 1))
    issues = shape_issues(c, want, shape)
    if issues:
        found = finding(key, 3, "different", **fields, actual=shape, refs=refs, rule=issues)
        build_suggestion(c, at, found, want, lane_target)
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
    if "range" not in want:
        return None
    low, high = want["range"]
    direction = want.get("direction", "rise")
    if direction == "flat":
        return (low, low) if low == high else None
    return (low, high) if direction == "rise" else (high, low)


def device_parameter_target(c: Context, found: dict[str, Any], want: dict[str, Any], device: dict[str, Any]) -> Any:
    rows = lookup(c, f"parameters:{canonical_key(device['ref'])}")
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


def track_parameter_target(found: dict[str, Any], at: At, parameter: dict[str, Any]) -> Any:
    raw_id = parameter.get("id")
    if isinstance(raw_id, str) and MIDI_PATTERN.fullmatch(raw_id):
        return {"kind": "parameter", "owner": at.row["ref"], "id": raw_id}
    key = str(raw_id or parameter.get("name") or "").lower()
    if key in ("volume", "pan"):
        control = at.record.get(key)
        if isinstance(control, dict) and control.get("ref"):
            return control["ref"]
    return withhold(found, f"cannot resolve track parameter ref for {parameter!r}")


def send_parameter_target(found: dict[str, Any], send: dict[str, Any]) -> Any:
    if send.get("ref"):
        return {"kind": "parameter", "owner": send["ref"], "id": "level"}
    return withhold(found, "send has no ref to build an automation parameter target")


def build_suggestion(
    c: Context,
    at: At,
    found: dict[str, Any],
    want: dict[str, Any],
    lane_target: LaneTarget,
) -> None:
    lane = lane_target.lane
    values = ends(want)
    if values is None:
        return withhold(found, "the intent gives no range (or a flat direction over a range): no values to write")
    if lane is not None and lane.get("automationClips"):
        return withhold(
            found,
            "the lane has automation clips, which play instead of the lane's content: the edit may not take effect",
        )
    if lane is not None:
        target = lane["target"]
    elif lane_target.device is not None:
        target = device_parameter_target(c, found, want, lane_target.device)
    elif lane_target.send is not None:
        target = send_parameter_target(found, lane_target.send)
    else:
        target = track_parameter_target(found, at, want["parameter"])
    if target is None or "suggestionNote" in found:
        return None
    first, last = span(want["bars"])
    start, end = c.bar_start(first), c.bar_start(last + 1) - POINT_TICK
    expect = {"expect": {"pointsHash": lane["pointsHash"]}} if lane is not None and lane["pointsHash"] else {}
    points_args = [
        {"beat": start, "value": values[0], "interpolation": "linear"},
        {"beat": end, "value": values[1], "interpolation": "hold"},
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
