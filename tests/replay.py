"""Answer the client from a committed native transcript: a request the transcript does not hold fails the test."""

import contextlib
import json
import socketserver
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from bitwig_agent.client import _encode_request, _parse_response
from bitwig_agent.protocol.limits import DEFAULT_TIMEOUT_MS

sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))

from native import transcript


class Replay:
    """Each recorded answer once, to a request equal to its recorded one (id aside); equal requests in recorded order.

    `reply` serves the `host` fixture over TCP, `call` stands in for BridgeClient; `check` raises the first request
    that had no answer, which over TCP the client only sees as a dropped connection."""

    def __init__(self, scenario: str) -> None:
        self.transcript = transcript.load(scenario)
        self.pending = [exchange for call in self.transcript.calls for exchange in call.exchanges]
        self.served: list[Any] = []
        self.unexpected: list[AssertionError] = []

    def answer(self, request: dict[str, Any]) -> Any:
        for index, exchange in enumerate(self.pending):
            if exchange.request == request:
                self.served.append(self.pending.pop(index).response)
                return self.served[-1]
        pending = [exchange.request for exchange in self.pending]
        error = AssertionError(f"{self.transcript.scenario} has no answer to {json.dumps(request)}; left: {pending}")
        self.unexpected.append(error)
        raise error

    def reply(self, request: dict[str, Any]) -> Any:
        """The recorded answer under the request's id; one that was not JSON as its text, none as no answer."""
        answer = self.answer({k: v for k, v in request.items() if k != "id"})
        if isinstance(answer, dict):
            return {**answer, "id": request["id"]}
        return None if answer is None else f"{answer}\n".encode()

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int = DEFAULT_TIMEOUT_MS) -> dict[str, Any]:
        request_id, payload = _encode_request(method, params, timeout_ms)
        response = self.reply(json.loads(payload))
        return _parse_response(json.dumps(response).encode(), request_id, method)

    def check(self) -> None:
        if self.unexpected:
            raise self.unexpected[0]


class _Answer(socketserver.StreamRequestHandler):
    server: "_Host"

    def handle(self) -> None:
        answer = self.server.replay.reply(json.loads(self.rfile.readline()))
        if answer is not None:
            self.wfile.write(answer if isinstance(answer, bytes) else f"{json.dumps(answer)}\n".encode())


class _Host(socketserver.ThreadingTCPServer):
    daemon_threads = True

    def __init__(self, replay: Replay) -> None:
        super().__init__((transcript.LOOPBACK, 0), _Answer)
        self.replay = replay


@contextlib.contextmanager
def listening(replay: Replay) -> Iterator[int]:
    """The replay on a loopback port, for a client in another thread or process; yields the port."""
    host = _Host(replay)
    with transcript.serving(host):
        yield host.server_address[1]
