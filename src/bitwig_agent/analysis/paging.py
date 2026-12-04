"""Paging of a result list, shared by every method that pages with `offset` and `limit` (design 12.1)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any


def page(items: Sequence[Any], offset: int, limit: int) -> tuple[list[Any], dict[str, int] | None]:
    """The slice of items and, when it is not all of them, truncated {shown, total, nextOffset?} (design 12.1)."""
    shown = list(items[offset : offset + limit])
    if len(shown) == len(items):
        return shown, None
    more = offset + limit < len(items)
    return shown, {"shown": len(shown), "total": len(items), **({"nextOffset": offset + limit} if more else {})}
