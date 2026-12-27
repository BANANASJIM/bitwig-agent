"""Unix CLI over the core: `bitwig-agent <resource> <verb> --field=value`.

stdout carries data only and stderr one error object; the exit code says what to do next. Help and
discovery are offline; only a method call contacts the host.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import difflib
import itertools
import os
import re
import shlex
import sys
import textwrap
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from bitwig_agent.core import batch as core_batch
from bitwig_agent.core import jobs as core_jobs
from bitwig_agent.core import shaping, text_views, views
from bitwig_agent.core.invoke import (
    Envelope,
    Error,
    FollowOptions,
    Result,
    Running,
    check,
    decode,
    follow,
    invalid_params,
    invoke,
    stopped,
    unknown_method,
    wrap,
)
from bitwig_agent.core.invoke import follow_running as core_follow_running
from bitwig_agent.core.serialize import dumps
from bitwig_agent.core.shaping import Shape

SENTENCE_END = re.compile(r"(?<!e\.g)(?<!i\.e)\.\s")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z][A-Za-z0-9_]*)*")
NEGATIVE_NUMBER = re.compile(r"-(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?")
OWN_FLAGS = {"format": "string", "fields": "string"}
START_FLAGS = ("-h", "--help", "--version", "--read-only", "--wait")
VERSION_FLAGS = frozenset({"--verbose", "-v"})
VERSION_PROBE_TIMEOUT_MS = 500
VERSION_USAGE = "bitwig-agent --version [--verbose|-v]\nbitwig-agent version [--verbose|-v]"
EXIT_INTERRUPTED = 130
EXIT_PIPE_CLOSED = 141
USAGE_CODES = frozenset({"invalid_params", "unknown_method"})
EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_UNKNOWN, EXIT_RUNNING = 0, 1, 2, 3, 4
SUMMARY_WIDTH = 90
BATCH_USAGE = "batch [--check] [--expectViewHash=HASH] [-|@file]"
BATCH_HELP = "\n".join(
    [
        "bitwig-agent batch [--check] [--expectViewHash=HASH] [-|@file]",
        "",
        "Run JSON Lines from stdin (or @file), one write per line, in order (the core batch method; MCP has it as",
        "the batch tool with calls=[{method, params}]):",
        '  {"method":"tracks.set","params":{"target":{"kind":"track","id":"...","name":"..."},"mute":true}}',
        "params is optional; blank lines are skipped. Every line is validated before the first call is sent;",
        "reads, ack and batch are refused (call them on their own). --check validates offline without opening TCP",
        "(exit 0 when valid, exit 2 with refusal details on stderr). --expectViewHash checks song.view level 0",
        "before dispatching writes and refuses on mismatch. stdout gets one result line per line: it",
        "continues past applied|already_matched|sent and stops at the first error (stderr, prefixed with the",
        "line number), other outcome or still-running job (that result is printed), then prints",
        '{"outcome":"not_applied","reason":"not_reached"} for each later line and exits with that call\'s code.',
        "Nothing is retried or run in parallel. A later line cannot use a ref an earlier one returns: send it",
        "in a second batch.",
        "Example:",
        "  jq -c '.tracks[] | {method:\"tracks.set\",params:{target:.ref,mute:true}}' t.json | bitwig-agent batch",
    ]
)
EXIT_TABLE = (
    "0  success: a read, or outcome applied | already_matched | sent",
    "1  error other than invalid_params/unknown_method, or outcome not_applied (nothing changed, or not every entry)",
    "2  usage: invalid_params or unknown_method; fix the command",
    "3  outcome unknown: stop, inspect the real state and never resend",
    "4  still running: a long job outlived its wait, not an error; follow next (usually jobs get --id=ID) or pass --wait",
    "130  interrupted (Ctrl-C): if a write was in flight its state is unknown; inspect and never resend",
    "141  stdout closed during batch: no further call was sent; the last result was not delivered",
)


@dataclass(frozen=True)
class Output:
    stdout: str = ""
    stderr: str = ""
    code: int = EXIT_OK


@dataclass
class Parsed:
    arguments: dict[str, Any] = field(default_factory=dict)
    view: Shape = field(default_factory=Shape)
    seen: set[str] = field(default_factory=set)


class Inputs:
    """JSON values from the command line, a file or stdin; stdin is read at most once."""

    def __init__(self, stdin: Callable[[], str]) -> None:
        self.stdin = stdin
        self.used = False

    def text(self, token: str) -> str:
        if token == "-":
            if self.used:
                raise ValueError("stdin can be read once: give - for a single value")
            self.used = True
            return self.stdin()
        if token.startswith("@"):
            try:
                with open(token[1:], encoding="utf-8") as handle:
                    return handle.read()
            except OSError as exc:
                raise ValueError(f"Cannot read {token[1:]}: {exc.strerror}") from exc
        return token

    def json(self, token: str, label: str) -> Any:
        text = self.text(token)
        try:
            if not text.strip():
                raise ValueError("empty input")
            return decode(text)
        except ValueError as exc:
            raise ValueError(f"{label}: not strict JSON ({exc})") from exc


def text_line(value: Any, pretty: bool = False) -> str:
    return dumps(value, pretty) + "\n"


def exit_code(envelope: Envelope) -> int:
    if isinstance(envelope, Error):
        return EXIT_USAGE if envelope.error["code"] in USAGE_CODES else EXIT_ERROR
    if isinstance(envelope, Running):
        return EXIT_RUNNING
    if not envelope.failed:
        return EXIT_OK
    return EXIT_UNKNOWN if envelope.result["outcome"] == "unknown" else EXIT_ERROR


def failure(envelope: Error) -> Output:
    return Output(stderr=text_line(envelope.error), code=exit_code(envelope))


def text_out(text: str) -> Output:
    return Output(stdout=text + "\n")


def summary(text: str) -> str:
    sentence = SENTENCE_END.split(text.strip().split("\n", 1)[0], maxsplit=1)[0].rstrip(".")
    return sentence if len(sentence) <= SUMMARY_WIDTH else sentence[: SUMMARY_WIDTH - 3].rstrip() + "..."


def command_line(method: str) -> str:
    return "bitwig-agent " + method.replace(".", " ")


def render_flag(key: str, value: Any, types: dict[str, Any]) -> str:
    if value is True and types.get(key) == "boolean":
        return f"--{key}"
    if isinstance(value, str) and types.get(key) == "string":
        return f"--{key}={shlex.quote(value)}"
    return f"--{key}={shlex.quote(dumps(value))}"


def example_command(method: str, arguments: dict[str, Any]) -> str:
    types = views.field_types(method)
    return " ".join([command_line(method), *(render_flag(k, v, types) for k, v in arguments.items())])


def resources() -> dict[str, int]:
    counts: dict[str, int] = {}
    for name in views.names():
        head = name.split(".", 1)[0]
        counts[head] = counts.get(head, 0) + 1
    return counts


def method_index() -> list[str]:
    """Every exposed method under its resource: the command words and the required fields, from the registry."""
    lines: list[str] = []
    for resource, count in resources().items():
        lines.append(f"  {resource} ({count} {'method' if count == 1 else 'methods'})")
        lines += [
            f"    {BATCH_USAGE if name == 'batch' else views.usage(name)}"
            for name in views.names()
            if name.split(".", 1)[0] == resource
        ]
    return lines


def overview() -> str:
    return "\n".join(
        [
            f"bitwig-agent {views.version()}: control Bitwig Studio from a shell",
            "",
            "Usage:",
            "  bitwig-agent [--read-only] [--wait] <resource> <verb> [--field=value]... [--] [ARGS]   (tracks.set = tracks set)",
            "  bitwig-agent <resource> --help | <resource> <verb> --help | help <resource> <verb>",
            f"  bitwig-agent help <topic>   topics: {', '.join(views.help()['topics'])}",
            "",
            "Loop:",
            *textwrap.wrap(views.help("loop")["text"], 100, initial_indent="  ", subsequent_indent="  "),
            "",
            "Methods (required fields; <verb> --help lists the rest):",
            *method_index(),
            "",
            "Input: --field=value; a string field is taken literally, any other field as JSON (a field that may",
            "  also be a string takes a value that is not JSON literally: --position=start).",
            "  A non-string value may be @file or - (stdin). ARGS is one JSON object: inline, @file or -.",
            "  Field names are the protocol's (--dryRun, --timeoutMs). Flags and ARGS merge; a repeat is an error.",
            "  A ref field also takes --<kind>=REF (--track, --clip, --device ...) when REF's own kind matches.",
            "Output: stdout is the result as JSON (indented on a terminal, one line in a pipe).",
            "  stderr carries errors and warnings, including unknown_field for missing columns.",
            "  Methods with a record list: --format=jsonl|csv|tsv [--fields=a,b.c] prints only the records, one",
            "  per line; other keys stay in the JSON, the exit code follows the outcome; a running handle or an",
            "  error prints as JSON.",
            "  notes get --format=grid and arranger list --format=timeline print a read-only text view of the",
            "  same result (never an input: write with the JSON records).",
            '  A partial list adds one {"warning"} line to stderr; the exit code follows the outcome.',
            'Batch: runs JSON Lines of writes {"method":"a.b","params":{}} in order and stops at the first error',
            "  or outcome not in applied|already_matched|sent, or a job still running; each later line prints",
            '  {"outcome":"not_applied","reason":"not_reached"}.',
            "",
            "Exit codes:",
            *(f"  {line}" for line in EXIT_TABLE),
        ]
    )


def resource_help(prefix: str) -> str:
    names = [name for name in views.names() if name.startswith(prefix + ".")]
    verbs = {name: name[len(prefix) + 1 :].replace(".", " ") for name in names}
    width = max(map(len, verbs.values()))
    lines = [f"  {verb:<{width}}  {summary(views.method(name)['description'])}" for name, verb in verbs.items()]
    return "\n".join([f"bitwig-agent {prefix} <verb>:", *lines, "", f"Details: bitwig-agent {prefix} <verb> --help"])


def method_help(name: str) -> str:
    info = views.method(name)
    table = [
        f"  --{f['name']:<20} {f['type']}{' (required)' if f['required'] else ''}"
        + (f"  {' '.join(f['description'].split())}" if f["description"] else "")
        for f in views.fields(name)
    ]
    lines = [
        f"{command_line(name)} [--field=value]...    ({views.effect(name)})",
        "",
        info["description"],
        "",
        "Example:",
        f"  {example_command(name, info['examples'][0])}",
        "",
        "Fields:",
        *table,
    ]
    if info["requires"]:
        lines += ["", "Requires: " + ", ".join(info["requires"])]
    if views.records(name):
        lines += [
            "",
            f"Rows: --format=jsonl|csv|tsv [--fields=a,b.c] prints the {views.records(name)} records, one per line",
        ]
    for view in views.text_views_of(name):
        lines += [f"View: --format={view} prints {text_views.summary(name, view)}"]
    return "\n".join([*lines, "", f"Full JSON schema: bitwig-agent help {name} --schema"])


@dataclass
class Flag:
    name: str
    kind: Any
    equals: bool
    value: str


def _takes_next(flag: Flag, tokens: list[str]) -> bool:
    if not tokens:
        return False
    nxt = tokens[0]
    if nxt == "-" or not nxt.startswith("-"):
        return True
    return flag.kind != "string" and bool(NEGATIVE_NUMBER.fullmatch(nxt))


def bind(flag: Flag, tokens: list[str], inputs: Inputs) -> Any:
    """The value of one flag: a bare boolean is true; otherwise `=VALUE` or the next token, as a literal string or JSON.

    A field whose union admits a string takes a value that is not JSON, or a JSON number or boolean its union has no
    type for (--bars=60), as that string."""
    if flag.kind == "boolean" and not flag.equals:
        if tokens and tokens[0] in ("true", "false"):
            raise ValueError(f"--{flag.name} is a bare flag: write --{flag.name}={tokens[0]}")
        return True
    value = flag.value
    if not flag.equals:
        if not _takes_next(flag, tokens):
            raise ValueError(f"--{flag.name} needs a value: --{flag.name}=VALUE")
        value = tokens.pop(0)
    if flag.kind == "string":
        return value
    literal = isinstance(flag.kind, views.StringUnion) and value != "-" and not value.startswith("@")
    try:
        decoded = inputs.json(value, f"--{flag.name}")
    except ValueError:
        if not literal:
            raise
        return value
    if literal and isinstance(decoded, bool | int | float) and not flag.kind.admits(decoded):
        return value
    return decoded


def set_view(view: Shape, name: str, value: Any) -> Shape:
    if name == "format":
        return dataclasses.replace(view, format=str(value))
    return dataclasses.replace(view, fields=shaping.comma_fields(str(value)))


def own_flags(method: str) -> list[str]:
    """The shaping options a method offers: format when it has views, fields when it has records."""
    return [*(["format"] if views.shapeable(method) else []), *(["fields"] if views.takes_fields(method) else [])]


def unknown_flag(method: str, name: str) -> str:
    extras = ["--timeoutMs", *([f"--{flag}" for flag in own_flags(method)])]
    close = difflib.get_close_matches(f"--{name}", extras, n=1, cutoff=0.6)
    hint = f" (did you mean {close[0]}?)" if close else ""
    return f"{views.unknown_field_message(method, name).rstrip('.')}. Also accepted: {', '.join(extras)}{hint}"


def parse_options(method: str, rest: list[str], inputs: Inputs) -> Parsed:
    types = views.field_types(method)
    flags = {**{k: v for k, v in OWN_FLAGS.items() if k not in types}, **types}
    parsed, operands, tokens = Parsed(), list[str](), list(rest)
    while tokens:
        token = tokens.pop(0)
        if token == "--":
            operands, tokens = operands + tokens, []
        elif not token.startswith("--"):
            if token != "-" and token.startswith("-"):
                raise ValueError(f"Unknown option {token}: fields are written --name=value")
            operands.append(token)
        else:
            name, equals, value = token[2:].partition("=")
            if name not in flags:
                subject = views.subject(method)
                bound = kind_ref(Flag(name, "object", bool(equals), value), tokens, inputs) if subject else None
                if bound is None:
                    raise ValueError(unknown_flag(method, name))
                store(parsed, True, str(subject), bound)
                continue
            bound = bind(Flag(name, flags[name], bool(equals), value), tokens, inputs)
            store(parsed, name in types, name, bound)
    merge_operand(parsed.arguments, operands, inputs)
    return parsed


def kind_ref(flag: Flag, tokens: list[str], inputs: Inputs) -> dict[str, Any] | None:
    """The ref of `--<kind>=REF` when REF's own kind is <kind>; None for any other value, which stays an unknown flag."""
    try:
        value = bind(flag, tokens, inputs)
    except ValueError:
        return None
    return value if isinstance(value, dict) and value.get("kind") == flag.name else None


