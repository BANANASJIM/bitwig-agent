from typing import Any

import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.sampler import EXPECT, SAMPLER_REF

TARGET: dict[str, Any] = {"target": SAMPLER_REF}


def test_get_takes_a_device_ref():
    assert validate_call("devices.sampler.get", TARGET)[0] == TARGET


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("devices.sampler.slices.insert", {"start": 0.25}),
        ("devices.sampler.slices.move", {"index": 2, "start": 0.75}),
        ("devices.sampler.slices.delete", {"index": 0}),
    ],
)
def test_edits_take_a_slice_and_the_slices_read(method: str, args: dict[str, Any]):
    call = {**TARGET, **args, "expect": EXPECT}
    assert validate_call(method, call)[0] == call
    with pytest.raises(ValidationError):
        validate_call(method, {**TARGET, **args})


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("devices.sampler.slices.insert", {"start": -0.1}),
        ("devices.sampler.slices.move", {"index": 3, "start": 0.5}),
        ("devices.sampler.slices.delete", {"index": 3}),
        ("devices.sampler.slices.delete", {"index": 0, "start": 0.5}),
    ],
)
def test_edits_refuse_a_slice_outside_the_slices_read(method: str, args: dict[str, Any]):
    with pytest.raises(ValidationError):
        validate_call(method, {**TARGET, **args, "expect": EXPECT})
