"""Verdicts of a run and the public verification record they make (verdict only: no commands, outputs or paths)."""

import datetime
import re
from pathlib import Path
from typing import get_args

from pydantic import ValidationError

import build
from bitwig_agent.protocol.verification import (
    HEADLINE_PLATFORM,
    Check,
    Extension,
    Host,
    Record,
    contract_hashes,
    tagged,
)

from . import evidence
from .config import ROOT, Config

VERDICTS = "verdicts.jsonl"
RECORDS = ROOT / "docs" / "verification"
CLEAN_BUILD = re.compile(r"([0-9a-f]{7,40})\+[0-9a-f]+")
"""`<short sha>+<classes digest>`: an uncommitted build carries `-dirty`, one outside git `unknown`."""
JUDGEMENTS = get_args(Check.model_fields["judgement"].annotation)


def clean_commit(run: Path) -> str:
    """The commit the run's extension was built from, refused unless the build is of a clean commit."""
    found = evidence.read_run(run)["extensionBuild"]
    match = CLEAN_BUILD.fullmatch(found)
    if match is None:
        raise SystemExit(f"refusing: extension build {found} is not of a clean commit")
    return match.group(1)


def checkout_at(commit: str) -> None:
    """Contract hashes come from this checkout, so it must be the extension's commit with unchanged sources."""
    if not build.git_output("rev-parse", "HEAD").startswith(commit) or build.git_output(
        "status", "--porcelain", "--", "src/bitwig_agent"
    ):
        raise SystemExit(f"refusing: check out the extension's commit {commit} with unchanged src/ first")


def verdict(run: Path, capability: str, result: str, judgement: str) -> Check:
    """Append the verdict on capability for the run, with its methods' contract hashes at the extension's commit."""
    checkout_at(clean_commit(run))
    hashes = contract_hashes()
    try:
        check = Check.model_validate(
            {
                "capability": capability,
                "methods": {name: hashes[name] for name in tagged(capability)},
                "result": result,
                "judgement": judgement,
            }
        )
    except ValidationError as exc:
        raise SystemExit(f"refusing: {exc}") from exc
    with (run / VERDICTS).open("a", encoding="utf-8") as handle:
        handle.write(check.model_dump_json() + "\n")
    return check


def make_record(run: Path) -> Record:
    """The record of a finished run whose proof passes; a capability's last verdict wins."""
    if not evidence.summary(run)[0]:
        raise SystemExit(f"refusing: the proof of {run.name} does not pass")
    data = evidence.read_run(run)
    checks = [Check.model_validate_json(line) for line in (run / VERDICTS).read_text(encoding="utf-8").splitlines()]
    return Record(
        format=1,
        date=datetime.date.fromisoformat(data["started"][:10]),
        host=Host(version=data["host"], jarSha256=data["jarSha256"], platform=HEADLINE_PLATFORM),
        extension=Extension(commit=clean_commit(run), build=data["extensionBuild"]),
        checks=list({check.capability: check for check in checks}.values()),
        evidence="sha256:" + evidence.sha256(run / "cli.log")[:16],
    )


def write_record(config: Config, run_id: str) -> Path:
    run = config.runs / run_id
    record = make_record(run)
    path = RECORDS / f"{run.name}.json"
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path