def store(parsed: Parsed, is_field: bool, name: str, bound: Any) -> None:
    if not is_field:
        if name in parsed.seen:
            raise ValueError(f"Duplicate argument: --{name}")
        parsed.seen.add(name)
        parsed.view = set_view(parsed.view, name, bound)
    elif name in parsed.arguments:
        raise ValueError(f"Duplicate argument: --{name}")
    else:
        parsed.arguments[name] = bound


def merge_operand(arguments: dict[str, Any], operands: list[str], inputs: Inputs) -> None:
    if not operands:
        return
    if len(operands) > 1:
        raise ValueError(f"Expected one ARGS object, got {len(operands)} operands: {' '.join(operands)}")
    values = inputs.json(operands[0], "ARGS")
    if not isinstance(values, dict):
        raise ValueError("ARGS must be a JSON object")
    repeated = sorted(set(values) & set(arguments))
    if repeated:
        raise ValueError(f"Given both as flag and in ARGS: {', '.join(repeated)}")
    arguments.update(values)


def respond(method: str, envelope: Envelope, view: Shape, pretty: bool) -> Output:
    if isinstance(envelope, Error):
        return failure(envelope)
    try:
        shaped = shaping.apply(method, envelope.result, view)
    except ValueError as exc:
        if views.read_only(method) or "outcome" not in envelope.result:
            return failure(invalid_params("", exc))
        raise
    stdout = shaped.text if shaped.text is not None else text_line(shaped.result, pretty)
    return Output(stdout=stdout, stderr=shaping.warning_lines(shaped), code=exit_code(envelope))


