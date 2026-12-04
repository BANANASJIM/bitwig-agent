"""clips.import of a MIDI file: one track's notes written by clips.insert or notes.set, never Bitwig's own import."""

import asyncio

import pytest
import test_configured_insert
from fakes import write_midi

from bitwig_agent.core.invoke import Error, invoke
from bitwig_agent.errors import bridge_error, unknown_result
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.base import leaf_rule_holds
from bitwig_agent.protocol.launcher import ARRANGER_CLIP_REF, CLIP_REF, SLOT_REF, TRACK_REF
from bitwig_agent.protocol.limits import MAX_CLIP_BEATS

NATIVE = {"outcome": "applied", "verification": "native_readback"}
NEW_CLIP = {**CLIP_REF, "name": "Lead"}
UNKNOWN = unknown_result("not_observed", "No callback.", next="Inspect launcher.list, then ack.")


def note(start, end, pitch, velocity=100, channel=0):
    return [(start, "note_on", channel, pitch, velocity), (end, "note_off", channel, pitch, 0)]


LEAD = {"name": "Lead", "events": note(0, 240, 72) + note(480, 960, 74, 90)}
BASS = {"name": "Bass", "events": note(0, 1920, 36)}


def Host(**overrides):
    return test_configured_insert.Host(
        **{"clips.insert": {**NATIVE, "ref": NEW_CLIP}, "notes.set": NATIVE, "transport.set": NATIVE, **overrides}
    )


def call(host, args):
    return test_configured_insert.call(host, "clips.import", args)


def failed(host, args):
    envelope = asyncio.run(invoke("clips.import", args, host))
    assert isinstance(envelope, Error), envelope
    return envelope.error


def refused(host, args):
    error = failed(host, args)
    assert host.calls == []
    return error


@pytest.fixture
def song(tmp_path):
    return write_midi(tmp_path / "song.mid", [LEAD, BASS], tempos=[(0, 100), (3840, 120)], meter=(3, 4))


def test_a_track_becomes_a_new_launcher_clip_in_whole_bars(tmp_path):
    path = write_midi(tmp_path / "lead.MID", [LEAD])
    host = Host()
    result = call(host, {"to": SLOT_REF, "path": path})
    assert host.calls == [
        (
            "clips.insert",
            {
                "to": SLOT_REF,
                "name": "Lead",
                "loop": {"length": 4},
                "notes": [
                    {"beat": 0, "pitch": 72, "velocity": 100, "duration": 0.5},
                    {"beat": 1, "pitch": 74, "velocity": 90, "duration": 1},
                ],
            },
        )
    ]
    assert result["outcome"] == "applied"
    assert result["verification"] == "native_readback"
    assert result["ref"] == NEW_CLIP
    assert result["file"] == {
        "name": "Lead",
        "track": {"index": 1, "name": "Lead", "notes": 2, "dropped": 0, "shortened": 0},
        "meter": [4, 4],
        "tempos": [],
    }
    assert leaf_rule_holds(result)


def test_several_tracks_with_notes_need_track(song):
    error = refused(Host(), {"to": SLOT_REF, "path": song})
    assert error["reason"] == "invalid_params"
    assert error["details"]["tracks"] == [
        {"index": 1, "name": "Lead", "notes": 2},
        {"index": 2, "name": "Bass", "notes": 1},
    ]


def test_a_track_without_notes_is_refused(song):
    error = refused(Host(), {"to": SLOT_REF, "path": song, "track": 0})
    assert error["reason"] == "invalid_params"
    assert "no track 0" in error["message"]


def test_the_chosen_track_goes_on_the_arranger_and_tempo_sets_the_first_tempo_and_meter(song):
    host = Host(**{"clips.insert": {**NATIVE, "ref": ARRANGER_CLIP_REF}})
    to = {"track": TRACK_REF, "start": 8}
    result = call(host, {"to": to, "path": song, "track": 2, "tempo": True})
    assert host.calls == [
        (
            "clips.insert",
            {
                "to": to,
                "name": "Bass",
                "length": 6,
                "notes": [{"beat": 0, "pitch": 36, "velocity": 100, "duration": 4}],
            },
        ),
        ("transport.set", {"tempo": 100, "timeSignature": "3/4"}),
    ]
    assert [(e["step"], e["outcome"]) for e in result["entries"]] == [("clip", "applied"), ("tempo", "applied")]
    assert result["file"]["tempos"] == [100, 120]
    assert result["ref"] == ARRANGER_CLIP_REF


def test_a_clip_ref_gets_the_tracks_notes_in_place_of_its_own(song):
    host = Host(**{"notes.set": {**NATIVE, "ref": CLIP_REF}})
    result = call(host, {"to": CLIP_REF, "path": song, "track": 1})
    assert host.calls == [
        (
            "notes.set",
            {
                "target": CLIP_REF,
                "range": "all",
                "notes": [
                    {"beat": 0, "pitch": 72, "velocity": 100, "duration": 0.5},
                    {"beat": 1, "pitch": 74, "velocity": 90, "duration": 1},
                ],
            },
        )
    ]
    assert result["ref"] == CLIP_REF


