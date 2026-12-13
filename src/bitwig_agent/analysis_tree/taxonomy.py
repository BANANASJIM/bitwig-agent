"""The drum vocabulary (`drum_taxonomy.json`) and how evidence about a drum sound combines into a category.

Categories (protocol DRUM_CATEGORIES): kick, snare_clap, hats (shakers and cabasa included), cymbals, toms, perc,
else unclassified. An override outranks the names (track, device); the first of the highest rank present wins.
Confidence is high when all evidence agrees, medium when lower-rank evidence disagrees, low without evidence.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cache
from importlib import resources
from typing import Any, Literal

Rank = Literal["override", "name"]
Confidence = Literal["high", "medium", "low"]
RANKS: tuple[Rank, ...] = ("override", "name")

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


def from_name(text: str) -> str | None:
    """The category a name points at; None when it names none or more than one."""
    found = match_tokens(text, data("drum_taxonomy.json")["tokens"])
    return next(iter(found)) if len(found) == 1 else None


@dataclass(frozen=True)
class Classified:
    category: str
    confidence: Confidence
    rank: Rank | None  # the rank that decided; None when nothing spoke


def combine(evidence: Sequence[tuple[Rank, str]]) -> Classified:
    """One category from evidence rows (rank, category), listed in precedence order within a rank."""
    if not evidence:
        return Classified(data("drum_taxonomy.json")["unclassified"], "low", None)
    rank, category = min(evidence, key=lambda row: RANKS.index(row[0]))
    return Classified(category, "high" if all(c == category for _, c in evidence) else "medium", rank)