@dataclass
class Progress:
    inflight: str | None = None
    last_write: str | None = None
    running: dict[str, Any] | None = None
    completed: int = 0
    stdout: list[str] = field(default_factory=list)
    emit: Callable[[str], None] | None = None
    read_only: bool = False
    wait: bool = False

    def put(self, line: str) -> None:
        if self.emit is not None:
            self.emit(line)
        else:
            self.stdout.append(line)


async def run(method: str, arguments: dict[str, Any], progress: Progress) -> Envelope:
    is_write = not (views.read_only(method) or progress.read_only)
    progress.inflight = method if is_write else None
    progress.last_write = method if is_write else None
    envelope = await invoke(method, arguments, read_only=progress.read_only)
    progress.inflight = None
    if isinstance(envelope, Error) or (isinstance(envelope, Result) and "outcome" not in envelope.result):
        progress.last_write = None
    progress.completed += 1
    return envelope


def stop_output(envelope: Envelope, code: int, progress: Progress) -> Output:
    """A cut-short call as output: an unknown write is a result line on stdout, a refusal an error on stderr."""
    if isinstance(envelope, Error):
        return Output(stdout="".join(progress.stdout), stderr=text_line(envelope.error), code=code)
    return Output(stdout="".join(progress.stdout) + text_line(envelope.result), code=code)


