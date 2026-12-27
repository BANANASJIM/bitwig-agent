"""Verdicts of a run and the public verification record they make (verdict only: no commands, outputs or paths)."""

import datetime
import re
import shlex
import shutil
from pathlib import Path

from pydantic import ValidationError
from tooling import sha256_of

import bitwig_agent
import build
from bitwig_agent.frontends.cli import command_line
from bitwig_agent.protocol.capabilities import CAPABILITIES, TAXONOMY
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
from .transcript import FOLDER, RECORDS

VERDICTS = "verdicts.jsonl"
PACKAGE = Path(bitwig_agent.__file__).resolve().parent
"""The bitwig_agent the contract hashes come from."""
CLEAN_BUILD = re.compile(r"([0-9a-f]{7,40})\+[0-9a-f]+")
"""`<short sha>+<classes digest>`: an uncommitted build carries `-dirty`, one outside git `unknown`."""
JUDGEMENTS = ("agent", "tester")
"""Who gives a harness verdict: an agent running a test checklist (the default) or a person."""
CALL = re.compile(r"\$ (.+)  # \d\d:\d\d:\d\d port=\d+ rc=0")
"""A cli.log command line (`bitwig.cli`) that succeeded."""


def clean_commit(run: Path) -> str:
    """The commit the run's extension was built from, refused unless the build is of a clean commit."""
    found = evidence.read_run(run)["extensionBuild"]
    match = CLEAN_BUILD.fullmatch(found)
    if match is None:
        raise SystemExit(f"refusing: extension build {found} is not of a clean commit")
    return match.group(1)


def checkout_at(commit: str) -> None:
    """Contract hashes come from this checkout, so it must be the extension's commit with unchanged sources."""
    if (
        not PACKAGE.is_relative_to(ROOT / "src")
        or not build.git_output("rev-parse", "HEAD").startswith(commit)
        or build.git_output("status", "--porcelain", "--", "src/bitwig_agent")
    ):
        raise SystemExit(
            f"refusing: run from this checkout's environment, at the extension's commit {commit} with unchanged src/"
        )


def calls(run: Path) -> list[list[str]]:
    """The argv of each successful CLI call of the run, help requests left out."""
    found = (CALL.fullmatch(line) for line in (run / "cli.log").read_text(encoding="utf-8").splitlines())
    argvs = [shlex.split(match.group(1)) for match in found if match]
    return [argv for argv in argvs if "-h" not in argv and "--help" not in argv]


def called(method: str, argvs: list[list[str]]) -> bool:
    """Whether one of the calls is of method: its command words followed by flags only."""
    words = command_line(method).split()
    return any(argv[: len(words)] == words and all(a.startswith("-") for a in argv[len(words) :]) for argv in argvs)


def unexercised(run: Path, capability: str) -> list[str]:
    """The capability's tagged methods the run never called successfully."""
    argvs = calls(run)
    return [method for method in tagged(capability) if not called(method, argvs)]


def require_capability(capability: str) -> None:
    """A verdict is on a capability id; a method name is refused with the capabilities it is tagged with."""
    if capability in {known.id for known in TAXONOMY}:
        return
    tags = CAPABILITIES.get(capability)
    hint = (
        f"a method; give one of its capabilities: {', '.join(tags)}" if tags else "the ids are in docs/capabilities.md"
    )
    raise SystemExit(f"refusing: unknown capability {capability} ({hint})")


def verdict(run: Path, capability: str, result: str, judgement: str) -> Check:
    """Append the verdict on capability for the run, with its methods' contract hashes at the extension's commit."""
    require_capability(capability)
    checkout_at(clean_commit(run))
    missing = unexercised(run, capability) if result == "pass" else []
    if missing:
        raise SystemExit(f"refusing: a pass on {capability} needs a successful call of each of {missing} in cli.log")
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
        evidence="sha256:" + sha256_of(run / "cli.log")[:16],
    )


def copy_transcripts(run: Path) -> list[Path]:
    """The run's scenario transcripts, committed beside its record (a later recording of a scenario replaces it)."""
    copied = []
    for found in sorted((run / FOLDER).rglob("*.json")):
        target = RECORDS / FOLDER / found.relative_to(run / FOLDER)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(found, target)
        copied.append(target)
    return copied


def write_record(config: Config, run_id: str) -> list[Path]:
    """The record and the run's transcripts it wrote."""
    run = config.runs / run_id
    record = make_record(run)
    path = RECORDS / f"{run.name}.json"
    path.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return [path, *copy_transcripts(run)]
