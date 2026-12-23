"""Shared test fakes: Grid hosts, PipeWire, recorder processes and bridge clients."""

import asyncio
import copy
import json
import math
import struct
import uuid
import wave
from pathlib import Path
from typing import Any, ClassVar

import mido
import pytest

from bitwig_agent.errors import BridgeError, bridge_error, unknown_result
from bitwig_agent.frontends import cli
from bitwig_agent.grid import bundled, values
from bitwig_agent.grid.apply import apply as apply_spec
from bitwig_agent.protocol import TOOLS, validate_call

WRITES = {name for name, spec in TOOLS.items() if name.startswith("grid.") and spec.project_write}


def seconds_text(type_name, raw):
    """Host-style display of a seconds parameter (3 significant digits) from the natively measured mappings."""
    seconds = raw**3 if type_name in ("AD", "ADSR") else 10**raw
    ms = seconds * 1000
    return f"{seconds:.2f} s" if ms >= 1000 else f"{ms:.{max(0, 2 - math.floor(math.log10(ms)))}f} ms"


class FakeGrid:
    def __init__(self, version="6.1.4"):
        self.catalog = bundled.bundled_schema()["modules"]
        self.version = version
        self.mods: dict[str, dict] = {}
        self.conns: dict[tuple[str, str], tuple[str, str]] = {}
        self.calls: list[tuple[str, dict]] = []
        self.shift = 0  # insert lands this far right of the request, like native reflow
        self.fail: dict[str, object] = {}
        self.caps_extra: dict = {}
        self.cut_reason = "deadline"  # reason of the first entry a capped insert does not run
        self.insert_caps: list[int] = []  # per insert call: apply only this many entries, then report partial
        self.voicing: dict[str, Any] | None = None  # Poly Grid voicing; None = Note/FX Grid
        self.timeouts: list[tuple[str, int]] = []
        self.transport: dict[str, Any] = {"playing": False}
        self.now = 0.0  # fake monotonic clock (seconds), advanced by insert_seconds per inserted entry
        self.insert_seconds = 0.0

    # state helpers
    def add(self, type_name, custom="", x=0, y=0):
        info = self.catalog[type_name]
        iid = str(uuid.uuid4())
        params = {}
        for p in info["parameters"]:
            params[p["parameterId"]] = {**p, "value": p["default"], "display": p.get("defaultDisplay")}
        if type_name in values.STEP_TYPES:  # the bundled schema has no step arrays; the live row carries one
            params["DATA"] = {"parameterId": "DATA", "kind": "steps", "value": [0.0] * 64, "display": None}
        self.mods[iid] = {
            "instanceId": iid,
            "customName": custom,
            "name": custom or type_name,
            "typeId": info["typeId"],
            "typeName": type_name,
            "x": x,
            "y": y,
            "info": info,
            "params": params,
        }
        return iid

    def named(self, custom):
        return next(m for m in self.mods.values() if m["customName"] == custom)

    def param(self, custom, pid):
        return self.named(custom)["params"][pid]["value"]

    def source(self, custom, port):
        c = self.conns.get((self.named(custom)["instanceId"], port))
        return (self.mods[c[0]]["customName"], c[1]) if c else None

    def writes(self):
        return [m for m, _ in self.calls if m in WRITES]

    def row(self, m, params, full=False):
        connected = {p for (t, p) in self.conns if t == m["instanceId"]}
        row = {
            "instanceId": m["instanceId"],
            "customName": m["customName"],
            "name": m["name"],
            "typeId": m["typeId"],
            "typeName": m["typeName"],
            "x": m["x"],
            "y": m["y"],
            "width": m["info"]["width"],
            "height": m["info"]["height"],
            "inputs": [
                {"key": i["key"], "name": i["name"], "connected": i["key"] in connected} for i in m["info"]["inputs"]
            ],
            "outputs": [{"key": o["key"], "name": o["name"]} for o in m["info"]["outputs"]],
            "ref": {
                "kind": "gridModule",
                "device": TARGET["target"],
                "id": m["instanceId"],
                "name": m["customName"]
                if m["customName"] and sum(o["customName"] == m["customName"] for o in self.mods.values()) == 1
                else f"_{m['typeName']}_{m['x']}_{m['y']}",
            },
        }
        if params:
            row["parameters"] = [
                {
                    "supported": True,
                    "kind": p["kind"],
                    "parameterId": pid,
                    "value": p["value"],
                    "display": p["display"],
                    **{k: p[k] for k in ("minimum", "maximum", "options", "numericUnit") if k in p},
                }
                for pid, p in m["params"].items()
                if p["kind"] != "steps"
            ]
            for pid, p in m["params"].items():
                if p["kind"] == "steps":
                    count = m["params"]["STEPS"]["value"]
                    row["parameters"].append(
                        {
                            "supported": True,
                            "kind": "steps",
                            "parameterId": pid,
                            "arrayLength": 64,
                            "stepCount": count,
                            "values": list(p["value"] if full else p["value"][:count]),
                        }
                    )
        return row

    # host
    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, copy.deepcopy(params)))
        self.timeouts.append((method, timeout_ms))
        if method in self.fail:
            outcome = self.fail[method]
            if isinstance(outcome, BridgeError):
                raise outcome
            return outcome
        return getattr(self, "h_" + method.replace("grid.", "").replace(".", "_"))(params)

    def h_status(self, p):
        return {"hostVersion": self.version, "grid": {"hostVersion": self.version, **self.caps_extra}}

    def h_catalog(self, p):
        entries = [{"typeId": m["typeId"], "name": n} for n, m in self.catalog.items()]
        return {
            "entries": entries[p["offset"] : p["offset"] + p["limit"]],
            "window": {"complete": p["offset"] + p["limit"] >= len(entries)},
        }

    def h_get(self, p):
        mods = [m for m in self.mods.values() if m["instanceId"] in p.get("moduleIds", self.mods)]
        page = mods[p["moduleOffset"] : p["moduleOffset"] + p["moduleLimit"]]
        conns = [
            {"targetModuleId": t, "targetPortKey": tp, "sourceModuleId": s, "sourcePortKey": sp}
            for (t, tp), (s, sp) in self.conns.items()
        ]
        return {
            "modules": [self.row(m, p["includeParameters"], p.get("full")) for m in page],
            "connections": conns,
            "window": {"total": len(mods), "complete": True},
        }

    def h_modules_insert(self, p):
        entries, added = [], []
        cap = self.insert_caps.pop(0) if self.insert_caps else len(p["modules"])
        for k, spec in enumerate(p["modules"]):
            if k >= cap:
                reason = self.cut_reason if k == cap else "not_reached"
                entries.append({"typeId": spec["typeId"], "outcome": "not_applied", "reason": reason})
                continue
            name = next(n for n, m in self.catalog.items() if m["typeId"] == spec["typeId"])
            iid = self.add(name, "", spec["x"] + self.shift, spec["y"])
            self.now += self.insert_seconds
            entries.append(
                {
                    "typeId": spec["typeId"],
                    "outcome": "applied",
                    "verification": "native_readback",
                    "moduleId": iid,
                    "actualPosition": {"x": spec["x"] + self.shift, "y": spec["y"]},
                    **({"file": spec["file"], "fileContentReadBack": False} if "file" in spec else {}),
                }
            )
            added.append(self.row(self.mods[iid], False))
        return {
            "outcome": "applied" if cap >= len(p["modules"]) else "not_applied",
            **({"verification": "native_readback"} if cap >= len(p["modules"]) else {}),
            "modules": entries,
            "modulesAdded": added,
        }

    def h_modules_replace(self, p):
        """Replace Module: another type is a fresh module at the old place keeping the cords of shared port keys; the
        same type keeps the module and resets it to the loaded defaults."""
        old = self.mods[p["moduleId"]]
        name = next(n for n, m in self.catalog.items() if m["typeId"] == p["typeId"])
        same = old["typeId"] == p["typeId"]
        iid = self.add(name, "", old["x"], old["y"])
        if same:
            self.mods[iid]["instanceId"] = old["instanceId"]
            self.mods[old["instanceId"]] = self.mods.pop(iid)
            iid = old["instanceId"]
        else:
            self.mods.pop(old["instanceId"])
        info = self.mods[iid]["info"]
        for o in self.mods.values():  # a wider module pushes what it now covers right on its row, like native reflow
            if o["instanceId"] != iid and o["y"] == old["y"] and old["x"] <= o["x"] < old["x"] + info["width"]:
                o["x"] = old["x"] + info["width"]
        ins, outs = {i["key"] for i in info["inputs"]}, {o["key"] for o in info["outputs"]}
        kept, dropped, conns = [], [], {}
        for (t, tp), (s, sp) in self.conns.items():
            if old["instanceId"] not in (t, s):
                conns[(t, tp)] = (s, sp)
                continue
            cord = {"from": f"{s}.{sp}", "to": f"{t}.{tp}"}
            if (t != old["instanceId"] or tp in ins) and (s != old["instanceId"] or sp in outs):
                swap = {old["instanceId"]: iid}
                conns[(swap.get(t, t), tp)] = (swap.get(s, s), sp)
                kept.append(cord)
            else:
                dropped.append(cord)
        self.conns = conns
        return {
            "outcome": "applied",
            "verification": "native_readback",
            "operation": "replace",
            "moduleId": iid,
            "replacedModuleId": old["instanceId"],
            "sameModule": same,
            "customName": "",
            "connectionsKept": kept,
            "connectionsDropped": dropped,
            "actualPosition": {"x": old["x"], "y": old["y"]},
            **({"file": p["file"], "fileContentReadBack": False} if "file" in p else {}),
        }

    def h_modules_set(self, p):
        m = self.mods[p["moduleId"]]
        if m["customName"] != p["expectedCustomName"]:
            raise bridge_error("target_changed", "name changed")
        m["customName"] = m["name"] = p["customName"]
        return {"outcome": "applied", "verification": "native_readback", "operation": "rename"}

    def h_modules_move(self, p):
        m = self.mods[p["moduleId"]]
        if (m["x"], m["y"]) != (p["expectedX"], p["expectedY"]):
            raise bridge_error("target_changed", "moved")
        for o in self.mods.values():  # host rule: the anchor may not lie inside another module's footprint
            if (
                o is not m
                and o["x"] <= p["x"] < o["x"] + o["info"]["width"]
                and o["y"] <= p["y"] < o["y"] + o["info"]["height"]
            ):
                raise bridge_error("overlap", "occupied anchor")
        m["x"], m["y"] = p["x"], p["y"]
        return {
            "outcome": "applied",
            "verification": "native_readback",
            "operation": "move",
            "actualPosition": {"x": p["x"], "y": p["y"]},
        }

    def h_modules_delete(self, p):
        self.mods.pop(p["moduleId"])
        self.conns = {k: v for k, v in self.conns.items() if p["moduleId"] not in (k[0], v[0])}
        return {"outcome": "applied", "verification": "native_readback", "operation": "delete", "removed": True}

    def h_parameters_set(self, p):
        entries = []
        for w in p["writes"]:
            par = self.mods[w["moduleId"]]["params"][w["parameterId"]]
            if w["expectedKind"] == "steps":
                n = len(w["expectedValues"])
                assert len(w["values"]) <= n <= 64
                if [values.f32(x) for x in par["value"][:n]] != [values.f32(x) for x in w["expectedValues"]]:
                    raise bridge_error("target_changed", "stale")
                par["value"][: len(w["values"])] = [values.f32(x) for x in w["values"]]
                entries.append(
                    {
                        "moduleId": w["moduleId"],
                        "parameterId": w["parameterId"],
                        "outcome": "applied",
                        "verification": "native_readback",
                    }
                )
                continue
            if (par["kind"], par["value"]) != (w["expectedKind"], w["expectedValue"]):
                raise bridge_error("target_changed", "stale")
            if "display" in w:
                par["value"], par["display"] = 99.0, w["display"]
            elif par.get("numericUnit") == "seconds":
                par["value"], par["display"] = (
                    w["value"],
                    seconds_text(self.mods[w["moduleId"]]["typeName"], w["value"]),
                )
            else:
                par["value"], par["display"] = w["value"], str(w["value"])
            entries.append(
                {
                    "moduleId": w["moduleId"],
                    "parameterId": w["parameterId"],
                    "outcome": "applied",
                    "verification": "native_readback",
                    "display": par["display"],
                }
            )
        return {"outcome": "applied", "verification": "native_readback", "written": len(entries), "writes": entries}

    def h_transport_get(self, p):
        return {**self.transport}

    def h_voicing_get(self, p):
        if self.voicing is None:
            return {
                "supported": False,
                "reason": "no_voicing_model: only Poly Grid has device voicing",
            }
        return {
            "supported": True,
            "voicing": dict(self.voicing),
            "mode": "poly" if self.voicing["voices"] > 1 else self.voicing["monoMode"],
        }

    def h_voicing_set(self, p):
        assert self.voicing is not None
        if any(self.voicing[k] != v for k, v in p["expected"].items()):
            raise bridge_error("target_changed", "stale voicing")
        self.voicing.update(p["set"])
        return {
            "outcome": "applied",
            "verification": "native_readback",
            "supported": True,
            "voicing": dict(self.voicing),
            "changedUnrequested": [],
        }

    def h_connections_set(self, p):
        entries = []
        for c in p["connections"]:
            key = (c["targetModuleId"], c["targetPortKey"])
            cur = self.conns.get(key)
            if (cur and {"moduleId": cur[0], "portKey": cur[1]}) != c["expectedSource"]:
                raise bridge_error("target_changed", "stale")
            if c["source"]:
                self.conns[key] = (c["source"]["moduleId"], c["source"]["portKey"])
            else:
                self.conns.pop(key, None)
            entries.append({"outcome": "applied", "verification": "native_readback"})
        return {
            "outcome": "applied",
            "verification": "native_readback",
            "written": len(entries),
            "connections": entries,
        }


