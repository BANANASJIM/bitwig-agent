"""Cut a release up to a local tag and a draft-release command, or verify a pushed release tag.

  pixi run release X.Y.Z [--dry-run | --push] [--commit REV] [--date YYYY-MM-DD]
  pixi run python -m release verify-tag vX.Y.Z      (PYTHONPATH=scripts; the release-tag workflow runs it)

`cut` checks the tree, dates the changelog, bumps pyproject.toml and the AUR recipe, commits ("Release X.Y.Z") on a
`release-X.Y.Z` branch, builds the wheel, sdist and extension (BITWIG_HOST_JARS) from that commit, writes SHA256SUMS,
records the asset hashes in the recipe in a second commit, proves the sdist rebuilds byte-identical from it, tags it
and writes the release notes. Every step checks its own result and stops on a mismatch. It prints the push and
`gh release create --draft` commands; `--push` runs them. `--dry-run` does everything but commit, tag and push, builds
into `build/release/X.Y.Z.dry-run` (the real output directory is left alone) and restores the edited files.
Publishing the draft stays a human step.
"""

import argparse
import datetime
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

from tooling import sha256_of

from . import ReleaseError
from .artifacts import SUMS, extension_properties, names, sdist_version, wheel_version, write_sums
from .changelog import released, section
from .recipe import DIRECTORY, Recipe

ROOT = Path(__file__).resolve().parents[2]
VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
CHANGELOG = "CHANGELOG.md"
PYPROJECT = "pyproject.toml"
RECIPE_FILES = (f"{DIRECTORY.as_posix()}/PKGBUILD", f"{DIRECTORY.as_posix()}/.SRCINFO")
PREPARED = (CHANGELOG, PYPROJECT, *RECIPE_FILES)
# PYTHONPATH (scripts/, for this package) would make `python -m build` scripts/build.py instead of pypa build; a
# SOURCE_DATE_EPOCH would change the sdist's timestamps, so the local sdist hash would differ from CI's rebuild.
DROPPED_ENV = {"PYTHONPATH", "SOURCE_DATE_EPOCH"}


def report(message: str) -> None:
    print(message, flush=True)


def run(*command: object, cwd: Path) -> str:
    """Run a command and return its stdout, without DROPPED_ENV."""
    environment = {key: value for key, value in os.environ.items() if key not in DROPPED_ENV}
    return subprocess.run(
        [str(part) for part in command], cwd=cwd, env=environment, check=True, capture_output=True, text=True
    ).stdout.strip()


def git(root: Path, *args: str) -> str:
    return run("git", *args, cwd=root)


def version_key(version: str) -> tuple[int, ...]:
    if not VERSION.fullmatch(version):
        raise ReleaseError(f"{version!r} is not a X.Y.Z version")
    return tuple(map(int, version.split(".")))


def released_versions(root: Path) -> list[str]:
    tags = git(root, "tag", "--list", "v*").split()
    return sorted((tag[1:] for tag in tags if VERSION.fullmatch(tag[1:])), key=version_key)


def previous_tag(root: Path, version: str) -> str:
    """The newest release tag below `version`; its recipe hashes are the stale ones a release must not carry."""
    below = [known for known in released_versions(root) if version_key(known) < version_key(version)]
    if not below:
        raise ReleaseError(f"No release tag below v{version}")
    return f"v{below[-1]}"


def pyproject_version(root: Path, ref: str | None = None) -> str:
    text = git(root, "show", f"{ref}:{PYPROJECT}") if ref else (root / PYPROJECT).read_text(encoding="utf-8")
    return str(tomllib.loads(text)["project"]["version"])


def recipe_at(root: Path, ref: str) -> Recipe:
    return Recipe(*(git(root, "show", f"{ref}:{path}") + "\n" for path in RECIPE_FILES))


def repository(root: Path) -> str:
    """The GitHub repository URL pyproject.toml names."""
    text = (root / PYPROJECT).read_text(encoding="utf-8")
    return str(tomllib.loads(text)["project"]["urls"]["Repository"])


