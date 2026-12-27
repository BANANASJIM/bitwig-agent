"""Scenarios: setup calls, the calls under test and expectations on their results, run against the current run.

A scenario file is `scenarios/<capability>/<name>.json`. A string param that is exactly `${name}` takes the value an
earlier call captured. The verdict goes to the run's verdicts.jsonl and the transcript to its transcripts folder,
which native-record commits beside the record.
"""

import json
import os
import re
import shlex
import subprocess
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from bitwig_agent.core import views
from bitwig_agent.frontends.cli import EXIT_UNKNOWN, example_command
from bitwig_agent.protocol.verification import HEADLINE_PLATFORM, Extension, Host, tagged

from . import bitwig, evidence, harness, record, transcript
from .config import Config

VARIABLE = re.compile(r"\$\{(\w+)\}")
MISSING = object()


def number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Expect(_Strict):
    """A check on a dotted path into `{rc, result, error}` (list items by index); near compares numbers."""

    path: str
    op: Literal["equals", "present", "absent", "near"]
    value: Any = None
    tolerance: float = 0

    @model_validator(mode="after")
    def _near_a_number(self) -> "Expect":
        if self.op == "near" and not number(self.value):
            raise ValueError(f"near on {self.path} needs a number as value")
        return self


class Call(_Strict):
    method: str
    params: dict[str, Any] = Field(default_factory=dict)
    rc: int = 0
    """The exit code the call must end with."""
    capture: dict[str, str] = Field(default_factory=dict)
    """Variable name to the path of its value."""
    expect: list[Expect] = Field(default_factory=list)

    @field_validator("method")
    @classmethod
    def _known(cls, method: str) -> str:
        if not views.exists(method):
            raise ValueError(f"unknown method {method}")
        return method

    @field_validator("rc")
    @classmethod
    def _not_unknown(cls, rc: int) -> int:
        if rc == EXIT_UNKNOWN:
            raise ValueError(f"rc {EXIT_UNKNOWN} is an unknown outcome, which stops a run and cannot be expected")
        return rc


class Scenario(_Strict):
    format: Literal[1]
    setup: list[Call] = Field(default_factory=list)
    steps: list[Call] = Field(min_length=1)

    @model_validator(mode="after")
    def _captured_before_use(self) -> "Scenario":
        captured: set[str] = set()
        for call in [*self.setup, *self.steps]:
            unknown = set(variables(call.params)) - captured
            if unknown:
                raise ValueError(f"{call.method} uses {sorted(unknown)} before a call captures them")
            captured |= set(call.capture)
        return self


def load(path: Path) -> tuple[str, Scenario]:
    """The capability (the file's folder) and the scenario, refused unless it calls every method tagged with it."""
    capability = path.parent.name
    record.require_capability(capability)
    try:
        scenario = Scenario.model_validate_json(path.read_text(encoding="utf-8"))
    except ValidationError as exc:
        raise SystemExit(f"refusing: {path}: {exc}") from exc
    called = {call.method for call in [*scenario.setup, *scenario.steps]}
    missing = [method for method in tagged(capability) if method not in called]
    if missing:
        raise SystemExit(f"refusing: {path} never calls {missing}, so it cannot pass {capability}")
    return capability, scenario


def variables(node: Any) -> Iterator[str]:
    """The names of the string values that are exactly `${name}`; keys and embedded forms stay literal."""
    if isinstance(node, str) and (found := VARIABLE.fullmatch(node)):
        yield found.group(1)
    elif isinstance(node, list):
        for item in node:
            yield from variables(item)
    elif isinstance(node, dict):
        for item in node.values():
            yield from variables(item)


def substitute(node: Any, values: dict[str, Any]) -> Any:
    if isinstance(node, str) and (found := VARIABLE.fullmatch(node)):
        return values[found.group(1)]
    if isinstance(node, list):
        return [substitute(item, values) for item in node]
    if isinstance(node, dict):
        return {key: substitute(item, values) for key, item in node.items()}
    return node


def argv(method: str, params: dict[str, Any]) -> list[str]:
    """The CLI words and --field=value flags, the form the record step counts as a call of method."""
    return shlex.split(example_command(method, params))[1:]


