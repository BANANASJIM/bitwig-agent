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


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "divisions", "divisions": 64},
        {"mode": "beats", "beat": "1/16T"},
        {"mode": "onsets", "sensitivity": 0.4},
        {"mode": "pitch", "sensitivity": 1},
        {"mode": "manual"},
    ],
)
def test_slicing_takes_a_mode_and_its_own_setting(args: dict[str, Any]):
    call = {**TARGET, **args}
    assert validate_call("devices.sampler.slicing.set", call)[0] == call


@pytest.mark.parametrize(
    "args",
    [
        {"mode": "divisions", "divisions": 65},
        {"mode": "beats", "divisions": 4},
        {"mode": "divisions", "beat": "1/8"},
        {"mode": "manual", "sensitivity": 0.5},
        {"mode": "onsets", "sensitivity": 1.5},
        {"mode": "beats", "beat": "1/3"},
    ],
)
def test_slicing_refuses_a_setting_of_another_mode(args: dict[str, Any]):
    with pytest.raises(ValidationError):
        validate_call("devices.sampler.slicing.set", {**TARGET, **args})


def test_load_takes_an_absolute_audio_file():
    for file in ("/samples/vocal.wav", "/samples/Vocal.AIFF", "/samples/loop.flac"):
        call = {**TARGET, "file": file, "keyTracking": False}
        assert validate_call("devices.sampler.load", call)[0] == call
    for file in ("samples/vocal.wav", "/samples/vocal.multisample", "/samples/../vocal.wav"):
        with pytest.raises(ValidationError):
            validate_call("devices.sampler.load", {**TARGET, "file": file})


ZONE = {
    "count": 2,
    "lowKey": 0,
    "highKey": 59,
    "lowVelocity": 0,
    "highVelocity": 127,
    "rootKey": 60,
    "start": 0,
    "end": 1,
}


def test_zone_edit_takes_the_zone_read_and_its_fields():
    call = {**TARGET, "index": 1, "lowKey": 48, "rootKey": 53, "end": 0.5, "expect": ZONE}
    assert validate_call("devices.sampler.zones.set", call)[0] == call
    for bad in (
        {"index": 2, "expect": ZONE},
        {"index": 0, "lowKey": 128, "expect": ZONE},
        {"index": 0, "start": -1, "expect": ZONE},
        {"index": 0},
    ):
        with pytest.raises(ValidationError):
            validate_call("devices.sampler.zones.set", {**TARGET, **bad})


def test_zone_edit_takes_key_tracking_and_compares_it_when_expected():
    call = {**TARGET, "index": 0, "keyTracking": True, "expect": {**ZONE, "keyTracking": False}}
    assert validate_call("devices.sampler.zones.set", call)[0] == call


def test_zone_edit_rejects_int32_overflow_for_index_and_count():
    max_int32 = 2**31 - 1
    valid = {**TARGET, "index": max_int32 - 1, "lowKey": 48, "expect": {**ZONE, "count": max_int32}}
    assert validate_call("devices.sampler.zones.set", valid)[0] == valid
    for bad in (
        {"index": 2**31, "expect": {**ZONE, "count": 2**31 + 1}},
        {"index": 4294967296, "expect": {**ZONE, "count": 4294967298}},
        {"index": 0, "expect": {**ZONE, "count": 2**31}},
    ):
        with pytest.raises(ValidationError):
            validate_call("devices.sampler.zones.set", {**TARGET, **bad})


def test_sample_edit_takes_key_tracking_or_a_root_key():
    for fields in ({"keyTracking": True}, {"rootKey": 82}, {"sliceTrigger": "velocity", "rootKey": 36}):
        call = {**TARGET, **fields}
        assert validate_call("devices.sampler.set", call)[0] == call
    for bad in ({}, {"rootKey": 128}, {"keyTracking": "on"}, {"sliceTrigger": "pedal"}):
        with pytest.raises(ValidationError):
            validate_call("devices.sampler.set", {**TARGET, **bad})
