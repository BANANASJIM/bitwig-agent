"""The release command against throwaway git repositories: a local bare origin, real pypa builds, a fake extension
build and no network, push or GitHub call."""

import argparse
import os
import re
import runpy
import subprocess
import sys
import tarfile
import tomllib
import zipfile
from importlib import resources
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from release import ReleaseError, cli
from release.artifacts import EXTENSION, names, sdist_version, wheel_version
from release.changelog import released, section
from release.recipe import Recipe

from bitwig_agent.protocol.shared import shared

REPO_ROOT = Path(__file__).resolve().parents[1]
DATE = "2026-12-24"
SLUG = "owner/bitwig-agent"
OLD_HASHES = {"bitwig_agent-0.1.0.tar.gz": "1" * 64, EXTENSION: "2" * 64}

PYPROJECT = """\
[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "bitwig-agent"
version = "0.1.0"
requires-python = ">=3.11"

[project.urls]
Repository = "https://github.com/owner/bitwig-agent"

[tool.hatch.build.targets.sdist]
exclude = ["/packaging"]

[tool.hatch.build.targets.wheel]
packages = ["src/bitwig_agent"]
"""

CHANGELOG = """\
# Changelog

## [Unreleased]

### Added

- A new thing.

## [0.1.0] - 2026-01-01

### Added

- The first thing.

[Unreleased]: https://github.com/owner/bitwig-agent/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/owner/bitwig-agent/releases/tag/v0.1.0
"""

FAKE_BUILD = """\
import subprocess, tomllib, zipfile
from pathlib import Path

root = Path(__file__).resolve().parents[1]
version = {version}
def git(*args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()
build = git("rev-parse", "--short", "HEAD") + ("-dirty" if git("status", "--porcelain") else "")
(root / "build").mkdir(exist_ok=True)
with zipfile.ZipFile(root / "build/BitwigAgent.bwextension", "w") as archive:
    archive.writestr("bitwig-agent-build.properties", f"version={{version}}\\nbuild={{build}}+0123456789ab\\n")
"""
PYPROJECT_VERSION = 'tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]'


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def commit_all(root: Path, message: str) -> None:
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", message)


