import pytest
from pydantic import ValidationError

from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.protocol.launcher import TRACK_REF

TRACK = "11111111-1111-1111-1111-111111111111"


def test_arranger_list_takes_an_optional_track_ref_and_the_old_arranger_methods_are_gone():
    assert validate_call("arranger.list", {"target": TRACK_REF})[0] == {"target": TRACK_REF}
    assert validate_call("arranger.list", {})[0] == {}
    assert TOOLS["arranger.list"].read_only
    for old in (
        "arranger.clips.list",
        "arranger.clips.create",
        "arranger.clips.copyFromLauncher",
        "arranger.clips.edit",
    ):
        assert old not in TOOLS
    for bad in ({"trackId": TRACK}, {"target": TRACK}, {"target": {**TRACK_REF, "extra": 1}}, {"target": None}):
        with pytest.raises(ValidationError):
            validate_call("arranger.list", bad)


def test_arranger_time_takes_a_range_of_tracks_and_a_time_menu_op():
    other = {**TRACK_REF, "id": "22222222-2222-2222-2222-222222222222", "name": "Bass"}
    for op in ("insertSilence", "remove", "duplicate"):
        args = {"range": {"tracks": [TRACK_REF, other], "start": 16, "end": 32}, "op": op}
        assert validate_call("arranger.time", args)[0] == args
    assert not TOOLS["arranger.time"].read_only
    assert TOOLS["arranger.time"].inspect == "arranger.list"
    span = {"tracks": [TRACK_REF], "start": 16, "end": 32}
    for bad in (
        {"range": {**span, "end": 16}, "op": "remove"},
        {"range": {**span, "tracks": []}, "op": "remove"},
        {"range": {**span, "tracks": [TRACK_REF, TRACK_REF]}, "op": "remove"},
        {"range": span, "op": "cut"},
        {"range": span, "op": "paste"},
        {"range": span},
        {"range": {**span, "kind": "range"}, "op": "remove"},
    ):
        with pytest.raises(ValidationError):
            validate_call("arranger.time", bad)