def _running_handle(running: dict[str, Any]) -> str | None:
    job = running.get("job")
    if isinstance(job, dict) and isinstance(job.get("id"), str):
        return f"job {job['id']}"
    run_id = running.get("runId")
    if isinstance(run_id, str):
        return f"run {run_id}"
    return None


def interrupted(progress: Progress) -> Output:
    method = progress.inflight
    done = f"; {progress.completed} call(s) finished" if progress.completed else ""
    running = progress.running
    handle = _running_handle(running) if isinstance(running, dict) else None
    if method and handle:
        message = (
            f"Interrupted while waiting on {method} ({handle}); the job may still be running and its outcome is "
            f"unknown: inspect the job/real state and never resend{done}"
        )
    elif method:
        message = f"Interrupted: {method} was in flight and its outcome is unknown: inspect the real state and never resend{done}"
    else:
        message = f"Interrupted: no write was in flight, nothing changed{done}"
    envelope = stopped(method, "cancelled", message)
    if isinstance(running, dict) and not isinstance(envelope, Error):
        extra = dict(envelope.result)
        for key in ("job", "runId", "next"):
            if key in running:
                extra[key] = running[key]
        envelope = wrap(extra)
    return stop_output(envelope, EXIT_INTERRUPTED, progress)


async def follow_running(method: str, arguments: dict[str, Any], envelope: Running, progress: Progress) -> Envelope:
    if core_jobs.is_acknowledged(envelope.result):
        return envelope
    progress.inflight = method
    progress.running = envelope.result

    def on_step(current: Envelope) -> None:
        progress.completed += 1
        if isinstance(current, Running):
            progress.running = current.result

    settled = await core_follow_running(
        envelope,
        FollowOptions(
            method=method,
            params=arguments,
            read_only=progress.read_only,
            on_step=on_step,
            follow_job=follow,
        ),
    )
    progress.inflight = None
    progress.running = None
    return settled


