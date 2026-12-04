"""The drum vocabulary (`drum_taxonomy.json`) and how evidence about a drum sound combines into a category.

Categories: kick, snare_clap, hats (shakers and cabasa included), cymbals, toms, perc, else unclassified. The
evidence ranks follow the design: an override, the name (track, device, chain), features measured from audio, and the
General MIDI key; the highest rank present wins. Confidence is high when all evidence agrees, medium when lower-rank
evidence disagrees, low when only the GM key or only features speak, and an override conflict is unclassified.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, Literal

Rank = Literal["override", "name", "features", "gm"]
Confidence = Literal["high", "medium", "low"]
RANKS: tuple[Rank, ...] = ("override", "name", "features", "gm")

_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


@cache
def data(name: str) -> dict[str, Any]:
    text = resources.files(__package__).joinpath(name).read_text(encoding="utf-8")
    loaded: dict[str, Any] = json.loads(text)
    return loaded


def words(text: str) -> list[str]:
    """The lower-case words of a name, split on spaces, punctuation, digits' edges and camelCase."""
    return [w.lower() for w in _WORDS.findall(text)]


def match_tokens(text: str, tokens: dict[str, list[str]]) -> set[str]:
    """The keys of tokens with a word in text (a plural 's' is ignored)."""
    seen = set(words(text))
    seen |= {w.removesuffix("s") for w in seen}
    return {key for key, names in tokens.items() if seen & set(names)}


def categories() -> tuple[str, ...]:
    return tuple(data("drum_taxonomy.json")["categories"])


def from_name(text: str) -> str | None:
    """The category a name points at; None when it names none or more than one."""
    found = match_tokens(text, data("drum_taxonomy.json")["tokens"])
    return next(iter(found)) if len(found) == 1 else None


def from_gm(key: int) -> str:
    """The category of a General MIDI drum key; keys outside the table are perc."""
    table = data("drum_taxonomy.json")
    found: str = next((c for c, keys in table["gm"].items() if key in keys), table["fallback"])
    return found


@dataclass(frozen=True)
class Classified:
    category: str
    confidence: Confidence
    rank: Rank | None  # the rank that decided; None when nothing spoke


def combine(evidence: Sequence[tuple[Rank, str]]) -> Classified:
    """One category from evidence rows (rank, category), listed in precedence order within a rank."""
    unclassified = data("drum_taxonomy.json")["unclassified"]
    if not evidence:
        return Classified(unclassified, "low", None)
    top = min((r for r, _ in evidence), key=RANKS.index)
    decided = [c for r, c in evidence if r == top]
    if top == "override" and len(set(decided)) > 1:
        return Classified(unclassified, "low", top)
    category = decided[0]
    ranks = {r for r, _ in evidence}
    if ranks <= {"gm"} or ranks <= {"features"}:
        confidence: Confidence = "low"
    else:
        confidence = "high" if all(c == category for _, c in evidence) else "medium"
    return Classified(category, confidence, top)