def check_recipe(recipe: Recipe, version: str, previous: Recipe) -> dict[str, str]:
    """The recipe's asset digests, once its version is `version` and no hash is the previous release's."""
    if recipe.version != version:
        raise ReleaseError(f"AUR recipe pkgver is {recipe.version}, not {version}")
    digests = recipe.digests()
    for asset in names(version)[1:]:
        if asset not in digests:
            raise ReleaseError(f"The AUR recipe does not download {asset}")
    stale = set(digests.values()) & set(previous.checksums)
    if stale:
        raise ReleaseError(f"AUR recipe still carries the previous release's sha256sums: {sorted(stale)}")
    return digests


def build_sdist(root: Path, outdir: Path) -> Path:
    run(sys.executable, "-m", "build", "--sdist", "--no-isolation", "--outdir", outdir, root, cwd=root)
    (sdist,) = outdir.glob("*.tar.gz")
    return sdist


def check_sdist_tracked(root: Path, sdist: Path) -> None:
    """Refuse an sdist that packs anything git does not track (a local cache hatchling does not ignore)."""
    tracked = set(git(root, "ls-files").splitlines())
    prefix = sdist.name.removesuffix(".tar.gz") + "/"
    with tarfile.open(sdist) as archive:
        members = {m.name.removeprefix(prefix) for m in archive if m.isfile()}
    extra = sorted(members - tracked - {"PKG-INFO"})
    if extra:
        raise ReleaseError(f"{sdist.name} packs {len(extra)} file(s) git does not track: {', '.join(extra[:10])}")


def check_reproducible(root: Path, sdist: str, expected: str) -> None:
    """Rebuild the sdist from the tree; hatchling's reproducible builds must give the recorded bytes."""
    with tempfile.TemporaryDirectory() as temporary:
        rebuilt = build_sdist(root, Path(temporary))
        if rebuilt.name != sdist or sha256_of(rebuilt) != expected:
            raise ReleaseError(f"{rebuilt.name} rebuilt from the tree is not the recorded {sdist} ({expected})")
    report(f"    ok: {sdist} rebuilds byte-identical (sha256 {expected})")


def preflight(root: Path, version: str, commit: str | None, push: bool) -> str:
    report("==> Preflight")
    version_key(version)
    status = git(root, "status", "--porcelain")
    if status:
        raise ReleaseError(f"Working tree is not clean:\n{status}")
    git(root, "fetch", "--quiet", "--tags", "origin", "main")
    target = commit or "origin/main"
    if git(root, "rev-parse", "HEAD") != git(root, "rev-parse", f"{target}^{{commit}}"):
        raise ReleaseError(f"HEAD is not {target}; check it out first")
    newer = [known for known in released_versions(root) if version_key(known) >= version_key(version)]
    if newer:
        raise ReleaseError(f"Release tags at or above {version} exist: {', '.join(f'v{known}' for known in newer)}")
    branch = f"release-{version}"
    if git(root, "branch", "--list", branch) or git(root, "ls-remote", "--heads", "origin", branch):
        raise ReleaseError(f"Branch {branch} exists locally or on origin (a failed earlier run?); delete it first")
    previous = previous_tag(root, version)
    released((root / CHANGELOG).read_text(encoding="utf-8"), version, "0000-00-00")
    recipe = Recipe.read(root)
    current = pyproject_version(root)
    recipe.digests()  # raises when PKGBUILD and .SRCINFO disagree on sources or sha256sums
    if recipe.version != current:
        raise ReleaseError(f"pyproject.toml is at {current} but the AUR recipe at {recipe.version}")
    jars = os.environ.get("BITWIG_HOST_JARS", "")
    if not jars or not Path(jars).is_dir():
        raise ReleaseError("Set BITWIG_HOST_JARS to the directory of <version>.jar host jars")
    if push:
        run("gh", "auth", "status", cwd=root)
    report(f"    ok: clean tree, HEAD {git(root, 'rev-parse', '--short', 'HEAD')} is {target}; {current} -> {version}")
    report(f"    ok: CHANGELOG.md Unreleased has entries; previous release {previous}")
    return previous