async def call(method: str, rest: list[str], inputs: Inputs, pretty: bool, progress: Progress) -> Output:
    try:
        parsed = parse_options(method, rest, inputs)
        shaping.check(method, parsed.view)
    except (ValueError, TypeError, RecursionError) as exc:
        return failure(invalid_params("", exc))
    envelope = await run(method, parsed.arguments, progress)
    if progress.wait and isinstance(envelope, Running):
        envelope = await follow_running(method, parsed.arguments, envelope, progress)
    return respond(method, envelope, parsed.view, pretty)


def parse_batch(text: str) -> list[tuple[int, str, dict[str, Any]]]:
    calls = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            item = decode(line)
        except ValueError as exc:
            raise ValueError(f"line {number}: not strict JSON ({exc})") from exc
        try:
            method, params = core_batch.parse_call(item)
        except ValueError as exc:
            raise ValueError(f"line {number}: {exc}") from exc
        calls.append((number, method, params))
    if not calls:
        raise ValueError("batch: no calls on input")
    return calls


def at_line(number: int, error: Error) -> Error:
    return Error({**error.error, "message": f"line {number}: {error.error['message']}"})


def pipe_closed(method: str, number: int) -> Output:
    message = (
        f"stdout closed: no further call was sent; line {number} ({method}) ran but its result was not delivered, "
        "so its outcome is unknown: inspect the real state and never resend"
    )
    envelope = stopped(method, "not_observed", message)
    payload = envelope.error if isinstance(envelope, Error) else envelope.result
    return Output(stderr=text_line(payload), code=EXIT_PIPE_CLOSED)


