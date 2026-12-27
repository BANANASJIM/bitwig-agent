"""The agent Skill may only teach what the CLI has: every command, method, field, reason and link must resolve."""

from __future__ import annotations

import asyncio
import os
import re
import shlex
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock

import pytest

from bitwig_agent.core.invoke import Result, check
from bitwig_agent.frontends import cli
from bitwig_agent.protocol.base import REASONS, ErrorCode
from bitwig_agent.protocol.registry import TOOLS

ROOT = Path(__file__).resolve().parent.parent
SKILL = ROOT / "skills" / "bitwig-agent"
FILES = sorted(SKILL.rglob("*.md"))
_GIT_ENV_OVERRIDES = frozenset(
    {
        "GIT_DIR",
        "GIT_WORK_TREE",
        "GIT_INDEX_FILE",
        "GIT_COMMON_DIR",
        "GIT_OBJECT_DIRECTORY",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    }
)


def _doc_files() -> list[Path]:
    if (ROOT / ".git").exists():
        env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_OVERRIDES}
        out = subprocess.check_output(["git", "ls-files", "-z", "docs"], cwd=ROOT, env=env, text=True)
        tracked = [ROOT / p for p in out.split("\0") if p.endswith(".md") and (ROOT / p).is_file()]
        return [ROOT / "USAGE.md", ROOT / "README.md", *sorted(tracked)]
    return [
        ROOT / "USAGE.md",
        ROOT / "README.md",
        *sorted(p for p in (ROOT / "docs").rglob("*.md") if "history" not in p.relative_to(ROOT / "docs").parts),
    ]


DOCS = _doc_files()
EXAMPLES = [*FILES, *DOCS]
LINKED = [*FILES, ROOT / "USAGE.md"]
COMMAND = re.compile(r"(?<![\w/.-])bitwig-agent(?=\s+\S)")
CODE = re.compile(r"```[^\n]*\n(.*?)```|`([^`\n]+)`", re.DOTALL)
SEPARATORS = re.compile(r"\s*(?:\|\||&&|[|;)]|\$\()\s*")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*")
DOTTED = re.compile(r"[a-z][A-Za-z0-9]*(?:\.[A-Za-z][A-Za-z0-9]*)+")
SNAKE = re.compile(r"[a-z]+(?:_[a-z]+)+")
CAMEL = re.compile(r"[a-z]+(?:[A-Z][a-z0-9]*)+")
LINK = re.compile(r"\]\((?!https?://|mailto:)([^)#\s]*)(?:#([^)\s]+))?\)")
HEADING = re.compile(r"^#{1,6}\s+(.*?)\s*$", re.MULTILINE)
PLACEHOLDER = re.compile(r"[<$]|\.\.\.|\u2026|^@|^-$|^[A-Z]+$|^\[[a-z ]+\]$")
ANGLE = re.compile(r"<[^<>]*>")
COMMENT = re.compile(r"\s+#.*")
CLI_FLAGS = {"help", "version", "format", "fields", "timeoutMs", "read-only"}
EXPOSED = {name: spec for name, spec in TOOLS.items() if spec.expose}
RESOURCES = {name.split(".")[0] for name in EXPOSED}
STALE = re.compile(r"bitwig-agent-rpc|bitwig-midi|stale_context|stale_target|\bexpected[A-Z]\w*|\btrackId\b")
OUTCOMES = {"already_matched", "not_applied"}
# Names the Skill uses that no method takes: result fields and a diagnostics event.
RESULT_NAMES = {
    "projectModified",
    "cursorClip",
    "selectedTrack",
    "diagnosticsMarker",
    "grid_rejected",
    "rawScale",
    "wouldFail",
    "parentPid",
    "waylandDisplay",
    "isError",
    "deltaDb",
    "onsetResolution",
    "hardwareInputs",
    "unreadFields",
    "midiLanes",
    "modulationRange",
    "automationClips",
    "armedTracks",
    "automationOverrideActive",
}


def schema_names() -> tuple[set[str], set[str]]:
    """Every property name and every enum or const string in the exposed methods' schemas."""
    properties: set[str] = set()
    values: set[str] = set()

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            properties.update(node.get("properties", {}))
            values.update(item for item in node.get("enum", []) if isinstance(item, str))
            if isinstance(node.get("const"), str):
                values.add(node["const"])
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    for spec in EXPOSED.values():
        walk(spec.model.model_json_schema())
    return properties, values


