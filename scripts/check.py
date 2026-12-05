#!/usr/bin/env python3
"""Run separated evidence layers; never install/launch/control a native host by default.

From an existing development environment:
  python scripts/check.py --layer offline
  python scripts/check.py --layer coverage  # not default: repeats the offline and java test runs
  python scripts/check.py  # BITWIG_API_JAR=/path/to/bitwig.jar selects the installed host jar

Default layers: lint, offline Python, Java simulated-host, Java/MCP fixture. Missing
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

ROOT = Path(__file__).resolve().parents[1]
LAYERS = ("lint", "offline", "java", "fixture", "extension", "coverage")
HOST_JAR = Path(os.environ.get("BITWIG_API_JAR") or "/opt/bitwig-studio/bin/bitwig.jar")
DESCRIPTIONS = {
    "lint": "Static gates: ruff, mypy, Java format, duplicate detection; no API jar or native host",
    "offline": "Python unit/adapter fixtures; no JVM or native host",
    "java": "Java transport and simulated-host tests; installed or pinned public API jar",
    "fixture": "Real MCP/Python/Java protocol + registry fixture; NOT native editing",
    "extension": "Builds the extension against the installed host jar; runs by default only when that jar exists",
    "coverage": "Opt-in: re-runs Python and Java tests; changed lines must be at least 90% covered",
}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--layer", choices=LAYERS, action="append", help="repeat to select; default lint, offline, java, fixture"
    )
    parser.add_argument("--report", type=Path, help="write machine-readable layer outcomes here")
    args = parser.parse_args()
    child_env = dict(os.environ)
    if child_env.get("BITWIG_API_JAR"):
        child_env["BITWIG_API_JAR"] = str(Path(child_env["BITWIG_API_JAR"]).resolve())
    selected = set(args.layer or ("lint", "offline", "java", "fixture"))
    if not args.layer:
        if HOST_JAR.is_file():
            selected.add("extension")
        else:
            print(f"NOTE: {HOST_JAR} not found; the extension is not compiled against the real host jar", flush=True)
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