def prepare(root: Path, version: str, date: str) -> None:
    report("==> Date the changelog and set the version")
    changelog = released((root / CHANGELOG).read_text(encoding="utf-8"), version, date)
    (root / CHANGELOG).write_text(changelog, encoding="utf-8")
    pyproject = (root / PYPROJECT).read_text(encoding="utf-8")
    pyproject = re.sub(r'^version = "[^"]*"$', f'version = "{version}"', pyproject, count=1, flags=re.MULTILINE)
    (root / PYPROJECT).write_text(pyproject, encoding="utf-8")
    Recipe.read(root).with_version(version).write(root)
    if pyproject_version(root) != version or Recipe.read(root).version != version:
        raise ReleaseError("pyproject.toml or the AUR recipe did not take the new version")
    section(changelog, version)
    report(f"    ok: CHANGELOG.md [{version}] - {date}; pyproject.toml, PKGBUILD and .SRCINFO at {version}")


def build(root: Path, version: str, out: Path, dry_run: bool) -> dict[str, str]:
    report("==> Build the wheel, sdist and extension")
    run(sys.executable, "-m", "build", "--no-isolation", "--outdir", out, root, cwd=root)
    run(sys.executable, root / "scripts/build.py", "--release", cwd=root)
    wheel, sdist, extension = names(version)
    shutil.copyfile(root / "build" / extension, out / extension)
    properties = extension_properties(out / extension)
    commit = git(root, "rev-parse", "--short", "HEAD") + ("-dirty" if dry_run else "")
    found = (wheel_version(out / wheel), sdist_version(out / sdist), properties.get("version"))
    if found != (version,) * 3 or not properties.get("build", "").startswith(f"{commit}+"):
        raise ReleaseError(
            f"Built versions {found}, extension build {properties.get('build')}: want {version}, {commit}"
        )
    check_sdist_tracked(root, out / sdist)
    digests = write_sums(out, [wheel, sdist, extension])
    report(f"    ok: wheel, sdist and extension at {version}; extension build {properties['build']}")
    for name, digest in digests.items():
        report(f"    ok: {digest}  {name}")
    return digests


def record_hashes(root: Path, version: str, previous: str, digests: dict[str, str]) -> None:
    report("==> Record the asset hashes in the AUR recipe")
    Recipe.read(root).with_checksums(digests).write(root)
    recorded = check_recipe(Recipe.read(root), version, recipe_at(root, previous))
    report(f"    ok: PKGBUILD and .SRCINFO sha256sums = {SUMS} for {', '.join(recorded)}; none is {previous}'s")


def commit(root: Path, paths: tuple[str, ...], message: str) -> None:
    git(root, "add", "--", *paths)
    git(root, "commit", "--quiet", "-m", message)
    report(f"    ok: committed {git(root, 'rev-parse', '--short', 'HEAD')} {message}")


def tag(root: Path, version: str, previous: str, digests: dict[str, str]) -> None:
    report("==> Tag")
    name = f"v{version}"
    git(root, "tag", "--annotate", name, "-m", f"bitwig-agent {version}")
    recorded = check_recipe(recipe_at(root, name), version, recipe_at(root, previous))
    if pyproject_version(root, name) != version or any(digests[asset] != value for asset, value in recorded.items()):
        raise ReleaseError(f"{name} does not carry version {version} and the built asset hashes")
    report(f"    ok: {name} at {git(root, 'rev-parse', '--short', f'{name}^{{commit}}')} carries {version} and {SUMS}")


