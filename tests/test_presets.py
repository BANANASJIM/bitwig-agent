import asyncio
import base64
import json
import struct
from pathlib import Path

import pytest
from pydantic import ValidationError

from bitwig_agent import presets
from bitwig_agent.core.composed import run
from bitwig_agent.protocol import CLIENT_SIDE, TOOLS, validate_call


def _string(key, value):
    raw_key, raw_val = key.encode(), value.encode()
    return struct.pack(">II", 1, len(raw_key)) + raw_key + b"\x08" + struct.pack(">I", len(raw_val)) + raw_val


def _plain(device, kind, category, creator, comment=""):
    meta = b"".join(
        _string(k, v)
        for k, v in [
            ("comment", comment),
            ("creator", creator),
            ("device_name", device),
            ("device_type", kind),
            ("preset_category", category),
        ]
    )
    ids = struct.pack(">II", 1, 3) + b"ids" + b"\x19" + struct.pack(">I", 1) + struct.pack(">I", 4) + b"abcd"
    return (
        b"BtWg0003000200c6000016bf000000000000000000"
        + struct.pack(">I", 4)
        + b"meta"
        + meta
        + ids
        + b"\x00" * 16
        + b"PAYLOAD"
    )


@pytest.fixture
def library(tmp_path):
    user = tmp_path / "Library"
    (user / "Presets" / "Polymer").mkdir(parents=True)
    (user / "Presets" / "Polymer" / "Warm Pad Study.bwpreset").write_bytes(
        _plain("Polymer", "note_to_audio", "Pad", "Ada", "Slow attack, wide")
    )
    (user / "Presets" / "Reverb").mkdir()
    (user / "Presets" / "Reverb" / "Big Hall.bwpreset").write_bytes(
        _plain("Convolution", "audio_to_audio", "Reverb", "Ada")
    )
    (user / "Presets" / "Notes.txt").write_text("not a preset", encoding="utf-8")
    packages = tmp_path / "installed-packages" / "5.0"
    (packages / "Bitwig" / "Essentials" / "Presets" / "Convolution").mkdir(parents=True)
    (packages / "Bitwig" / "Essentials" / "Presets" / "Convolution" / "Warm Room.bwpreset").write_bytes(
        b"BtWg0003000400b80000052d0000" + bytes(range(256))
    )
    (packages / "Bitwig" / "Drums").mkdir(parents=True)
    (packages / "Bitwig" / "Drums" / "Kick Heavy.bwpreset").write_bytes(b"BtWg" + b"\x00" * 100)
    return [("user", user), ("package", tmp_path / "installed-packages")]


def names(result):
    return [p["name"] for p in result["presets"]]


def test_plain_headers_are_read_and_encrypted_ones_degrade_to_paths(library):
    result = presets.search({}, library)
    assert result["scanned"]["presets"] == 4
    assert result["scanned"]["metadataReadable"] == 2
    by = {p["name"]: p for p in result["presets"]}
    pad = by["Warm Pad Study"]
    assert (pad["device"], pad["deviceType"], pad["category"], pad["creator"], pad["comment"]) == (
        "Polymer",
        "instrument",
        "Pad",
        "Ada",
        "Slow attack, wide",
    )
    assert by["Big Hall"]["deviceType"] == "audio-effect"
    room = by["Warm Room"]
    assert (room["source"], room["creator"], room["package"], room["folders"], room["metadataReadable"]) == (
        "package",
        "Bitwig",
        "Essentials",
        ["Presets", "Convolution"],
        False,
    )
    assert "device" not in room
    assert room["insert"] == {"kind": "file", "path": room["path"]}
    assert Path(room["path"]).is_absolute()


def test_query_filters_rank_and_page(library):
    assert names(presets.search({"query": "warm"}, library)) == ["Warm Pad Study", "Warm Room"]
    assert names(presets.search({"query": "WARM-pad"}, library)) == ["Warm Pad Study"]
    assert names(presets.search({"query": "slow wide"}, library)) == ["Warm Pad Study"]  # comment words count
    assert names(presets.search({"deviceName": "convolution"}, library)) == [
        "Big Hall",
        "Warm Room",
    ]  # metadata or folder
    assert names(presets.search({"deviceType": "audio-effect"}, library)) == ["Big Hall"]
    assert names(presets.search({"category": "pad"}, library)) == ["Warm Pad Study"]
    assert names(presets.search({"category": "drums"}, library)) == ["Kick Heavy"]  # folder when no metadata
    assert names(presets.search({"query": "nothing-here"}, library)) == []
    page = presets.search({"limit": 2, "offset": 1}, library)
    assert page["window"] == {"offset": 1, "limit": 2, "total": 4, "complete": False, "nextOffset": 3}
    assert len(page["presets"]) == 2
    tail = presets.search({"limit": 2, "offset": page["window"]["nextOffset"]}, library)
    assert tail["window"] == {"offset": 3, "limit": 2, "total": 4, "complete": True}
    assert "nextOffset" not in tail["window"]
    assert len(tail["presets"]) == 1


