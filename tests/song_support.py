"""Shared support for the song.view, song.diff and level 3 tests: the 8-bar song host, its uuid-id variant and the
helpers that read and diff it."""

import asyncio
import random
from copy import deepcopy

from fakes import ReadsProject, track_ref

from bitwig_agent.protocol import validate_call
from bitwig_agent.song import diff_handler, view
from bitwig_agent.song import intent as song_intent

TRIADS = {"F": (53, 57, 60), "Dm": (50, 53, 57), "Bb": (46, 50, 53), "C": (48, 52, 55)}
PROGRESSION = ["F", "Dm", "Bb", "C", "Dm", "Bb", "C", "F"]


def clip(track, name, start, length, kind="instrument"):
    ref = {"kind": "clip", "track": track, "lane": "main", "start": start, "name": name}
    return {
        "ref": ref,
        "name": name,
        "start": start,
        "length": length,
        "kind": kind,
        "loopEnabled": False,
        "playStart": 0,
    }


def chord_notes():
    return [
        {"beat": 4 * bar, "pitch": pitch, "velocity": 90, "duration": 4}
        for bar, chord in enumerate(PROGRESSION)
        for pitch in TRIADS[chord]
    ]


def point(beat, display):
    return {"beat": beat, "value": 0.5, "display": display, "interpolation": "hold"}


def bpm_point(beat, bpm):
    return {"beat": beat, "value": (bpm - 20) / 646, "display": f"{bpm:g} bpm", "interpolation": "hold"}


class SongHost(ReadsProject):
    """An 8-bar project, song bar 1 at beat 4 (a one-bar lead-in): Band group > Pad, Bass, Drums, Lead from bar 5, a
    muted Keys track and a track without clips."""

    def __init__(self, shuffle=None):
        group, pad, bass, drums, lead, keys, fx = (
            track_ref("g", "Band"),
            track_ref("p", "Pad"),
            track_ref("b", "Bass"),
            track_ref("d", "Drums"),
            track_ref("l", "Lead"),
            track_ref("k", "Keys"),
            track_ref("f", "FX"),
        )
        self.calls = []
        self.fails = {}
        self.rows = [
            {"ref": group, "type": "Group", "isGroup": True, "parent": None, "mute": False},
            {"ref": pad, "type": "Instrument", "parent": group, "mute": False},
            {"ref": bass, "type": "Instrument", "parent": group, "mute": False},
            {"ref": drums, "type": "Instrument", "parent": group, "mute": False},
            {"ref": lead, "type": "Instrument", "parent": None, "mute": False},
            {"ref": keys, "type": "Instrument", "parent": None, "mute": True},
            {"ref": fx, "type": "Effect", "parent": None, "mute": False},
        ]
        self.clips = [
            clip(pad, "Pad", 4, 32),
            clip(bass, "Bass", 4, 32),
            clip(drums, "beat", 4, 16),
            clip(lead, "Lead pre", 20, 16),
            clip(keys, "Keys", 4, 32),
        ]
        self.notes = {
            "Pad": chord_notes(),
            "Bass": [
                {"beat": 4 * i, "pitch": TRIADS[c][0] - 12, "velocity": 100, "duration": 4}
                for i, c in enumerate(PROGRESSION)
            ],
            "beat": [{"beat": b, "pitch": 36, "velocity": 100, "duration": 0.25} for b in range(16)],
            "Lead pre": [{"beat": 0, "pitch": 69, "velocity": 100, "duration": 16}],
            "Keys": [{"beat": 0, "pitch": 40, "velocity": 100, "duration": 32}],
        }
        self.lanes = {"tempo": [bpm_point(0, 150)], "timeSignature": [point(0, "4/4")]}
        self.key = {
            "root": {"value": 5, "label": "F"},
            "scale": {"value": 2741, "label": "Major"},
            "scaleName": "major",
        }
        if shuffle is not None:
            rng = random.Random(shuffle)
            rng.shuffle(self.clips)
            for rows in self.notes.values():
                rng.shuffle(rows)

    async def read(self, method, params, timeout_ms=5000):
        self.calls.append(method)
        if method in self.fails:
            raise self.fails[method]
        if method == "tracks.list":
            return {"tracks": self.rows, "window": {"complete": True}, "tree": {"complete": True}}
        if method == "arranger.list":
            return {
                "clips": deepcopy(self.clips),
                "markers": [
                    {"ref": {"kind": "marker", "index": 0, "name": "verse", "beat": 4}, "name": "verse", "beat": 4},
                    {"ref": {"kind": "marker", "index": 1, "name": "pre", "beat": 20}, "name": "pre", "beat": 20},
                ],
                "markersComplete": True,
                "tempo": 150,
                "timeSignature": "4/4",
                "window": {"complete": True},
            }
        if method == "notes.get":
            name = params["target"]["name"]
            if ("notes.get", name) in self.fails:
                raise self.fails["notes.get", name]
            return {"notes": deepcopy(self.notes[name]), "complete": True}
        if method == "devices.list":
            names = {"d": ["Drum Machine"]}.get(params["target"]["id"], ["Polysynth"])
            return {"devices": [{"name": n} for n in names]}
        if method == "automation.points.get":
            return {"points": self.lanes[params["target"]["id"]], "truncated": False}
        if method == "project.key.get":
            return self.key
        raise AssertionError(method)


