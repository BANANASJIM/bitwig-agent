"""The shipped native name tables: shape and last real-jar verification offline, the real-jar check where a jar is.

The real-jar check is the opt-in `local_resource` test: `BITWIG_HOST_JARS` (os.pathsep-separated) must name the jar of
every host.json entry; `pytest -m local_resource -o addopts=`. The default run only checks the recorded hashes.
After editing a table, re-verify it on its jar: `PYTHONPATH=scripts python -m remap.table verify <table> <jar>
--record tests/fixtures/names_verified.json`.
"""

import json
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from remap import classfile, table
from tooling import sha256_of

ROOT = Path(__file__).resolve().parents[1]
SHARED = ROOT / "src/bitwig_agent/shared"
HOSTS = json.loads((SHARED / "host.json").read_text(encoding="utf-8"))
RECORD = json.loads((ROOT / "tests/fixtures/names_verified.json").read_text(encoding="utf-8"))


def names(entry: dict) -> dict:
    return json.loads((SHARED / f"{entry['names']}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("entry", HOSTS, ids=lambda e: e["names"])
def test_every_member_has_a_descriptor_and_its_table_was_verified_on_the_entry_jar(entry):
    assert table.shape_errors(names(entry)) == []
    path = SHARED / f"{entry['names']}.json"
    assert RECORD[entry["names"]] == {"jarSha256": entry["jarSha256"], "tableSha256": sha256_of(path)}, (
        "the table changed since its last real-jar verify, or was verified on another jar"
    )
    assert path.read_text(encoding="utf-8") == table.render(names(entry)), "tables keep the generated layout"


@pytest.mark.local_resource
@pytest.mark.parametrize("entry", HOSTS, ids=lambda e: e["names"])
def test_every_member_resolves_on_the_entry_jar(entry):
    jars = [Path(p) for p in os.environ["BITWIG_HOST_JARS"].split(os.pathsep)]
    jar = next((p for p in jars if p.is_file() and sha256_of(p) == entry["jarSha256"]), None)
    assert jar, f"no jar in BITWIG_HOST_JARS has SHA-256 {entry['jarSha256']}"
    assert table.resolve_errors(names(entry), classfile.read_jar(jar)) == []
