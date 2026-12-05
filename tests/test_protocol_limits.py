import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.base import TRACK
from bitwig_agent.protocol.grid import TARGET
from bitwig_agent.protocol.limits import (
    CAPTURE_MAX_SECONDS,
    GRID_MODULES,
    LONG_TIMEOUT_MS,
    MARKER_WINDOW,
    PRESET_PAGE,
    SEND_WINDOW,
    TRACK_WINDOW,
    bundle_limits,
)

TRACK_REF = {"kind": "track", "id": TRACK, "name": "Lead"}


def test_the_bundle_carries_the_windows_the_host_reads():
    limits = bundle_limits()
    assert limits["markerWindow"] == MARKER_WINDOW
    assert limits["gridModules"] == GRID_MODULES
    assert limits["sendWindow"] == SEND_WINDOW


def test_meter_windows_run_up_to_the_long_timeout():
    ok = {"targets": [TRACK_REF], "windowMs": LONG_TIMEOUT_MS - 300}
    assert validate_call("meters.get", ok)[1] == LONG_TIMEOUT_MS
    with pytest.raises(ValidationError):
        validate_call("meters.get", {**ok, "windowMs": LONG_TIMEOUT_MS})


def test_captures_run_up_to_the_loudness_limit():
    args = {"outPath": "/tmp/capture.wav"}
    assert validate_call("audio.capture", {**args, "seconds": CAPTURE_MAX_SECONDS})
    with pytest.raises(ValidationError):
        validate_call("audio.capture", {**args, "seconds": CAPTURE_MAX_SECONDS + 1})


def test_preset_search_pages_up_to_the_preset_page():
    assert validate_call("presets.search", {"limit": PRESET_PAGE})
    with pytest.raises(ValidationError):
        validate_call("presets.search", {"limit": PRESET_PAGE + 1})


def refs(count):
    return [{**TRACK_REF, "id": f"{n:08x}-1234-1234-1234-123456789abc"} for n in range(count)]


def test_arranger_time_takes_a_track_window_of_tracks():
    span = {"start": 0, "end": 4}
    assert validate_call("arranger.time", {"range": {**span, "tracks": refs(TRACK_WINDOW)}, "op": "remove"})
    with pytest.raises(ValidationError):
        validate_call("arranger.time", {"range": {**span, "tracks": refs(TRACK_WINDOW + 1)}, "op": "remove"})


def test_grid_parameter_batches_take_the_long_timeout():
    args = {
        **TARGET,
        "moduleId": TRACK,
        "parameterId": "P",
        "expectedKind": "float",
        "expectedValue": 0.1,
        "value": 0.2,
    }
    assert validate_call("grid.parameters.set", {**args, "timeoutMs": LONG_TIMEOUT_MS})[1] == LONG_TIMEOUT_MS