def test_missing_roots_are_reported_not_invented(tmp_path):
    result = presets.search({"query": "x"}, [("user", tmp_path / "absent")])
    assert result["presets"] == []
    assert result["roots"] == []
    assert result["window"]["total"] == 0


def test_env_override_replaces_default_roots(monkeypatch, tmp_path):
    monkeypatch.setenv("BITWIG_PRESET_ROOTS", str(tmp_path))
    (tmp_path / "A.bwpreset").write_bytes(b"BtWg")
    assert names(presets.search({})) == ["A"]


def test_blob_values_do_not_hide_later_keys():
    blob = struct.pack(">II", 1, 18) + b"orig_file_checksum" + b"\x0d" + struct.pack(">I", 4) + b"\x00\x01\x02\x03"
    data = (
        b"BtWg0003000200c6"
        + struct.pack(">I", 4)
        + b"meta"
        + _string("device_name", "Polymer")
        + blob
        + _string("preset_category", "Pad")
    )
    assert presets.read_meta(data) == {"device_name": "Polymer", "preset_category": "Pad"}


def test_truncated_or_garbage_headers_do_not_raise():
    assert presets.read_meta(b"") is None
    assert presets.read_meta(b"BtWg" + b"\x00" * 10) is None
    full = _plain("Polymer", "note_to_audio", "Pad", "Ada")
    for cut in range(0, len(full), 7):
        presets.read_meta(full[:cut])  # never raises


def test_tool_is_client_side_with_bounded_args(library, monkeypatch):
    assert "presets.search" in CLIENT_SIDE
    for bad in ({"limit": 0}, {"limit": 1001}, {"deviceType": "synth"}, {"query": ""}, {"extra": 1}):
        with pytest.raises(ValidationError):
            validate_call("presets.search", bad)
    monkeypatch.setenv("BITWIG_PRESET_ROOTS", str(library[0][1]))
    result = asyncio.run(run("presets.search", None, {"query": "big hall"}, 5000))
    assert names(result) == ["Big Hall"]


def test_tags_after_an_integer_value_are_read_and_searchable(tmp_path):
    revision = struct.pack(">II", 1, 11) + b"revision_no" + b"\x03" + struct.pack(">I", 164824)
    data = (
        b"BtWg0003000200c6"
        + struct.pack(">I", 4)
        + b"meta"
        + _string("device_name", "Poly Grid")
        + revision
        + _string("tags", "dark warm")
    )
    assert presets.read_meta(data) == {"device_name": "Poly Grid", "tags": "dark warm"}
    (tmp_path / "Night.bwpreset").write_bytes(data)
    found = presets.search({"query": "warm"}, [("user", tmp_path)])["presets"]
    assert [(p["name"], p["tags"]) for p in found] == [("Night", ["dark", "warm"])]


def test_save_takes_a_device_and_a_new_preset_path():
    track = {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}
    device = {"kind": "device", "track": track, "index": 0, "name": "Polymer"}
    path = "/home/me/Bitwig Studio/Library/Presets/Polymer/Night.bwpreset"
    args = {"target": device, "path": path, "tags": "dark warm", "creator": "Ada"}
    assert validate_call("presets.save", args)[0] == args
    assert "presets.save" not in CLIENT_SIDE
    for bad in (
        {"target": device, "path": "/p/Night.txt"},
        {"target": device, "path": "/p/.bwpreset"},
        {"target": device, "path": "relative/Night.bwpreset"},
        {"target": device, "path": path, "tags": ""},
        {"target": device, "path": path, "tags": " \t "},
        {"target": device, "path": path, "overwrite": True},
        {"path": path},
    ):
        with pytest.raises(ValidationError):
            validate_call("presets.save", bad)


