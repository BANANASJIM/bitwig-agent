from typing import Any

import pytest
from pydantic import ValidationError

from bitwig_agent.presets import search
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.base import TRACK
from bitwig_agent.protocol.launcher import SLOT_REF
from bitwig_agent.protocol.limits import DEFAULT_TIMEOUT_MS, LONG_DEFAULT_TIMEOUT_MS, LONG_TIMEOUT_MS
from bitwig_agent.protocol.messages import invalid_params_message
from bitwig_agent.protocol.positions import DEVICE_POSITION

UUID = "abcdef01-2345-6789-abcd-0123456789ab"
TRACK_REF: dict[str, Any] = {"kind": "track", "id": TRACK, "name": "Lead"}
DEVICE: dict[str, Any] = {"kind": "device", "track": TRACK_REF, "index": 1, "name": "Instrument Layer"}
CHAIN: dict[str, Any] = {"kind": "chain", "device": DEVICE, "id": UUID, "name": "Pad"}
CHAIN_DEVICE: dict[str, Any] = {"kind": "device", "chain": CHAIN, "index": 0, "name": "Polysynth"}
PAGE: dict[str, Any] = {"kind": "remotePage", "device": DEVICE, "index": 0, "name": "Main"}
FILE = {"kind": "file", "path": "/tmp/Poly Sketch.bwpreset"}


@pytest.mark.parametrize(
    ("kind", "fields"),
    [
        ("file", {"path": "relative.bwpreset"}),
        ("file", {"path": "/tmp/../preset.bwpreset"}),
        ("file", {"path": "/tmp//preset.bwpreset"}),
        ("file", {"path": "//tmp/preset.bwpreset"}),
        ("file", {"path": "/tmp/preset\u0085.bwpreset"}),
        ("file", {"path": "/tmp/preset.bwpreset", "id": "unexpected"}),
        ("clap", {"id": "has space"}),
        ("clap", {"id": "org.valid", "path": "/tmp/preset"}),
        ("clap", {"id": None}),
        ("vst2", {"id": "2147483648"}),
        ("vst2", {"id": "0001"}),
        ("vst3", {"id": "not-32-hex"}),
        ("bitwig", {"id": "missing-hyphens"}),
    ],
)
def test_insertion_rejects_ambiguous_or_malformed_identifiers(kind, fields):
    with pytest.raises(ValidationError):
        validate_call("devices.insert", {"to": TRACK_REF, "insert": {"kind": kind, **fields}})


def test_file_insertion_preserves_path_and_omits_id():
    args = {"to": CHAIN, "insert": FILE}
    params, _ = validate_call("devices.insert", args)
    assert params == args


def test_relative_preset_roots_give_absolute_insert_paths(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "installed-packages").mkdir()
    root = tmp_path / "Library"
    root.mkdir()
    preset = root / "Warm Room.bwpreset"
    preset.touch()
    monkeypatch.setenv("BITWIG_PRESET_ROOTS", "installed-packages/../Library")
    result = search({})
    assert result["roots"] == [str(root.resolve())]
    (hit,) = result["presets"]
    assert hit["source"] == "user"
    assert hit["path"] == str(preset.resolve())
    params, _ = validate_call("devices.insert", {"to": TRACK_REF, "insert": hit["insert"]})
    assert params["insert"]["path"] == str(preset.resolve())
    if str(root).startswith("/"):
        doubled = search({}, [("user", tmp_path.parent / ("/" + str(root)))])
        assert doubled["roots"] == [str(root.resolve())]
        assert validate_call("devices.insert", {"to": TRACK_REF, "insert": doubled["presets"][0]["insert"]})[0][
            "insert"
        ]["path"] == str(preset.resolve())


def test_a_presets_search_hit_inserts_unchanged(tmp_path):
    preset = tmp_path / "Warm Pad.bwpreset"
    preset.write_bytes(b"")
    hit = search({}, [("user", tmp_path)])["presets"][0]
    params, _ = validate_call("devices.insert", {"to": TRACK_REF, "insert": hit["insert"]})
    assert params["insert"] == {"kind": "file", "path": str(preset.resolve())}


