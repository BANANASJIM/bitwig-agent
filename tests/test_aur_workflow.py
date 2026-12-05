"""The Arch workflow must take its dependencies from the recipe, not its own list."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = (ROOT / ".github/workflows/aur.yml").read_text(encoding="utf-8")
SRCINFO = (ROOT / "packaging/aur/.SRCINFO").read_text(encoding="utf-8")


def test_workflow_does_not_hardcode_recipe_dependencies() -> None:
    names = {
        re.split(r"[<>=]", line.partition(" = ")[2])[0]
        for line in SRCINFO.splitlines()
        if line.strip().partition(" = ")[0] in {"depends", "makedepends", "checkdepends"}
    }
    assert {"python-mido", "python-wcwidth", "python-hypothesis"} <= names
    assert not {n for n in names if n != "python" and re.search(rf"\b{n}\b", WORKFLOW)}