TRACK = "12345678-1234-1234-1234-123456789abc"
DEVICE: dict[str, Any] = {
    "kind": "device",
    "track": {"kind": "track", "id": TRACK, "name": "Grid"},
    "index": 0,
    "name": "Poly Grid",
}
TARGET: dict[str, Any] = {"target": DEVICE}


SPEC: dict[str, Any] = {
    "target": DEVICE,
    "namespace": "H: ",
    "modules": [
        {"name": "H: mul", "type": "Multiply", "x": 0, "y": 0},
        {"name": "H: add", "type": "Add", "x": 3, "y": 0},
        {"name": "H: env", "type": "ADSR", "x": 6, "y": 0, "params": {"ATTACK": 0.5, "GATE": False}},
        {"name": "H: acc", "type": "Accents", "x": 0, "y": 4, "params": {"STEPS": 4, "MODE": {"label": "Trigger"}}},
        {"name": "H: lp", "type": "Low-pass", "x": 3, "y": 4, "params": {"CUTOFF": {"display": "1.2 kHz"}}},
    ],
    "connections": [
        {"from": "H: mul.OUT", "to": "H: add.IN"},
        {"from": "H: add.OUT", "to": "H: env.IN"},
        {"from": "H: acc.OUT", "to": "H: lp.IN"},
    ],
}


