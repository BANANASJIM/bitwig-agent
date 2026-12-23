"""Pitch-class names, modes and key specs shared by every analysis tool (stdlib only).

One name table per spelling; a key travels between tools as a spec 'F:ionian' (tonic, ':', mode), the form
audio.analyze takes and project.analyze reports. Names from music21 ('E-', 'F#') are normalised with `normalize`.
"""

from __future__ import annotations

from bitwig_agent.protocol.base import InputError

SHARP_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
FLAT_NAMES = ("C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B")
MODES = {
    "ionian": (0, 2, 4, 5, 7, 9, 11),
    "dorian": (0, 2, 3, 5, 7, 9, 10),
    "phrygian": (0, 1, 3, 5, 7, 8, 10),
    "lydian": (0, 2, 4, 6, 7, 9, 11),
    "mixolydian": (0, 2, 4, 5, 7, 9, 10),
    "aeolian": (0, 2, 3, 5, 7, 8, 10),
    "locrian": (0, 1, 3, 5, 6, 8, 10),
    "harmonic_minor": (0, 2, 3, 5, 7, 8, 11),
}
MODE_ALIASES = {"major": "ionian", "minor": "aeolian"}
_LETTERS = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_ACCIDENTALS = {"": 0, "#": 1, "b": -1}


def _normalize_single(name: str) -> str:
    text = name.strip().replace("♯", "#").replace("♭", "b")
    return text[:1].upper() + text[1:].replace("-", "b")


def _single_pitch_class(name: str) -> int | None:
    letter, accidental = _LETTERS.get(name[:1]), name[1:]
    if letter is None or accidental not in _ACCIDENTALS:
        return None
    return (letter + _ACCIDENTALS[accidental]) % 12


def _normalize_mode(mode: str) -> str:
    lowered = mode.strip().lower().replace(" ", "_")
    return MODE_ALIASES.get(lowered, lowered)


def normalize(name: str) -> str:
    """A pitch name in this module's spelling: music21's '-' flat becomes 'b' ('E-' -> 'Eb', 'B--' -> 'Bbb')."""
    text = name.strip()
    first, sep, second = text.partition("/")
    if sep:
        if "/" not in second:
            first_pc = _single_pitch_class(_normalize_single(first))
            second_pc = _single_pitch_class(_normalize_single(second))
            if first_pc is not None and first_pc == second_pc:
                return FLAT_NAMES[first_pc]
        return text
    return _normalize_single(text)


def pitch_class(name: str) -> int:
    """'C' -> 0, 'C#' -> 1, 'Bb' -> 10, 'E-' -> 3; ValueError for anything else."""
    normalized = normalize(name)
    pc = _single_pitch_class(normalized)
    if pc is None:
        raise InputError(f"not a pitch name: {normalized!r} (A-G with an optional # or b)")
    return pc


def note_name(midi: int, names: tuple[str, ...] = SHARP_NAMES) -> str:
    """Scientific pitch notation with middle C (MIDI 60) as C4."""
    return f"{names[midi % 12]}{midi // 12 - 1}"


def key_spec(tonic: str, mode: str) -> str:
    """The spec of a key: ('E-', 'major') -> 'Eb:ionian'."""
    return f"{normalize(tonic)}:{_normalize_mode(mode)}"


def parse_key(spec: str) -> tuple[int, str]:
    """'F:aeolian' / 'C#:dorian' / 'Bb:major' -> (tonic pitch class, mode); ValueError for anything else."""
    tonic, _, mode = spec.partition(":")
    mode = _normalize_mode(mode)
    try:
        pc = pitch_class(tonic)
    except ValueError:
        pc = None
    if pc is None or mode not in MODES:
        raise InputError(
            f"key must look like 'F:aeolian' (tonic A-G with optional #/b; mode one of {', '.join(MODES)})"
        )
    return pc, mode