def test_notes_follow_the_note_rules(tmp_path):
    events = sorted(
        note(0, 960, 60)  # shortened: the next C4 starts at 480
        + note(480, 960, 60)
        + note(480, 600, 64)  # dropped: a longer E4 starts together with it
        + note(480, 720, 64)
        + note(240, 240, 67)  # dropped: no length
        + note(960, 1200, 62, channel=9)
        + [(1440, "note_on", 0, 65, 80)],  # never ends: held to the track end
        key=lambda event: event[0],
    )
    path = write_midi(tmp_path / "rules.mid", [{"events": [*events, (1920, "note_on", 0, 70, 0)]}])
    host = Host()
    result = call(host, {"to": SLOT_REF, "path": path})
    assert host.calls[0][1]["notes"] == [
        {"beat": 0, "pitch": 60, "velocity": 100, "duration": 1},
        {"beat": 1, "pitch": 60, "velocity": 100, "duration": 1},
        {"beat": 1, "pitch": 64, "velocity": 100, "duration": 0.5},
        {"beat": 2, "pitch": 62, "velocity": 100, "duration": 0.5, "channel": 9},
        {"beat": 3, "pitch": 65, "velocity": 80, "duration": 1},
    ]
    assert result["file"]["track"] == {"index": 1, "name": None, "notes": 5, "dropped": 2, "shortened": 1}
    assert result["file"]["name"] == "rules"


# the last: a key signature meta event with an invalid key, which mido refuses with its own KeySignatureError
BAD_KEY = bytes.fromhex("4d546864000000060001000101e04d54726b0000000c00ff590209ff00ff2f00")


@pytest.mark.parametrize("content", [b"", b"not midi at all", b"MThd\x00\x00\x00\x06\x00\x01", BAD_KEY])
def test_an_unreadable_file_is_refused(tmp_path, content):
    path = tmp_path / "bad.mid"
    path.write_bytes(content)
    assert refused(Host(), {"to": SLOT_REF, "path": str(path)})["reason"] == "invalid_file"


def test_a_file_without_notes_is_refused(tmp_path):
    path = write_midi(tmp_path / "empty.mid", [{"name": "Empty", "events": []}], tempos=[(0, 90)])
    error = refused(Host(), {"to": SLOT_REF, "path": path})
    assert error["reason"] == "invalid_file"
    assert "clips.insert" in error["next"]


def test_notes_longer_than_a_clip_are_refused(tmp_path):
    path = write_midi(tmp_path / "long.mid", [{"events": note(0, 480 * (MAX_CLIP_BEATS + 1), 60)}])
    assert refused(Host(), {"to": SLOT_REF, "path": path})["reason"] == "limit_reached"


def test_a_long_import_timeout_is_cut_to_each_step_method_ceiling(song):
    host = Host(**{"clips.insert": {**NATIVE, "ref": ARRANGER_CLIP_REF}})
    result = call(
        host, {"to": {"track": TRACK_REF, "start": 8}, "path": song, "track": 2, "tempo": True, "timeoutMs": 60000}
    )
    assert [(e["step"], e["outcome"]) for e in result["entries"]] == [("clip", "applied"), ("tempo", "applied")]


def test_a_write_error_is_the_call_error(song):
    host = Host(**{"clips.insert": bridge_error("target_exists", "The slot is occupied.")})
    assert failed(host, {"to": SLOT_REF, "path": song, "track": 1, "tempo": True})["reason"] == "target_exists"
    assert [method for method, _ in host.calls] == ["clips.insert"]


def test_an_unknown_write_sets_no_tempo(song):
    result = call(Host(**{"clips.insert": UNKNOWN}), {"to": SLOT_REF, "path": song, "track": 1, "tempo": True})
    assert [(e["step"], e["outcome"]) for e in result["entries"]] == [("clip", "unknown"), ("tempo", "not_applied")]
    assert result["reason"] == "not_observed"
    assert result["next"] == UNKNOWN["next"]


def test_an_unknown_tempo_is_never_resent(song):
    result = call(Host(**{"transport.set": UNKNOWN}), {"to": SLOT_REF, "path": song, "track": 1, "tempo": True})
    assert result["outcome"] == "unknown"
    assert result["ref"] == NEW_CLIP
    assert "never resend transport.set or clips.import" in result["next"]


def test_a_refused_tempo_says_how_to_finish(song):
    refusal = bridge_error("unsafe_state", "Recording is on.")
    result = call(Host(**{"transport.set": refusal}), {"to": SLOT_REF, "path": song, "track": 1, "tempo": True})
    assert result["outcome"] == "not_applied"
    assert result["reason"] == "unsafe_state"
    assert result["next"].startswith("The notes are written; the tempo was not set")


@pytest.mark.parametrize("extra", [{"track": 0}, {"tempo": True}, {"to": CLIP_REF}])
def test_midi_fields_need_a_midi_file(extra):
    with pytest.raises(ValueError, match=r"\.mid/\.midi file only"):
        validate_call("clips.import", {"to": SLOT_REF, "path": "/samples/beat.wav", **extra})