class EndMarkerHost(SongHost):
    """The 8-bar song with an End marker at its end beat and a Count-in marker before its first note."""

    async def read(self, method, params, timeout_ms=5000):
        out = await super().read(method, params, timeout_ms)
        if method == "arranger.list":
            extra = [("Count-in", 0), ("End", 36)]
            out["markers"] += [
                {"ref": {"kind": "marker", "index": 2 + i, "name": n, "beat": b}, "name": n, "beat": b}
                for i, (n, b) in enumerate(extra)
            ]
        return out


def view_run(host=None, **args):
    host = host or SongHost()
    args.setdefault("originBeat", 4)
    result = asyncio.run(view.handle(host, args, 5000))
    return host, result


def looped_drums():
    """Drums as a 4-beat pattern looped over bars 1-4, with a chance note, a spread note and one off the 1/64 grid."""
    host = SongHost()
    drums = next(c for c in host.clips if c["name"] == "beat")
    drums |= {"loopEnabled": True, "loop": {"start": 0, "length": 4}}
    host.notes["beat"] = [
        {"beat": 0, "pitch": 36, "velocity": 100, "duration": 0.25},
        {"beat": 1, "pitch": 42, "velocity": 80, "duration": 0.25, "chance": 0.5},
        {"beat": 2, "pitch": 38, "velocity": 100, "duration": 0.25, "velocitySpread": 0.2},
        {"beat": 3.0234375, "pitch": 42, "velocity": 100, "duration": 0.25},
    ]
    return host


IDS = {key: f"00000000-0000-0000-0000-00000000000{n}" for n, key in enumerate("gpbdlkf")}
BACK = {v: k for k, v in IDS.items()}


def remap(node, table):
    if isinstance(node, dict):
        return {k: table.get(v, v) if k == "id" else remap(v, table) for k, v in node.items()}
    if isinstance(node, list):
        return [remap(v, table) for v in node]
    return node


class Host(SongHost):
    """The song fixture with uuid track ids, as the host's refs are (a suggestion is validated against the protocol)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.rows, self.clips = remap(self.rows, IDS), remap(self.clips, IDS)
        self.partial = set()

    async def read(self, method, params, timeout_ms=5000):
        out = await super().read(method, remap(params, BACK), timeout_ms)
        if method == "notes.get" and params["target"]["name"] in self.partial:
            return out | {"complete": False}
        return out


def seen(host=None, level=2, **args):
    host = host or Host()
    return host, asyncio.run(view.handle(host, {"level": level, "originBeat": 4, **args}, 5000))


def locked(level=2, host=None):
    """The intent that locks the current state, as song.view format=intent writes it."""
    host, out = seen(host, level)
    return host, song_intent.export(out)


def diff_run(intent, host=None, **args):
    host = host or Host()
    args.setdefault("originBeat", 4)
    parsed, _ = validate_call("song.diff", {"intent": intent, **args})
    return asyncio.run(diff_handler.handle(host, parsed, 5000))


def only(result, id):
    found = [f for f in result["findings"] if f["id"] == id]
    assert len(found) == 1, [f["id"] for f in result["findings"]]
    return found[0]


def mutated(path, value, level=2):
    """The locked intent with one field changed: path is a list of keys."""
    _, doc = locked(level)
    node = doc
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return doc


def ids(result):
    return sorted(f["id"] for f in result["findings"])


def valid(finding):
    for item in finding["suggestion"]["calls"]:
        validate_call(item["method"], item["params"])