def test_an_integer_position_is_refused_in_one_readable_sentence():
    with pytest.raises(ValidationError) as caught:
        validate_call("devices.insert", {"to": TRACK_REF, "position": 1, "insert": FILE})
    assert invalid_params_message("devices.insert", caught.value) == f"position: Value error, {DEVICE_POSITION}"


@pytest.mark.parametrize(
    "path",
    [
        "",
        "audio.wav",
        "./audio.wav",
        "~/audio.wav",
        "file:///tmp/audio.wav",
        "https://example.com/audio.wav",
        "C:/audio.wav",
        "C:audio.wav",
        "C:\\..\\audio.wav",
        "//tmp/audio.wav",
        "/tmp/../audio.wav",
        "/tmp/./audio.wav",
        "/tmp//audio.wav",
        "/tmp/audio.wav/",
        "/tmp/audio\x00.wav",
        "/tmp/audio\n.wav",
        "/tmp/audio\x7f.wav",
        "/tmp/audio\u0085.wav",
        None,
        True,
        123,
        [],
        {},
        "/" + "a" * 4096,
        "/" + "𝄞" * 2048,
    ],
)
def test_file_import_and_device_insertion_share_path_syntax(path):
    cases: list[tuple[str, dict[str, Any]]] = [
        ("clips.import", {"to": SLOT_REF}),
    ]
    for method, args in cases:
        with pytest.raises(ValidationError):
            validate_call(method, {**args, "path": path})
    with pytest.raises(ValidationError):
        validate_call("devices.insert", {"to": TRACK_REF, "insert": {"kind": "file", "path": path}})


@pytest.mark.parametrize("parent", [TRACK_REF, CHAIN])
@pytest.mark.parametrize(
    "position",
    [
        "start",
        "end",
        {"before": DEVICE},
        {"after": CHAIN_DEVICE},
    ],
)
def test_insert_position_round_trips_for_a_track_and_a_chain(parent, position):
    args = {
        "to": parent,
        "position": position,
        "insert": {"kind": "bitwig", "id": "11111111-2222-4333-8444-555555555555"},
    }
    params, _ = validate_call("devices.insert", args)
    assert params == args
    params, _ = validate_call("devices.insert", {"to": parent, "insert": args["insert"]})
    assert "position" not in params


@pytest.mark.parametrize(
    "changes",
    [
        {"position": "before"},
        {"position": "middle"},
        {"position": {"before": TRACK_REF}},
        {"position": {"before": DEVICE, "after": DEVICE}},
        {"position": 1},
        {"to": DEVICE},
        {"to": {"kind": "track", "id": TRACK}},
        {"to": {"parent": TRACK_REF}},
        {"parent": TRACK_REF},
        {"kind": "clap", "id": "x.y"},
        {"insert": {"kind": "clap", "id": "x.y", "name": "Synth"}},
        {"expectedDeviceCount": 2},
        {"trackId": TRACK},
        {"deviceIndex": 1},
    ],
)
def test_insert_rejects_old_fields_and_malformed_positions(changes):
    args = {"to": TRACK_REF, "insert": {"kind": "clap", "id": "x.y"}, **changes}
    with pytest.raises(ValidationError):
        validate_call("devices.insert", args)


@pytest.mark.parametrize("method", ["devices.get", "devices.select", "devices.delete", "devices.remote.get"])
@pytest.mark.parametrize("target", [DEVICE, CHAIN_DEVICE])
def test_device_targets_take_a_root_or_a_chain_device_ref(method, target):
    params, _ = validate_call(method, {"target": target})
    assert params == {"target": target}


@pytest.mark.parametrize("method", ["devices.get", "devices.set", "devices.select", "devices.delete", "devices.move"])
@pytest.mark.parametrize(
    "target",
    [TRACK_REF, CHAIN, PAGE, {**DEVICE, "index": 16}, {"trackId": TRACK, "deviceIndex": 0}],
)
def test_device_targets_reject_other_refs_and_the_old_triple(method, target):
    required: dict[str, dict[str, Any]] = {
        "devices.set": {"enabled": True},
        "devices.move": {"position": "end"},
    }
    args = required.get(method, {})
    with pytest.raises(ValidationError):
        validate_call(method, {"target": target, **args})