FIELDS, ENUM_VALUES = schema_names()
KNOWN_SNAKE = set(REASONS) | {code.value for code in ErrorCode} | OUTCOMES | ENUM_VALUES | RESULT_NAMES


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "1")


def code_spans(text: str) -> list[str]:
    return [block or span for block, span in CODE.findall(text)]


def commands(text: str) -> list[str]:
    """Each `bitwig-agent ...` invocation in code, cut at pipes, `;`, `&&` and `)`."""
    found = []
    for code in code_spans(text):
        for line in code.splitlines():
            for part in SEPARATORS.split(line):
                match = COMMAND.search(part)
                if match:
                    found.append(COMMENT.sub("", part[match.start() :]).strip())
    return found


def tokens(command: str) -> list[str]:
    """The words of an example; `[--flag=value]` marks an optional flag, and a line that is a synopsis has none."""
    command = ANGLE.sub(lambda match: match.group(0).replace(" ", "_"), command)
    try:
        words = shlex.split(command)[1:]
    except ValueError:
        words = command.split()[1:]
    words = [word[1:-1] if word.startswith("[--") and word.endswith("]") else word for word in words]
    return [] if words[:1] and words[0].startswith("<") else words


def is_resource(path: str) -> bool:
    return any(name.startswith(path + ".") for name in EXPOSED)


def resolve(words: list[str]) -> tuple[str, int]:
    """The longest leading run of words that names a method or resource, joined with dots."""
    path, count = "", 0
    for index, word in enumerate(words):
        candidate = ".".join(words[: index + 1])
        if not WORD.fullmatch(word) or (candidate not in EXPOSED and not is_resource(candidate)):
            break
        path, count = candidate, index + 1
    return path, count


def run_cli(argv: list[str]) -> str:
    """The error a real offline `bitwig-agent` run gives for argv, or an empty string when it exits 0."""
    out = asyncio.run(cli.execute(argv))
    return "" if out.code == 0 else (out.stderr or out.stdout).strip()[:160]


def offline_run(strict: bool):
    """Stands in for the host call: the real argument validation, or nothing when the example is partial."""

    async def run(method: str, arguments: dict[str, Any], progress: cli.Progress):
        return (check(method, arguments) if strict else None) or Result({})

    return run


def offline_respond(method: str, envelope: Any, view: Any, pretty: bool) -> cli.Output:
    return cli.failure(envelope) if hasattr(envelope, "error") else cli.Output()


def is_name_only(words: list[str], index: int) -> bool:
    """A `--flag` quoted without a value, as prose names it."""
    follower = words[index + 1 : index + 2]
    return words[index].startswith("--") and "=" not in words[index] and (not follower or follower[0].startswith("--"))


def without_placeholders(words: list[str]) -> tuple[list[str], bool]:
    """The example's words minus every flag value or operand that is a placeholder, and whether any was dropped."""
    kept, partial, index = [], False, 0
    while index < len(words):
        word = words[index]
        value = word.partition("=")[2] if word.startswith("--") else word
        if (
            word.startswith("--")
            and "=" not in word
            and index + 1 < len(words)
            and PLACEHOLDER.search(words[index + 1])
        ):
            partial, index = True, index + 2
        elif PLACEHOLDER.search(value):
            partial, index = True, index + 1
        else:
            kept.append(word)
            index += 1
    return kept, partial


def parse_problems(words: list[str], fragment: bool = False) -> list[str]:
    """Parse the example with the CLI's own flag and value rules and validate it against the method, sending nothing.

    A placeholder (`<ref>`, `$VAR`, `@file`, `...`) is dropped with its flag and the example is then only parsed:
    its remaining flags and values must parse, but a field it left out is not an error. So is a `fragment`, a method
    and flags quoted in prose, whose bare `--flag` names are dropped."""
    argv, dropped = without_placeholders([word for word in words if word != "\\"])
    partial = dropped or fragment
    if fragment:
        argv = [word for index, word in enumerate(argv) if not is_name_only(argv, index)]
    with mock.patch.object(cli, "run", offline_run(not partial)), mock.patch.object(cli, "respond", offline_respond):
        out = asyncio.run(cli.execute(argv))
    return [] if out.code == 0 else [(out.stderr or out.stdout).strip()[:200]]


