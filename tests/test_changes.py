import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import changes
import check


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("README.md", "docs"),
        ("CHANGELOG.md", "docs"),
        ("docs/packaging.md", "docs"),
        ("docs/verification/2026-12-04-x.json", "docs"),
        ("skills/bitwig-agent/SKILL.md", "docs"),
        ("src/bitwig_agent/grid/names.py", "python"),
        ("tests/test_client.py", "python"),
        ("packaging/aur/PKGBUILD", "python"),
        ("src/bitwig_agent/protocol/clips.py", "protocol"),
        ("src/bitwig_agent/shared/display.json", "protocol"),
        ("src/bitwig_agent/data/grid_schema_6_1_10.json", "protocol"),
        ("extension/src/main/java/A.java", "java"),
        ("extension/deps.toml", "ci"),
        (".github/workflows/ci.yml", "ci"),
        ("scripts/lint.py", "ci"),
        ("pixi.lock", "ci"),
        ("pyproject.toml", "ci"),
        ("something/new.bin", "ci"),
        ("LICENSE", "ci"),
        ("nested/README.md", "ci"),
    ],
)
def test_a_path_has_one_class(path, name):
    assert changes.classify_path(path) == name


def test_a_mixed_change_is_the_union_of_its_classes():
    assert changes.classify(["README.md", "extension/src/A.java"]) == {"docs", "java"}


def test_an_empty_or_unknown_change_needs_everything():
    assert changes.classify([]) == {"ci"}
    assert changes.select(None) == ({"ci"}, set(changes.LAYERS) - {"docs"})


def test_a_docs_only_change_runs_lint_and_the_doc_tests():
    assert changes.layers_for({"docs"}) == {"lint", "docs"}


def test_code_changes_drop_the_separate_doc_layer_because_the_full_tests_cover_it():
    assert "docs" not in changes.layers_for({"docs", "python"})
    assert changes.layers_for({"python"}) == {"lint", "offline", "fixture", "package"}


def test_protocol_and_java_changes_reach_the_java_side():
    assert {"java", "fixture"} <= changes.layers_for({"protocol"})
    assert {"offline", "java", "fixture"} <= changes.layers_for({"java"})


def test_the_job_switches_skip_the_heavy_jobs_for_docs():
    assert changes.switches(changes.layers_for({"docs"})) == {
        "docs": True,
        "python": False,
        "java": False,
        "package": False,
        "check": False,
    }
    assert all(v for k, v in changes.switches(changes.layers_for({"ci"})).items() if k != "docs")


def test_every_doc_test_exists():
    assert all((changes.ROOT / name).is_file() for name in changes.DOC_TESTS)


def test_check_runs_the_four_default_layers_when_asked_for_all():
    assert check.default_layers(True, "origin/main") == {"lint", "offline", "java", "fixture"}


def test_check_falls_back_to_everything_when_the_base_is_unknown():
    assert check.default_layers(False, "no-such-ref-for-the-test") == {"lint", "offline", "java", "fixture"}


def test_changed_since_lists_edits_and_untracked_files(tmp_path, monkeypatch):
    def git(*args):
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "base")
    (tmp_path / "new.md").write_text("x", encoding="utf-8")
    monkeypatch.setattr(changes, "ROOT", tmp_path)
    assert changes.changed_since("main") == ["new.md"]