def test_set_requires_enabled_and_move_a_destination():
    assert validate_call("devices.set", {"target": DEVICE, "enabled": False})[0]["enabled"] is False
    with pytest.raises(ValidationError):
        validate_call("devices.set", {"target": DEVICE})
    for where in ({"position": "start"}, {"position": {"after": CHAIN_DEVICE}}, {"to": CHAIN, "position": "end"}):
        params, _ = validate_call("devices.move", {"target": CHAIN_DEVICE, **where})
        assert params == {"target": CHAIN_DEVICE, **where}
    for bad in (
        {},
        {"to": CHAIN},
        {"position": "middle"},
        {"position": 0},
        {"to": {"position": "end"}},
        {"toIndex": 1},
    ):
        with pytest.raises(ValidationError):
            validate_call("devices.move", {"target": CHAIN_DEVICE, **bad})


def test_lists_take_a_container_target_and_chains_a_device():
    for parent in (TRACK_REF, CHAIN):
        assert validate_call("devices.list", {"target": parent})[0] == {"target": parent}
        assert validate_call("devices.list", {"target": parent, "presetNames": True})[0]["presetNames"] is True
    assert validate_call("chains.list", {"target": DEVICE})[0] == {"target": DEVICE}
    for method, parent in (("devices.list", DEVICE), ("chains.list", CHAIN), ("chains.list", TRACK_REF)):
        with pytest.raises(ValidationError):
            validate_call(method, {"target": parent})
    for method in ("devices.list", "chains.list", "parameters.list"):
        with pytest.raises(ValidationError):
            validate_call(method, {"trackId": TRACK})


def test_chain_set_takes_mix_fields_and_a_selector_choice_by_chain_ref():
    call = {"target": CHAIN, "volume": {"display": "-6 dB"}, "pan": 0.25, "mute": True, "solo": False, "active": True}
    assert validate_call("chains.set", call)[0] == call
    guarded = {"target": CHAIN, "mute": True, "expect": {"volume": 0.7, "active": False}}
    assert validate_call("chains.set", guarded)[0] == guarded
    for bad in (
        {"target": CHAIN},
        {"target": CHAIN, "expect": {"mute": False}},
        {"target": CHAIN, "active": False},
        {"target": CHAIN, "volume": 1.5},
        {"target": CHAIN, "mute": True, "expect": {}},
        {"target": CHAIN_DEVICE, "mute": True},
        {"target": CHAIN, "name": "Renamed"},
    ):
        with pytest.raises(ValidationError):
            validate_call("chains.set", bad)


def test_chain_insert_takes_a_container_device_and_a_drum_pad_pitch():
    assert validate_call("chains.insert", {"to": DEVICE})[0] == {"to": DEVICE}
    assert validate_call("chains.insert", {"to": CHAIN_DEVICE, "pad": 36})[0] == {"to": CHAIN_DEVICE, "pad": 36}
    for bad in ({"to": CHAIN}, {"to": TRACK_REF}, {"to": DEVICE, "pad": 128}, {"to": DEVICE, "position": "end"}):
        with pytest.raises(ValidationError):
            validate_call("chains.insert", bad)
    assert TOOLS["chains.insert"].project_write
    assert TOOLS["chains.set"].inspect == TOOLS["chains.insert"].inspect == "chains.list"


@pytest.mark.parametrize("page", [0, 7, 4095])
def test_remote_get_takes_an_optional_page_index(page):
    assert validate_call("devices.remote.get", {"target": DEVICE, "page": page})[0]["page"] == page
    for bad in (-1, 4096, 1.0, True, "1", None):
        with pytest.raises(ValidationError):
            validate_call("devices.remote.get", {"target": DEVICE, "page": bad})


@pytest.mark.parametrize(
    "name",
    [
        "devices.layers.list",
        "devices.layers.insert",
        "devices.remote.page",
        "devices.remote.set",
        "parameters.layer.list",
        "parameters.layer.set",
    ],
)
def test_the_old_device_methods_are_gone(name):
    assert name not in TOOLS
    with pytest.raises(ValueError, match="Unknown method"):
        validate_call(name, {})