@dataclass
class BatchRows:
    """The core batch as rows while it runs: a result line on stdout, an error on stderr naming its input line."""

    numbers: list[int]
    methods: list[str]
    progress: Progress
    stderr: str = ""
    seen: int = 0
    ran: int = 0
    """The last call that ran: every row after a stop is not_reached."""
    verdict: Envelope | None = None
    """The stopping call's envelope, else the last one: it sets the exit code."""

    def start(self, index: int) -> None:
        method = self.methods[index]
        self.progress.inflight = method
        self.progress.last_write = method

    def put(self, envelope: Envelope) -> None:
        index, self.seen = self.seen, self.seen + 1
        if self.verdict is None or not self.verdict.stops:  # a call that ran, not a not_reached row
            self.ran, self.verdict = index, envelope
            self.progress.inflight = None
            self.progress.completed += 1
        if isinstance(envelope, Error):
            self.stderr = failure(at_line(self.numbers[index], envelope)).stderr
        else:
            self.progress.put(text_line(envelope.result))


def parse_batch_options(rest: list[str]) -> tuple[str, bool, str | None]:
    source: str | None = None
    check_only = False
    expect_view_hash: str | None = None
    tokens = list(rest)
    while tokens:
        token = tokens.pop(0)
        if token == "--check":
            check_only = True
        elif token == "--expectViewHash" or token.startswith("--expectViewHash="):
            if expect_view_hash is not None:
                raise ValueError("Duplicate argument: --expectViewHash")
            _, equals, value = token.partition("=")
            if not equals:
                if not tokens or (tokens[0] != "-" and tokens[0].startswith("-")):
                    raise ValueError("--expectViewHash needs a value: --expectViewHash=HASH")
                value = tokens.pop(0)
            expect_view_hash = value
        elif token == "-" or token.startswith("@"):
            if source is not None:
                raise ValueError(
                    "batch takes - (stdin, the default) or @file (plus optional --check and --expectViewHash=HASH)"
                )
            source = token
        else:
            raise ValueError(
                "batch takes - (stdin, the default) or @file (plus optional --check and --expectViewHash=HASH)"
            )
    return source or "-", check_only, expect_view_hash


def _batch_refusal(envelope: Error, numbers: list[int]) -> Output:
    entries = envelope.error.get("entries")
    if not isinstance(entries, list):
        return failure(envelope)
    failed = [(i, entry) for i, entry in enumerate(entries) if isinstance(entry, dict) and "code" in entry]
    if not failed:
        return failure(envelope)
    annotated = [
        {**entry, "line": numbers[i]} if isinstance(entry, dict) and "code" in entry else entry
        for i, entry in enumerate(entries)
    ]
    details = "; ".join(f"line {numbers[i]}: {entry['message']}" for i, entry in failed)
    message = details if len(failed) == 1 else f"{len(failed)} of {len(entries)} calls refused, nothing ran. {details}"
    return Output(stderr=text_line({**envelope.error, "message": message, "entries": annotated}), code=EXIT_USAGE)


def _batch_check(
    calls: list[dict[str, Any]],
    batch_args: dict[str, Any],
    numbers: list[int],
    pretty: bool,
) -> Output:
    shape = check("batch", batch_args)
    if shape is not None:
        return failure(shape)
    error = core_batch.validate_batch(calls)
    if error is not None:
        return _batch_refusal(error, numbers)
    return Output(stdout=text_line({"valid": True, "calls": len(calls)}, pretty), code=EXIT_OK)


async def _preflight_batch(batch_args: dict[str, Any], read_only: bool) -> Output | None:
    if read_only:
        refused_ro = await invoke("batch", batch_args, read_only=True)
        if isinstance(refused_ro, Error):
            return failure(refused_ro)
    shape = check("batch", batch_args)
    return failure(shape) if shape is not None else None


async def batch(rest: list[str], inputs: Inputs, progress: Progress, *, pretty: bool = False) -> Output:
    try:
        if progress.wait:
            raise ValueError("--wait applies to single method calls, not batch")
        source, check_only, expect_view_hash = parse_batch_options(rest)
        numbered = parse_batch(inputs.text(source))
    except (ValueError, TypeError, RecursionError) as exc:
        return failure(invalid_params("", exc))
    numbers = [number for number, _, _ in numbered]
    calls: list[dict[str, Any]] = [{"method": method, "params": params} for _, method, params in numbered]
    batch_args: dict[str, Any] = {"calls": calls}
    if expect_view_hash is not None:
        batch_args["expectViewHash"] = expect_view_hash
    if check_only:
        return _batch_check(calls, batch_args, numbers, pretty)
    refused = await _preflight_batch(batch_args, progress.read_only)
    if refused is not None:
        return refused
    rows = BatchRows(numbers, [method for _, method, _ in numbered], progress)
    try:
        envelope = await core_batch.run(calls, emit=rows.put, start=rows.start, expect_view_hash=expect_view_hash)
    except BrokenPipeError:
        return pipe_closed(calls[rows.ran]["method"], rows.numbers[rows.ran])
    if isinstance(envelope, Error):
        return _batch_refusal(envelope, rows.numbers)
    return Output(stdout="".join(progress.stdout), stderr=rows.stderr, code=exit_code(rows.verdict or envelope))