def apply_grid(host, spec, **extra):
    args, timeout = validate_call("grid.apply", {**copy.deepcopy(spec), **extra})
    return asyncio.run(apply_spec(host, args, timeout))


class LayoutGrid:
    def __init__(self, modules, connections, cap=64):
        self.modules = copy.deepcopy(modules)
        self.connections = copy.deepcopy(connections)
        self.cap = cap  # the real host returns fewer rows than asked
        self.calls = []

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, copy.deepcopy(params)))
        assert method == "grid.get"
        rows = [
            m
            for m in self.modules
            if m["instanceId"] in params.get("moduleIds", [m["instanceId"] for m in self.modules])
        ]
        page = rows[params["moduleOffset"] : params["moduleOffset"] + min(params["moduleLimit"], self.cap)]
        page = [m if params["includeParameters"] else {k: v for k, v in m.items() if k != "parameters"} for m in page]
        return {
            "modules": page,
            "connections": self.connections,
            "window": {
                "offset": params["moduleOffset"],
                "total": len(rows),
                "complete": params["moduleOffset"] + len(page) >= len(rows),
            },
        }


RECIPE_TRACK = "11111111-1111-1111-1111-111111111111"
RECIPE_DEVICE = {
    "kind": "device",
    "track": {"kind": "track", "id": RECIPE_TRACK, "name": "Grid"},
    "index": 0,
    "name": "Poly Grid",
}
RECIPE_TARGET = {"target": RECIPE_DEVICE}


