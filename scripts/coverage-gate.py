#!/usr/bin/env python3
"""Fail when lines changed against the base branch are covered below THRESHOLD percent.

Runs the offline Python tests and the Java simulated-host tests under coverage, then
diff-cover reports changed executable lines (Python and Java together) that no test ran.
No global percentage; native bindings are excluded because only native E2E can run them.

  python scripts/coverage-gate.py [--compare-branch origin/main]
  python scripts/coverage-gate.py --stage {python,java,report}
"""

import argparse
import subprocess
import sys

from tooling import ROOT, dependency

THRESHOLD = 90
EXCLUDE = ("**/nativehost/Native*.java", "extension/src/host/**", "tests/**", "extension/src/test/**")
BUILD = ROOT / "build"
OUT = BUILD / "coverage"
PYTHON_XML = OUT / "python.xml"
JAVA_XML = OUT / "java.xml"


def run(*command: object) -> None:
    subprocess.run([str(part) for part in command], cwd=ROOT, check=True)


def python_coverage() -> None:
    PYTHON_XML.unlink(missing_ok=True)
    run(sys.executable, "-m", "pytest", "-q", f"--cov-report=xml:{PYTHON_XML}", "--cov")


def java_coverage() -> None:
    java_exec = OUT / "java.exec"
    JAVA_XML.unlink(missing_ok=True)
    java_exec.unlink(missing_ok=True)
    run(sys.executable, "scripts/test-java.py", "--jacoco", java_exec)
    run(
        "java", "-jar", dependency("jacoco-cli"), "report", java_exec,
        "--classfiles", BUILD / "test-classes", "--sourcefiles", ROOT / "extension/src/main/java",
        "--xml", JAVA_XML, "--quiet",
    )  # fmt: skip


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--compare-branch", default="origin/main")
    parser.add_argument("--stage", choices=("all", "python", "java", "report"), default="all")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if args.stage in ("all", "python"):
        python_coverage()
    if args.stage in ("all", "java"):
        java_coverage()
    if args.stage in ("python", "java"):
        return 0
    for report in (PYTHON_XML, JAVA_XML):
        if not report.is_file() or not report.stat().st_size:
            parser.error(f"Missing or empty coverage report: {report}")
    return subprocess.run(
        [
            "diff-cover", str(PYTHON_XML), str(JAVA_XML),
            "--compare-branch", args.compare_branch,
            "--fail-under", str(THRESHOLD),
            "--exclude", *EXCLUDE,
            "--src-roots", str(ROOT / "extension/src/main/java"),
        ],
        cwd=ROOT, check=False,
    ).returncode  # fmt: skip


if __name__ == "__main__":
    raise SystemExit(main())
