import ast
import asyncio
import sys
from pathlib import Path
from typing import Any, cast

import pytest

from bitwig_agent.analysis.sections import ConstantMeter
from bitwig_agent.core import fs, serialize, views
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Song
from bitwig_agent.protocol import TOOLS
from bitwig_agent.song import view as song_view

PROTOCOL = Path(__file__).resolve().parents[1] / "src" / "bitwig_agent" / "protocol"
OWN = "bitwig_agent.protocol"
ALLOWED_THIRD_PARTY = {"pydantic"}


def imported_modules(path: Path) -> set[str]:
    modules = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add(f"{OWN}.{node.module or ''}" if node.level else node.module or "")
    return modules


@pytest.mark.parametrize("path", sorted(PROTOCOL.glob("*.py")), ids=lambda p: p.name)
def test_protocol_imports_only_stdlib_pydantic_and_itself(path):
    for name in imported_modules(path):
        own = name == OWN or name.startswith(f"{OWN}.")
        top = name.split(".")[0]
        assert own or top in ALLOWED_THIRD_PARTY or top in sys.stdlib_module_names, f"{path.name} imports {name}"


FRONTENDS = PROTOCOL.parent / "frontends"


def _is_frontend_stub(name: str) -> bool:
    prefix = "bitwig_agent.frontends."
    if not name.startswith(prefix):
        return False
    module = name[len(prefix) :]
    return (
        module.startswith("_") and (FRONTENDS / f"{module}.pyi").is_file() and not (FRONTENDS / f"{module}.py").exists()
    )


@pytest.mark.parametrize("path", sorted(FRONTENDS.glob("[!_]*.py")), ids=lambda p: p.name)
def test_frontends_import_only_core_among_internal_modules(path):
    for name in imported_modules(path):
        if name.split(".")[0] == "bitwig_agent":
            allowed = name == "bitwig_agent.core" or name.startswith("bitwig_agent.core.") or _is_frontend_stub(name)
            assert allowed, f"{path.name} imports {name}"


@pytest.mark.parametrize("path", sorted(FRONTENDS.glob("_*.pyi")), ids=lambda p: p.name)
def test_frontend_stubs_import_no_internal_modules(path):
    for name in imported_modules(path):
        assert name.split(".")[0] != "bitwig_agent", f"{path.name} imports {name}"


def _core_import_edges() -> dict[str, set[str]]:
    core = PROTOCOL.parent / "core"
    edges: dict[str, set[str]] = {}
    for path in sorted(core.glob("*.py")):
        module = "bitwig_agent.core" if path.stem == "__init__" else f"bitwig_agent.core.{path.stem}"
        deps: set[str] = set()
        for stmt in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(stmt, ast.Import):
                deps |= {a.name for a in stmt.names if a.name.startswith("bitwig_agent.core")}
            elif isinstance(stmt, ast.ImportFrom) and stmt.module:
                if stmt.module == "bitwig_agent.core":
                    deps |= {f"bitwig_agent.core.{a.name}" for a in stmt.names}
                elif stmt.module.startswith("bitwig_agent.core."):
                    deps.add(stmt.module)
        edges[module] = deps
    return edges


def _find_cycles(edges: dict[str, set[str]]) -> list[list[str]]:
    counter = 0
    stack: list[str] = []
    on_stack: set[str] = set()
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    cycles: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal counter
        indices[node] = lowlink[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for neighbor in edges.get(node, ()):
            if neighbor not in indices:
                strongconnect(neighbor)
                lowlink[node] = min(lowlink[node], lowlink[neighbor])
            elif neighbor in on_stack:
                lowlink[node] = min(lowlink[node], indices[neighbor])
        if lowlink[node] == indices[node]:
            component: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.append(member)
                if member == node:
                    break
            if len(component) > 1 or node in edges.get(node, ()):
                cycles.append(component)

    for module in edges:
        if module not in indices:
            strongconnect(module)
    return cycles


def test_core_has_no_top_level_import_cycles():
    assert _find_cycles(_core_import_edges()) == []


def test_views_cache_returns_isolated_copies_and_view_hash_for_fails_closed():
    first_help = views.help("tracks.set")
    first_help["inputSchema"]["properties"]["target"]["poisoned"] = True
    first_help["example"]["target"]["poisoned"] = True
    first_help["example"]["extra"] = 1
    fresh_help = views.help("tracks.set")
    assert "poisoned" not in fresh_help["inputSchema"]["properties"]["target"]
    assert "poisoned" not in fresh_help["example"]["target"]
    assert "extra" not in fresh_help["example"]
    assert "poisoned" not in TOOLS["tracks.set"].examples[0]["target"]

    first_method = views.method("tracks.set")
    first_method["examples"][0]["target"]["poisoned"] = True
    first_method["examples"].append({"injected": True})
    fresh_method = views.method("tracks.set")
    assert "poisoned" not in fresh_method["examples"][0]["target"]
    assert len(fresh_method["examples"]) == len(TOOLS["tracks.set"].examples)

    first_tools = views.tools(profile="compact")
    first_tools[0].input_schema["poisoned"] = True
    assert "poisoned" not in views.tools(profile="compact")[0].input_schema

    with pytest.raises(ValueError, match="below mix"):
        asyncio.run(song_view.view_hash_for(cast(Any, None), acquire.Saved([]), 1000, {"level": 3}))

    midi_song = Song((), (), ConstantMeter(4.0), None, 0.0, {"kind": "midi"})
    with pytest.raises(ValueError, match="include_muted=True"):
        asyncio.run(song_view.view_hash_for(midi_song, acquire.Saved([]), 1000))

    excluded_song = Song(
        (), (), ConstantMeter(4.0), None, 0.0, {"kind": "project", "excluded": [{"track": "Pad", "reason": "muted"}]}
    )
    with pytest.raises(ValueError, match="include_muted=True"):
        asyncio.run(song_view.view_hash_for(excluded_song, acquire.Saved([]), 1000))


def test_core_serialize_and_fs_helpers(tmp_path, monkeypatch):
    assert serialize.canonical_key({"b": 1, "a": [2, {"d": 3, "c": 4}]}) == '{"a":[2,{"c":4,"d":3}],"b":1}'
    assert serialize.is_number(0) is True
    assert serialize.is_number(1.5) is True
    assert serialize.is_number(True) is False
    assert serialize.is_number(False) is False
    assert serialize.is_number("1") is False
    assert serialize.is_number(None) is False

    target = tmp_path / "state.json"
    fs.atomic_write_text(target, '{"ok":true}')
    assert target.read_text(encoding="utf-8") == '{"ok":true}'
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]

    def boom(self: Path, dst: Path) -> Path:
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", boom)
    with pytest.raises(OSError, match="replace failed"):
        fs.atomic_write_text(target, '{"ok":false}')
    assert target.read_text(encoding="utf-8") == '{"ok":true}'
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]