class RecipeGrid:
    """Just enough native behavior for the diff/batch protocol; counts every call."""

    TYPES: ClassVar[dict[str, str]] = {"Union": "type-union", "ADSR": "type-adsr", "Audio Out": "type-out"}

    def __init__(self):
        self.calls = []
        self.modules: dict[str, Any] = {}
        self.cables: dict[tuple[str, str], Any] = {}  # (targetModuleId, targetPortKey) -> source endpoint
        for number in range(2):
            self.add(f"default-{number}", "type-default", [], [])
        self.cables[("default-1", "IN")] = {"moduleId": "default-0", "portKey": "OUT"}
        self.modules["default-0"]["outputs"].append({"key": "OUT", "name": "Out"})
        self.modules["default-1"]["inputs"].append({"key": "IN", "name": "In", "connected": True})

    def add(self, module_id, type_id, inputs, outputs, parameters=()):
        self.modules[module_id] = {
            "instanceId": module_id,
            "typeId": type_id,
            "name": type_id,
            "customName": "",
            "x": 0,
            "y": 0,
            "inputs": inputs,
            "outputs": outputs,
            "parameters": list(parameters),
        }

    def rows(self, ids=None, parameters=True):
        rows = []
        for module_id, module in self.modules.items():
            if ids is not None and module_id not in ids:
                continue
            row = {key: value for key, value in module.items() if key != "parameters"}
            row["inputs"] = [
                {**port, "connected": (module_id, port["key"]) in self.cables} for port in module["inputs"]
            ]
            row["parameters"] = [dict(item) for item in module["parameters"]] if parameters else []
            rows.append(row)
        return rows

    def connections(self):
        return [
            {
                "sourceModuleId": source["moduleId"],
                "sourcePortKey": source["portKey"],
                "targetModuleId": target[0],
                "targetPortKey": target[1],
            }
            for target, source in self.cables.items()
        ]

    def parameter(self, module_id, parameter_id):
        return next(item for item in self.modules[module_id]["parameters"] if item["parameterId"] == parameter_id)

    async def __call__(self, method, params):
        self.calls.append((method, params))
        if method == "grid.get":
            ids = set(params["moduleIds"]) if "moduleIds" in params else None
            rows = self.rows(ids, params.get("includeParameters", True))
            return {
                "target": RECIPE_DEVICE,
                "window": {"offset": 0, "total": len(rows), "complete": True},
                "modules": rows,
                "connections": [c for c in self.connections() if ids is None or c["targetModuleId"] in ids],
            }
        if method == "grid.modules.delete":
            module_id = params["moduleId"]
            removed = self.modules.pop(module_id)
            self.cables = {
                key: value
                for key, value in self.cables.items()
                if key[0] != module_id and value["moduleId"] != module_id
            }
            return {
                "outcome": "applied",
                "verification": "native_readback",
                "modulesRemoved": [{"moduleId": module_id, "typeId": removed["typeId"]}],
                "moduleCount": len(self.modules),
            }
        if method == "grid.modules.insert":
            module_id = f"module-{len(self.modules)}-{params['typeId']}"
            name = next(key for key, value in self.TYPES.items() if value == params["typeId"])
            ports = {
                "Union": ([], [{"key": "OUT", "name": "Signal Out"}]),
                "ADSR": ([{"key": "IN", "name": "Signal In"}], [{"key": "OUT", "name": "Signal Out"}]),
                "Audio Out": ([{"key": "IN", "name": "Audio In"}], []),
            }[name]

            def floats(*names):
                return [
                    {
                        "supported": True,
                        "parameterId": f"{name}.{item}",
                        "name": item,
                        "kind": "float",
                        "value": 0.5,
                        "minimum": 0.0,
                        "maximum": 2.0,
                    }
                    for item in names
                ]

            def booleans(*names):
                return [
                    {
                        "supported": True,
                        "parameterId": f"{name}.{item}",
                        "name": item,
                        "kind": "boolean",
                        "value": False,
                    }
                    for item in names
                ]

            parameters = {
                "Union": booleans("Key Tracking")
                + floats("Pitch Offset", "Saw Level", "Triangle Level", "Pulse Level"),
                "ADSR": booleans("Gate on Notes", "Affect Voice Lifetime")
                + floats("Attack", "Decay", "Sustain", "Release")
                + [
                    {
                        "supported": True,
                        "parameterId": "ADSR.Model",
                        "name": "Model",
                        "kind": "enum",
                        "value": 0,
                        "options": [{"value": 0, "label": "Digital"}, {"value": 3, "label": "Analog"}],
                    }
                ],
                "Audio Out": [],
            }[name]
            self.add(module_id, params["typeId"], *ports, parameters=parameters)
            row = self.rows({module_id}, parameters=False)[0]
            row.pop("parameters")
            return {
                "outcome": "applied",
                "verification": "native_readback",
                "moduleId": module_id,
                "modulesAdded": [row],
                "moduleCount": len(self.modules),
            }
        if method == "grid.parameters.set":
            entries = params["writes"]
            for entry in entries:
                current = self.parameter(entry["moduleId"], entry["parameterId"])
                if current["kind"] != entry["expectedKind"] or current["value"] != entry["expectedValue"]:
                    raise bridge_error("target_changed", "stale")
            results = []
            for entry in entries:
                current = self.parameter(entry["moduleId"], entry["parameterId"])
                changed = current["value"] != entry["value"]
                results.append(
                    {
                        "moduleId": entry["moduleId"],
                        "parameterId": entry["parameterId"],
                        "outcome": "applied" if changed else "already_matched",
                        "verification": "native_readback",
                        "previousValue": current["value"],
                        "value": entry["value"],
                    }
                )
                current["value"] = entry["value"]
            return {
                "outcome": "applied",
                "verification": "native_readback",
                "written": len(results),
                "writes": results,
            }
        if method == "grid.connections.set":
            edits = params["connections"]
            assert all(
                edit["expectedSource"] == self.cables.get((edit["targetModuleId"], edit["targetPortKey"]))
                for edit in edits
            )
            for edit in edits:
                self.cables[edit["targetModuleId"], edit["targetPortKey"]] = edit["source"]
            return {
                "outcome": "applied",
                "verification": "native_readback",
                "written": len(edits),
                "connections": [
                    {
                        "targetModuleId": edit["targetModuleId"],
                        "targetPortKey": edit["targetPortKey"],
                        "outcome": "applied",
                        "verification": "native_readback",
                    }
                    for edit in edits
                ],
                "connectionsChanged": [
                    {
                        "target": {"moduleId": edit["targetModuleId"], "portKey": edit["targetPortKey"]},
                        "from": None,
                        "to": edit["source"],
                    }
                    for edit in edits
                ],
                "moduleCount": len(self.modules),
            }
        raise AssertionError(method)


