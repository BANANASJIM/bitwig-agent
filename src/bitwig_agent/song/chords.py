"""Chord symbols as pitch-class sets: what an intent's `chord` means, compared with the bar's chord tones and bass.

music21 (the optional `analysis` extra, which `project.harmony` already needs) parses the symbol. Agents write flats
as `Bb`, `Dm/F`; music21 spells them `B-`, so the root and the bass are normalised first.
"""

from __future__ import annotations

import re
from functools import lru_cache

FLAT = re.compile(r"(^|/)([A-G])b")


class ChordError(ValueError):
    """A chord symbol music21 cannot read."""


@lru_cache(maxsize=256)
def parse(symbol: str) -> tuple[frozenset[int], int]:
    """The pitch classes of a chord symbol and its bass pitch class: "Dm/F" -> ({2, 5, 9}, 5)."""
    from music21 import harmony  # noqa: PLC0415 - the optional [analysis] extra
    from music21.exceptions21 import Music21Exception  # noqa: PLC0415

    try:
        chord = harmony.ChordSymbol(FLAT.sub(r"\1\2-", symbol))
        if chord.bass() is None:  # music21 makes a chord of no pitches from a figure it cannot identify
            raise ValueError("no chord")
        return frozenset(chord.pitchClasses), int(chord.bass().pitchClass)
    except (Music21Exception, ValueError) as exc:
        raise ChordError(f"{symbol!r} is not a chord symbol music21 reads ({exc})") from exc
