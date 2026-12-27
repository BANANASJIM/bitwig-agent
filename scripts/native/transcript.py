"""Transcripts: every request and response of a scenario, recorded on the wire, scrubbed, committed and replayed."""

import contextlib
import json
import re
import socket
import socketserver
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, model_validator

from bitwig_agent.protocol.limits import MAX_MESSAGE_BYTES
from bitwig_agent.protocol.verification import Extension, Host, Opaque

from .config import ROOT

RECORDS = ROOT / "docs" / "verification"
FOLDER = "transcripts"
"""Under a run directory and under RECORDS: `<capability>/<scenario>.json`."""
LOOPBACK = "127.0.0.1"
POLL_SECONDS = 0.05
"""How soon a relay notices it is shut down."""
SECRET_KEY = re.compile(r"(?i)licen[cs]e|activation|serial|e-?mail")
SCRUBBED = "<scrubbed>"
USER = "<user>"
ABSOLUTE_PATH = re.compile(r"(?:^|[\s\"'=(])/[^\s/\"]|\b[A-Za-z]:(?:\\\\|/)")
"""In the JSON text: a POSIX path at the start of a token or a Windows drive path; scrubbed ones start with <...> or ~."""


Phase = Literal["setup", "step"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Exchange(_Strict):
    """One request line and its answer, without the random request id; text that is not JSON is kept as text."""

    at: float
    """Seconds since the scenario started."""
    ms: float
    request: Any
    response: Any
    """None when the connection closed without an answer."""


class Call(_Strict):
    phase: Phase
    argv: list[str]
    at: float
    rc: int
    exchanges: list[Exchange]


class Transcript(_Strict):
    format: Literal[1]
    provenance: Literal["native", "fixture"]
    """fixture: built by hand to exercise the format, never native evidence."""
    scenario: str
    """`<capability>/<scenario>`, its path under FOLDER."""
    run: Opaque
    host: Host
    extension: Extension
    calls: list[Call]

    @model_validator(mode="after")
    def _no_absolute_path(self) -> "Transcript":
        found = ABSOLUTE_PATH.search(self.model_dump_json())
        if found:
            raise ValueError(f"an absolute path is left after scrubbing: {found.group(0)!r}")
        return self


def load(scenario: str) -> Transcript:
    return Transcript.model_validate_json((RECORDS / FOLDER / f"{scenario}.json").read_text(encoding="utf-8"))


def scrubber(paths: dict[str, str], user: str) -> Callable[[Any], Any]:
    """Replace each path by its placeholder and the user name as a word by USER; blank licence-like fields."""
    pattern = re.compile("|".join([*map(re.escape, sorted(paths, key=len, reverse=True)), rf"\b{re.escape(user)}\b"]))

    def text(value: str) -> str:
        return pattern.sub(lambda found: paths.get(found.group(0), USER), value)

    def scrub(node: Any) -> Any:
        if isinstance(node, str):
            return text(node)
        if isinstance(node, list):
            return [scrub(item) for item in node]
        if isinstance(node, dict):
            return {text(k): SCRUBBED if SECRET_KEY.search(k) else scrub(v) for k, v in node.items()}
        return node

    return scrub


def decode(line: bytes) -> Any:
    """A wire line without its id; None for no line."""
    if not line:
        return None
    try:
        message = json.loads(line)
    except (ValueError, RecursionError):
        return line.decode("utf-8", "replace")
    if isinstance(message, dict):
        message.pop("id", None)
    return message


class _Relay(socketserver.StreamRequestHandler):
    server: "Recorder"

    def handle(self) -> None:
        line = self.rfile.readline(MAX_MESSAGE_BYTES + 1)
        start = time.monotonic()
        try:
            with socket.create_connection((LOOPBACK, self.server.upstream)) as upstream:
                upstream.sendall(line)
                with upstream.makefile("rb") as response:
                    answer = response.readline(MAX_MESSAGE_BYTES + 1)
        except OSError:
            answer = b""
        self.server.add(start, line, answer)
        self.wfile.write(answer)


class Recorder(socketserver.ThreadingTCPServer):
    """A loopback relay to the extension's port that keeps every exchange: one request per connection."""

    daemon_threads = True

    def __init__(self, upstream: int) -> None:
        super().__init__((LOOPBACK, 0), _Relay)
        self.upstream = upstream
        self.start = time.monotonic()
        self.lock = threading.Lock()
        self.exchanges: list[Exchange] = []

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def clock(self) -> float:
        return round(time.monotonic() - self.start, 3)

    def add(self, start: float, line: bytes, answer: bytes) -> None:
        exchange = Exchange(
            at=round(start - self.start, 3),
            ms=round((time.monotonic() - start) * 1000, 1),
            request=decode(line),
            response=decode(answer),
        )
        with self.lock:
            self.exchanges.append(exchange)

    def take(self) -> list[Exchange]:
        """The exchanges since the last take, in the order they were answered."""
        with self.lock:
            taken, self.exchanges = self.exchanges, []
        return taken


@contextlib.contextmanager
def serving(server: socketserver.BaseServer) -> Iterator[None]:
    """Serve on a daemon thread until the block ends, then close the server."""
    with server:
        threading.Thread(target=server.serve_forever, args=(POLL_SECONDS,), daemon=True).start()
        try:
            yield
        finally:
            server.shutdown()


@contextlib.contextmanager
def recording(upstream: int) -> Iterator[Recorder]:
    recorder = Recorder(upstream)
    with serving(recorder):
        yield recorder
