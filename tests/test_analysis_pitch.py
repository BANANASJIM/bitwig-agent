"""Pitch names and key specs shared by the analysis tools: one table per spelling, one key format."""

import pytest

from bitwig_agent.analysis import pitch
from bitwig_agent.audio.analysis import parse_key
from bitwig_agent.audio.source import WavError
from bitwig_agent.project_analysis.metrics import harmony


def test_names_normalise_music21_spellings_and_map_to_pitch_classes():
    assert [pitch.normalize(n) for n in ("E-", "B--", "f#", "C")] == ["Eb", "Bbb", "F#", "C"]
    assert [pitch.pitch_class(n) for n in ("C", "C#", "Db", "E-", "Bb", "B")] == [0, 1, 1, 3, 10, 11]
    assert all(
        pitch.pitch_class(s) == pitch.pitch_class(f) for s, f in zip(pitch.SHARP_NAMES, pitch.FLAT_NAMES, strict=True)
    )
    assert (pitch.note_name(61), pitch.note_name(61, pitch.FLAT_NAMES)) == ("C#4", "Db4")
    with pytest.raises(ValueError, match="not a pitch name"):
        pitch.pitch_class("H")


def test_key_specs_round_trip_between_the_tools():
    assert pitch.key_spec("E-", "major") == "Eb:ionian"
    assert pitch.key_spec("a", "minor") == "A:aeolian"
    assert pitch.parse_key("Bb:major") == (10, "ionian")
    with pytest.raises(ValueError, match="key must look like"):
        pitch.parse_key("H:ionian")
    with pytest.raises(WavError, match="key must look like"):
        parse_key("C:blues")


@pytest.mark.parametrize(("pcs", "expected"), [((3, 7, 10), "Eb:ionian"), ((9, 0, 4), "A:aeolian")])
@pytest.mark.usefixtures("music21")
def test_a_project_key_spec_is_an_audio_key(pcs, expected):
    classes = [0.0] * 12
    for pc, weight in zip(pcs, (4, 2, 2), strict=True):
        classes[pc] = weight
    row = harmony.key_row(harmony.find_key(classes), 0, 4)
    assert row is not None
    assert row["spec"] == expected
    assert "-" not in row["tonic"] + row["name"] + "".join(row["candidates"])
    assert parse_key(row["spec"]) == pitch.parse_key(expected)


BLACK_KEY_LABELS = [
    ("C♯ / D♭", "Db", 1),
    ("D♯ / E♭", "Eb", 3),
    ("F♯ / G♭", "Gb", 6),
    ("G♯ / A♭", "Ab", 8),
    ("A♯ / B♭", "Bb", 10),
]


@pytest.mark.parametrize(("label", "canonical", "pc"), BLACK_KEY_LABELS)
def test_unicode_enharmonic_labels_normalize_and_parse(label, canonical, pc):
    assert pitch.normalize(label) == canonical
    assert pitch.pitch_class(label) == pc
    assert pitch.key_spec(label, "Major") == f"{canonical}:ionian"
    assert pitch.key_spec(label, "Minor") == f"{canonical}:aeolian"
    assert pitch.key_spec(label, "Harmonic Minor") == f"{canonical}:harmonic_minor"
    assert pitch.parse_key(f"{label}:Major") == (pc, "ionian")
    assert pitch.parse_key(f"{label}:Minor") == (pc, "aeolian")


def test_single_unicode_accidentals_and_invalid_slash_pairs():
    assert [pitch.normalize(n) for n in ("A♯", "B♭", "f♯", "g♭")] == ["A#", "Bb", "F#", "Gb"]
    assert pitch.pitch_class("A♯") == pitch.pitch_class("B♭") == 10
    for bad in ("C♯ / D", "A♯ / B♭ / C", "H♯ / I♭"):
        with pytest.raises(ValueError, match="not a pitch name"):
            pitch.pitch_class(bad)