RATE = 48000


def write_midi(path, tracks, tempos=(), meter=None, ticks=480):
    """A type-1 Standard MIDI File: a conductor track with tempos [(tick, bpm)] and meter, then one track per entry of
    tracks, {"name", "events": [(tick, type, channel, note, velocity)]} with events in tick order."""
    conductor = mido.MidiTrack()
    timed = [(tick, mido.MetaMessage("set_tempo", tempo=mido.bpm2tempo(bpm))) for tick, bpm in tempos]
    if meter:
        timed.append((0, mido.MetaMessage("time_signature", numerator=meter[0], denominator=meter[1])))
    out = mido.MidiFile(type=1, ticks_per_beat=ticks, tracks=[conductor])
    for spec in tracks:
        track = mido.MidiTrack()
        if spec.get("name"):
            track.append(mido.MetaMessage("track_name", name=spec["name"]))
        out.tracks.append(track)
        delta_from(
            track, [(t, mido.Message(kind, channel=ch, note=n, velocity=v)) for t, kind, ch, n, v in spec["events"]]
        )
    delta_from(conductor, sorted(timed, key=lambda event: event[0]))
    out.save(str(path))
    return str(path)


def delta_from(track, timed):
    last = 0
    for tick, message in timed:
        track.append(message.copy(time=tick - last))
        last = tick