HEADER_VECTORS = json.loads((Path(__file__).parent / "fixtures/preset_headers.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", HEADER_VECTORS, ids=lambda c: c["name"])
def test_header_vectors_shared_with_the_extension(case):
    assert presets.read_meta(base64.b64decode(case["header"])) == case["expected"]


def test_string_list_tags_do_not_break_search(tmp_path):
    header = next(c for c in HEADER_VECTORS if c["name"] == "string list keeps later fields")["header"]
    (tmp_path / "Night.bwpreset").write_bytes(base64.b64decode(header))
    found = presets.search({"query": "dark"}, [("user", tmp_path)])["presets"]
    assert [(p["name"], p["tags"], p["creator"]) for p in found] == [("Night", ["warm", "dark"], "Ada")]


def test_presets_search_schema_documents_limit_and_offset():
    props = TOOLS["presets.search"].model.model_json_schema()["properties"]
    assert "description" in props["limit"]
    assert "nextOffset" in props["offset"]["description"]
    assert "nextOffset" in TOOLS["presets.search"].description


def test_device_name_preserves_punctuation_and_does_not_leak_sibling_devices(tmp_path, library):
    user = tmp_path / "Library"
    packages = tmp_path / "installed-packages" / "5.0" / "Bitwig" / "Essentials" / "Presets"
    encrypted = b"BtWg0003000400b80000052d0000" + bytes(range(64))

    for device, preset_name in [
        ("Delay+", "Tape Bloom"),
        ("Delay-2", "Slap Echo"),
        ("Note Delay", "Swing Bounce"),
        ("EQ+", "Air Lift"),
        ("EQ-2", "Low Cut"),
        ("EQ-5", "Vocal Scoop"),
        ("Freq Shifter", "Ring Detune"),
        ("Filter+", "Drive Sweep"),
        ("Filter", "Clean Lowpass"),
    ]:
        (user / "Presets" / device).mkdir(parents=True, exist_ok=True)
        (user / "Presets" / device / f"{preset_name}.bwpreset").write_bytes(
            _plain(device, "audio_to_audio", "FX", "Ada")
        )
        (packages / device).mkdir(parents=True, exist_ok=True)
        (packages / device / f"Factory {preset_name}.bwpreset").write_bytes(encrypted)

    roots = [("user", user), ("package", tmp_path / "installed-packages")]

    assert names(presets.search({"deviceName": "Delay+"}, roots)) == ["Tape Bloom", "Factory Tape Bloom"]
    assert names(presets.search({"deviceName": "  delay+ "}, roots)) == ["Tape Bloom", "Factory Tape Bloom"]
    assert names(presets.search({"deviceName": "Delay-2"}, roots)) == ["Slap Echo", "Factory Slap Echo"]
    assert names(presets.search({"deviceName": "Note Delay"}, roots)) == ["Swing Bounce", "Factory Swing Bounce"]
    assert names(presets.search({"deviceName": "EQ+"}, roots)) == ["Air Lift", "Factory Air Lift"]
    assert names(presets.search({"deviceName": "EQ-2"}, roots)) == ["Low Cut", "Factory Low Cut"]
    assert names(presets.search({"deviceName": "EQ-5"}, roots)) == ["Vocal Scoop", "Factory Vocal Scoop"]
    assert names(presets.search({"deviceName": "Filter+"}, roots)) == ["Drive Sweep", "Factory Drive Sweep"]
    assert names(presets.search({"deviceName": "Filter"}, roots)) == ["Clean Lowpass", "Factory Clean Lowpass"]
    assert names(presets.search({"deviceName": "Reverb"}, library)) == []


def _plain_with_tags(device, category, comment, tags):
    meta = b"".join(
        _string(k, v)
        for k, v in [
            ("comment", comment),
            ("creator", "Ada"),
            ("device_name", device),
            ("device_type", "note_to_audio"),
            ("preset_category", category),
            ("tags", tags),
        ]
    )
    return (
        b"BtWg0003000200c6000016bf000000000000000000"
        + struct.pack(">I", 4)
        + b"meta"
        + meta
        + b"\x00" * 16
        + b"PAYLOAD"
    )


def test_tags_filter_matches_single_and_multiple_tags_case_insensitively(tmp_path):
    user = tmp_path / "Library" / "Presets" / "Polymer"
    user.mkdir(parents=True)
    (user / "Dark Pad.bwpreset").write_bytes(_plain_with_tags("Polymer", "Pad", "Slow wash", "dark warm analog"))
    (user / "Bright Lead.bwpreset").write_bytes(_plain_with_tags("Polymer", "Lead", "Bright pluck", "bright warm"))
    (user / "No Tags.bwpreset").write_bytes(_plain("Polymer", "note_to_audio", "Pad", "Ada", "Warmth inside comment"))
    packages = tmp_path / "installed-packages" / "5.0" / "Bitwig" / "Essentials" / "Presets" / "Polymer"
    packages.mkdir(parents=True)
    (packages / "Encrypted Warm.bwpreset").write_bytes(b"BtWg0003000400b80000052d0000" + bytes(range(64)))
    roots = [("user", tmp_path / "Library"), ("package", tmp_path / "installed-packages")]

    assert names(presets.search({"tags": "warm"}, roots)) == ["Bright Lead", "Dark Pad"]
    assert names(presets.search({"tags": "DARK"}, roots)) == ["Dark Pad"]
    assert names(presets.search({"tags": "dark warm"}, roots)) == ["Dark Pad"]
    assert names(presets.search({"tags": ["Warm", "Analog"]}, roots)) == ["Dark Pad"]
    assert names(presets.search({"tags": ["dark", "bright"]}, roots)) == []
    assert names(presets.search({"tags": "nonexistent"}, roots)) == []
    assert names(presets.search({"tags": "war"}, roots)) == []

    assert validate_call("presets.search", {"tags": "dark warm"})[0]["tags"] == "dark warm"
    assert validate_call("presets.search", {"tags": ["dark", "warm"]})[0]["tags"] == ["dark", "warm"]
    bad_cases: tuple[dict[str, object], ...] = ({"tags": ""}, {"tags": " \t "}, {"tags": []}, {"tags": ["   "]})
    for bad in bad_cases:
        with pytest.raises(ValidationError):
            validate_call("presets.search", bad)


def test_unicode_cjk_nfc_nfd_and_punctuation_filters(tmp_path):
    user = tmp_path / "Library"
    (user / "Presets" / "Cafe\u0301").mkdir(parents=True)
    (user / "Presets" / "Cafe\u0301" / "U\u0308ber Pad.bwpreset").write_bytes(
        _plain_with_tags("Cafe\u0301", "ベース", "Warm tone", "cafe\u0301 warm")
    )
    (user / "Presets" / "Polymer").mkdir(parents=True)
    (user / "Presets" / "Polymer" / "钢琴 Lead.bwpreset").write_bytes(
        _plain_with_tags("Polymer", "Lead", "Привет мир", "bright")
    )
    (user / "Presets" / "Polymer" / "Amber.bwpreset").write_bytes(
        _plain("Polymer", "note_to_audio", "Pad", "Ada", "Timber wash")
    )
    roots = [("user", user)]

    assert names(presets.search({"query": "钢琴"}, roots)) == ["钢琴 Lead"]
    assert names(presets.search({"query": "不存在"}, roots)) == []
    assert names(presets.search({"query": "привет"}, roots)) == ["钢琴 Lead"]
    assert names(presets.search({"category": "ベース"}, roots)) == ["U\u0308ber Pad"]
    assert names(presets.search({"category": "ドラム"}, roots)) == []

    # NFC queries match NFD paths, device names, and tags; accented letters are preserved (not stripped to "ber").
    assert names(presets.search({"deviceName": "Café"}, roots)) == ["U\u0308ber Pad"]
    assert names(presets.search({"query": "Café"}, roots)) == ["U\u0308ber Pad"]
    assert names(presets.search({"query": "Über"}, roots)) == ["U\u0308ber Pad"]
    assert names(presets.search({"tags": "Café"}, roots)) == ["U\u0308ber Pad"]
    assert names(presets.search({"tags": "cafe\u0301"}, roots)) == ["U\u0308ber Pad"]

    # Pure punctuation or whitespace filters match nothing instead of silently matching everything.
    assert names(presets.search({"query": "---"}, roots)) == []
    assert names(presets.search({"query": "   "}, roots)) == []
    assert names(presets.search({"category": "---"}, roots)) == []
    assert names(presets.search({"deviceName": "   "}, roots)) == []
    # Mixed punctuation token alongside a real word still ignores the punctuation token.
    assert names(presets.search({"query": "钢琴 - Lead"}, roots)) == ["钢琴 Lead"]
