#!/usr/bin/env python3
"""Run separated evidence layers; never install/launch/control a native host by default.

From an existing development environment:
  python scripts/check.py --layer offline
  python scripts/check.py --layer coverage  # not default: repeats the offline and java test runs
  python scripts/check.py --layer extension  # BITWIG_API_JAR=/path/to/bitwig.jar selects the host jar

Default layers: those the changed paths need (scripts/changes.py classifies the diff against origin/main and the
working tree); --all runs lint, offline Python, Java simulated-host and Java/MCP fixture regardless. Missing
requested prerequisites fail, never skip-to-green. No layer launches a native host.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import changes

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("lint", "docs", "offline", "java", "fixture", "extension", "coverage")
DESCRIPTIONS = {
    "lint": "Static gates: ruff, mypy, Java format, duplicate detection; no API jar or native host",
    "docs": "Doc-example and generated-doc freshness tests only; what a docs-only change can break",
    "offline": "Python unit/adapter fixtures; no JVM or native host",
    "java": "Java transport and simulated-host tests; installed or pinned public API jar",
    "fixture": "Real MCP/Python/Java protocol + registry fixture; NOT native editing",
    "extension": "Opt-in: builds the extension against the host jar named by BITWIG_API_JAR or installed",
    "coverage": "Opt-in: re-runs Python and Java tests; changed lines must be at least 90% covered",
}


def default_layers(everything: bool, base: str) -> set[str]:
    if everything:
        return {"lint", "offline", "java", "fixture"}
    classes, layers = changes.select(changes.changed_since(base))
    chosen = layers - {"package"}
    print(
        f"CHANGED [{', '.join(sorted(classes))}] -> {', '.join(layer for layer in LAYERS if layer in chosen)}",
        flush=True,
    )
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--layer", choices=LAYERS, action="append", help="repeat to select; default follows the changed paths"
    )
    parser.add_argument("--all", action="store_true", help="run every default layer regardless of what changed")
    parser.add_argument("--base", default="origin/main", help="ref the change classification diffs against")
    parser.add_argument("--report", type=Path, help="write machine-readable layer outcomes here")
    args = parser.parse_args()
    child_env = dict(os.environ)
    if child_env.get("BITWIG_API_JAR"):
        child_env["BITWIG_API_JAR"] = str(Path(child_env["BITWIG_API_JAR"]).resolve())
    selected = set(args.layer or default_layers(args.all, args.base))
    outcomes = []
    for layer in LAYERS:
        if layer not in selected:
            print(f"NOT REQUESTED [{layer}]: {DESCRIPTIONS[layer]}", flush=True)
            outcomes.append({"layer": layer, "status": "not_requested", "scope": DESCRIPTIONS[layer]})
            continue
        print(f"RUN [{layer}]: {DESCRIPTIONS[layer]}", flush=True)
        started = time.monotonic()
        result: dict[str, Any] = {"layer": layer, "scope": DESCRIPTIONS[layer]}
        commands = {
            "lint": [sys.executable, str(ROOT / "scripts/lint.py")],
            "docs": [sys.executable, "-m", "pytest", "-q", *changes.DOC_TESTS],
            "offline": [sys.executable, "-m", "pytest", "-q"],
            "java": [sys.executable, str(ROOT / "scripts/test-java.py")],
            "fixture": [sys.executable, str(ROOT / "scripts/smoke-mcp-java.py")],
            "extension": [sys.executable, str(ROOT / "scripts/build.py")],
            "coverage": [sys.executable, str(ROOT / "scripts/coverage-gate.py")],
        }
        command = commands[layer]
        result["command"] = command
        try:
            completed = subprocess.run(
                command,
                cwd=ROOT,
                env=child_env,
                check=False,
                timeout={
                    "lint": 600,
                    "docs": 300,
                    "offline": 900,
                    "java": 900,
                    "fixture": 240,
                    "extension": 600,
                    "coverage": 1500,
                }[layer],
            )
            result.update(status="passed" if completed.returncode == 0 else "failed", returncode=completed.returncode)
        except (OSError, subprocess.TimeoutExpired) as exc:
            result.update(status="failed", reason=str(exc))
        result["seconds"] = round(time.monotonic() - started, 3)
        print(f"{result['status'].upper()} [{layer}] {result.get('reason', '')}", flush=True)
        outcomes.append(result)
    report = {
        "recordedAt": datetime.now(UTC).isoformat(),
        "layers": outcomes,
        "boundary": "Passing checks are scoped evidence, not host E2E completion or user approval.",
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return int(any(result["status"] in {"failed", "blocked"} for result in outcomes))


if __name__ == "__main__":
    sys.exit(main())
