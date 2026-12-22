"""The one JSON text form of results and errors, shared by every frontend."""

from __future__ import annotations

import json
import math
from typing import Any, TypeGuard


def _reject_constant(value: str) -> None:
    raise ValueError(f"Non-finite JSON number: {value}")


def _finite_float(value: str) -> float:
    parsed = float(value)
    if not math.isfinite(parsed):
        raise ValueError("JSON number is outside the finite float range")
    return parsed


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON field: {key}")
        result[key] = value
    return result


def load_json(value: str) -> Any:
    """Decode strict JSON, rejecting duplicate keys and non-finite numbers."""
    return json.loads(
        value, parse_constant=_reject_constant, parse_float=_finite_float, object_pairs_hook=_unique_object
    )


def dumps(value: Any, pretty: bool = False) -> str:
    """Compact one-line JSON (indented when pretty); non-finite numbers are refused, non-ASCII kept."""
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        indent=2 if pretty else None,
        separators=None if pretty else (",", ":"),
    )


def canonical_key(value: Any) -> str:
    """Canonical sorted-key JSON string for dictionary and lookup keys."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def is_number(value: Any) -> TypeGuard[int | float]:
    """True for int or float values while rejecting booleans."""
    return isinstance(value, int | float) and not isinstance(value, bool)