def options(version: str = "0.2.0", **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {"version": version, "date": DATE, "commit": None, "dry_run": False, "push": False}
    return argparse.Namespace(**(values | overrides))


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A released 0.1.0 (tag v0.1.0 on origin) with Unreleased entries and a native record added since."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    jars = tmp_path / "jars"
    jars.mkdir()
    monkeypatch.setenv("BITWIG_HOST_JARS", str(jars))
    origin, root = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "--quiet", "--bare", "--initial-branch=main", str(origin)], check=True)
    subprocess.run(["git", "clone", "--quiet", str(origin), str(root)], check=True, capture_output=True)
    git(root, "config", "user.name", "Release Test")
    git(root, "config", "user.email", "release@example.invalid")
    git(root, "switch", "--quiet", "--create", "main")
    (root / "pyproject.toml").write_text(PYPROJECT, encoding="utf-8")
    (root / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
    (root / ".gitignore").write_text("build/\ndist/\n", encoding="utf-8")
    (root / "src/bitwig_agent").mkdir(parents=True)
    (root / "src/bitwig_agent/__init__.py").write_text("", encoding="utf-8")
    (root / "scripts").mkdir()
    (root / "scripts/build.py").write_text(FAKE_BUILD.format(version=PYPROJECT_VERSION), encoding="utf-8")
    (root / "packaging/aur").mkdir(parents=True)
    Recipe.read(REPO_ROOT).with_version("0.1.0").with_checksums(OLD_HASHES).write(root)
    commit_all(root, "Release 0.1.0")
    git(root, "tag", "--annotate", "v0.1.0", "-m", "bitwig-agent 0.1.0")
    (root / "docs/verification").mkdir(parents=True)
    (root / "docs/verification/run-1.json").write_text("{}", encoding="utf-8")
    (root / "docs/verification/transcripts/c").mkdir(parents=True)
    (root / "docs/verification/transcripts/c/s.json").write_text("{}", encoding="utf-8")
    commit_all(root, "Record a native run")
    git(root, "push", "--quiet", "origin", "main", "v0.1.0")
    return root


def test_dry_run_checks_every_step_and_leaves_the_tree_unchanged(project: Path, capsys: pytest.CaptureFixture) -> None:
    head = git(project, "rev-parse", "HEAD")
    cli.cut(project, options(dry_run=True))
    out = capsys.readouterr().out
    assert git(project, "status", "--porcelain") == ""
    assert git(project, "rev-parse", "HEAD") == head
    assert git(project, "tag", "--list", "v0.2.0") == ""
    assert git(project, "branch", "--list", "release-0.2.0") == ""
    release = project / "build/release/0.2.0.dry-run"
    assert not (project / "build/release/0.2.0").exists()
    sums = (release / "SHA256SUMS").read_text(encoding="utf-8")
    assert [line.split("  ")[1] for line in sums.splitlines()] == list(names("0.2.0"))
    assert f"build `{head[:7]}-dirty+0123456789ab`" in (release / "notes.md").read_text(encoding="utf-8")
    assert "rebuilds byte-identical" in out
    assert "Dry run complete" in out
    assert "gh release create v0.2.0 --repo owner/bitwig-agent --verify-tag --draft --prerelease" in out


def test_dry_run_leaves_an_existing_release_directory_untouched(project: Path) -> None:
    final = project / "build/release/0.2.0"
    final.mkdir(parents=True)
    (final / "keep.txt").write_text("kept", encoding="utf-8")
    cli.cut(project, options(dry_run=True))
    assert [path.name for path in final.iterdir()] == ["keep.txt"]
    assert (final / "keep.txt").read_text(encoding="utf-8") == "kept"


def test_cut_commits_tags_and_records_the_built_hashes_without_pushing(
    project: Path, capsys: pytest.CaptureFixture
) -> None:
    base = git(project, "rev-parse", "--short", "HEAD")
    cli.cut(project, options())
    out = capsys.readouterr().out
    assert git(project, "branch", "--show-current") == "release-0.2.0"
    assert git(project, "log", "--format=%s", f"{base}..v0.2.0").splitlines() == [
        "Record the 0.2.0 release asset hashes in the AUR recipe",
        "Release 0.2.0",
    ]
    assert git(project, "cat-file", "-t", "v0.2.0") == "tag"
    assert git(project, "ls-remote", "--tags", "origin", "v0.2.0") == ""
    release = project / "build/release/0.2.0"
    lines = (release / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
    sums = {name: digest for digest, name in (line.split("  ") for line in lines)}
    tagged = cli.recipe_at(project, "v0.2.0")
    assert tagged.version == "0.2.0"
    assert tagged.digests() == {name: sums[name] for name in tagged.assets}
    changelog = git(project, "show", "v0.2.0:CHANGELOG.md")
    assert f"## [Unreleased]\n\n## [0.2.0] - {DATE}\n\n### Added\n\n- A new thing." in changelog
    assert "[Unreleased]: https://github.com/owner/bitwig-agent/compare/v0.2.0...HEAD\n" in changelog
    assert "[0.2.0]: https://github.com/owner/bitwig-agent/releases/tag/v0.2.0\n" in changelog
    notes = (release / "notes.md").read_text(encoding="utf-8")
    release_commit = git(project, "rev-parse", "--short", "v0.2.0~1")
    assert f"build `{release_commit}+0123456789ab`" in notes
    assert "[run-1](https://github.com/owner/bitwig-agent/blob/v0.2.0/docs/verification/run-1.json)" in notes
    assert "transcripts" not in notes
    assert "- A new thing." in notes
    assert "git push origin v0.2.0" in out
    cli.verify_tag(project, "v0.2.0")  # the release-tag workflow's check passes on the produced tag


def test_the_sdist_must_pack_only_tracked_files(project: Path) -> None:
    sdist = project.parent / "bitwig_agent-0.2.0.tar.gz"

    def pack(*names: str) -> None:
        with tarfile.open(sdist, "w:gz") as archive:
            for name in names:
                archive.add(project / "pyproject.toml", f"bitwig_agent-0.2.0/{name}")

    pack("PKG-INFO", "pyproject.toml")
    cli.check_sdist_tracked(project, sdist)
    (project / ".hypothesis").mkdir()
    (project / ".hypothesis/.gitignore").write_text("*\n", encoding="utf-8")
    assert git(project, "status", "--porcelain") == ""  # git itself does not see the cache
    pack("PKG-INFO", "pyproject.toml", ".hypothesis/x")
    with pytest.raises(ReleaseError, match=r"1 file\(s\) git does not track: .hypothesis/x"):
        cli.check_sdist_tracked(project, sdist)


def test_a_failed_build_stops_with_recovery_steps(project: Path, capsys: pytest.CaptureFixture) -> None:
    (project / "scripts/build.py").write_text(FAKE_BUILD.format(version='"9.9.9"'), encoding="utf-8")
    commit_all(project, "Break the extension version")
    git(project, "push", "--quiet", "origin", "main")
    with pytest.raises(ReleaseError, match="Built versions"):
        cli.cut(project, options())
    assert "git checkout - && git branch -D release-0.2.0" in capsys.readouterr().out
    assert git(project, "tag", "--list", "v0.2.0") == ""


def test_a_failure_before_the_first_commit_restores_main(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    head = git(project, "rev-parse", "HEAD")

    def refuse(*args: object) -> None:
        raise ReleaseError("commit refused")

    monkeypatch.setattr(cli, "commit", refuse)
    with pytest.raises(ReleaseError, match="commit refused"):
        cli.cut(project, options())
    assert "Nothing was committed or pushed" in capsys.readouterr().out
    assert git(project, "status", "--porcelain") == ""
    assert git(project, "branch", "--show-current") == "main"
    assert git(project, "rev-parse", "HEAD") == head
    assert git(project, "branch", "--list", "release-0.2.0") == ""


def test_a_failing_recovery_does_not_hide_the_original_error(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    def refuse(*args: object) -> None:
        raise ReleaseError("commit refused")

    def broken(*args: object) -> None:
        raise ReleaseError("checkout failed")

    monkeypatch.setattr(cli, "commit", refuse)
    monkeypatch.setattr(cli, "recover", broken)
    with pytest.raises(ReleaseError, match="commit refused") as raised:
        cli.cut(project, options())
    assert str(raised.value.__cause__) == "checkout failed"
    assert "Recovery failed too: checkout failed" in capsys.readouterr().out


def test_a_failed_prepare_restores_the_edited_files(project: Path) -> None:
    commit_pyproject(project, PYPROJECT.replace('version = "0.1.0"', 'version="0.1.0"'))
    with pytest.raises(ReleaseError, match="did not take the new version"):
        cli.cut(project, options())
    assert git(project, "status", "--porcelain") == ""
    assert git(project, "branch", "--show-current") == "main"


def commit_all_empty(root: Path) -> None:
    git(root, "commit", "--quiet", "--allow-empty", "-m", "Local only")


def retag(root: Path, name: str) -> None:
    git(root, "tag", "--annotate", name, "-m", name)


def commit_changelog(root: Path, text: str) -> None:
    (root / "CHANGELOG.md").write_text(text, encoding="utf-8")
    commit_all(root, "Edit changelog")
    git(root, "push", "--quiet", "origin", "main")


def commit_pyproject(root: Path, text: str) -> None:
    (root / "pyproject.toml").write_text(text, encoding="utf-8")
    commit_all(root, "Edit pyproject")
    git(root, "push", "--quiet", "origin", "main")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda root: (root / "stray.txt").write_text("x", encoding="utf-8"), "not clean"),
        (commit_all_empty, "HEAD is not origin/main"),
        (lambda root: retag(root, "v0.3.0"), "at or above 0.2.0 exist: v0.3.0"),
        (lambda root: retag(root, "v0.2.0"), "at or above 0.2.0 exist: v0.2.0"),
        (lambda root: git(root, "branch", "release-0.2.0"), "Branch release-0.2.0 exists"),
        (lambda root: git(root, "push", "--quiet", "origin", "HEAD:refs/heads/release-0.2.0"), "on origin"),
        (lambda root: commit_changelog(root, CHANGELOG.replace("### Added\n\n- A new thing.\n\n", "", 1)), "empty"),
        (lambda root: commit_changelog(root, CHANGELOG.replace("compare", "diff")), "no \\[Unreleased\\]"),
        (lambda root: commit_pyproject(root, PYPROJECT.replace("0.1.0", "0.1.5")), "AUR recipe at 0.1.0"),
    ],
)
def test_preflight_refuses(project: Path, change, message: str) -> None:
    change(project)
    with pytest.raises(ReleaseError, match=message):
        cli.cut(project, options())


def test_preflight_takes_a_given_commit_and_refuses_bad_input(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    commit_all_empty(project)
    assert cli.preflight(project, "0.2.0", "HEAD", push=False) == "v0.1.0"
    assert "HEAD" in capsys.readouterr().out
    with pytest.raises(ReleaseError, match=r"not a X\.Y\.Z version"):
        cli.preflight(project, "0.2", "HEAD", push=False)
    monkeypatch.delenv("BITWIG_HOST_JARS")
    with pytest.raises(ReleaseError, match="BITWIG_HOST_JARS"):
        cli.preflight(project, "0.2.0", "HEAD", push=False)


def test_preflight_with_push_requires_gh_auth(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[object, ...]] = []
    real = cli.run

    def run(*command: object, cwd: Path) -> str:
        if command[0] == "gh":
            calls.append(command)
            return ""
        return real(*command, cwd=cwd)

    monkeypatch.setattr(cli, "run", run)
    cli.preflight(project, "0.2.0", None, push=True)
    assert calls == [("gh", "auth", "status")]


def tag_release(root: Path, version: str, hashes: dict[str, str]) -> None:
    (root / "pyproject.toml").write_text(PYPROJECT.replace("0.1.0", version), encoding="utf-8")
    Recipe.read(root).with_version(version).with_checksums(hashes).write(root)
    commit_all(root, f"Release {version}")
    git(root, "tag", "--annotate", f"v{version}", "-m", version)


def test_prepare_refuses_a_version_it_cannot_set(project: Path) -> None:
    (project / "pyproject.toml").write_text(PYPROJECT.replace('version = "0.1.0"', 'version="0.1.0"'), encoding="utf-8")
    with pytest.raises(ReleaseError, match="did not take the new version"):
        cli.prepare(project, "0.2.0", DATE)


def test_tag_refuses_a_tag_without_the_built_hashes(project: Path) -> None:
    built = {"bitwig_agent-0.2.0.tar.gz": "3" * 64, EXTENSION: "4" * 64}
    tag_release(project, "0.2.0", built)
    git(project, "tag", "--delete", "v0.2.0")
    with pytest.raises(ReleaseError, match=re.escape("does not carry version 0.2.0 and the built asset hashes")):
        cli.tag(project, "0.2.0", "v0.1.0", built | {EXTENSION: "5" * 64})


def test_module_entry_point(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["release", "--help"])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_module("release", run_name="__main__")
    assert exit_.value.code == 0


def test_verify_tag_rejects_the_previous_release_hashes(project: Path) -> None:
    tag_release(project, "0.2.0", {"bitwig_agent-0.2.0.tar.gz": "1" * 64, EXTENSION: "2" * 64})
    with pytest.raises(ReleaseError, match="previous release's sha256sums"):
        cli.verify_tag(project, "v0.2.0")


def test_verify_tag_rejects_an_sdist_hash_the_tag_does_not_rebuild(project: Path) -> None:
    tag_release(project, "0.2.0", {"bitwig_agent-0.2.0.tar.gz": "3" * 64, EXTENSION: "4" * 64})
    with pytest.raises(ReleaseError, match=re.escape("is not the recorded bitwig_agent-0.2.0.tar.gz")):
        cli.verify_tag(project, "v0.2.0")


def test_verify_tag_rejects_version_disagreement(project: Path) -> None:
    with pytest.raises(ReleaseError, match=re.escape("pyproject.toml is at 0.1.0, not 0.2.0")):
        cli.verify_tag(project, "v0.2.0")
    with pytest.raises(ReleaseError, match=re.escape("No release tag below v0.0.1")):
        cli.previous_tag(project, "0.0.1")
    (project / "pyproject.toml").write_text(PYPROJECT.replace("0.1.0", "0.2.0"), encoding="utf-8")
    with pytest.raises(ReleaseError, match=re.escape("pkgver is 0.1.0, not 0.2.0")):
        cli.verify_tag(project, "v0.2.0")


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("wrong", ["v0.1.0", "v0.2.01", "v0.2.0-rc1", "0.2.0"])
def test_verify_tag_requires_exact_tag_in_each_source_url(project: Path, index: int, wrong: str) -> None:
    tag_release(project, "0.2.0", {"bitwig_agent-0.2.0.tar.gz": "3" * 64, EXTENSION: "4" * 64})
    recipe = Recipe.read(project)
    source = recipe.fields("source")[index]
    stale = source.replace("/v0.2.0/", f"/{wrong}/")
    Recipe(recipe.pkgbuild, recipe.srcinfo.replace(source, stale)).write(project)
    with pytest.raises(ReleaseError, match=r"AUR source.*tag v0\.2\.0"):
        cli.verify_tag(project, "v0.2.0")


def test_verify_tag_requires_the_extension_as_well_as_the_sdist(project: Path) -> None:
    tag_release(project, "0.2.0", {"bitwig_agent-0.2.0.tar.gz": "3" * 64, EXTENSION: "4" * 64})
    recipe = Recipe.read(project)
    Recipe(recipe.pkgbuild, recipe.srcinfo.replace(f"/{EXTENSION}", "/other.bwextension")).write(project)
    with pytest.raises(ReleaseError, match=re.escape(f"does not download {EXTENSION}")):
        cli.verify_tag(project, "v0.2.0")


def test_verify_tag_requires_the_recipe_to_download_the_sdist(project: Path) -> None:
    tag_release(project, "0.2.0", {"bitwig_agent-0.2.0.tar.gz": "3" * 64, EXTENSION: "4" * 64})
    recipe = Recipe.read(project)
    Recipe(recipe.pkgbuild, recipe.srcinfo.replace("bitwig_agent-0.2.0.tar.gz", "other.tar.gz")).write(project)
    with pytest.raises(ReleaseError, match=re.escape("does not download bitwig_agent-0.2.0.tar.gz")):
        cli.verify_tag(project, "v0.2.0")


def test_publish_pushes_then_drafts_on_the_pushed_tag_and_checks_the_draft(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    out = project / "build/release/0.2.0"
    commands = cli.publish_commands(project, "0.2.0", SLUG, out, out / "notes.md")
    assert commands[0] == ["git", "push", "origin", "v0.2.0"]
    assert commands[2][:9] == ["gh", "release", "create", "v0.2.0", "--repo", "owner/bitwig-agent", "--verify-tag",
                               "--draft", "--prerelease"]  # fmt: skip
    assert commands[2][-4:] == [f"build/release/0.2.0/{name}" for name in (*names("0.2.0"), "SHA256SUMS")]
    ran: list[tuple[object, ...]] = []
    assets = ",".join(sorted((*names("0.2.0"), "SHA256SUMS")))
    replies = {"view": f"true\t{assets}"}

    def run(*command: object, cwd: Path) -> str:
        ran.append(command)
        return replies["view"] if command[:3] == ("gh", "release", "view") else ""

    monkeypatch.setattr(cli, "run", run)
    cli.publish(project, "0.2.0", SLUG, commands)
    assert [list(command) for command in ran[:3]] == commands
    replies["view"] = f"false\t{assets}"
    with pytest.raises(ReleaseError, match="is not a draft"):
        cli.publish(project, "0.2.0", SLUG, commands)
    assert (
        "To withdraw them: git push origin --delete refs/tags/v0.2.0 refs/heads/release-0.2.0"
        in capsys.readouterr().out
    )


def test_a_major_release_is_not_a_prerelease(project: Path) -> None:
    out = project / "build/release/1.0.0"
    (*_, draft) = cli.publish_commands(project, "1.0.0", SLUG, out, out / "notes.md")
    assert "--draft" in draft
    assert "--prerelease" not in draft


@pytest.mark.parametrize("failing", [0, 1, 2])
def test_a_failed_push_says_what_was_pushed_and_what_remains(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, failing: int
) -> None:
    out = project / "build/release/0.2.0"
    commands = cli.publish_commands(project, "0.2.0", SLUG, out, out / "notes.md")

    def run(*command: object, cwd: Path) -> str:
        if list(command) == commands[failing]:
            raise subprocess.CalledProcessError(1, [str(part) for part in command], output="", stderr="denied\n")
        return ""

    monkeypatch.setattr(cli, "run", run)
    with pytest.raises(subprocess.CalledProcessError):
        cli.publish(project, "0.2.0", SLUG, commands)
    printed = capsys.readouterr().out
    assert f"Failed: {subprocess.list2cmdline(commands[failing])}" in printed
    for remaining in commands[failing:]:
        assert f"  {subprocess.list2cmdline(remaining)}" in printed
    pushed = ["refs/tags/v0.2.0", "refs/heads/release-0.2.0"][:failing]
    if pushed:
        assert f"To withdraw them: git push origin --delete {' '.join(pushed)}\n" in printed
    else:
        assert "--delete" not in printed
    assert ("gh release delete v0.2.0 --repo owner/bitwig-agent --yes" in printed) == (failing == 2)


def test_cut_with_push_publishes(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    published: list[str] = []
    monkeypatch.setattr(cli, "preflight", lambda *args: "v0.1.0")
    for step in ("prepare", "record_hashes", "check_reproducible", "tag"):
        monkeypatch.setattr(cli, step, lambda *args: None)
    monkeypatch.setattr(cli, "commit", lambda *args: None)
    monkeypatch.setattr(cli, "git", lambda *args: "")
    monkeypatch.setattr(cli, "build", lambda *args: dict.fromkeys(names("0.2.0"), "0" * 64))
    monkeypatch.setattr(cli, "extension_properties", lambda path: {"build": "abc+def"})
    monkeypatch.setattr(cli, "notes", lambda *args: args[3] / "notes.md")
    monkeypatch.setattr(cli, "publish", lambda root, version, slug, commands: published.append(version))
    cli.cut(project, options(push=True))
    assert published == ["0.2.0"]


def test_main_reports_failures(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    seen: list[argparse.Namespace] = []
    monkeypatch.setattr(cli, "cut", lambda root, args: seen.append(args))
    assert cli.main(["cut", "0.2.0", "--dry-run", "--date", DATE]) == 0
    assert seen[0].dry_run
    assert not seen[0].push
    assert seen[0].date == DATE

    def refuse(root: Path, tag: str) -> None:
        raise ReleaseError("stale recipe")

    monkeypatch.setattr(cli, "verify_tag", refuse)
    assert cli.main(["verify-tag", "v0.2.0"]) == 1
    assert "release: stale recipe" in capsys.readouterr().err

    def fail(root: Path, tag: str) -> None:
        raise subprocess.CalledProcessError(2, ["git", "fetch"], output="", stderr="no network\n")

    monkeypatch.setattr(cli, "verify_tag", fail)
    assert cli.main(["verify-tag", "v0.2.0"]) == 1
    assert "git fetch failed:\nno network" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cli.main(["cut", "0.2.0", "--dry-run", "--push"])


def test_run_drops_the_environment_that_changes_the_builds(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("PYTHONPATH", "scripts")
    monkeypatch.setenv("SOURCE_DATE_EPOCH", "0")
    code = "import os; print(os.environ.get('PYTHONPATH'), os.environ.get('SOURCE_DATE_EPOCH'))"
    assert cli.run(sys.executable, "-c", code, cwd=tmp_path) == "None None"


def test_recipe_edits_match_the_committed_recipe_and_reject_disagreement() -> None:
    recipe = Recipe.read(REPO_ROOT)
    same = recipe.with_version(recipe.version)  # a release resets pkgrel; a pkgrel bump on the same version is not one
    assert (same.version, same.digests(), same.assets) == (recipe.version, recipe.digests(), recipe.assets)
    assert recipe.with_checksums(recipe.digests()) == recipe
    bumped = recipe.with_version("10.0.0")
    assert bumped.version == "10.0.0"
    assert bumped.assets == ["bitwig_agent-10.0.0.tar.gz", EXTENSION]
    assert bumped.fields("noextract") == ["BitwigAgent-10.0.0.bwextension"]
    assert "pkgrel=1" in bumped.pkgbuild
    with pytest.raises(ReleaseError, match="No built asset"):
        recipe.with_checksums({EXTENSION: "0" * 64})
    with pytest.raises(ReleaseError, match="disagree on pkgver"):
        _ = Recipe(recipe.pkgbuild.replace("pkgver=", "pkgver=1"), recipe.srcinfo).version
    with pytest.raises(ReleaseError, match="disagree on sha256sums"):
        Recipe(recipe.pkgbuild, recipe.srcinfo.replace(recipe.checksums[0], "f" * 64)).digests()


def test_recipe_resets_pkgrel_in_both_files() -> None:
    srcinfo = "pkgbase = x\n\tpkgver = 0.6.0\n\tpkgrel = 3\n"
    edited = Recipe("pkgver=0.6.0\npkgrel=3\n", srcinfo).with_version("0.7.0")
    assert "\tpkgrel = 1\n" in edited.srcinfo
    assert "pkgrel=1\n" in edited.pkgbuild


def test_check_skips_the_tests_the_sdist_lacks() -> None:
    skipped = ["tests/test_aur_workflow.py", "tests/test_release.py"]
    recipe = Recipe.read(REPO_ROOT)
    sdist = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"][
        "targets"
    ]["sdist"]
    assert "/tests/test_coverage_gate.py" in sdist["exclude"]
    for path in skipped:
        assert f"--ignore={path}" in recipe.pkgbuild
        assert f"/{path}" in sdist["exclude"]


def test_recipe_version_pattern_matches_whole_dotted_numbers() -> None:
    srcinfo = "pkgbase = x\n\tpkgver = 0.6.0\n\tsource = a-0.6.0.tar.gz\n\tsource = b-10.6.0-0.6.0.1.zip\n"
    edited = Recipe("pkgver=0.6.0\npkgrel=3\nsha256sums=()\n", srcinfo).with_version("0.7.0")
    assert edited.fields("source") == ["a-0.7.0.tar.gz", "b-10.6.0-0.6.0.1.zip"]
    assert edited.pkgbuild.startswith("pkgver=0.7.0\npkgrel=1\n")


def test_changelog_edits() -> None:
    text = released(CHANGELOG, "0.2.0", DATE)
    assert section(text, "0.2.0") == "### Added\n\n- A new thing."
    assert section(text, "0.1.0") == "### Added\n\n- The first thing."
    with pytest.raises(ReleaseError, match=re.escape("no '## [Unreleased]' heading")):
        released("# Changelog\n", "0.2.0", DATE)
    with pytest.raises(ReleaseError, match=re.escape("no dated [0.3.0] section")):
        section(text, "0.3.0")


def test_artifact_metadata_checks(tmp_path: Path) -> None:
    root = tmp_path / "bitwig_agent-0.2.0"
    root.mkdir()
    (root / "PKG-INFO").write_text("Metadata-Version: 2.4\nName: bitwig-agent\nVersion: 0.2.0\n", encoding="utf-8")
    sdist = tmp_path / "bitwig_agent-0.2.0.tar.gz"
    with tarfile.open(sdist, "w:gz") as archive:
        archive.add(root, root.name)
    assert sdist_version(sdist) == "0.2.0"
    (root / "packaging").mkdir()
    (root / "packaging/PKGBUILD").write_text("", encoding="utf-8")
    with tarfile.open(sdist, "w:gz") as archive:
        archive.add(root, root.name)
    with pytest.raises(ReleaseError, match="contains packaging/"):
        sdist_version(sdist)
    with tarfile.open(sdist, "w:gz") as archive:
        archive.add(root / "packaging", f"{root.name}/PKG-INFO")
    with pytest.raises(ReleaseError, match="no regular PKG-INFO"):
        sdist_version(sdist)
    wheel = tmp_path / "other.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("other-1.0.dist-info/METADATA", "Name: other\nVersion: 1.0\n")
    with pytest.raises(ReleaseError, match="is not one bitwig-agent distribution"):
        wheel_version(wheel)


def test_installed_macos_assets_follow_the_host_table(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bitwig_agent.protocol.shared.shared", shared.__wrapped__)
    check = runpy.run_path(str(REPO_ROOT / "scripts/smoke-package.py"))["check_macos_assets"]
    monkeypatch.setattr(resources, "files", lambda _: tmp_path)
    data = tmp_path / "shared"
    data.mkdir()
    hosts = data / "host.json"
    hosts.write_text('[{"names":"names_1_0_0"}]', encoding="utf-8")
    check()

    hosts.write_text('[{"platform":"macos","names":"names_1_0_1_macos"}]', encoding="utf-8")
    source = tmp_path / "audio/coreaudio.m"
    source.parent.mkdir()
    with pytest.raises(RuntimeError, match=r"coreaudio\.m"):
        check()
    source.write_bytes(b"  ")
    with pytest.raises(RuntimeError, match=r"coreaudio\.m"):
        check()
    source.write_bytes(b"int main(void) { return 0; }\n")
    with pytest.raises(FileNotFoundError, match="names_1_0_1_macos"):
        check()
    table = data / "names_1_0_1_macos.json"
    table.write_text('{"classes":{"A":"a"},"members":{}}', encoding="utf-8")
    with pytest.raises(RuntimeError, match="names_1_0_1_macos"):
        check()
    table.write_text('{"classes":{"A":"a"},"members":{"A.b":{"owner":"A","name":"b"}}}', encoding="utf-8")
    check()


def test_build_write_resources_prepends_checkout_src_to_pythonpath(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = runpy.run_path(str(REPO_ROOT / "scripts/build.py"))
    write_resources = module["write_resources"]
    seen: list[str] = []

    def fake_run(cmd, *, check, env):
        assert check is True
        seen.append(env["PYTHONPATH"])

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    write_resources(tmp_path / "a")
    monkeypatch.setenv("PYTHONPATH", "/existing/path")
    write_resources(tmp_path / "b")

    expected_src = str(REPO_ROOT / "src")
    assert seen == [expected_src, f"{expected_src}{os.pathsep}/existing/path"]
