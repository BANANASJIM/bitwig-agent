"""grid.render against a fake host serving grid.get pages (real 131-module excerpt as fixture)."""

import asyncio
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import cast

import pytest
from fakes import DEVICE, LayoutGrid, parse_arguments

from bitwig_agent.errors import BridgeError
from bitwig_agent.grid import render as grid_render
from bitwig_agent.protocol import CLIENT_SIDE, validate_call
from bitwig_agent.protocol.base import leaf_rule_holds

TRACK = "12345678-1234-1234-1234-123456789abc"
TARGET = {"target": DEVICE}
FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "grid_layout.json").read_text(encoding="utf-8"))


def mod(name, typ, x, y, w=1, h=1, inputs=("IN",), outputs=("OUT",), custom=None, iid=None):  # noqa: PLR0913, PLR0917
    return {
        "instanceId": iid or name,
        "customName": name if custom is None else custom,
        "name": name,
        "typeName": typ,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "inputs": [{"key": k, "name": k, "connected": False} for k in inputs],
        "outputs": [{"key": k, "name": k} for k in outputs],
        "parameters": [],
    }


def cable(a, b):
    return {"sourceModuleId": a, "sourcePortKey": "OUT", "targetModuleId": b, "targetPortKey": "IN"}


def run(host, tmp_path, name="out.svg", **extra):
    args, timeout = validate_call("grid.render", {**TARGET, "outPath": str(tmp_path / name), **extra})
    return asyncio.run(grid_render.render(host, args, timeout))


def test_fixture_pages_completely_and_renders_wellformed_svg(tmp_path):
    host = LayoutGrid(FIXTURE["modules"], FIXTURE["connections"])
    result = run(host, tmp_path)
    assert len(FIXTURE["modules"]) > 128
    assert result["moduleCount"] == len(FIXTURE["modules"])
    assert result["connectionCount"] == len(FIXTURE["connections"])
    structure = [p for m, p in host.calls if not p["includeParameters"]]
    assert [p["moduleOffset"] for p in structure] == [0, 64, 128]
    assert sum(result["categories"].values()) == result["moduleCount"]
    root = ET.parse(tmp_path / "out.svg").getroot()  # well-formed XML
    assert root.tag.endswith("svg")
    text = " ".join(t.text or "" for t in root.iter() if t.tag.endswith("text"))
    comment = next(m for m in FIXTURE["modules"] if m["typeName"] == "Comment")
    assert comment["parameters"][0]["value"].strip().split("\n")[0][:10] in text  # comment TEXT is drawn
    assert any(m["typeName"] == "Label" and m["customName"][:8] in text for m in FIXTURE["modules"])
    assert result["outcome"] == "applied"
    assert result["verification"] == "file_readback"
    assert leaf_rule_holds(result)
    assert result["bytes"] == (tmp_path / "out.svg").stat().st_size
    assert result["density"] <= 1
    assert result["boundingBox"]["width"] > 0