def write_wav(path, samples, rate=RATE, header_zero=False, sampwidth=2):
    if sampwidth == 4:
        frames = b"".join(struct.pack("<ii", int(s * 2147483647), int(s * 2147483647)) for s in samples)
    else:
        frames = b"".join(struct.pack("<hh", int(s * 32767), int(s * 32767)) for s in samples)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(sampwidth)
        w.setframerate(rate)
        w.writeframes(frames)
    if header_zero:
        raw = bytearray(path.read_bytes())
        raw[40:44] = b"\0\0\0\0"
        path.write_bytes(bytes(raw))


def _voices(midis, step, total, frames, sample):
    n = int(total * RATE)
    out = [0.0] * n
    for i, m in enumerate(midis):
        hz = 440 * 2 ** ((m - 69) / 12)
        start = int((0.1 + i * step) * RATE)
        for k in range(min(frames, n - start)):
            out[start + k] += sample(k, hz)
    return out


def notes(midis, step=0.125, length=0.1, total=None):
    """Sine notes with fast attack/decay at each step."""
    frames = int(length * RATE)
    return _voices(
        midis,
        step,
        total or step * len(midis) + 0.3,
        frames,
        lambda k, hz: 0.8 * min(1, k / 48) * (1 - k / frames) * math.sin(2 * math.pi * hz * k / RATE),
    )


def overlapping(midis, step=0.1, decay=0.26, total=None):
    """Plucks whose exponential tail (about 260 ms) runs under the next several notes, summed."""

    def pluck(k, hz):
        t = k / RATE
        return (
            0.25
            * min(1, k / 48)
            * math.exp(-t / (decay / 4))
            * (math.sin(2 * math.pi * hz * t) + 0.4 * math.sin(4 * math.pi * hz * t))
        )

    return _voices(midis, step, total or 0.1 + step * len(midis) + 0.6, RATE, pluck)


def spawn_dead(args):
    """A pw-record that exits at once."""
    NODES.append(args[2].split("node.name=")[1].split()[0])
    return type("Dead", (FakeProc,), {"poll": lambda self: 1})(args[-1])


class FakePW:
    """Mimics pw-link/pactl output and state; records every call."""

    def __init__(self, links, sink=False):
        self.links = set(links)
        self.sink = sink
        self.module = 42  # the pactl module index of the bwtest null sink
        self.extra_outputs = ""
        self.calls = []

    def run(self, args, timeout=5.0):  # noqa: PLR0911
        self.calls.append(args)
        if args[:2] == ["pw-link", "-l"]:
            text = "alsa_output.pci:playback_FL\n  |<- Bitwig Studio:out1\nalsa_output.pci:playback_FR\n  |<- Bitwig Studio:out2\n"
            ports: dict[str, list[str]] = {}
            for a, b in sorted(self.links):
                ports.setdefault(a, []).append(b)
            for a, targets in ports.items():
                text += a + "\n" + "".join(f"  |-> {t}\n" for t in targets)
            return 0, text, ""
        if args[:2] == ["pw-link", "-o"]:
            return (
                0,
                "Bitwig Studio:out1\nBitwig Studio:out2\nFirefox:output_FL\nFirefox:output_FR\n" + self.extra_outputs,
                "",
            )
        if args[:2] == ["pw-link", "-i"]:
            return (
                0,
                "".join(f"{n}:input_{c}\n" for n in NODES for c in ("FL", "FR")) + "alsa_output.pci:playback_FL\n",
                "",
            )
        if args[:2] == ["pw-link", "-d"]:
            self.links.discard((args[2], args[3]))
            return 0, "", ""
        if args[0] == "pw-link":
            if (args[1], args[2]) in self.links:
                return 1, "", "failed to link ports: File exists"
            self.links.add((args[1], args[2]))
            return 0, "", ""
        if args[0] == "pactl":
            return self.pactl(args)
        raise AssertionError(args)

    def pactl(self, args):
        if args[:4] == ["pactl", "list", "short", "modules"]:
            own = f"{self.module}\tmodule-null-sink\tsink_name=bwtest sink_properties=device.description=bwtest\n"
            return 0, "3\tmodule-other\t\n" + (own if self.sink else ""), ""
        if args[:3] == ["pactl", "list", "short"]:
            return 0, ("7\tbwtest\tmodule\tfmt\tRUNNING\n" if self.sink else "1\tother\tm\tf\tIDLE\n"), ""
        if args[:2] == ["pactl", "load-module"]:
            self.sink = True
            return 0, f"{self.module}\n", ""
        if args[:2] == ["pactl", "unload-module"]:
            if not self.sink or args[2] != str(self.module):
                return 1, "", "Failed to unload module: Module not found"
            self.sink = False
            return 0, "", ""
        raise AssertionError(args)