def is_resource(path: str) -> bool:
    return any(name.startswith(path + ".") for name in views.names())


def known(path: str) -> bool:
    return views.exists(path) or is_resource(path)


def split_path(argv: list[str]) -> tuple[int, int]:
    """Bounds of the words naming a method or resource; a first word that names none takes every leading word."""
    start = 1 if argv[:1] == ["help"] else 0
    count = start
    while count < len(argv) and WORD.fullmatch(argv[count]) and known(".".join(argv[start : count + 1])):
        count += 1
    if count == start:
        while count < len(argv) and WORD.fullmatch(argv[count]):
            count += 1
    return start, count


def wants_help(argv: list[str], rest: list[str]) -> bool:
    options = rest[: rest.index("--")] if "--" in rest else rest
    return not argv or "-h" in options or "--help" in options


def verb_needed(path: str) -> Error:
    verbs = ", ".join(name[len(path) + 1 :].replace(".", " ") for name in views.names() if name.startswith(path + "."))
    return invalid_params(
        "", ValueError(f"{path} is a resource: choose a verb ({verbs}); see bitwig-agent {path} --help")
    )


def odd_first_token(argv: list[str]) -> Error | None:
    """The error for a first argument that is neither a word nor a help/version flag, naming it."""
    token = argv[0] if argv else "bitwig-agent"
    if WORD.fullmatch(token) or token in START_FLAGS or not argv:
        return None
    if token.startswith("-"):
        close = difflib.get_close_matches(token, START_FLAGS, n=1, cutoff=0.6)
        hint = f" (did you mean {close[0]}?)" if close else ""
        return invalid_params(
            "", ValueError(f"Unknown option {token}{hint}: start with a resource, see bitwig-agent --help")
        )
    spaced = ".".join(token.split())
    hint = (
        f"give the words as separate arguments: bitwig-agent {' '.join(token.split())}"
        if known(spaced)
        else "see bitwig-agent --help"
    )
    return invalid_params("", ValueError(f"Unknown command {token!r}: {hint}"))


def format_version_probe(result: dict[str, Any]) -> list[str]:
    extension = result.get("extension")
    ext_version = extension.get("version") if isinstance(extension, dict) else None
    ext_build = extension.get("build") if isinstance(extension, dict) else None
    ext_text = f"{ext_version or 'unknown'} (build {ext_build})" if ext_build else str(ext_version or "unknown")
    host_version = result.get("hostVersion") or "unknown"
    support = result.get("bitwigSupport")
    tier = support.get("tier") if isinstance(support, dict) and support.get("tier") else "unknown"
    mismatch = result.get("extensionMismatch")
    if isinstance(mismatch, dict) and mismatch.get("warning"):
        mismatch_text = f"yes ({mismatch['warning']})"
    else:
        mismatch_text = "yes" if mismatch else "no"
    return [
        f"extension: {ext_text}",
        f"host: {host_version} (support: {tier})",
        f"mismatch: {mismatch_text}",
    ]


async def version_output(rest: list[str]) -> Output:
    if not rest:
        return text_out(f"bitwig-agent {views.version()}")
    if rest in (["--help"], ["-h"]):
        return text_out(VERSION_USAGE)
    if len(rest) != 1 or rest[0] not in VERSION_FLAGS:
        return failure(
            invalid_params("", ValueError(f"Unknown option for version: {' '.join(rest)}; use --verbose or -v"))
        )
    lines = [f"bitwig-agent {views.version()}", f"protocol: {views.protocol()}"]
    envelope = await invoke("status", {"timeoutMs": VERSION_PROBE_TIMEOUT_MS})
    if isinstance(envelope, Result):
        lines.extend(format_version_probe(envelope.result))
    else:
        reason = envelope.error.get("reason") if isinstance(envelope, Error) else None
        detail = f" ({reason})" if reason and reason not in ("transport", "deadline") else ""
        lines.append(f"host: unreachable{detail}")
    return text_out("\n".join(lines))


