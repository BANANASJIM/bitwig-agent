"""song.view level 3 and song.diff level 3: the mix records, the intent's mix lock, the comparators and the
suggestions, over the 8-bar song fixture with a mix (a sidechained Pad, an automated Lead)."""

import asyncio
import hashlib
import json
from copy import deepcopy

import pytest
from fakes import track_ref
from pydantic import ValidationError
from song_support import BACK, IDS, Host, ids, locked, only, seen, valid
from song_support import diff_run as run

from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.song import diff_handler, diff_mix, mix, view
from bitwig_agent.song import intent as song_intent
from bitwig_agent.song.text import render

ROWS = "gpbdlkf"
CUTOFF = "CONTENTS/PID1a"


def point(beat, value, interpolation="linear"):
    return {"beat": beat, "value": value, "display": f"{value}", "interpolation": interpolation}


class MixHost(Host):
    """The song host with a mixer, device chains (Pad: Polysynth > Compressor+ sidechained to Drums; Lead: Polymer >
    Delay+; Drums: Drum Machine), and automation (the Lead's Polymer Cutoff rises 0.3 to 0.85 over bars 5-8)."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.chains = {"p": ["Polysynth", "Compressor+"], "l": ["Polymer", "Delay+"], "d": ["Drum Machine"]}
        self.off = set()  # (track key, index) of a bypassed device
        self.fails_on = {}  # (method, track key[, index]) -> BridgeError
        self.sidechain = {"p": "d"}  # track key -> the track key feeding its Compressor+
        self.cutoff = [point(20, 0.3), point(36, 0.85)]
        self.cutoff_clips = 0
        self.cutoff_count = None  # the count the lane list states, when it should disagree with the points
        self.patch = {}  # method -> a function that changes that read's result
        self.extra_lanes = []
        self.catalog = [{"name": "Delay+", "insert": {"kind": "file", "path": "/factory/Delay+.bwdevice"}}]
        self.parameters = [
            {"ref": self.parameter("l", 0, "Polymer", CUTOFF, "Cutoff"), "name": "Cutoff", "value": {"value": 0.5}},
            {"ref": self.parameter("l", 0, "Polymer", "RES", "Resonance"), "name": "Resonance", "value": {"value": 0}},
        ]

    def tref(self, key):
        return track_ref(
            IDS[key], {"p": "Pad", "l": "Lead", "d": "Drums", "g": "Band", "b": "Bass", "k": "Keys", "f": "FX"}[key]
        )

    def dref(self, key, index):
        return {"kind": "device", "track": self.tref(key), "index": index, "name": self.chains[key][index]}

    def parameter(self, key, index, device, pid, name):
        return {"kind": "parameter", "owner": {**self.dref(key, index), "name": device}, "id": pid, "name": name}

    def cutoff_ref(self):
        return self.parameter("l", 0, "Polymer", CUTOFF, "Cutoff")

    def fail(self, method, *where):
        error = self.fails_on.get((method, *where))
        if error:
            raise error

    def lanes_of(self, key):
        if key != "l":
            return []
        lanes = [
            {
                "target": self.cutoff_ref(),
                "name": "Cutoff",
                "count": self.cutoff_count or len(self.cutoff),
                "pointsHash": self.hash(self.cutoff),
                "automationClips": self.cutoff_clips,
            },
            {"target": None, "name": "Nested", "count": 1, "pointsHash": None, "automationClips": 0, "reason": "chain"},
            *self.extra_lanes,
        ]
        return lanes

    @staticmethod
    def hash(points):
        return hashlib.sha256(json.dumps(points).encode()).hexdigest()

    def tracks_get(self, target, key):
        self.fail("tracks.get", key)
        volume = {"kind": "parameter", "owner": target, "id": "volume"}
        return {
            "ref": target,
            "volume": {"value": 0.7, "display": "-3.0 dB", "ref": volume},
            "pan": {"value": 0.5, "display": "C", "ref": {**volume, "id": "pan"}},
            "mute": key == "k",
            "solo": False,
            "sends": [],
        }

    def devices_list(self, target, key):
        self.fail("devices.list", key)
        names = self.chains.get(key, [])
        return {"devices": [{"ref": self.dref(key, i), "name": n, "type": "x"} for i, n in enumerate(names)]}

    def sidechain_get(self, target, key):
        self.fail("devices.sidechain.get", key, target["index"])
        if self.chains[key][target["index"]] != "Compressor+":
            return {"components": []}
        feeder = self.sidechain.get(key)
        source = {"kind": "post_fader", "track": self.tref(feeder)} if feeder else {"kind": "none"}
        component = {
            "ref": {"kind": "sidechain", "device": target, "index": 0, "id": "SC"},
            "label": "Sidechain",
            "kind": "audio",
            "kinds": ["none", "pre_fader", "post_fader"],
            "writable": True,
            "source": source,
            "sourceName": "Post-Fader" if feeder else None,  # the chooser's own name, not the track's
        }
        return {"components": [component]}

    def devices_get(self, target, key):
        self.fail("devices.get", key, target["index"])
        return {"ref": target, "enabled": (key, target["index"]) not in self.off}

    def lanes_list(self, target, key):
        self.fail("automation.lanes.list", key)
        return {"ref": target, "lanes": self.lanes_of(key)}

    def points_get(self, target, key):
        if target["id"] != CUTOFF:
            raise bridge_error("target_not_found", "gone")
        return {"lane": {"pointsHash": self.hash(self.cutoff)}, "points": deepcopy(self.cutoff)}

    def parameters_list(self, target, key):
        self.fail("parameters.list", key)
        return {"parameters": self.parameters}

    def catalog_get(self, target, key):
        self.fail("devices.catalog")
        return {"devices": self.catalog}

    async def read(self, method, params, timeout_ms=5000):
        target = params.get("target", {})
        key = BACK.get(target.get("id", "")) or BACK.get((target.get("track") or {}).get("id", ""))
        reads = {
            "tracks.get": self.tracks_get,
            "devices.list": self.devices_list,
            "devices.sidechain.get": self.sidechain_get,
            "devices.get": self.devices_get,
            "automation.lanes.list": self.lanes_list,
            "parameters.list": self.parameters_list,
            "devices.catalog": self.catalog_get,
            "tracks.routing.get": lambda *_: {"output": {"entry": {"kind": "none"}, "name": "Master"}},
            "modulators.list": lambda *_: {"modulators": []},
        }
        if method == "automation.points.get" and target.get("owner", {}).get("kind") != "transport":
            return self.points_get(target, key)
        out = reads[method](target, key) if method in reads else await super().read(method, params, timeout_ms)
        return self.patch[method](out) if method in self.patch else out


def mixed(host=None, **args):
    host = host or MixHost()
    return host, asyncio.run(view.handle(host, {"level": 3, "originBeat": 4, **args}, 5000))


def test_a_long_timeout_reaches_each_child_read_only_up_to_its_own_ceiling():
    asked = set()

    class Strict(MixHost):
        async def read(self, method, params, timeout_ms=5000):
            asked.add(method)
            assert timeout_ms <= TOOLS[method].max_timeout_ms, method
            return await super().read(method, params, timeout_ms)

    out = asyncio.run(view.handle(Strict(), {"level": 3, "originBeat": 4}, 60000))
    assert {"project.key.get", "devices.get"} <= asked
    assert out["mix"]


def mix_of(out, name):
    return next(m for m in out["mix"] if m["track"] == name)


def diff3(intent, host=None, **args):
    return run({"intent": 1, **intent}, host or MixHost(), **args)


# --- the view --------------------------------------------------------------------------------------------------


def test_level_three_reads_the_mix_of_every_track_with_refs():
    _, out = mixed()
    assert [m["track"] for m in out["mix"]] == ["Band", "Pad", "Bass", "Drums", "Lead", "Keys", "FX"]
    pad = mix_of(out, "Pad")
    assert pad["volume"]["display"] == "-3.0 dB"
    assert (pad["volume"]["db"], pad["pan"]["position"], pad["mute"], pad["solo"], pad["sends"]) == (
        -3.0,
        0.0,
        False,
        False,
        [],
    )
    assert [(d["name"], d["index"], d["bypass"]) for d in pad["devices"]] == [
        ("Polysynth", 0, False),
        ("Compressor+", 1, False),
    ]
    compressor = pad["devices"][1]
    assert compressor["sidechains"][0]["source"]["track"]["name"] == "Drums"
    assert compressor["sidechains"][0]["writable"] is True
    assert mix_of(out, "Keys")["mute"] is True
    assert mix_of(out, "Bass")["devices"] == []


def test_the_automation_shape_is_per_section_in_the_intents_words():
    _, out = mixed()
    lane = next(lane for lane in mix_of(out, "Lead")["automation"] if lane["name"] == "Cutoff")
    assert lane["count"] == 2
    rows = {r["section"]: r for r in lane["sections"]}
    pre = rows["pre"]
    assert (pre["startBar"], pre["bars"], pre["direction"], pre["start"], pre["end"], pre["min"], pre["max"]) == (
        5.0,
        4.0,
        "rise",
        0.3,
        0.85,
        0.3,
        0.85,
    )
    assert rows["verse"]["direction"] == "flat"
    assert mix_of(out, "Pad")["automation"] == []


@pytest.mark.usefixtures("music21")
def test_an_unmapped_lane_and_a_cut_lane_are_unknown_with_their_reason_never_a_shape():
    host = MixHost()
    host.cutoff = [point(20 + i, 0.3) for i in range(3)]
    host.cutoff_count = 99
    _, out = mixed(host)
    lanes = {lane["name"]: lane for lane in mix_of(out, "Lead")["automation"]}
    assert lanes["Nested"]["unknown"] == "chain"
    assert lanes["Cutoff"]["unknown"] == "truncated"
    assert "sections" not in lanes["Cutoff"]
    assert out["source"]["complete"] is False
    assert {(u["element"], u["reason"]) for u in out["source"]["unknown"]} == {
        ("automation", "chain"),
        ("automation", "truncated"),
    }


def test_a_lane_that_maps_to_no_ref_and_one_that_vanished_between_reads_are_unknown():
    host = MixHost()
    host.extra_lanes = [
        {
            "target": host.parameter("l", 0, "Polymer", "GONE", "Gone"),
            "name": "Gone",
            "count": 1,
            "pointsHash": "x",
            "automationClips": 0,
        }
    ]
    _, out = mixed(host)
    gone = next(lane for lane in mix_of(out, "Lead")["automation"] if lane["name"] == "Gone")
    assert gone["unknown"] == "gone"  # the failed read's own message


def test_reads_that_fail_leave_their_element_unknown_and_the_source_incomplete():
    host = MixHost()
    host.fails_on[("devices.get", "p", 1)] = bridge_error("native_unavailable", "x", "update")
    host.fails_on[("devices.sidechain.get", "l", 0)] = bridge_error("native_unavailable", "x", "update")
    host.fails_on[("devices.list", "d")] = bridge_error("native_unavailable", "x", "update")
    host.fails_on[("automation.lanes.list", "l")] = bridge_error("native_unavailable", "x", "update")
    _, out = mixed(host)
    assert mix_of(out, "Pad")["devices"][1]["bypass"] == {"unknown": "native_unavailable"}
    assert mix_of(out, "Lead")["devices"][0]["sidechains"] == {"unknown": "native_unavailable"}
    assert mix_of(out, "Drums")["devices"] == {"unknown": "native_unavailable"}
    assert mix_of(out, "Lead")["automation"] == {"unknown": "native_unavailable"}
    assert out["source"]["complete"] is False
    assert {u["element"] for u in out["source"]["unknown"] if u.get("track") in {"Pad", "Lead", "Drums"}} == {
        "deviceBypass",
        "sidechain",
        "devices",
        "drums",  # the same failing devices.list of Drums, as the acquisition reads it
        "automation",
    }


def test_bypass_is_read_and_the_tracks_filter_narrows_the_mix_and_the_reads_are_counted():
    host = MixHost()
    host.off.add(("l", 1))
    _, out = mixed(host, tracks=["Lead"])
    assert [m["track"] for m in out["mix"]] == ["Lead"]
    assert [d["bypass"] for d in out["mix"][0]["devices"]] == [False, True]
    by_method = out["source"]["reads"]["byMethod"]
    assert by_method["devices.get"] == 5
    assert by_method["tracks.get"] == 7


def test_devices_list_enabled_avoids_devices_get_and_falls_back_only_when_omitted():
    class EnabledHost(MixHost):
        def __init__(self, omit=()):
            super().__init__()
            self.omit = set(omit)

        def devices_list(self, target, key):
            listed = super().devices_list(target, key)
            for i, row in enumerate(listed["devices"]):
                if (key, i) not in self.omit:
                    row["enabled"] = (key, i) not in self.off
            return listed

    host = EnabledHost()
    host.off.add(("l", 1))
    _, out = mixed(host, tracks=["Lead", "Pad"])
    assert [d["bypass"] for d in mix_of(out, "Lead")["devices"]] == [False, True]
    assert [d["bypass"] for d in mix_of(out, "Pad")["devices"]] == [False, False]
    assert "devices.get" not in out["source"]["reads"]["byMethod"]
    assert "devices.get" not in host.calls

    partial = EnabledHost(omit={("p", 0)})
    partial.off.add(("p", 0))
    partial.off.add(("l", 1))
    _, out_partial = mixed(partial, tracks=["Lead", "Pad"])
    assert [d["bypass"] for d in mix_of(out_partial, "Pad")["devices"]] == [True, False]
    assert [d["bypass"] for d in mix_of(out_partial, "Lead")["devices"]] == [False, True]
    assert out_partial["source"]["reads"]["byMethod"]["devices.get"] == 1


def test_levels_below_three_read_no_mix():
    host = MixHost()
    out = asyncio.run(view.handle(host, {"level": 2, "originBeat": 4}, 5000))
    assert "mix" not in out
    assert "tracks.get" not in host.calls
    assert "devices.get" not in host.calls


def test_the_text_view_lists_the_mix_with_bypass_sidechain_and_automation():
    host = MixHost()
    host.off.add(("l", 1))
    host.fails_on[("devices.get", "p", 0)] = bridge_error("native_unavailable", "x")
    host.fails_on[("devices.sidechain.get", "l", 0)] = bridge_error("native_unavailable", "x")
    host.fails_on[("devices.list", "d")] = bridge_error("native_unavailable", "x")
    _, out = mixed(host)
    text = render(out)
    assert "# L3  track" in text
    lines = {line.split("  ")[0]: line for line in text.splitlines() if "  vol " in line}
    assert "Polysynth[bypass ?] > Compressor+[sidechain: Drums]" in lines["Pad"]
    assert "Polymer[sidechain ?] > Delay+[bypassed]" in lines["Lead"]
    assert "Cutoff" in lines["Lead"]
    assert "pre:rise 0.3-0.85" in lines["Lead"]
    assert "Nested ? (chain)" in lines["Lead"]
    assert "devices ? (native_unavailable)" in lines["Drums"]
    assert "Keys[muted]" in lines["Keys[muted]"]
    host.fails_on[("automation.lanes.list", "p")] = bridge_error("native_unavailable", "x")
    assert "automation ? (native_unavailable)" in render(mixed(host)[1])


def test_the_view_is_deterministic():
    first = mixed()[1]
    assert view.canonical(mixed(MixHost(shuffle=3))[1]) == view.canonical(first)


# --- the intent lock -------------------------------------------------------------------------------------------


def test_format_intent_locks_devices_the_sidechain_and_the_automation_shape():
    _, doc = locked(3, MixHost())
    assert doc["mix"]["Pad"] == {
        "volume": {"db": -3.0},
        "pan": 0.0,
        "devices": [{"name": "Polysynth"}, {"name": "Compressor+"}],
        "sidechain": {"device": "Compressor+", "from": "Drums"},
    }
    lead = doc["mix"]["Lead"]
    assert lead["devices"] == [{"name": "Polymer"}, {"name": "Delay+"}]
    assert {
        "parameter": {"device": "Polymer", "name": "Cutoff"},
        "bars": "5-8",
        "direction": "rise",
        "range": [0.3, 0.85],
    } in lead["automation"]
    assert all(a["bars"] in {"1-4", "5-8"} for a in lead["automation"])
    assert doc["mix"]["Bass"] == {"volume": {"db": -3.0}, "pan": 0.0}
    validate_call("song.diff", {"intent": doc})


def test_the_lock_leaves_out_what_is_unknown_or_ambiguous_and_names_duplicate_devices_by_position():
    host = MixHost()
    host.chains["l"] = ["Polymer", "Polymer"]
    host.fails_on[("devices.list", "d")] = bridge_error("native_unavailable", "x")
    host.fails_on[("devices.sidechain.get", "p", 1)] = bridge_error("native_unavailable", "x")
    host.fails_on[("automation.lanes.list", "p")] = bridge_error("native_unavailable", "x")
    _, doc = locked(3, host)
    assert "devices" not in doc["mix"]["Drums"]
    assert "sidechain" not in doc["mix"]["Pad"]
    assert "automation" not in doc["mix"]["Pad"]
    assert doc["mix"]["Lead"]["automation"][0]["parameter"]["device"] == 0


def test_the_lock_omits_a_sidechain_without_a_track_source_and_an_unreadable_lane():
    host = MixHost()
    host.sidechain = {}
    host.cutoff_count = 99
    _, doc = locked(3, host)
    assert "sidechain" not in doc["mix"]["Pad"]
    assert "automation" not in doc["mix"]["Lead"]


def test_the_locked_state_diffs_to_nothing_at_level_three():
    host = MixHost()
    _, doc = locked(3, host)
    result = run(doc, MixHost())
    assert result["findings"] == []
    assert result["summary"]["total"] == 0
    assert "lookups" not in result


# --- the diff: devices -----------------------------------------------------------------------------------------


def test_devices_are_an_ordered_subsequence_and_extra_devices_are_allowed():
    assert diff3({"mix": {"Pad": {"devices": [{"name": "Compressor+"}]}}})["findings"] == []
    assert diff3({"mix": {"Lead": {"devices": [{"name": "Polymer"}, {"name": "Delay+"}]}}})["findings"] == []


def test_a_missing_device_is_inserted_after_the_one_before_it_through_the_catalog():
    result = diff3({"mix": {"Pad": {"devices": [{"name": "Polysynth"}, {"name": "Delay+"}], "source": "plan"}}})
    found = only(result, "L3.Pad.devices[1]")
    assert (found["kind"], found["expected"], found["source"]) == ("missing", {"name": "Delay+", "position": 1}, "plan")
    (call,) = found["suggestion"]["calls"]
    assert call["method"] == "devices.insert"
    assert call["params"]["position"]["after"]["name"] == "Polysynth"
    assert call["params"]["insert"] == {"kind": "file", "path": "/factory/Delay+.bwdevice"}
    valid(found)
    assert result["lookups"] == [{"method": "devices.catalog", "for": "catalog:Delay+"}]


def test_the_first_expected_device_goes_to_the_start():
    found = only(diff3({"mix": {"Pad": {"devices": [{"name": "Delay+"}, {"name": "Polysynth"}]}}}), "L3.Pad.devices[0]")
    assert found["suggestion"]["calls"][0]["params"]["position"] == "start"


@pytest.mark.parametrize(
    ("catalog", "note"),
    [
        ([], "lists 0 installed devices named 'Delay+'"),
        (
            [
                {"name": "Delay+", "insert": {"kind": "file", "path": "/a"}},
                {"name": "Delay+", "insert": {"kind": "vst3", "id": "a" * 32}},
            ],
            "lists 2 installed devices",
        ),
        ("fail", "devices.catalog could not be read: native_unavailable"),
    ],
)
def test_an_insert_is_withheld_when_the_catalog_does_not_name_one_device(catalog, note):
    host = MixHost()
    if catalog == "fail":
        host.fails_on[("devices.catalog",)] = bridge_error("native_unavailable", "x")
    else:
        host.catalog = catalog
    found = only(diff3({"mix": {"Pad": {"devices": [{"name": "Delay+"}]}}}, host), "L3.Pad.devices[0]")
    assert found["suggestion"] is None
    assert note in found["suggestionNote"]


def test_an_insert_is_withheld_after_a_device_that_is_missing_too_or_in_a_full_window():
    result = diff3({"mix": {"Pad": {"devices": [{"name": "Polysynth"}, {"name": "A+"}, {"name": "B+"}]}}})
    assert only(result, "L3.Pad.devices[2]")["suggestionNote"].startswith("the device before it")
    host = MixHost()
    host.chains["p"] = [f"Fx{i}" for i in range(16)]
    full = only(diff3({"mix": {"Pad": {"devices": [{"name": "Delay+"}]}}}, host), "L3.Pad.devices[0]")
    assert "window is full" in full["suggestionNote"]


def test_a_device_in_the_wrong_order_is_different_without_a_suggestion():
    found = only(
        diff3({"mix": {"Pad": {"devices": [{"name": "Compressor+"}, {"name": "Polysynth"}]}}}), "L3.Pad.devices[1]"
    )
    assert found["kind"] == "different"
    assert found["suggestion"] is None
    assert "devices.move" in found["suggestionNote"]


def test_an_unreadable_chain_is_unknown():
    host = MixHost()
    host.fails_on[("devices.list", "p")] = bridge_error("native_unavailable", "x")
    result = diff3(
        {"mix": {"Pad": {"devices": [{"name": "Polysynth"}], "sidechain": {"device": "Compressor+", "from": "Drums"}}}},
        host,
    )
    assert {(f["id"], f["kind"], f["suggestion"]) for f in result["findings"]} == {
        ("L3.Pad.devices", "unknown", None),
        ("L3.Pad.sidechain", "unknown", None),
    }
    assert result["summary"]["unknown"] == 2


# --- the diff: sidechain ---------------------------------------------------------------------------------------


def sidechain(name="Pad", device="Compressor+", source="Drums"):
    return {"mix": {name: {"sidechain": {"device": device, "from": source}}}}


def test_a_sidechain_fed_by_the_named_track_passes():
    assert diff3(sidechain())["findings"] == []


def test_a_sidechain_from_another_track_is_different_and_set_with_expect():
    found = only(diff3(sidechain(source="Bass")), "L3.Pad.sidechain")
    assert found["kind"] == "different"
    assert found["actual"] == [{"device": 1, "sources": ["Drums"]}]
    (call,) = found["suggestion"]["calls"]
    assert call["method"] == "devices.sidechain.set"
    assert call["params"]["source"] == {"kind": "post_fader", "track": track_ref(IDS["b"], "Bass")}
    assert call["params"]["expect"]["source"]["track"]["name"] == "Drums"
    valid(found)


def test_an_unset_sidechain_is_missing_and_takes_a_track_kind_the_component_accepts():
    host = MixHost()
    host.sidechain = {}
    found = only(diff3(sidechain(), host), "L3.Pad.sidechain")
    assert found["kind"] == "missing"
    call = found["suggestion"]["calls"][0]
    assert call["params"]["source"]["kind"] == "post_fader"
    assert call["params"]["expect"] == {"source": {"kind": "none"}}  # the write checks it is still unset


def edit_component(**fields):
    def patch(out):
        out["components"] and out["components"][0].update(fields)
        return out

    return patch


def test_the_sidechain_suggestion_is_withheld_when_it_cannot_take_effect():
    host = MixHost()
    host.patch["devices.sidechain.get"] = edit_component(writable=False)
    assert "cannot be set" in only(diff3(sidechain(source="Bass"), host), "L3.Pad.sidechain")["suggestionNote"]
    own = only(diff3(sidechain(source="Pad"), MixHost()), "L3.Pad.sidechain")
    assert own["suggestionNote"] == "a track cannot feed its own sidechain"
    kinds = MixHost()
    kinds.patch["devices.sidechain.get"] = edit_component(kinds=["none"])
    assert "cannot be set" in only(diff3(sidechain(source="Bass"), kinds), "L3.Pad.sidechain")["suggestionNote"]


def test_a_sidechain_with_two_candidates_is_not_guessed():
    host = MixHost()
    host.chains["p"] = ["Compressor+", "Compressor+"]
    host.sidechain = {}
    found = only(diff3(sidechain(), host), "L3.Pad.sidechain")
    assert found["kind"] == "missing"
    assert "more than one sidechain component" in found["suggestionNote"]


def test_a_sidechain_on_a_device_the_track_lacks_is_missing_and_unreadable_components_are_unknown():
    missing = only(diff3(sidechain(device="Nope+")), "L3.Pad.sidechain")
    assert (missing["kind"], missing["actual"]) == ("missing", ["Polysynth", "Compressor+"])
    host = MixHost()
    host.fails_on[("devices.sidechain.get", "p", 1)] = bridge_error("native_unavailable", "x")
    unknown = only(diff3(sidechain(), host), "L3.Pad.sidechain")
    assert (unknown["kind"], unknown["reason"], unknown["suggestion"]) == ("unknown", "native_unavailable", None)


def test_the_feeder_is_resolved_over_every_track_whatever_the_call_narrows_to():
    twice = MixHost()
    twice.rows.append({"ref": track_ref("00000000-0000-0000-0000-0000000000d2", "Drums"), "type": "Instrument"})
    both = only(diff3(sidechain(), twice, tracks=["Pad"]), "L0.track.Drums")
    assert both["kind"] == "ambiguous"
    assert len(both["candidates"]) == 2
    assert [f["id"] for f in diff3(sidechain(), twice, tracks=["Pad"])["findings"]] == ["L0.track.Drums"]
    assert only(diff3(sidechain(source="Ghost"), tracks=["Pad"]), "L0.track.Ghost")["kind"] == "missing"


def test_an_unreadable_candidate_that_may_be_the_fed_one_makes_the_sidechain_unknown():
    host = MixHost()
    host.chains["p"] = ["Compressor+", "Compressor+"]
    host.sidechain = {}
    host.fails_on[("devices.sidechain.get", "p", 1)] = bridge_error("native_unavailable", "x")
    found = only(diff3(sidechain(), host), "L3.Pad.sidechain")
    assert (found["kind"], found["reason"], found["suggestion"]) == ("unknown", "native_unavailable", None)


def test_a_repeated_device_that_is_missing_is_missing_not_reordered():
    host = MixHost()
    host.chains["p"] = ["EQ+"]
    found = only(diff3({"mix": {"Pad": {"devices": [{"name": "EQ+"}, {"name": "EQ+"}]}}}, host), "L3.Pad.devices[1]")
    assert found["kind"] == "missing"


def test_an_unknown_or_shared_source_track_is_reported_once_and_not_compared():
    result = diff3(sidechain(source="Ghost"))
    assert ids(result) == ["L0.track.Ghost"]
    assert result["findings"][0]["kind"] == "missing"


# --- the diff: automation --------------------------------------------------------------------------------------


def automation(**fields):
    entry = {"parameter": {"device": "Polymer", "name": "Cutoff"}, "bars": "5-8", **fields}
    return {"mix": {"Lead": {"automation": [entry]}}}


KEY = "L3.Lead.automation.Polymer.Cutoff.5-8"


def test_a_lane_that_moves_as_the_intent_says_passes_and_existence_alone_is_enough():
    assert diff3(automation(direction="rise", range=[0.3, 0.85]))["findings"] == []
    assert diff3(automation())["findings"] == []
    assert diff3(automation(direction="rise", range=[0.3, 0.85]), levels=[3])["findings"] == []
    assert (
        diff3({"mix": {"Lead": {"automation": [{"parameter": {"device": 0, "id": CUTOFF}, "bars": "5-8"}]}}})[
            "findings"
        ]
        == []
    )


def test_the_range_and_the_direction_are_compared_within_the_documents_parameter_tolerance():
    close = automation(direction="rise", range=[0.31, 0.84]) | {"tolerance": {"parameter": 0.02}}
    assert diff3(close)["findings"] == []
    off = only(diff3(automation(direction="fall", range=[0.2, 0.9])), KEY)
    assert (off["kind"], off["rule"]) == ("different", ["direction", "range"])
    assert (off["actual"]["start"], off["actual"]["end"], off["actual"]["direction"]) == (0.3, 0.85, "up")
    flat = diff3(automation(direction="flat") | {"tolerance": {"parameter": 0.6}})
    assert flat["findings"] == []


def test_a_different_lane_is_rewritten_over_the_bars_with_the_points_of_the_range_and_the_hash():
    found = only(diff3(automation(direction="fall", range=[0.2, 0.9])), KEY)
    (call,) = found["suggestion"]["calls"]
    params = call["params"]
    assert call["method"] == "automation.points.set"
    assert params["target"]["id"] == CUTOFF
    assert [(p["beat"], p["value"]) for p in params["points"]] == [(20.0, 0.9), (36.0 - 1 / 1048576, 0.2)]
    assert params["range"] == {"start": 20.0, "end": 36.0 - 1 / 1048576}
    assert params["expect"]["pointsHash"] == MixHost.hash(MixHost().cutoff)
    assert found["suggestion"]["affects"] == ["bars 5-8"]
    assert "outside bars 5-8 stay" in found["suggestion"]["cost"]
    valid(found)


def test_no_range_or_a_flat_direction_over_a_range_gives_no_values_to_write():
    assert "no values" in only(diff3(automation(direction="fall")), KEY)["suggestionNote"]
    bad = only(diff3(automation(direction="flat", range=[0.2, 0.9])), KEY)
    assert bad["suggestion"] is None
    flat = only(diff3(automation(direction="flat", range=[0.5, 0.5])), KEY)
    assert [p["value"] for p in flat["suggestion"]["calls"][0]["params"]["points"]] == [0.5, 0.5]


def test_a_lane_with_automation_clips_gets_no_suggestion():
    host = MixHost()
    host.cutoff_clips = 1
    found = only(diff3(automation(direction="fall", range=[0.2, 0.9]), host), KEY)
    assert "automation clips" in found["suggestionNote"]
    assert found["suggestion"] is None


def test_a_lane_that_is_absent_is_missing_and_its_parameter_ref_comes_from_parameters_list():
    result = diff3(
        {
            "mix": {
                "Lead": {
                    "automation": [
                        {"parameter": {"device": "Polymer", "name": "Resonance"}, "bars": "1-4", "range": [0.1, 0.4]}
                    ]
                }
            }
        }
    )
    found = only(result, "L3.Lead.automation.Polymer.Resonance.1-4")
    assert found["kind"] == "missing"
    (call,) = found["suggestion"]["calls"]
    assert call["params"]["target"]["id"] == "RES"
    assert "expect" not in call["params"]
    assert call["params"]["range"]["start"] == 4.0
    valid(found)
    assert result["lookups"][0]["method"] == "parameters.list"


@pytest.mark.parametrize(
    ("rows", "note"),
    [([], "names 0 parameters"), ("fail", "parameters.list could not be read: native_unavailable")],
)
def test_a_missing_lane_is_withheld_when_the_parameter_is_not_one_row_of_the_device(rows, note):
    host = MixHost()
    if rows == "fail":
        host.fails_on[("parameters.list", "l")] = bridge_error("native_unavailable", "x")
    else:
        host.parameters = rows
    intent = {
        "mix": {
            "Lead": {
                "automation": [{"parameter": {"device": "Polymer", "id": "RES"}, "bars": "1-4", "range": [0.1, 0.4]}]
            }
        }
    }
    found = only(diff3(intent, host), "L3.Lead.automation.Polymer.RES.1-4")
    assert found["suggestion"] is None
    assert note in found["suggestionNote"]


def test_a_lane_without_points_is_missing_and_a_lane_that_could_not_be_read_is_unknown():
    host = MixHost()
    host.cutoff = []
    assert only(diff3(automation(range=[0.3, 0.85]), host), KEY)["kind"] == "missing"
    unreadable = MixHost()
    unreadable.cutoff_count = 99
    found = only(diff3(automation(range=[0.3, 0.85]), unreadable), KEY)
    assert (found["kind"], found["reason"], found["suggestion"]) == ("unknown", "truncated", None)
    nested = diff3(
        {"mix": {"Lead": {"automation": [{"parameter": {"device": "Polymer", "name": "Nested"}, "bars": "5-8"}]}}}
    )
    assert nested["findings"][0]["kind"] == "missing"  # a lane without a parameter ref has no device owner to match


def test_a_device_that_is_not_there_or_named_twice_is_missing_or_ambiguous():
    absent = diff3({"mix": {"Lead": {"automation": [{"parameter": {"device": "Nope", "name": "X"}, "bars": "5"}]}}})
    assert (absent["findings"][0]["kind"], absent["findings"][0]["actual"]) == ("missing", ["Polymer", "Delay+"])
    host = MixHost()
    host.chains["l"] = ["Polymer", "Polymer"]
    twice = diff3(
        {"mix": {"Lead": {"automation": [{"parameter": {"device": "Polymer", "name": "Cutoff"}, "bars": "5"}]}}}, host
    )
    found = twice["findings"][0]
    assert (found["kind"], len(found["candidates"])) == ("ambiguous", 2)
    by_position = diff3(
        {"mix": {"Lead": {"automation": [{"parameter": {"device": 1, "name": "Cutoff"}, "bars": "5"}]}}}, host
    )
    assert by_position["findings"][0]["kind"] == "missing"  # position 1 is the second Polymer: it has no Cutoff lane


def test_an_unreadable_chain_or_lane_list_makes_the_automation_unknown():
    host = MixHost()
    host.fails_on[("automation.lanes.list", "l")] = bridge_error("native_unavailable", "x")
    assert diff3(automation(range=[0.3, 0.85]), host)["findings"][0]["kind"] == "unknown"
    chain = MixHost()
    chain.fails_on[("devices.list", "l")] = bridge_error("native_unavailable", "x")
    assert diff3(automation(range=[0.3, 0.85]), chain)["findings"][0]["kind"] == "unknown"


def test_the_bars_and_tracks_of_the_call_narrow_the_mix_findings():
    intent = {
        "mix": {
            "Lead": {
                "automation": [
                    {"parameter": {"device": "Polymer", "name": "Cutoff"}, "bars": "5-8", "direction": "fall"}
                ]
            },
            "Pad": {"devices": [{"name": "Nope"}]},
        }
    }
    assert ids(diff3(intent)) == [KEY, "L3.Pad.devices[0]"]
    assert ids(diff3(intent, bars="1-4")) == ["L3.Pad.devices[0]"]
    assert ids(diff3(intent, tracks=["Lead"])) == [KEY]


def test_an_unknown_mix_track_is_missing_once():
    result = diff3({"mix": {"Ghost": {"devices": [{"name": "X"}]}}})
    assert [(f["id"], f["kind"]) for f in result["findings"]] == [("L0.track.Ghost", "missing")]


# --- the handler -----------------------------------------------------------------------------------------------


def test_the_view_is_read_at_level_three_when_the_intent_has_a_mix():
    song = {"intent": 1, "mix": {}}
    assert diff_handler.view_args(song, {}, [0, 1, 2, 3])["level"] == 3
    assert diff_handler.view_args(song, {}, [0, 1, 2])["level"] == 0


def test_a_diff_without_a_mix_reads_no_mixer():
    host = MixHost()
    run({"intent": 1, "song": {"bpm": 150}}, host)
    assert "tracks.get" not in host.calls
    assert "devices.get" not in host.calls


def apply_points(host, params):
    """automation.points.set as the host does it: the points in range become the listed ones, the rest stay."""
    start, end = params["range"]["start"], params["range"]["end"]
    kept = [p for p in host.cutoff if not start <= p["beat"] <= end]
    written = [point(p["beat"], p["value"], p.get("interpolation", "linear")) for p in params["points"]]
    host.cutoff = sorted(kept + written, key=lambda p: p["beat"])


def test_a_range_next_to_an_existing_point_is_met_once_the_suggestion_is_applied():
    host = MixHost()  # the lane keeps its point at beat 36, the first of bar 9
    intent = automation(direction="fall", range=[0.1, 0.4])
    found = only(diff3(intent, host), KEY)
    points = found["suggestion"]["calls"][0]["params"]["points"]
    assert points[-1]["interpolation"] == "hold"  # the written segment ends inside the bars, not at the next point
    apply_points(host, found["suggestion"]["calls"][0]["params"])
    assert (36, 0.85) in [(p["beat"], p["value"]) for p in host.cutoff]
    assert diff3(intent, host)["findings"] == []


def test_a_whole_loop_the_intent_is_applied_as_suggested_and_the_rediff_is_clean():
    host = MixHost()
    _, doc = locked(3, MixHost())
    doc["mix"]["Lead"]["automation"] = [
        {"parameter": {"device": "Polymer", "name": "Cutoff"}, "bars": "5-8", "direction": "fall", "range": [0.2, 0.9]}
    ]
    doc["mix"]["Pad"]["sidechain"]["from"] = "Bass"
    first = run(doc, host)
    assert {f["id"] for f in first["findings"]} == {KEY, "L3.Pad.sidechain"}
    for found in first["findings"]:
        for call in found["suggestion"]["calls"]:
            params = call["params"]
            if call["method"] == "devices.sidechain.set":
                host.sidechain["p"] = "b"
            else:
                apply_points(host, params)
                assert params["expect"]["pointsHash"]
    assert run(doc, host)["findings"] == []


def test_registry_accepts_level_three_and_the_help_names_the_mix():
    assert validate_call("song.view", {"level": 3})[0] == {"level": 3}
    assert validate_call("song.diff", {"intent": {"intent": 1}, "levels": [3]})[0]["levels"] == [3]
    assert "mix" in song_intent.render(seen(MixHost(), 3)[1])
    assert mix.DIRECTIONS["up"] == "rise"


def test_a_sidechain_source_without_a_track_is_named_by_the_chooser():
    host = MixHost()
    host.patch["devices.sidechain.get"] = edit_component(source={"kind": "all_ins"}, sourceName="All ins")
    _, out = mixed(host)
    assert "Compressor+[sidechain: All ins]" in render(out)
    found = only(diff3(sidechain(), host), "L3.Pad.sidechain")
    assert found["actual"] == [{"device": 1, "sources": ["All ins"]}]
    assert "sidechain" not in song_intent.export(out)["mix"]["Pad"]


class RichMixHost(MixHost):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.sends_by_key = {
            "l": [
                {
                    "ref": {"kind": "send", "track": self.tref("l"), "index": 0, "name": "A-Reverb"},
                    "value": {"value": 0.5, "display": "-12.0 dB"},
                    "enabled": True,
                    "preFader": False,
                    "effectTrack": self.tref("f"),
                }
            ]
        }
        self.volumes_by_key = {}
        self.pans_by_key = {}
        self.track_lane_points = {}
        self.sidechains_by_device = {}

    def tracks_get(self, target, key):
        base = super().tracks_get(target, key)
        if key in self.volumes_by_key:
            base["volume"] = {**base["volume"], **self.volumes_by_key[key]}
        if key in self.pans_by_key:
            base["pan"] = {**base["pan"], **self.pans_by_key[key]}
        if key in self.sends_by_key:
            base["sends"] = deepcopy(self.sends_by_key[key])
        return base

    def sidechain_get(self, target, key):
        device_name = self.chains[key][target["index"]]
        if (key, device_name) in self.sidechains_by_device:
            feeder = self.sidechains_by_device[(key, device_name)]
            source = {"kind": "post_fader", "track": self.tref(feeder)} if feeder else {"kind": "none"}
            return {
                "components": [
                    {
                        "ref": {"kind": "sidechain", "device": target, "index": 0, "id": "SC"},
                        "label": "Sidechain",
                        "kind": "audio",
                        "kinds": ["none", "pre_fader", "post_fader"],
                        "writable": True,
                        "source": source,
                    }
                ]
            }
        return super().sidechain_get(target, key)

    def lanes_of(self, key):
        lanes = super().lanes_of(key)
        for lane_key, (target, name, pts) in self.track_lane_points.items():
            if lane_key[0] == key:
                lanes.append(
                    {
                        "target": target,
                        "name": name,
                        "count": len(pts),
                        "pointsHash": self.hash(pts),
                        "automationClips": 0,
                    }
                )
        return lanes

    def points_get(self, target, key):
        owner = target.get("owner") or {}
        track_id = owner.get("id") if owner.get("kind") == "track" else (owner.get("track") or {}).get("id")
        resolved = key or BACK.get(track_id or "")
        for (lane_key, pid), (_, _, pts) in self.track_lane_points.items():
            if lane_key == resolved and target["id"] == pid:
                return {"lane": {"pointsHash": self.hash(pts)}, "points": deepcopy(pts)}
        return super().points_get(target, key)


def test_volume_and_pan_comparisons_tolerances_and_validated_suggestions():
    host = RichMixHost()
    assert diff3({"mix": {"Pad": {"volume": {"db": -3.0}, "pan": 0.0}}}, host)["findings"] == []
    assert diff3({"mix": {"Pad": {"volume": "-3.0 dB"}}}, host)["findings"] == []
    assert diff3({"mix": {"Pad": {"volume": -3.0}}}, host)["findings"] == []
    assert diff3({"mix": {"Pad": {"volume": 0.7}}}, host)["findings"] == []
    assert diff3({"mix": {"Pad": {"volume": {"value": 0.7}}}}, host)["findings"] == []
    tol_ok = diff3(
        {"mix": {"Pad": {"volume": {"db": -3.4}, "pan": 0.04}}, "tolerance": {"levelDb": 0.5, "pan": 0.05}}, host
    )
    assert tol_ok["findings"] == []

    diff_res = diff3({"mix": {"Pad": {"volume": {"db": -6.0}, "pan": -0.5, "source": "mix"}}}, host)
    vol = only(diff_res, "L3.Pad.volume")
    assert (vol["kind"], vol["actual"], vol["source"]) == ("different", -3.0, "mix")
    assert vol["suggestion"]["calls"] == [
        {
            "method": "tracks.set",
            "params": {"target": host.tref("p"), "volume": {"display": "-6 dB"}, "expect": {"volume": 0.7}},
        }
    ]
    valid(vol)

    pan = only(diff_res, "L3.Pad.pan")
    assert (pan["kind"], pan["actual"]) == ("different", 0.0)
    assert pan["suggestion"]["calls"][0]["params"]["pan"] == 0.25
    valid(pan)

    norm_diff = only(diff3({"mix": {"Pad": {"volume": 0.5}}}, host), "L3.Pad.volume")
    assert norm_diff["suggestion"]["calls"][0]["params"]["volume"] == 0.5
    valid(norm_diff)


def test_volume_silent_and_unreadable_mixer_fields_fail_closed():
    host = RichMixHost()
    host.volumes_by_key["p"] = {"value": 0.0, "display": "-inf dB"}
    assert diff3({"mix": {"Pad": {"volume": "-inf dB"}}}, host)["findings"] == []
    loud_vs_silent = only(diff3({"mix": {"Pad": {"volume": {"db": -6.0}}}}, host), "L3.Pad.volume")
    assert loud_vs_silent["kind"] == "different"
    assert loud_vs_silent["actual"] == "-inf dB"
    valid(loud_vs_silent)

    silent_wanted = only(diff3({"mix": {"Lead": {"volume": "-inf dB"}}}, host), "L3.Lead.volume")
    assert silent_wanted["kind"] == "different"
    assert silent_wanted["suggestion"]["calls"][0]["params"]["volume"] == {"display": "-inf dB"}
    valid(silent_wanted)

    host.volumes_by_key["b"] = {"value": None, "display": None}
    host.pans_by_key["b"] = {"value": None, "display": None}
    unknowns = diff3({"mix": {"Bass": {"volume": {"db": -3.0}, "pan": 0.0}}}, host)
    assert {(f["id"], f["kind"]) for f in unknowns["findings"]} == {
        ("L3.Bass.volume", "unknown"),
        ("L3.Bass.pan", "unknown"),
    }


def test_sends_mapping_and_list_forms_diff_suggest_and_export_round_trip():
    host = RichMixHost()
    assert diff3({"mix": {"Lead": {"sends": {"A-Reverb": {"db": -12.0}}}}}, host)["findings"] == []
    assert diff3({"mix": {"Lead": {"sends": {"FX": -12.0}}}}, host)["findings"] == []
    assert (
        diff3({"mix": {"Lead": {"sends": [{"target": "FX", "level": 0.5, "enabled": True, "preFader": False}]}}}, host)[
            "findings"
        ]
        == []
    )

    changed = diff3(
        {"mix": {"Lead": {"sends": [{"name": "A-Reverb", "level": {"db": -6.0}, "enabled": False, "preFader": True}]}}},
        host,
    )
    found = only(changed, "L3.Lead.sends.A-Reverb")
    assert found["kind"] == "different"
    assert set(found["rule"]) == {"level", "enabled", "preFader"}
    (call,) = found["suggestion"]["calls"]
    assert call["method"] == "tracks.sends.set"
    assert call["params"]["value"] == {"display": "-6 dB"}
    assert call["params"]["enabled"] is False
    assert call["params"]["mode"] == "PRE"
    valid(found)

    missing = only(diff3({"mix": {"Lead": {"sends": {"Delay": {"db": -10.0}}}}}, host), "L3.Lead.sends.Delay")
    assert missing["kind"] == "missing"

    _, doc = locked(3, host)
    assert doc["mix"]["Lead"]["sends"] == [
        {"name": "A-Reverb", "level": {"db": -12.0}, "enabled": True, "preFader": False}
    ]
    assert run(doc, host)["findings"] == []


def test_multiple_sidechains_per_track_diff_and_export():
    host = RichMixHost()
    host.chains["p"] = ["Polysynth", "Compressor+", "Gate"]
    host.sidechains_by_device[("p", "Compressor+")] = "d"
    host.sidechains_by_device[("p", "Gate")] = "b"
    want = {
        "mix": {
            "Pad": {
                "sidechains": [
                    {"device": "Compressor+", "from": "Drums"},
                    {"device": "Gate", "from": "Bass"},
                ]
            }
        }
    }
    assert diff3(want, host)["findings"] == []

    wrong = deepcopy(want)
    wrong["mix"]["Pad"]["sidechains"][1]["from"] = "Lead"
    found = only(diff3(wrong, host), "L3.Pad.sidechains[1]")
    assert found["kind"] == "different"
    assert found["path"] == "mix.Pad.sidechains[1]"
    assert found["suggestion"]["calls"][0]["params"]["source"]["track"]["name"] == "Lead"
    valid(found)

    _, doc = locked(3, host)
    assert "sidechain" not in doc["mix"]["Pad"]
    assert doc["mix"]["Pad"]["sidechains"] == [
        {"device": "Compressor+", "from": "Drums"},
        {"device": "Gate", "from": "Bass"},
    ]
    assert run(doc, host)["findings"] == []


def test_track_owned_and_send_owned_automation_diff_suggest_and_export():
    host = RichMixHost()
    vol_target = {"kind": "parameter", "owner": host.tref("l"), "id": "volume"}
    send_target = {"kind": "parameter", "owner": host.sends_by_key["l"][0]["ref"], "id": "level"}
    host.track_lane_points[("l", "volume")] = (vol_target, "Volume", [point(20, 0.2), point(36, 0.8)])
    host.track_lane_points[("l", "level")] = (send_target, "A-Reverb", [point(20, 0.1), point(36, 0.6)])

    ok = {
        "mix": {
            "Lead": {
                "automation": [
                    {"parameter": {"id": "volume"}, "bars": "5-8", "direction": "rise", "range": [0.2, 0.8]},
                    {"parameter": {"name": "Volume"}, "bars": "5-8", "direction": "rise"},
                    {"parameter": {"send": "A-Reverb"}, "bars": "5-8", "direction": "rise", "range": [0.1, 0.6]},
                    {"parameter": {"send": 0, "id": "level"}, "bars": "5-8", "direction": "rise"},
                ]
            }
        }
    }
    assert diff3(ok, host)["findings"] == []

    missing_pan = diff3(
        {
            "mix": {
                "Lead": {
                    "automation": [
                        {"parameter": {"id": "pan"}, "bars": "5-8", "direction": "rise", "range": [0.2, 0.8]},
                        {"parameter": {"id": "midi/1/cc/74"}, "bars": "5-8", "direction": "rise", "range": [0.0, 1.0]},
                    ]
                }
            }
        },
        host,
    )
    assert "lookups" not in missing_pan
    pan_f = only(missing_pan, "L3.Lead.automation.track.pan.5-8")
    assert pan_f["kind"] == "missing"
    assert pan_f["suggestion"]["calls"][0]["params"]["target"]["id"] == "pan"
    valid(pan_f)
    midi_f = only(missing_pan, "L3.Lead.automation.track.midi/1/cc/74.5-8")
    assert midi_f["suggestion"]["calls"][0]["params"]["target"]["id"] == "midi/1/cc/74"
    valid(midi_f)

    host.fails_on[("devices.list", "l")] = bridge_error("native_unavailable", "x")
    assert (
        diff3(
            {"mix": {"Lead": {"automation": [{"parameter": {"id": "volume"}, "bars": "5-8", "direction": "rise"}]}}},
            host,
        )["findings"]
        == []
    )
    host.fails_on.clear()

    host.track_lane_points.pop(("l", "level"))
    missing_send_lane = only(
        diff3(
            {
                "mix": {
                    "Lead": {
                        "automation": [
                            {"parameter": {"send": "A-Reverb"}, "bars": "5-8", "direction": "rise", "range": [0.1, 0.5]}
                        ]
                    }
                }
            },
            host,
        ),
        "L3.Lead.automation.send.A-Reverb.level.5-8",
    )
    assert missing_send_lane["kind"] == "missing"
    assert missing_send_lane["suggestion"]["calls"][0]["params"]["target"]["owner"]["kind"] == "send"
    valid(missing_send_lane)

    host.track_lane_points[("l", "level")] = (send_target, "A-Reverb", [point(20, 0.1), point(36, 0.6)])
    _, doc = locked(3, host)
    params = [a["parameter"] for a in doc["mix"]["Lead"]["automation"]]
    assert {"id": "volume"} in params
    assert {"send": "A-Reverb", "id": "level"} in params
    assert run(doc, host)["findings"] == []


@pytest.mark.parametrize(
    "bad",
    [
        {"intent": 1, "mix": {"Pad": {"volume": {}}}},
        {"intent": 1, "mix": {"Pad": {"volume": {"db": -3, "value": 0.5}}}},
        {"intent": 1, "mix": {"Pad": {"pan": 1.5}}},
        {"intent": 1, "mix": {"Pad": {"sends": [{"name": "A", "target": "B", "level": -6}]}}},
        {"intent": 1, "mix": {"Pad": {"sends": [{"name": "A"}]}}},
        {"intent": 1, "mix": {"Pad": {"automation": [{"parameter": {}, "bars": "1-4"}]}}},
        {"intent": 1, "mix": {"Pad": {"automation": [{"parameter": {"device": 0, "send": 0}, "bars": "1-4"}]}}},
        {
            "intent": 1,
            "mix": {
                "Pad": {
                    "sidechain": {"device": "C", "from": "Drums"},
                    "sidechains": [{"device": "C", "from": "Drums"}],
                }
            },
        },
    ],
)
def test_expanded_mix_schema_rejects_invalid_inputs(bad):
    with pytest.raises(ValidationError):
        validate_call("song.diff", {"intent": bad})


def test_case_insensitive_db_disabled_send_unknown_fields_and_ambiguous_send_intent():
    assert validate_call("song.diff", {"intent": {"intent": 1, "mix": {"Pad": {"volume": "-6 db"}}}})[0]
    assert validate_call("song.diff", {"intent": {"intent": 1, "mix": {"Pad": {"volume": "-INF db"}}}})[0]
    assert diff_mix.parse_level("-6 db") == ("db", -6.0)
    assert diff_mix.parse_level("-INF db") == ("db", None)
    with pytest.raises(ValueError, match="invalid dB level"):
        diff_mix.parse_level("not-a-level")

    host = RichMixHost()
    host.sends_by_key["l"] = [
        {
            "ref": {"kind": "send", "track": host.tref("l"), "index": 0, "name": "A-Reverb"},
            "value": {"value": 0.5, "display": "-6.0 dB"},
            "enabled": False,
            "preFader": None,
            "effectTrack": host.tref("f"),
        }
    ]
    res = diff3(
        {
            "mix": {
                "Lead": {
                    "sends": [{"name": "A-Reverb", "level": "-12 db", "enabled": False, "preFader": True}],
                }
            }
        },
        host,
    )
    diff_f = only(res, "L3.Lead.sends.A-Reverb")
    assert diff_f["kind"] == "different"
    params = diff_f["suggestion"]["calls"][0]["params"]
    assert params["enabled"] is False
    assert params["expect"]["enabled"] is False
    valid(diff_f)
    unk_f = only(res, "L3.Lead.sends.A-Reverb.unknown")
    assert unk_f["kind"] == "unknown"
    assert unk_f["rule"] == ["preFader"]

    colliding = [
        {"name": "S1", "effectTrack": {"name": "Reverb"}, "value": 0.5, "display": "-6.0 dB"},
        {"name": "Reverb", "effectTrack": {"name": "Delay"}, "value": 0.4, "display": "-9.0 dB"},
    ]
    assert [row["name"] for row in song_intent.sends_intent(colliding)] == ["S1"]
    assert song_intent.send_ref({"name": "Reverb", "index": 1}, colliding) == 1
    assert song_intent.send_ref({"name": "S1", "index": 0}, colliding) == "S1"


def test_chain_device_automation_lane_is_not_misattributed_to_root_device():
    chain_points = [point(20, 0.2), point(36, 0.8)]

    class ChainMixHost(MixHost):
        def points_get(self, target, key):
            if target["id"] == "CONTENTS/FREQ":
                return {"lane": {"pointsHash": self.hash(chain_points)}, "points": deepcopy(chain_points)}
            return super().points_get(target, key)

    host = ChainMixHost()
    chain_owner = {
        "kind": "device",
        "chain": {"kind": "chain", "device": host.dref("l", 0), "index": 0, "name": "Layer 1"},
        "index": 0,
        "name": "EQ-2",
    }
    chain_ref = {"kind": "parameter", "owner": chain_owner, "id": "CONTENTS/FREQ", "name": "Freq"}
    host.extra_lanes = [
        {
            "target": chain_ref,
            "name": "Freq",
            "count": len(chain_points),
            "pointsHash": host.hash(chain_points),
            "automationClips": 0,
        }
    ]

    _, doc = locked(3, host)
    lead_auto = doc["mix"]["Lead"]["automation"]
    assert any(a["parameter"] == {"device": "Polymer", "name": "Cutoff"} for a in lead_auto)
    assert not any(a["parameter"].get("name") == "Freq" for a in lead_auto)

    res = diff3(
        {
            "mix": {
                "Lead": {
                    "automation": [
                        {
                            "parameter": {"device": "Polymer", "name": "Freq"},
                            "bars": "5-8",
                            "direction": "rise",
                            "range": [0.2, 0.8],
                        }
                    ]
                }
            }
        },
        host,
    )
    missing = only(res, "L3.Lead.automation.Polymer.Freq.5-8")
    assert missing["kind"] == "missing"


def test_unnamed_device_automation_lane_round_trips_through_intent_and_diff():
    class UnnamedLaneHost(MixHost):
        def lanes_of(self, key):
            lanes = super().lanes_of(key)
            if key == "l":
                lanes[0]["name"] = None
                lanes[0]["target"].pop("name", None)
            return lanes

    _, doc = locked(3, UnnamedLaneHost())
    lead_auto = doc["mix"]["Lead"]["automation"]
    assert any(a["parameter"] == {"device": "Polymer", "id": CUTOFF} for a in lead_auto)
    assert run(doc, UnnamedLaneHost())["findings"] == []

    by_id_in_name = {
        "mix": {
            "Lead": {
                "automation": [
                    {
                        "parameter": {"device": "Polymer", "name": CUTOFF},
                        "bars": "5-8",
                        "direction": "rise",
                        "range": [0.3, 0.85],
                    }
                ]
            }
        }
    }
    assert diff3(by_id_in_name, UnnamedLaneHost())["findings"] == []


def test_send_findings_preserves_integer_send_key_and_handler_catches_invalid_level():
    class SendHost(MixHost):
        def tracks_get(self, target, key):
            row = super().tracks_get(target, key)
            if key == "l":
                row["sends"] = [
                    {
                        "ref": {"kind": "send", "track": target, "index": 0, "name": "A-Reverb"},
                        "value": {"value": 0.5, "display": "-6.0 dB"},
                        "enabled": True,
                        "preFader": False,
                    }
                ]
            return row

    res = asyncio.run(
        diff_handler.handle(
            SendHost(),
            {
                "intent": {
                    "intent": 1,
                    "mix": {"Lead": {"sends": [{"name": 0, "level": {"db": -12.0}}, {"target": 0, "enabled": True}]}},
                }
            },
            5000,
        )
    )
    found = only(res, "L3.Lead.sends.0")
    assert found["kind"] == "different"
    assert found["actual"] == {"level": -6.0}

    with pytest.raises(BridgeError) as exc:
        asyncio.run(
            diff_handler.handle(
                SendHost(),
                {"intent": {"intent": 1, "mix": {"Lead": {"volume": "not-a-db"}}}},
                5000,
            )
        )
    assert exc.value.error["reason"] == "invalid_params"


def test_lane_of_prefers_exact_name_over_id_alias():
    lane_id_first = {
        "name": "Other",
        "target": {"owner": {"kind": "device", "index": 0}, "id": "CONTENTS/PID1", "name": "Other"},
    }
    lane_exact_second = {
        "name": "CONTENTS/PID1",
        "target": {"owner": {"kind": "device", "index": 0}, "id": "CONTENTS/PID2", "name": "CONTENTS/PID1"},
    }
    record = {"automation": [lane_id_first, lane_exact_second]}
    assert diff_mix.lane_of(record, {"index": 0}, {"name": "CONTENTS/PID1"}) is lane_exact_second
    assert diff_mix.lane_of(record, {"index": 0}, {"id": "CONTENTS/PID9"}) is None