NODES: list[str] = []  # capture nodes the fake pw-record has "created"
SINK_LINKS = {("Bitwig Studio:out1", "bwtest:playback_FL"), ("Bitwig Studio:out2", "bwtest:playback_FR")}


class FakeProc:
    def __init__(self, path):
        self.path, self.returncode, self.stderr, self.signals = path, None, None, []

    def poll(self):
        return self.returncode

    def send_signal(self, sig):
        self.signals.append(sig)

        write_wav(Path(self.path), notes([60, 62], total=1.0), sampwidth=4)
        self.returncode = 0

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


def track_ref(tid, name=None):
    return {"kind": "track", "id": tid, "name": name or tid}


class FakeBridge:
    def __init__(self, playing=(), engine=True, solo=None, holds=()):
        self.calls = []
        self.playing = playing
        self.engine = engine
        self.holds = list(holds)
        self.solo = dict(solo or {})
        self.fail_set = None

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, params))
        if method == "status":
            return {"engineActive": self.engine, "holds": self.holds}
        if method == "context.get":
            return {
                "tracks": [
                    {"ref": track_ref(tid, name), "name": name, "launcherSlots": [{"slotIndex": 0, "playing": True}]}
                    for tid, name in self.playing
                ]
                + [
                    {
                        "ref": track_ref("idle", "Idle"),
                        "name": "Idle",
                        "launcherSlots": [{"slotIndex": 0, "playing": False}],
                    }
                ]
            }
        if method == "tracks.list":
            return {"tracks": [{"ref": track_ref(t), "index": i} for i, t in enumerate(self.solo)]}
        if method == "tracks.get":
            return {"ref": params["target"], "solo": self.solo[params["target"]["id"]]}
        if method == "tracks.set" and not (params["target"]["id"] == self.fail_set and params["solo"] is False):
            self.solo[params["target"]["id"]] = params["solo"]
        elif method == "tracks.set":
            return unknown_result("deadline", "boom")
        return {"outcome": "applied", "verification": "api_readback"}


async def execute_cli(argv, stdin="", pretty=False):
    """The stdout result or stderr error as one payload, and the exit code."""
    out = await cli.execute(argv, stdin=lambda: stdin, pretty=pretty)
    assert out.stdout or out.stderr
    assert out.stderr.count("\n") <= 1
    return ({"result": json.loads(out.stdout)} if out.stdout else {"error": json.loads(out.stderr)}), out.code


def parse_arguments(method: str, rest: list[str], stdin: str = "") -> tuple[dict[str, Any], int]:
    parsed = cli.parse_options(method, rest, cli.Inputs(lambda: stdin))
    return validate_call(method, parsed.arguments)


LAYER_UNKNOWN_RESULT = {
    "outcome": "unknown",
    "reason": "deadline",
    "message": "Inspect the parameter before another write",
}


def assert_rejected_before_tcp(error, host):
    assert error["code"] == "invalid_params"
    assert "outcome" not in error
    assert host.connections == 0


def assert_display_rejected(module, param, text):
    host = FakeGrid()
    spec = {
        "target": DEVICE,
        "modules": [{"name": "X", "type": module, "x": 0, "y": 0, "params": {param: {"display": text}}}],
    }
    with pytest.raises(BridgeError) as err:
        apply_grid(host, spec)
    assert err.value.error["reason"] == "invalid_params"
    assert host.writes() == []


INVALID_NAMES: list[Any] = [None, True, 1, [], {}, "𝄞" * 513, "x" * 1023 + "𝄞"]


