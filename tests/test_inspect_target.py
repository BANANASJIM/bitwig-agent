import json
from typing import Any

import pytest

from bitwig_agent.client import BridgeClient
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.launcher import ARRANGER_CLIP_REF, CLIP_REF, TRACK_REF
from bitwig_agent.protocol.registry import EVERY_TRACK, inspect_for

pytestmark = pytest.mark.anyio

CASES = [(name, example) for name, spec in TOOLS.items() if spec.inspect for example in spec.host_examples]
ARRANGER_WRITES: dict[str, dict[str, Any]] = {
    "clips.set": {"target": ARRANGER_CLIP_REF, "name": "Other"},
    "clips.transpose": {"target": ARRANGER_CLIP_REF, "semitones": 2},
    "notes.set": {"target": ARRANGER_CLIP_REF, "notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]},
}


def read_of(hint: str) -> tuple[str, dict[str, Any]]:
    name, _, args = hint.partition(" ")
    return name, json.loads(args) if args else {}


@pytest.mark.parametrize(("method", "example"), CASES, ids=[f"{name}-{i}" for i, (name, _) in enumerate(CASES)])
def test_the_read_an_unknown_result_names_accepts_the_request_it_follows(method, example):
    hint = inspect_for(method, example)
    if hint == EVERY_TRACK:
        assert example["target"] == "all"
        return
    name, args = read_of(hint)
    model = TOOLS[name].model
    if args or name != "jobs.get":  # a job id is in the result, not the request
        model.model_validate(args)


@pytest.mark.parametrize("method", ARRANGER_WRITES)
def test_an_arranger_clip_write_is_read_back_from_the_arranger(method):
    assert (
        inspect_for(method, ARRANGER_WRITES[method])
        == f"arranger.list {json.dumps({'target': TRACK_REF}, separators=(',', ':'))}"
    )


def test_a_launcher_clip_write_still_reads_the_clip():
    assert read_of(inspect_for("clips.set", {"target": CLIP_REF, "name": "Other"})) == (
        "clips.get",
        {"target": CLIP_REF},
    )


@pytest.mark.parametrize("method", ARRANGER_WRITES)
async def test_an_unknown_arranger_clip_write_points_at_the_arranger(host, method):
    host.delay = 1
    result = await BridgeClient(host.port, response_grace_seconds=0.01).call(method, ARRANGER_WRITES[method], 100)
    assert result["outcome"] == "unknown"
    assert result["next"].startswith("arranger.list ")