def field_problems(path: str, flags: list[str]) -> list[str]:
    if path not in EXPOSED:
        return [] if "--help" in flags else [f"{path} is a resource: add a verb or --help"]
    allowed = set(EXPOSED[path].model.model_fields) | CLI_FLAGS
    return [f"{path}: no field {flag}" for flag in flags if flag[2:] not in allowed]


def problems(command: str) -> list[str]:
    words = tokens(command)
    flags = [word.partition("=")[0] for word in words if word.startswith("--")]
    leading = [word for word in words if not word.startswith("-") and "<" not in word]
    if not words or leading[:1] == ["batch"]:
        return []
    if not leading:
        return [f"unknown option {flag}" for flag in flags if flag not in {"--help", "--version"}]
    if leading[0] == "help":
        return [error] if (error := run_cli(leading)) else []
    path, count = resolve(leading)
    stray = [word for word in leading[count:] if WORD.fullmatch(word)]
    if not path or stray:
        return [f"{' '.join(leading[: count + 1])}: not a method or resource"]
    if failure := run_cli([*leading[:count], "--help"]):
        return [failure]
    parsed = [] if "--help" in flags or (not flags and len(words) <= count) else parse_problems(words)
    return field_problems(path, flags) or parsed


def prose_method_problems(span: str) -> list[str]:
    """A span written as space-form method (`clips copy`, `notes get`) must name an exposed method."""
    words = span.split()
    if len(words) < 2 or words[0] not in RESOURCES:
        return []
    path, count = resolve(words)
    if path not in EXPOSED:
        return [f"`{span}`: not an exposed method"]
    flags = [word.partition("=")[0] for word in words if word.startswith("--")]
    parsed = (
        [f"`{span}`: {error}" for error in parse_problems(tokens(f"x {span}"), fragment=True)] if words[count:] else []
    )
    return field_problems(path, flags) or parsed


def single_names(text: str) -> set[str]:
    return {span for span in code_spans(text) if re.fullmatch(r"[\w]+", span)}


def slug(heading: str) -> str:
    return re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-")


def link_problems(path: Path) -> list[str]:
    found = []
    for target, anchor in LINK.findall(path.read_text(encoding="utf-8")):
        file = (path.parent / target).resolve() if target else path
        if not file.exists():
            found.append(f"{path.name}: {target} is missing")
        elif (
            anchor
            and file.suffix == ".md"
            and anchor not in {slug(h) for h in HEADING.findall(file.read_text(encoding="utf-8"))}
        ):
            found.append(f"{path.name}: {target}#{anchor} has no such heading")
    return found


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: str(path.relative_to(ROOT)))
def test_every_command_example_resolves_parses_and_validates_offline(path: Path):
    failures = [
        f"{command}  ->  {problem}"
        for command in commands(path.read_text(encoding="utf-8"))
        for problem in problems(command)
    ]
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize("path", EXAMPLES, ids=lambda path: str(path.relative_to(ROOT)))
def test_methods_named_in_prose_are_exposed(path: Path):
    text = path.read_text(encoding="utf-8")
    dotted = sorted(
        name
        for name in {span.split()[0] for span in code_spans(text) if span.strip()}
        if DOTTED.fullmatch(name)
        and not name.endswith(".py")
        and name.split(".")[0] in RESOURCES - set(EXPOSED)
        and name not in EXPOSED
    )
    spaced = [p for span in code_spans(text) if "bitwig-agent" not in span for p in prose_method_problems(span.strip())]
    assert not dotted + spaced, dotted + spaced


@pytest.mark.parametrize("path", FILES, ids=lambda path: str(path.relative_to(SKILL)))
def test_reasons_fields_and_enum_values_in_prose_exist(path: Path):
    names = single_names(path.read_text(encoding="utf-8"))
    reasons = sorted(name for name in names if SNAKE.fullmatch(name) and name not in KNOWN_SNAKE)
    fields = sorted(name for name in names if CAMEL.fullmatch(name) and name not in FIELDS | RESULT_NAMES)
    assert not reasons + fields, f"unknown reasons or enum values {reasons}, unknown fields {fields}"