def test_overlaps_unconnected_sections_and_density(tmp_path):
    mods = [
        mod("H: a", "Clock", 0, 0, 2, 1),
        mod("H: b", "AD", 1, 0, 2, 1),
        mod("M: c", "Dice", 5, 0),
        mod("lonely", "Delay", 0, 3),
        mod("note", "Comment", 8, 0, 3, 1, inputs=(), outputs=()),
    ]
    mods[4]["parameters"] = [{"parameterId": "TEXT", "value": "hello <&> world"}]
    host = LayoutGrid(mods, [cable("H: a", "H: b"), cable("H: b", "M: c")])
    result = run(host, tmp_path, namespace="H: ")
    assert result["overlapCount"] == 1
    names = {result["overlaps"][0][0]["name"], result["overlaps"][0][1]["name"]}
    assert names == {"H: a", "H: b"}
    assert [m["name"] for m in result["unconnected"]] == ["lonely"]  # comments are never "unconnected"
    sections = {s["prefix"]: s for s in result["sections"]}
    assert set(sections) == {"H: ", "M: "}
    assert sections["H: "]["boundingBox"] == {"x": 0, "y": 0, "width": 3, "height": 1}
    assert sections["H: "]["moduleCount"] == 2
    assert result["boundingBox"] == {"x": 0, "y": 0, "width": 11, "height": 4}
    assert result["density"] == round(len({(0, 0), (1, 0), (2, 0), (5, 0), (0, 3), (8, 0), (9, 0), (10, 0)}) / 44, 3)
    assert result["namespace"] == {"prefix": "H: ", "moduleCount": 2}
    svg = (tmp_path / "out.svg").read_text(encoding="utf-8")
    ET.fromstring(svg)
    assert "hello &lt;&amp;&gt; world" in svg
    assert 'opacity="0.3"' in svg
    # structure first; parameters are fetched only for the Comment
    assert [p.get("moduleIds") for m, p in host.calls if p["includeParameters"]] == [["note"]]


def test_a_file_that_does_not_read_back_as_written_is_unknown(tmp_path, monkeypatch):
    real = grid_render._write
    monkeypatch.setattr(grid_render, "_write", lambda path, data, overwrite: real(path, data[:-1], overwrite))
    result = run(LayoutGrid([mod("a", "Clock", 0, 0)], []), tmp_path)
    assert (result["outcome"], result["reason"]) == ("unknown", "readback_mismatch")
    assert "verification" not in result


def test_categories_come_from_one_table():
    assert grid_render.category("ADSR") == "envelope"
    assert grid_render.category("Label") == "text"
    assert grid_render.category("Audio Out") == "output"
    assert grid_render.category("Frobnicator") == "other"
    assert grid_render.category("Low-pass 12") == "filter"


def test_show_connections_false_and_scale(tmp_path):
    mods = [mod("a", "Clock", 0, 0), mod("b", "AD", 3, 0)]
    host = LayoutGrid(mods, [cable("a", "b")])
    run(host, tmp_path, "on.svg")
    run(host, tmp_path, "off.svg", showConnections=False, scale=2)
    on, off = (ET.parse(tmp_path / n).getroot() for n in ("on.svg", "off.svg"))
    assert len([e for e in on.iter() if e.tag.endswith("path")]) == 1
    assert not [e for e in off.iter() if e.tag.endswith("path")]
    assert float(cast(str, off.get("width"))) == 2 * float(cast(str, on.get("width")))


def test_refuses_overwrite_unless_asked(tmp_path):
    host = LayoutGrid([mod("a", "Clock", 0, 0)], [])
    run(host, tmp_path)
    host.calls.clear()
    with pytest.raises(BridgeError) as err:
        run(host, tmp_path)
    assert err.value.error["reason"] == "target_exists"
    assert host.calls == []
    assert run(host, tmp_path, overwrite=True)["outcome"] == "applied"


def test_incomplete_paging_fails_instead_of_drawing_part(tmp_path):
    host = LayoutGrid([mod(f"m{i}", "Add", i * 2, 0) for i in range(5)], [])
    original = host.call

    async def short(method, params, timeout_ms=5000):
        result = await original(method, params, timeout_ms)
        if params["moduleOffset"]:
            result["modules"] = []
        return result

    host.cap = 2
    host.call = short  # type: ignore[method-assign]
    with pytest.raises(BridgeError) as err:
        run(host, tmp_path)
    assert err.value.error["reason"] == "not_ready"
    assert not (tmp_path / "out.svg").exists()


