"""A thin bridge; the Bitwig host owns state and operation outcomes."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from bitwig_agent.errors import BridgeError, NotApplied, UnknownOutcome
    from bitwig_agent.frontends.python import (
        AsyncBitwig,
        Bitwig,
        RunningJob,
        connect,
        find_one,
        ref_of,
        validate_batch,
    )

__all__ = [
    "AsyncBitwig",
    "Bitwig",
    "BridgeError",
    "NotApplied",
    "RunningJob",
    "UnknownOutcome",
    "connect",
    "find_one",
    "ref_of",
    "validate_batch",
]

_EXPORTS = {
    "BridgeError": "bitwig_agent.errors",
    "NotApplied": "bitwig_agent.errors",
    "UnknownOutcome": "bitwig_agent.errors",
    "AsyncBitwig": "bitwig_agent.frontends.python",
    "Bitwig": "bitwig_agent.frontends.python",
    "RunningJob": "bitwig_agent.frontends.python",
    "connect": "bitwig_agent.frontends.python",
    "find_one": "bitwig_agent.frontends.python",
    "ref_of": "bitwig_agent.frontends.python",
    "validate_batch": "bitwig_agent.frontends.python",
}


def __getattr__(name: str) -> Any:
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(module_name), name)
