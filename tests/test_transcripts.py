"""Native transcripts without Bitwig: the committed ones, scrubbing, the wire recorder and the replay that serves them."""

from unittest.mock import patch

import pytest
from pydantic import ValidationError
from replay import Replay, listening, transcript

from bitwig_agent.client import BridgeClient
from bitwig_agent.errors import BridgeError

SCENARIO = "project.key-signature/set-and-read"
FIXTURES: set[str] = set()
"""Hand-built format fixtures, not native evidence: each is re-recorded by its scenario in a native run."""

pytestmark = pytest.mark.anyio


def committed() -> dict[str, transcript.Transcript]:
    root = transcript.RECORDS / transcript.FOLDER
    names = [path.relative_to(root).with_suffix("").as_posix() for path in root.rglob("*.json")]
    return {name: transcript.load(name) for name in names}


def test_committed_transcripts_load_under_their_scenario_and_fixtures_say_so():
    found = committed()
    assert SCENARIO in found
    assert all(item.scenario == name for name, item in found.items())
    assert {name for name, item in found.items() if item.provenance == "fixture"} <= FIXTURES


@pytest.mark.parametrize(
    "text",
    [
        "/home/someone/x.bwpreset",
        "open '--path=/srv/p/a.bwproject'",
        "C:\\Users\\a",
        "/My Library/Private Project.bwproject",
        "--path=/External Disk/Library/a.wav",
        "/My Recording.wav",
        "C:/Program Files/Library/a.wav",
    ],
)
def test_a_transcript_with_an_absolute_path_is_refused(text):
    data = transcript.load(SCENARIO).model_dump()
    data["calls"][0]["argv"].append(text)
    with pytest.raises(ValidationError, match="an absolute path is left after scrubbing"):
        transcript.Transcript.model_validate(data)


def test_known_root_with_spaces_is_scrubbed_without_flagging_relative_paths_or_labels():
    scrub = transcript.scrubber({"/External Disk/My Library": "<run>"}, "tester")
    data = transcript.load(SCENARIO).model_dump()
    args = ["--path=/External Disk/My Library/a b.wav", "a/b", "C# / Db", "https://example.org/a"]
    data["calls"][0]["argv"] = scrub(args)
    assert transcript.Transcript.model_validate(data).calls[0].argv == ["--path=<run>/a b.wav", *args[1:]]


def test_scrubbing_replaces_paths_and_the_user_and_blanks_licence_fields():
    scrub = transcript.scrubber({"/h/u": "~", "/h/u/state/runs/r1": "<run>"}, "u")
    raw = {"path": "/h/u/state/runs/r1/user/a.bwpreset", "/h/u/x": ["user u", "unused"], "licenseKey": "K-1", "n": 3}
    assert scrub(raw) == {
        "path": "<run>/user/a.bwpreset",
        "~/x": ["user <user>", "unused"],
        "licenseKey": "<scrubbed>",
        "n": 3,
    }


def test_reply_too_deep_for_the_json_parser_is_still_recorded_as_text(monkeypatch):
    def too_deep(line):
        raise RecursionError

    monkeypatch.setattr(transcript.json, "loads", too_deep)
    assert transcript.decode(b"[[[]]]\n") == "[[[]]]\n"


def exchanges(replay: Replay) -> list[transcript.Exchange]:
    return [exchange for call in replay.transcript.calls for exchange in call.exchanges]


async def call_as_recorded(client, exchange: transcript.Exchange):
    request = exchange.request
    return await client.call(request["method"], request["params"], request["timeoutMs"])


async def test_replay_answers_in_recorded_order_and_refuses_a_request_it_lacks():
    replay = Replay(SCENARIO)
    recorded = exchanges(replay)
    assert [await call_as_recorded(replay, e) for e in recorded] == [e.response["result"] for e in recorded]
    with pytest.raises(AssertionError, match="has no answer to"):
        await call_as_recorded(replay, recorded[0])
    with pytest.raises(AssertionError, match="has no answer to"):
        replay.check()


async def test_the_recorder_keeps_each_exchange_as_the_replay_served_it(host):
    replay = Replay(SCENARIO)
    host.reply = replay.reply
    recorded = exchanges(replay)[0]
    with transcript.recording(host.port) as recorder:
        result = await call_as_recorded(BridgeClient(recorder.port), recorded)
        [exchange] = recorder.take()
        assert recorder.take() == []
    assert (exchange.request, exchange.response) == (recorded.request, recorded.response)
    assert result == recorded.response["result"]


async def recorded_response_on_transport_error(port):
    with transcript.recording(port) as recorder:
        with pytest.raises(BridgeError) as caught:
            await BridgeClient(recorder.port).call("status", {})
        assert caught.value.error["reason"] == "transport"
        [exchange] = recorder.take()
        return exchange.response


async def test_the_recorder_keeps_text_and_a_missing_answer(host):
    host.reply = lambda request: b"not json\n"
    assert await recorded_response_on_transport_error(host.port) == "not json\n"

    with patch.object(transcript, "socket") as upstream:
        upstream.create_connection.side_effect = ConnectionRefusedError
        assert await recorded_response_on_transport_error(host.port) is None
        upstream.create_connection.assert_called_once_with((transcript.LOOPBACK, host.port))


@pytest.mark.parametrize(("reply", "expected"), [(b"not json\n", "not json\n"), (None, None)])
async def test_exchange_is_available_before_the_relay_forwards_the_answer(host, monkeypatch, reply, expected):
    host.reply = lambda request: reply
    visible: list[transcript.Exchange] = []
    setup = transcript._Relay.setup

    def observe(handler):
        setup(handler)
        forward = handler.wfile.write

        def write(data):
            visible.extend(handler.server.take())
            return forward(data)

        handler.wfile.write = write

    monkeypatch.setattr(transcript._Relay, "setup", observe)
    with transcript.recording(host.port) as recorder:
        with pytest.raises(BridgeError):
            await BridgeClient(recorder.port).call("status", {})
        assert [exchange.response for exchange in visible] == [expected]
        assert recorder.take() == []


async def test_a_replay_on_a_port_serves_text_and_no_answer_as_recorded(monkeypatch):
    replay = Replay(SCENARIO)
    responses = iter(["not json", None])
    monkeypatch.setattr(replay, "answer", lambda request: next(responses))
    with listening(replay) as port:
        for _ in range(2):
            with pytest.raises(BridgeError):
                await BridgeClient(port).call("status", {})