def notes(root: Path, version: str, previous: str, out: Path, build_id: str) -> Path:
    """The release body: the changelog section, the checks this command ran, and SHA256SUMS."""
    repo = repository(root)
    changes = section((root / CHANGELOG).read_text(encoding="utf-8"), version)
    records = git(
        root, "diff", "--name-only", "--diff-filter=A", f"{previous}..HEAD", "--", ":(glob)docs/verification/*.json"
    )
    native = [f"  - [{Path(path).stem}]({repo}/blob/v{version}/{path})" for path in records.split()] or ["  - none"]
    body = "\n".join([
        changes,
        "",
        "## Verification",
        "",
        f"- `pixi run release {version}`: versions agree in pyproject.toml, the AUR recipe, the wheel, the sdist and the"
        f" extension (build `{build_id}`); the sdist rebuilds byte-identical from the tag; the recipe's sha256sums"
        f" equal SHA256SUMS and none is {previous}'s.",
        f"- Native verification records added since {previous}:",
        *native,
        f"- What is natively verified, task by task: the [capability map]({repo}/blob/v{version}/docs/capabilities.md).",
        "",
        "## SHA256SUMS",
        "",
        "```",
        (out / SUMS).read_text(encoding="utf-8").rstrip(),
        "```",
        "",
    ])  # fmt: skip
    path = out / "notes.md"
    path.write_text(body, encoding="utf-8")
    report(f"    ok: release notes {path}")
    return path


def publish_commands(root: Path, version: str, slug: str, out: Path, notes_file: Path) -> list[list[str]]:
    """Push the tag and the release branch, then create the draft release on that pushed tag (never a new tag).
    A 0.y.z release is marked prerelease."""
    name = f"v{version}"
    out = out.relative_to(root)
    assets = [(out / asset).as_posix() for asset in (*names(version), SUMS)]
    prerelease = ["--prerelease"] if version_key(version)[0] == 0 else []
    return [
        ["git", "push", "origin", name],
        ["git", "push", "origin", f"release-{version}"],
        ["gh", "release", "create", name, "--repo", slug, "--verify-tag", "--draft", *prerelease,
         "--title", name, "--notes-file", notes_file.relative_to(root).as_posix(), *assets],
    ]  # fmt: skip


def withdraw_hint(pushed: list[str]) -> None:
    """Say which refs this run already pushed and how to withdraw them."""
    if pushed:
        report(f"Already pushed: {' '.join(pushed)}. To withdraw them: git push origin --delete {' '.join(pushed)}")


def publish(root: Path, version: str, slug: str, commands: list[list[str]]) -> None:
    report("==> Push and create the draft release")
    for index, command in enumerate(commands):
        try:
            run(*command, cwd=root)
        except subprocess.CalledProcessError:
            # commands are: push the tag, push the branch, create the draft; only refs this run pushed are named.
            pushed = [f"refs/tags/v{version}", f"refs/heads/release-{version}"][:index]
            report(f"Failed: {subprocess.list2cmdline(command)}")
            report("To finish, run:")
            for remaining in commands[index:]:
                report("  " + subprocess.list2cmdline(remaining))
            withdraw_hint(pushed)
            if index == len(commands) - 1:
                report(f"If a draft was created anyway: gh release delete v{version} --repo {slug} --yes")
            raise
        report(f"    ok: {subprocess.list2cmdline(command[:4])}")
    view = run("gh", "release", "view", f"v{version}", "--repo", slug, "--json", "isDraft,assets",
               "--jq", '[.isDraft, (.assets | map(.name) | sort | join(","))] | @tsv', cwd=root)  # fmt: skip
    expected = ",".join(sorted((*names(version), SUMS)))
    if view != f"true\t{expected}":
        withdraw_hint([f"refs/tags/v{version}", f"refs/heads/release-{version}"])
        raise ReleaseError(f"Draft release v{version} is not a draft with exactly {expected}: {view}")
    report(f"    ok: draft release v{version} with {expected}")


def recover(root: Path, version: str, committed: bool) -> None:
    """After a failed real run: undo an uncommitted release, or say how to discard the committed one."""
    branch = f"release-{version}"
    if committed:
        report(f"Nothing was pushed. To start over: git checkout - && git branch -D {branch}"
               f" (and git tag -d v{version} if it was created)")  # fmt: skip
        return
    git(root, "checkout", "HEAD", "--", *PREPARED)
    if git(root, "branch", "--show-current") == branch:
        git(root, "checkout", "--quiet", "-")
        git(root, "branch", "--quiet", "-D", branch)
    report(f"Nothing was committed or pushed; restored {', '.join(PREPARED)} and removed branch {branch} if made.")


