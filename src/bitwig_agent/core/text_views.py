"""The named read-only text views of read results: which method has which, and how each is rendered."""

from __future__ import annotations

import importlib
from collections.abc import Callable
from typing import Any

Renderer = Callable[[dict[str, Any]], str]
WarningFn = Callable[[dict[str, Any]], tuple[dict[str, str], ...]]


def _lazy_renderer(module_path: str, attr: str) -> Renderer:
    resolved: Renderer | None = None

    def call(result: dict[str, Any]) -> str:
        nonlocal resolved
        if resolved is None:
            resolved = getattr(importlib.import_module(module_path), attr)
        return resolved(result)

    return call


def _lazy_warnings(module_path: str, attr: str) -> WarningFn:
    resolved: WarningFn | None = None

    def call(result: dict[str, Any]) -> tuple[dict[str, str], ...]:
        nonlocal resolved
        if resolved is None:
            resolved = getattr(importlib.import_module(module_path), attr)
        return resolved(result)

    return call


VIEWS: dict[tuple[str, str], tuple[Renderer, str]] = {
    ("notes.get", "grid"): (
        _lazy_renderer("bitwig_agent.core.notes_grid", "render"),
        "a read-only pitch x step grid of the same notes (velocity marks, off-grid onsets listed exactly)",
    ),
    ("arranger.list", "timeline"): (
        _lazy_renderer("bitwig_agent.core.arranger_timeline", "render"),
        "a read-only tracks x bars timeline with a clip legend in beats, markers, tempo and off-grid clips",
    ),
    ("song.view", "text"): (
        _lazy_renderer("bitwig_agent.song.text", "render"),
        "a read-only text view: song map, bar grid (section, chords, layers, onsets) and what could not be read",
    ),
    ("song.view", "intent"): (
        _lazy_renderer("bitwig_agent.song.intent", "render"),
        "the view as an intent document (JSON, see help song.intent): the current state as the expectations to lock",
    ),
}


WARNINGS: dict[tuple[str, str], WarningFn] = {
    ("song.view", "intent"): _lazy_warnings("bitwig_agent.song.intent", "omitted"),
}


def render(name: str, view: str, result: dict[str, Any]) -> str:
    return VIEWS[(name, view)][0](result)


def warnings(name: str, view: str, result: dict[str, Any]) -> tuple[dict[str, str], ...]:
    """What the rendering left out of the result, for the views that leave something out."""
    return WARNINGS[(name, view)](result) if (name, view) in WARNINGS else ()


def summary(name: str, view: str) -> str:
    return VIEWS[(name, view)][1]