def refused(argv: list[str], path: str, rest: list[str]) -> Output | None:
    odd = odd_first_token(argv)
    if odd is not None:
        return failure(odd)
    if is_resource(path) and rest and WORD.fullmatch(rest[0]):
        verbs = list(itertools.takewhile(WORD.fullmatch, rest))
        return failure(unknown_method(".".join([path, *verbs])))
    return None


def _strip_global_flags(argv: list[str]) -> tuple[list[str], bool, bool]:
    split = argv.index("--") if "--" in argv else len(argv)
    head, tail = argv[:split], argv[split:]
    read_only = "--read-only" in head
    wait = "--wait" in head
    if not read_only and not wait:
        return argv, False, False
    return [token for token in head if token not in ("--read-only", "--wait")] + tail, read_only, wait


async def dispatch(argv: list[str], inputs: Inputs, pretty: bool, progress: Progress) -> Output:
    argv, read_only, wait = _strip_global_flags(argv)
    if read_only:
        progress.read_only = True
    if wait:
        progress.wait = True
    start, count = split_path(argv)
    path, rest = ".".join(argv[start:count]), argv[count:]
    early = refused(argv, path, rest)
    if early is not None:
        return early
    if argv[:1] in (["--version"], ["version"]):
        return await version_output(argv[1:])
    if argv[:1] == ["batch"] and not wants_help(argv, argv[1:]):
        return await batch(argv[1:], inputs, progress, pretty=pretty)
    if start or wants_help(argv, rest):
        return describe(path, "--schema" in rest, pretty)
    if is_resource(path) or not views.exists(path):
        return failure(verb_needed(path) if is_resource(path) else unknown_method(path))
    return await call(path, rest, inputs, pretty, progress)


def describe(path: str, schema: bool, pretty: bool) -> Output:
    if not path:
        return text_out(overview())
    if path == "batch":
        return Output(stdout=text_line(views.method(path), pretty)) if schema else text_out(BATCH_HELP)
    if path in views.help()["topics"]:
        return text_out(views.help(path)["text"])
    if views.exists(path):
        return Output(stdout=text_line(views.method(path), pretty)) if schema else text_out(method_help(path))
    if is_resource(path):
        return text_out(resource_help(path))
    return failure(unknown_method(path))


def _internal_failure(progress: Progress, exc: Exception) -> Output:
    method = progress.inflight or progress.last_write
    detail = f"{type(exc).__name__}: {exc}"
    if method:
        message = (
            f"{method} failed after dispatch ({detail}); the write may have taken effect, "
            "so its outcome is unknown: inspect the real state and never resend"
        )
    else:
        message = f"Internal CLI failure ({detail}); no write ran"
    envelope = stopped(method, "internal", message)
    return stop_output(envelope, exit_code(envelope), progress)


async def execute(
    argv: list[str], stdin: Callable[[], str] | None = None, pretty: bool = False, progress: Progress | None = None
) -> Output:
    """Everything the process would print and its exit code; the only side effects are the host call and reading stdin."""
    state = progress or Progress()
    try:
        return await dispatch(argv, Inputs(stdin or sys.stdin.read), pretty, state)
    except Exception as exc:  # noqa: BLE001
        return _internal_failure(state, exc)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(OSError, ValueError):
                reconfigure(encoding="utf-8", errors="replace")


def write_stdout(text: str) -> None:
    """Write and flush; a closed reader is dropped quietly, and re-raised so a batch can stop."""
    try:
        sys.stdout.write(text)
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise


def write_final(text: str) -> None:
    with contextlib.suppress(BrokenPipeError):
        write_stdout(text)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    progress = Progress(emit=write_stdout)
    try:
        out = asyncio.run(
            execute(sys.argv[1:] if argv is None else argv, pretty=sys.stdout.isatty(), progress=progress)
        )
    except KeyboardInterrupt:
        out = interrupted(progress)
    write_final(out.stdout)
    sys.stderr.write(out.stderr)
    return out.code


if __name__ == "__main__":
    sys.exit(main())