def cut(root: Path, args: argparse.Namespace) -> None:
    """Steps of `cut` (module docstring); `args` carries version, date, commit, dry_run and push."""
    version, dry_run, push = args.version, args.dry_run, args.push
    previous = preflight(root, version, args.commit, push)
    final = root / "build/release" / version
    out = final.with_name(f"{version}.dry-run") if dry_run else final
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    slug = repository(root).removeprefix("https://github.com/")
    committed = False
    try:
        prepare(root, version, args.date)
        if not dry_run:
            git(root, "switch", "--quiet", "--create", f"release-{version}")
            commit(root, PREPARED, f"Release {version}")
            committed = True
        digests = build(root, version, out, dry_run)
        build_id = extension_properties(out / names(version)[2])["build"]
        record_hashes(root, version, previous, digests)
        if not dry_run:
            commit(root, RECIPE_FILES, f"Record the {version} release asset hashes in the AUR recipe")
        report("==> Rebuild the sdist from the recorded tree")
        check_reproducible(root, names(version)[1], digests[names(version)[1]])
        if not dry_run:
            tag(root, version, previous, digests)
        report("==> Release notes")
        notes_file = notes(root, version, previous, out, build_id)
    except BaseException as error:
        if not dry_run:
            try:
                recover(root, version, committed)
            except Exception as failure:
                report(f"Recovery failed too: {failure}")
                raise error from failure
        raise
    finally:
        if dry_run:
            git(root, "checkout", "HEAD", "--", *PREPARED)
    commands = publish_commands(root, version, slug, final, final / notes_file.relative_to(out))
    if dry_run:
        report(
            "Dry run complete: nothing committed, tagged or pushed; edited files restored;"
            f" {final} untouched. Outputs in {out}"
        )
    elif push:
        publish(root, version, slug, commands)
    if not push:
        report("A real run then prints:" if dry_run else "Next, from the repository root, push and create the draft:")
        for command in commands:
            report("  " + subprocess.list2cmdline(command))
    report(
        f"Then open a pull request from release-{version} and merge it with a merge commit, so main contains the tag;"
        " verify the draft's assets and publish it so publish-pypi.yml promotes the verified release (docs/packaging.md)."
    )


def verify_tag(root: Path, name: str) -> None:
    """The release-tag check: one version everywhere, the sdist rebuilt from the tag matches the recipe hash, and no
    recipe hash is the previous release's (the extension needs proprietary host jars, so it cannot be rebuilt)."""
    version = name.removeprefix("v")
    version_key(version)
    if pyproject_version(root) != version:
        raise ReleaseError(f"pyproject.toml is at {pyproject_version(root)}, not {version}")
    previous = previous_tag(root, version)
    digests = check_recipe(Recipe.read(root), version, recipe_at(root, previous))
    report(f"ok: pyproject.toml, PKGBUILD and .SRCINFO at {version}; no sha256sum is {previous}'s")
    sdist = names(version)[1]
    check_reproducible(root, sdist, digests[sdist])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="release", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    cutting = commands.add_parser("cut", help="cut release X.Y.Z up to a local tag and the draft-release command")
    cutting.add_argument("version")
    cutting.add_argument("--commit", help="release this commit (checked out) instead of origin/main")
    cutting.add_argument("--date", default=datetime.date.today().isoformat(), help="release date (default today)")
    mode = cutting.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="do everything but commit, tag and push")
    mode.add_argument("--push", action="store_true", help="also push the tag and branch and create the draft release")
    verifying = commands.add_parser("verify-tag", help="check a release tag's recipe against a fresh sdist build")
    verifying.add_argument("tag")
    args = parser.parse_args(argv)
    try:
        if args.command == "cut":
            cut(ROOT, args)
        else:
            verify_tag(ROOT, args.tag)
    except subprocess.CalledProcessError as error:
        print(f"release: {subprocess.list2cmdline(error.cmd)} failed:\n{error.stderr}{error.stdout}", file=sys.stderr)
        return 1
    except ReleaseError as error:
        print(f"release: {error}", file=sys.stderr)
        return 1
    return 0
