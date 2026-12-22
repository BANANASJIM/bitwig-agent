"""Compact MCP tool descriptions and schema slimming without removing structural constraints."""

from __future__ import annotations

from typing import Any

MAX_DESCRIPTION_CHARS = 220
_MIN_BREAK_CHARS = 40
_MAP_KEYWORDS = frozenset({"properties", "$defs", "patternProperties", "dependentSchemas"})
_STRIP_KEYWORDS = frozenset({"title", "description"})


def compact_description(name: str, description: str, *, limit: int = MAX_DESCRIPTION_CHARS) -> str:
    cleaned = " ".join(description.split())
    if len(cleaned) <= limit:
        return cleaned
    suffix = f' Call help(topic="{name}") for full contract.'
    budget = limit - len(suffix)
    cut = cleaned[:budget]
    sentence = cut.rfind(". ")
    if sentence >= _MIN_BREAK_CHARS:
        return cut[: sentence + 1] + suffix
    if cut.endswith(".") and len(cut) >= _MIN_BREAK_CHARS:
        return cut + suffix
    ellipsis_cut = cleaned[: max(budget - 3, 1)]
    space = ellipsis_cut.rfind(" ")
    head = (ellipsis_cut[:space] if space >= _MIN_BREAK_CHARS else ellipsis_cut).rstrip(" ,;:")
    return f"{head}...{suffix}"


def _slim_value(node: Any) -> Any:
    if isinstance(node, dict):
        result: dict[str, Any] = {}
        for key, value in node.items():
            if key in _STRIP_KEYWORDS:
                continue
            if key in _MAP_KEYWORDS and isinstance(value, dict):
                result[key] = {member_key: _slim_value(member_val) for member_key, member_val in value.items()}
            else:
                result[key] = _slim_value(value)
        return result
    if isinstance(node, list):
        return [_slim_value(item) for item in node]
    return node


def slim_schema(schema: dict[str, Any]) -> dict[str, Any]:
    slimmed: dict[str, Any] = _slim_value(schema)
    return slimmed