def parsed(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def observed(done: subprocess.CompletedProcess[str]) -> dict[str, Any]:
    return {"rc": done.returncode, "result": parsed(done.stdout), "error": parsed(done.stderr)}


def field(document: Any, path: str) -> Any:
    node = document
    for part in path.split("."):
        if isinstance(node, dict) and part in node:
            node = node[part]
        elif isinstance(node, list) and part.isdecimal() and int(part) < len(node):
            node = node[int(part)]
        else:
            return MISSING
    return node


def json_equal(left: Any, right: Any) -> bool:
    """JSON numbers compare by value, but booleans are a separate type even inside arrays and objects."""
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(json_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, bool) or isinstance(right, bool):
        return left is right
    return bool(left == right)


def holds(expect: Expect, value: Any) -> bool:
    if expect.op == "present":
        return value is not MISSING
    if expect.op == "absent":
        return value is MISSING
    if expect.op == "equals":
        return json_equal(value, expect.value)
    return number(value) and abs(value - expect.value) <= expect.tolerance


def failures(call: Call, output: dict[str, Any]) -> list[str]:
    """What the call's output breaks: its exit code, an expectation, or a capture with nothing at its path."""
    found = [f"rc {output['rc']}, expected {call.rc}"] if output["rc"] != call.rc else []
    found += [
        f"{e.path} {e.op} {json.dumps(e.value)}: got {json.dumps(field(output, e.path), default=lambda _: 'nothing')}"
        for e in call.expect
        if not holds(e, field(output, e.path))
    ]
    return found + [
        f"capture {name}: nothing at {path}" for name, path in call.capture.items() if field(output, path) is MISSING
    ]


def write_transcript(config: Config, run: Path, name: str, calls: list[transcript.Call]) -> Path:
    """The scrubbed transcript in the run directory; refused if a path is left that scrubbing did not know."""
    user = harness.account()
    paths = {
        str(run): "<run>",
        str(config.state_root): "<state>",
        **{str(host.root): "<host-root>" for host in config.hosts.values()},
        str(harness.java_tmpdir(user.pw_name)): "<java-tmp>",
        user.pw_dir: "~",
    }
    data = evidence.read_run(run)
    raw = {
        "format": 1,
        "provenance": "native",
        "scenario": name,
        "run": run.name,
        "host": Host(version=data["host"], jarSha256=data["jarSha256"], platform=HEADLINE_PLATFORM),
        "extension": Extension(commit=record.clean_commit(run), build=data["extensionBuild"]),
        "calls": [call.model_dump() for call in calls],
    }
    try:
        written = transcript.Transcript.model_validate(transcript.scrubber(paths, user.pw_name)(raw))
    except ValidationError as exc:
        raise SystemExit(f"refusing to write the transcript of {name}: {exc}") from exc
    path = run / transcript.FOLDER / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(written.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return path


def run_scenario(config: Config, file: str) -> int:
    """Run the scenario at file (relative to the caller's directory) through the current run's CLI and a recorder.

    It stops at the first call that fails: a setup failure gives no verdict, a step failure a fail. A call that
    exits with an unknown outcome stops the run as a fail verdict, in setup too: it was recorded, never retried."""
    owner, run = harness.owned_run()
    capability, scenario = load(Path(os.environ.get("INIT_CWD", ".")) / file)
    record.checkout_at(record.clean_commit(run))
    name = f"{capability}/{Path(file).stem}"
    calls: list[transcript.Call] = []
    values: dict[str, Any] = {}
    broken: tuple[str, list[str], bool] | None = None
    with transcript.recording(owner["port"]) as recorder:
        planned: list[tuple[transcript.Phase, Call]] = [("setup", c) for c in scenario.setup]
        for phase, call in [*planned, *(("step", c) for c in scenario.steps)]:
            args = argv(call.method, substitute(call.params, values))
            harness.refuse_cli(args)
            at = recorder.clock()
            output = observed(bitwig.cli(args, recorder.port, run))
            calls.append(transcript.Call(phase=phase, argv=args, at=at, rc=output["rc"], exchanges=recorder.take()))
            unknown = output["rc"] == EXIT_UNKNOWN
            found = ["outcome unknown, stopped without retrying; inspect Bitwig"] if unknown else failures(call, output)
            if found:
                broken = (phase, [f"{shlex.join(args)}: {text}" for text in found], unknown)
                break
            values |= {key: field(output, path) for key, path in call.capture.items()}
    print(write_transcript(config, run, name, calls))
    if broken and broken[0] == "setup" and not broken[2]:
        raise SystemExit("setup failed, no verdict:\n" + "\n".join(broken[1]))
    print(record.verdict(run, capability, "fail" if broken else "pass", "readback").model_dump_json())
    print("\n".join(broken[1]) if broken else f"{name}: every expectation held")
    return int(bool(broken))
