#!/usr/bin/env python3
"""Classify changed paths into change classes and the check layers they need; CI and check.py share this.

python scripts/changes.py [--base origin/main]      print classes and layers for the working tree against BASE
python scripts/changes.py --github-output FILE      append job switches for the changes job (reads git diff HEAD^1 HEAD)
python scripts/changes.py --all --github-output F   force every layer (push, dispatch)

Classes: docs, python, protocol, java, ci. A path no rule names counts as ci, which needs every layer.
"""

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DOC_TESTS = (
    "tests/test_skill_commands.py",
    "tests/test_protocol_reference.py",
    "tests/test_capability_map.py",
)

LAYERS = ("lint", "docs", "offline", "java", "fixture", "package")

CLASS_LAYERS = {
    "docs": {"docs"},
    "python": {"offline", "fixture", "package"},
    "protocol": {"offline", "java", "fixture", "package"},
    "java": {"offline", "java", "fixture"},
    "ci": set(LAYERS),
}

CI_PREFIXES = (".github/", "scripts/", "config/")
CI_FILES = {"pixi.lock", "pyproject.toml", ".gitattributes", "extension/deps.toml"}
PROTOCOL_PREFIXES = (
    "src/bitwig_agent/protocol/",
    "src/bitwig_agent/shared/",
    "src/bitwig_agent/data/",
)
JAVA_PREFIXES = ("extension/src/", "third-party/")
PYTHON_PREFIXES = ("src/", "tests/", "examples/", "packaging/")
DOC_PREFIXES = ("docs/", "skills/")


def classify_path(path: str) -> str:
    if path in CI_FILES or path.startswith(CI_PREFIXES):
        return "ci"
    if path.startswith(PROTOCOL_PREFIXES):
        return "protocol"
    if path.startswith(JAVA_PREFIXES):
        return "java"
    if path.startswith(PYTHON_PREFIXES) or path == "native-hosts.example.toml":
        return "python"
    if path.startswith(DOC_PREFIXES) or ("/" not in path and path.endswith(".md")):
        return "docs"
    return "ci"


def classify(paths: list[str]) -> set[str]:
    return {classify_path(path) for path in paths} or {"ci"}


def layers_for(classes: set[str]) -> set[str]:
    needed = {"lint"}.union(*(CLASS_LAYERS[name] for name in classes))
    if "offline" in needed:
        needed.discard("docs")
    return needed


def git_lines(*args: str) -> list[str]:
    done = subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8")
    return [line for line in done.stdout.splitlines() if line]


def changed_since(base: str) -> list[str] | None:
    try:
        fork = git_lines("merge-base", base, "HEAD")[0]
        tracked = git_lines("diff", "--name-only", "--no-renames", fork)
        untracked = git_lines("ls-files", "--others", "--exclude-standard")
    except (OSError, subprocess.CalledProcessError, IndexError):
        return None
    return sorted({*tracked, *untracked})


def changed_in_merge_commit() -> list[str] | None:
    try:
        return git_lines("diff", "--name-only", "--no-renames", "HEAD^1", "HEAD")
    except (OSError, subprocess.CalledProcessError):
        return None


def select(paths: list[str] | None) -> tuple[set[str], set[str]]:
    classes = classify(paths) if paths is not None else {"ci"}
    return classes, layers_for(classes)


def switches(layers: set[str]) -> dict[str, bool]:
    return {
        "docs": "docs" in layers,
        "python": "offline" in layers,
        "java": bool(layers & {"java", "fixture"}),
        "package": "package" in layers,
        "check": bool(layers & {"offline", "java", "fixture"}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--all", action="store_true", help="select every layer")
    parser.add_argument("--github-output", type=Path, help="append job switches to this file")
    args = parser.parse_args()
    if args.all:
        paths = None
    elif args.github_output:
        paths = changed_in_merge_commit()
    else:
        paths = changed_since(args.base)
    classes, layers = select(paths)
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as out:
            for name, value in switches(layers).items():
                out.write(f"{name}={str(value).lower()}\n")
    print(f"classes: {', '.join(sorted(classes))}")
    print(f"layers: {', '.join(layer for layer in LAYERS if layer in layers)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
