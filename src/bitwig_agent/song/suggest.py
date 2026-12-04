"""Suggestions: the calls that would fix a finding, each validated against its protocol model before it is offered.

A suggestion is data. Nothing here sends a call: the agent may pass `calls` to `batch` as written. It is built only
from refs and values read in this call, so a call that cannot be made well-formed is not offered.
"""

from __future__ import annotations

from typing import Any

from bitwig_agent.protocol import validate_call

NOTE_TICK = 1 / 1048576  # Bitwig's beat resolution: the smallest range that holds one onset


def call(method: str, **params: Any) -> dict[str, Any]:
    return {"method": method, "params": params}


def build(
    calls: list[dict[str, Any]], verify: str, affects: list[str] | None = None, cost: str | None = None
) -> tuple[dict[str, Any] | None, str | None]:
    """(suggestion, None) when every call validates, else (None, why the first one does not)."""
    for item in calls:
        try:
            validate_call(item["method"], item["params"])
        except ValueError as exc:
            return None, f"{item['method']}: {exc}"
    return {"calls": calls, "verify": verify, "affects": affects or [], "cost": cost}, None


def offer(
    found: dict[str, Any],
    calls: list[dict[str, Any]],
    verify: str,
    affects: list[str] | None = None,
    cost: str | None = None,
) -> None:
    """Set the finding's suggestion, or `suggestionNote` saying why the calls are not well-formed (never both)."""
    found["suggestion"], why = build(calls, verify, affects, cost)
    if why:
        found["suggestionNote"] = why
