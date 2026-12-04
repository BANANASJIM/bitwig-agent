"""The named read-only text views of read results: which method has which, and how each is rendered."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from bitwig_agent.core import arranger_timeline, notes_grid
from bitwig_agent.song import intent as song_intent
from bitwig_agent.song import text as song_text

Renderer = Callable[[dict[str, Any]], str]

VIEWS: dict[tuple[str, str], tuple[Renderer, str]] = {
    ("notes.get", "grid"): (
        notes_grid.render,
        "a read-only pitch x step grid of the same notes (velocity marks, off-grid onsets listed exactly)",
    ),
    ("arranger.list", "timeline"): (
        arranger_timeline.render,
        "a read-only tracks x bars timeline with a clip legend in beats, markers, tempo and off-grid clips",
    ),
    ("song.view", "text"): (
        song_text.render,
        "a read-only text view: song map, bar grid (section, chords, layers, onsets) and what could not be read",
    ),
    ("song.view", "intent"): (
        song_intent.render,
        "the view as an intent document (JSON, see help song.intent): the current state as the expectations to lock",
    ),
}


WARNINGS: dict[tuple[str, str], Callable[[dict[str, Any]], tuple[dict[str, str], ...]]] = {
    ("song.view", "intent"): song_intent.omitted,
}


def render(name: str, view: str, result: dict[str, Any]) -> str:
    return VIEWS[(name, view)][0](result)


def warnings(name: str, view: str, result: dict[str, Any]) -> tuple[dict[str, str], ...]:
    """What the rendering left out of the result, for the views that leave something out."""
    return WARNINGS[(name, view)](result) if (name, view) in WARNINGS else ()


def summary(name: str, view: str) -> str:
    return VIEWS[(name, view)][1]