def test_catalog_is_a_filterable_record_list():
    assert TOOLS["devices.catalog"].records == "devices"
    assert validate_call("devices.catalog", {})[0] == {}
    args = {"query": "delay", "category": "Drum"}
    assert validate_call("devices.catalog", args)[0] == args
    for bad in ({"query": ""}, {"category": 1}, {"name": "x"}):
        with pytest.raises(ValidationError):
            validate_call("devices.catalog", bad)


def test_duplicate_takes_a_device_and_replace_an_insert_object():
    assert validate_call("devices.duplicate", {"target": DEVICE})[0] == {"target": DEVICE}
    args = {"target": DEVICE, "insert": FILE}
    assert validate_call("devices.replace", args)[0] == args
    clap = {"target": DEVICE, "insert": {"kind": "clap", "id": "org.example.eq"}}
    assert validate_call("devices.replace", clap)[0] == clap
    for bad in (
        {"target": DEVICE},
        {"target": DEVICE, "insert": {"kind": "file", "id": UUID}},
        {"target": DEVICE, "insert": {"kind": "vst3", "id": "short"}},
        {"target": TRACK_REF, "insert": FILE},
    ):
        with pytest.raises(ValidationError):
            validate_call("devices.replace", bad)
    copy = {"target": DEVICE, "to": TRACK_REF, "position": {"after": DEVICE}}
    assert validate_call("devices.duplicate", copy)[0] == copy
    for wrong in ({"target": DEVICE, "position": 1}, {"target": DEVICE, "to": DEVICE}):
        with pytest.raises(ValidationError):
            validate_call("devices.duplicate", wrong)
    assert TOOLS["devices.replace"].inspect == "devices.list"
    assert TOOLS["devices.duplicate"].inspect == "devices.list"


def test_file_and_configured_inserts_use_long_timeout():
    clap = {"kind": "clap", "id": "org.example.eq"}
    assert validate_call("devices.insert", {"to": TRACK_REF, "insert": clap})[1] == DEFAULT_TIMEOUT_MS
    assert validate_call("devices.insert", {"to": TRACK_REF, "insert": FILE})[1] == LONG_DEFAULT_TIMEOUT_MS
    assert (
        validate_call("devices.insert", {"to": TRACK_REF, "insert": clap, "params": {"Gain": 0.5}})[1]
        == LONG_DEFAULT_TIMEOUT_MS
    )
    assert (
        validate_call("devices.insert", {"to": TRACK_REF, "insert": FILE, "timeoutMs": LONG_TIMEOUT_MS})[1]
        == LONG_TIMEOUT_MS
    )
    assert validate_call("devices.replace", {"target": DEVICE, "insert": clap})[1] == DEFAULT_TIMEOUT_MS
    assert validate_call("devices.replace", {"target": DEVICE, "insert": FILE})[1] == LONG_DEFAULT_TIMEOUT_MS
    assert (
        validate_call("devices.replace", {"target": DEVICE, "insert": FILE, "timeoutMs": LONG_TIMEOUT_MS})[1]
        == LONG_TIMEOUT_MS
    )
    assert validate_call("chains.insert", {"to": DEVICE})[1] == DEFAULT_TIMEOUT_MS
    assert validate_call("chains.insert", {"to": DEVICE, "insert": clap})[1] == DEFAULT_TIMEOUT_MS
    assert validate_call("chains.insert", {"to": DEVICE, "insert": FILE})[1] == LONG_DEFAULT_TIMEOUT_MS
    assert (
        validate_call("chains.insert", {"to": DEVICE, "insert": FILE, "timeoutMs": LONG_TIMEOUT_MS})[1]
        == LONG_TIMEOUT_MS
    )
    for method, base in (
        ("devices.insert", {"to": TRACK_REF, "insert": FILE}),
        ("devices.replace", {"target": DEVICE, "insert": FILE}),
        ("chains.insert", {"to": DEVICE, "insert": FILE}),
    ):
        with pytest.raises(ValidationError):
            validate_call(method, {**base, "timeoutMs": LONG_TIMEOUT_MS + 1})
