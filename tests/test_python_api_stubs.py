from __future__ import annotations

import ast
import subprocess
import sys
from importlib import resources
from pathlib import Path

from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.stubs import py_ident, render_stubs, write_stubs

EXPOSED = {name for name, spec in TOOLS.items() if spec.expose}
HIDDEN = {name for name, spec in TOOLS.items() if not spec.expose}


def _collect_stub_methods(tree: ast.Module, root_class: str) -> set[str]:
    classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
    found: set[str] = set()

    def walk(class_name: str, prefix: str) -> None:
        cls = classes[class_name]
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                segment = (
                    stmt.name[:-1] if stmt.name.endswith("_") and py_ident(stmt.name[:-1]) == stmt.name else stmt.name
                )
                found.add(f"{prefix}.{segment}" if prefix else segment)
            elif (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and isinstance(stmt.annotation, ast.Name)
            ):
                segment = stmt.target.id
                walk(stmt.annotation.id, f"{prefix}.{segment}" if prefix else segment)

    walk(root_class, "")
    return found


def test_generated_stubs_are_current_and_packaged():
    pkg = resources.files("bitwig_agent")
    assert pkg.joinpath("py.typed").is_file()
    stub_resource = pkg.joinpath("frontends/_namespaces.pyi")
    assert stub_resource.is_file()
    actual = stub_resource.read_text(encoding="utf-8")
    assert actual == render_stubs(), "run `python -m bitwig_agent.protocol stubs`"


def test_stubs_cover_all_exposed_methods_and_zero_hidden_methods():
    text = render_stubs()
    tree = ast.parse(text)
    sync_methods = _collect_stub_methods(tree, "_SyncNamespaces")
    async_methods = _collect_stub_methods(tree, "_AsyncNamespaces")
    assert sync_methods == EXPOSED
    assert async_methods == EXPOSED
    assert not (sync_methods & HIDDEN)
    for hidden in HIDDEN:
        assert hidden.rsplit(".", 1)[-1] not in text or hidden not in sync_methods


def test_protocol_cli_stubs_writes_identical_bytes(tmp_path: Path):
    out = tmp_path / "_namespaces.pyi"
    write_stubs(out)
    assert out.read_text(encoding="utf-8") == render_stubs()

    cli_out = tmp_path / "cli_namespaces.pyi"
    subprocess.run(
        [sys.executable, "-m", "bitwig_agent.protocol", "stubs", "--out", str(cli_out)],
        check=True,
    )
    assert cli_out.read_text(encoding="utf-8") == render_stubs()