class _ProjectRead:
    """One page of what the extension's project.read does, over a host that answers the individual reads through
    call: the same reads in the same order, each entry holding that read's result or its error."""

    def __init__(self, call, params, page):
        self.call, self.page = call, page
        self.include = set(params.get("include", ()))
        self.muted = params.get("includeMuted")
        self.offset = params.get("offset", 0)
        self.reads: list[dict[str, Any]] = []
        self.devices: set[str] = set()

    async def read(self, method, target=None):
        entry: dict[str, Any] = {"method": method} | ({} if target is None else {"target": target})
        self.reads.append(entry)
        try:
            entry["result"] = await self.call(method, {} if target is None else {"target": target})
        except BridgeError as exc:
            entry["error"] = exc.error
        return entry.get("result")

    async def devices_of(self, row):
        if row["ref"]["id"] in self.devices:
            return
        self.devices.add(row["ref"]["id"])
        listed = await self.read("devices.list", row["ref"])
        for device in (listed or {}).get("devices", []) if "devices" in self.include else []:
            await self.read("modulators.list", device["ref"])
            await self.read("devices.sidechain.get", device["ref"])

    async def lanes_of(self, row):
        for lane in ((await self.read("automation.lanes.list", row["ref"])) or {}).get("lanes", []):
            if lane.get("target") is not None:
                await self.read("automation.points.get", lane["target"])

    async def notes_of(self, shown, clips):
        wanted = {r["ref"]["id"] for r in shown if self.muted or not r.get("mute")}
        sounding: set[str] = set()
        for clip in clips:
            if clip["ref"]["track"]["id"] in wanted and clip.get("kind") == "instrument":
                notes = await self.read("notes.get", clip["ref"])
                if notes and notes["notes"]:
                    sounding.add(clip["ref"]["track"]["id"])
        for row in shown:
            if row["ref"]["id"] in sounding:
                await self.devices_of(row)

    async def run(self):
        listed = await self.read("tracks.list")
        arranged = await self.read("arranger.list") if listed else None
        if not arranged:
            return {"reads": self.reads}
        rows = listed["tracks"]
        shown = rows[self.offset : self.offset + self.page]
        if self.offset == 0:
            for lane in ("tempo", "timeSignature"):
                await self.read(
                    "automation.points.get", {"kind": "parameter", "owner": {"kind": "transport"}, "id": lane}
                )
        for row in shown:
            if "mixer" in self.include:
                await self.read("tracks.get", row["ref"])
            if "devices" in self.include:
                await self.devices_of(row)
        for row in shown:
            if "devices" in self.include:
                await self.read("tracks.routing.get", row["ref"])
            if "automation" in self.include:
                await self.lanes_of(row)
        await self.notes_of(shown, arranged["clips"])
        out: dict[str, Any] = {"reads": self.reads}
        if self.offset + self.page < len(rows):
            out["truncated"] = {"shown": len(shown), "total": len(rows), "nextOffset": self.offset + self.page}
        return out


async def project_read(call, params, page=50):
    return await _ProjectRead(call, params, page).run()


class ReadsProject:
    """A host fake that answers project.read over its own read method (read(method, params, timeout_ms))."""

    read: Any

    async def call(self, method, params, timeout_ms=5000):
        if method == "project.read":
            return await project_read(self.read, params)
        return await self.read(method, params, timeout_ms)


class RunningRender:
    """What a host that renders in a job answers: the result itself, or while `follows` a running handle that
    jobs.get returns for `running` more calls and then ends as the original result."""

    JOB = "render:a1b2c3:1"
    follows = False
    running = 0
    finished: dict[str, Any]

    def followed(self, result):
        if not self.follows:
            return result
        self.finished = result
        return self.handle()

    def rendered(self, params, signals):
        """The export.audio result: one stereo FLAC per source, in order, each reported with its source."""
        import numpy as np  # noqa: PLC0415 - the optional audio extra
        import soundfile as sf  # noqa: PLC0415 - the optional audio extra

        files = []
        for i, (source, signal) in enumerate(zip(params["sources"], signals, strict=True)):
            path = Path(params["directory"]) / f"{params['baseName']}-{i + 1:02d}.flac"
            sf.write(path, np.stack([signal, signal], axis=1), 48000, subtype="PCM_24")
            files.append({"source": source, "file": str(path)})
        return self.followed({"outcome": "applied", "files": files})

    def handle(self):
        job = {"id": self.JOB, "method": "export.audio", "state": "running", "progress": {"phase": "rendering"}}
        return {"job": job, "next": f"Follow it with jobs.get {self.JOB}; never resend it."}

    def jobs_get(self, params):
        if params["id"] != self.JOB:
            raise bridge_error("target_not_found", f"No current job has id {params['id']}.")
        if self.running > 0:
            self.running -= 1
            return self.handle()
        return {**self.finished, "job": {"id": params["id"], "method": "export.audio", "state": "completed"}}


ARRANGER_FRAME = {
    "markers": [],
    "markersComplete": True,
    "tempo": 120,
    "timeSignature": "4/4",
    "window": {"complete": True},
}


class ProjectReads:
    """The reads of a project that a song acquisition makes, besides the track and arranger lists."""

    async def read(self, method, params):
        return getattr(self, method.replace(".", "_"))(params)

    def arranger_list(self, params):
        return {"clips": [], **ARRANGER_FRAME}

    def project_key_get(self, params):
        return {"root": {"label": "F"}, "scale": {"label": "Major"}, "scaleName": None}

    def automation_points_get(self, params):
        return {"points": [], "truncated": False}