@pytest.mark.parametrize(
    ("guide", "fmt", "expected"),
    [("README.md", "tsv", "ref.id\tname\ntrack-1\tBass\n"), ("USAGE.md", "jsonl", '{"ref.id":"track-1"}\n')],
)
def test_track_examples_print_the_id_without_warnings(guide, fmt, expected):
    text = (ROOT / guide).read_text(encoding="utf-8")
    (example,) = (cmd for cmd in commands(text) if cmd.startswith(f"bitwig-agent tracks list --format={fmt} "))
    tracks = Result({"tracks": [{"ref": {"id": "track-1"}, "name": "Bass"}]})
    with mock.patch.object(cli, "run", return_value=tracks):
        out = asyncio.run(cli.execute(tokens(example)))
    assert (out.code, out.stdout, out.stderr) == (0, expected, "")


def test_the_skill_names_no_removed_entry_point_or_field():
    text = "\n".join(path.read_text(encoding="utf-8") for path in FILES)
    assert sorted(set(STALE.findall(text))) == []
    assert not re.search(r'version:\s*"0\.4', text)


def test_every_reference_is_reachable_from_skill_md():
    entry = SKILL / "SKILL.md"
    linked = {(entry.parent / target).resolve() for target, _ in LINK.findall(entry.read_text(encoding="utf-8"))}
    references = {path.resolve() for path in (SKILL / "references").glob("*.md")}
    assert references <= linked, sorted(path.name for path in references - linked)


@pytest.mark.parametrize("path", LINKED, ids=lambda path: str(path.relative_to(ROOT)))
def test_local_links_and_anchors_resolve(path: Path):
    assert not link_problems(path)


def test_long_references_open_with_a_contents_section():
    long = [
        path for path in (SKILL / "references").glob("*.md") if len(path.read_text(encoding="utf-8").splitlines()) > 100
    ]
    missing = [
        path.name for path in long if "## Contents" not in "\n".join(path.read_text(encoding="utf-8").splitlines()[:16])
    ]
    assert not missing


def test_the_checker_rejects_what_the_cli_does_not_have():
    bad = [
        "bitwig-agent notes apply --target=x",
        "bitwig-agent notes apply --help",
        "bitwig-agent grid modules insert --help",
        "bitwig-agent context fetch",
        "bitwig-agent audio capture now",
        "bitwig-agent tracks set --volumeDb=1",
        "bitwig-agent help nothing",
        "bitwig-agent tracks --target=x",
        "bitwig-agent tracks set --target=<track> --name -7",
        "bitwig-agent transport set playing=true",
        "bitwig-agent devices sampler set --target=<device> --keyTracking true",
        "bitwig-agent tracks set --target=<track> --volume=0.5 --loudness=2",
    ]
    good = [
        "bitwig-agent --help",
        "bitwig-agent tracks set --target=<track> --volume=0.5",
        "bitwig-agent clips pitch --target=<clip> --semitones -12",
        "bitwig-agent help values",
        "bitwig-agent help grid.apply",
        "bitwig-agent tracks --help",
        "bitwig-agent status",
        "bitwig-agent grid apply @patch.json --dryRun",
    ]
    assert all(problems(command) for command in bad)
    assert not [command for command in good if problems(command)]
    assert prose_method_problems("notes apply")
    assert prose_method_problems("clips copy --from=x --bogus=1")
    assert prose_method_problems("tracks set --name -7")
    assert prose_method_problems("transport set playing=true")
    assert not prose_method_problems("clips pitch --semitones -12")
    assert not prose_method_problems("clips pitch --semitones=-12")
    assert not prose_method_problems("clips copy")
    assert not prose_method_problems("tracks sends set")
    assert "no_such_reason" not in KNOWN_SNAKE
    assert "target_not_found" in KNOWN_SNAKE
    assert "volumeDb" not in FIELDS
    assert "volume" in FIELDS


def test_the_link_checker_rejects_a_missing_heading_and_file(tmp_path):
    page = tmp_path / "a.md"
    page.write_text("# Top\n\n[ok](#top) [bad](#nope) [gone](b.md)\n", encoding="utf-8")
    assert link_problems(page) == ["a.md: #nope has no such heading", "a.md: b.md is missing"]
