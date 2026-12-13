"""notes.get voice: the top or bottom note of each chord, in the record notes.set writes back."""

import asyncio

import pytest
from pydantic import ValidationError

from bitwig_agent.notes_voice import notes_get
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.clips import CHORD_TOLERANCE
from bitwig_agent.protocol.launcher import CLIP_REF as CLIP


def n(beat, pitch, **extra):
    return {"beat": beat, "pitch": pitch, "velocity": 90, "duration": 0.5, **extra}


class Host:
    def __init__(self, notes):
        self.notes = notes
        self.calls = []

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, params))
        if method == "notes.get":
            return {"ref": params["target"], "count": len(self.notes), "complete": True, "notes": self.notes}
        return {"outcome": "applied"}


def read(notes, **args):
    host = Host(notes)
    return asyncio.run(notes_get(host, {"target": CLIP, **args}, 1000)), host


def voice(notes, which="top", **args):
    result, _ = read(notes, voice=which, **args)
    return result


BLOCKS = [n(0, 60), n(0, 64), n(0, 67), n(4, 62), n(4, 65), n(4, 69)]


def test_block_chords_keep_the_highest_or_lowest_note_of_each():
    assert [x["pitch"] for x in voice(BLOCKS)["notes"]] == [67, 69]
    assert [x["pitch"] for x in voice(BLOCKS, "bottom")["notes"]] == [60, 62]
    assert voice(BLOCKS)["voice"] == {"voice": "top", "chordTolerance": CHORD_TOLERANCE, "chords": 2, "ties": []}
    assert voice(BLOCKS)["count"] == 2


def test_a_rolled_chord_within_the_tolerance_is_one_chord_and_beyond_it_two():
    rolled = [n(0, 60), n(0.05, 64), n(0.1, 67)]
    assert [x["pitch"] for x in voice(rolled)["notes"]] == [67]
    wide = [n(0, 60), n(0.5, 64)]
    assert [x["pitch"] for x in voice(wide)["notes"]] == [60, 64]
    assert [x["pitch"] for x in voice(wide, chordTolerance=1)["notes"]] == [64]


def test_chords_overlapping_in_time_stay_separate_by_onset():
    held = [n(0, 60, duration=4), n(0, 64, duration=4), n(2, 62, duration=4), n(2, 67, duration=4)]
    assert [(x["beat"], x["pitch"]) for x in voice(held)["notes"]] == [(0, 64), (2, 67)]
    assert [(x["beat"], x["pitch"]) for x in voice(held, "bottom")["notes"]] == [(0, 60), (2, 62)]


def test_a_single_note_is_its_own_top_and_bottom_and_an_empty_clip_has_no_chords():
    single = [n(1, 60)]
    assert voice(single)["notes"] == voice(single, "bottom")["notes"] == single
    assert voice([])["voice"]["chords"] == 0


def test_unison_doubles_are_all_kept_and_reported():
    doubles = [n(0, 60), n(0, 67), n(0, 67, channel=1)]
    result = voice(doubles)
    assert [x["pitch"] for x in result["notes"]] == [67, 67]
    assert result["voice"]["ties"] == [{"pitch": 67, "beats": [0, 0]}]


def test_the_selection_is_a_write_back_of_only_those_notes():
    source = [n(0, 60, chance=0.5), n(0, 67, channel=2), n(4, 62), n(4, 69)]
    top = voice(source)["notes"]
    longer = [{**x, "duration": 3.5} for x in top]
    args, _ = validate_call("notes.set", {"target": CLIP, "notes": longer})
    assert "range" not in args
    assert [(x["beat"], x["pitch"], x.get("channel"), x["duration"]) for x in args["notes"]] == [
        (0, 67, 2, 3.5),
        (4, 69, None, 3.5),
    ]


def test_the_host_read_never_sees_the_selector_and_no_voice_is_the_plain_read():
    _, host = read(BLOCKS, voice="top", chordTolerance=0.25)
    assert host.calls == [("notes.get", {"target": CLIP})]
    plain, _ = read(BLOCKS)
    assert plain["notes"] == BLOCKS
    assert "voice" not in plain


def test_arguments_are_validated():
    assert validate_call("notes.get", {"target": CLIP, "voice": "top", "chordTolerance": 0.25})
    for bad in ({"voice": "middle"}, {"chordTolerance": 0.25}, {"voice": "top", "chordTolerance": 0}):
        with pytest.raises(ValidationError):
            validate_call("notes.get", {"target": CLIP, **bad})