def test_validation_and_exposure(tmp_path):
    for bad in (
        {"outPath": "relative.svg"},
        {"outPath": "/tmp/../x.svg"},
        {"outPath": str(tmp_path / "x"), "fileType": "gif"},
        {"outPath": str(tmp_path / "x"), "scale": 9},
    ):
        with pytest.raises(ValueError, match=re.escape("1 validation error for GridRenderArgs")):
            validate_call("grid.render", {**TARGET, **bad})
    assert "grid.render" in CLIENT_SIDE
    params, _ = parse_arguments(
        "grid.render",
        [
            f"--target={json.dumps(DEVICE)}",
            f"--outPath={tmp_path / 'a.svg'}",
            "--overwrite",
            "--fileType",
            "png",
        ],
    )
    assert params["overwrite"] is True
    assert params["fileType"] == "png"
    assert params["target"] == DEVICE


def test_png_uses_converter_or_errors_clearly(tmp_path, monkeypatch):
    host = LayoutGrid([mod("a", "Clock", 0, 0)], [])
    monkeypatch.setattr(grid_render.shutil, "which", lambda name: None)
    with pytest.raises(BridgeError) as err:
        run(host, tmp_path, "a.png", fileType="png")
    assert "rsvg-convert or magick" in err.value.error["message"]
    assert host.calls == []
    monkeypatch.undo()
    run(host, tmp_path, "a.png", fileType="png")
    assert (tmp_path / "a.png").read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


def test_empty_device_is_invalid_params(tmp_path):
    with pytest.raises(BridgeError) as err:
        run(LayoutGrid([], []), tmp_path)
    assert err.value.error["reason"] == "invalid_params"
    assert not (tmp_path / "out.svg").exists()


def test_write_failures_are_errors(tmp_path):
    existing = tmp_path / "there.svg"
    existing.write_bytes(b"x")
    with pytest.raises(BridgeError) as err:
        grid_render._write(str(existing), b"y", False)
    assert err.value.error["reason"] == "target_exists"
    with pytest.raises(BridgeError) as err:
        grid_render._write(str(tmp_path), b"y", True)
    assert err.value.error["reason"] == "job_failed"


def test_failing_converter_is_a_job_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(grid_render, "_converter", lambda: ["false"])
    host = LayoutGrid([mod("m", "Add", 0, 0)], [])
    with pytest.raises(BridgeError) as err:
        run(host, tmp_path, "a.png", fileType="png")
    assert err.value.error["reason"] == "job_failed"


def test_three_way_overlap_reports_all_pairwise_intersections():
    mods = [
        mod("A", "Label", 0, 0, 4, 4),
        mod("B", "Clock", 1, 1, 2, 2),
        mod("C", "AD", 1, 1, 2, 2),
    ]
    summary = grid_render.summarize(mods, [])
    assert summary["overlapCount"] == 3
    got = {tuple(sorted((a["name"], b["name"]))) for a, b in summary["overlaps"]}
    assert got == {("A", "B"), ("A", "C"), ("B", "C")}


def test_null_type_name_and_dimensions_render_without_crashing(tmp_path):
    mods = [
        {
            "instanceId": "m1",
            "customName": None,
            "name": None,
            "typeId": "11111111-1111-1111-1111-111111111111",
            "typeName": None,
            "x": 0,
            "y": 0,
            "width": None,
            "height": None,
            "inputs": [{"key": "IN", "name": "IN", "connected": False}],
            "outputs": [{"key": "OUT", "name": "OUT"}],
            "parameters": [],
        },
        {
            "instanceId": "m2",
            "customName": "Named",
            "name": "Named",
            "typeId": None,
            "typeName": None,
            "x": 2,
            "y": 0,
            "width": None,
            "height": None,
            "inputs": [{"key": "IN", "name": "IN", "connected": True}],
            "outputs": [],
            "parameters": [],
        },
    ]
    result = run(LayoutGrid(mods, [cable("m1", "m2")]), tmp_path)
    assert result["outcome"] == "applied"
    assert result["moduleCount"] == 2
    assert result["boundingBox"] == {"x": 0, "y": 0, "width": 3, "height": 1}
    assert result["categories"] == {"other": 2}
    ET.parse(tmp_path / "out.svg")
