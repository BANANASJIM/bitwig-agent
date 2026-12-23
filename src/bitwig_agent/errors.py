"""Client-side failures: an error changed nothing; an unknown outcome is a result, never an error."""

from __future__ import annotations

from typing import Any

from bitwig_agent.protocol.base import REASONS, Outcome


class BridgeError(Exception):
    """Nothing changed on the host; keep the host's error fields intact."""

    def __init__(self, error: dict[str, Any]):
        self.error = error
        super().__init__(error["message"])

    @property
    def code(self) -> str:
        return str(self.error["code"])

    @property
    def reason(self) -> str:
        return str(self.error.get("reason", ""))

    @property
    def message(self) -> str:
        return str(self.error["message"])

    @property
    def next(self) -> str | None:
        value = self.error.get("next")
        return str(value) if value is not None else None

    @property
    def details(self) -> dict[str, Any] | None:
        value = self.error.get("details")
        return value if isinstance(value, dict) else None

    @property
    def current(self) -> dict[str, Any] | None:
        value = self.error.get("current")
        return value if isinstance(value, dict) else None

    @property
    def observed(self) -> dict[str, Any] | None:
        value = self.error.get("observed")
        return value if isinstance(value, dict) else None

    @property
    def entries(self) -> list[dict[str, Any]] | None:
        value = self.error.get("entries")
        return value if isinstance(value, list) else None

    @property
    def alternatives(self) -> list[dict[str, Any]] | None:
        value = self.error.get("alternatives")
        return value if isinstance(value, list) else None

    def __reduce__(self) -> tuple[Any, ...]:
        return (BridgeError, (self.error,))


class _OutcomeError(Exception):
    _default_message = ""

    def __init__(self, result: dict[str, Any]):
        self.result = result
        super().__init__(self._format_message())

    def _format_message(self) -> str:
        reason, message = self.reason, self.message
        text = f"{reason}: {message}" if reason and message else (message or reason or self._default_message)
        return f"{text} (next: {self.next})" if self.next else text

    @property
    def reason(self) -> str | None:
        value = self.result.get("reason")
        return str(value) if value is not None else None

    @property
    def message(self) -> str | None:
        value = self.result.get("message")
        return str(value) if value is not None else None

    @property
    def next(self) -> str | None:
        value = self.result.get("next")
        return str(value) if value is not None else None

    def __reduce__(self) -> tuple[Any, ...]:
        return (type(self), (self.result,))


class NotApplied(_OutcomeError):
    """A write result whose outcome is not_applied; kept distinct from BridgeError."""

    _default_message = Outcome.NOT_APPLIED.value

    @property
    def entries(self) -> list[dict[str, Any]] | None:
        value = self.result.get("entries")
        return value if isinstance(value, list) else None


class UnknownOutcome(_OutcomeError):
    """A write result whose outcome is unknown; stop and inspect, never retry."""

    _default_message = Outcome.UNKNOWN.value


class HostChanged(Exception):
    """A composed step after which the host has, or may have, changed: the call returns this result, never an error."""

    def __init__(self, result: dict[str, Any]):
        self.result = result
        super().__init__(result["message"])


def bridge_error(
    reason: str, message: str, next: str | None = None, *, fields: dict[str, Any] | None = None, **details: Any
) -> BridgeError:
    """fields: the envelope's other keys, current (the ref now where a stale ref pointed), observed (the values an
    expect did not match) or entries (why each refused batch entry failed)."""
    error: dict[str, Any] = {"code": REASONS[reason].value, "reason": reason, "message": message}
    if next:
        error["next"] = next
    error.update(fields or {})
    if details:
        error["details"] = details
    return BridgeError(error)


NOT_REACHED = {"outcome": Outcome.NOT_APPLIED.value, "reason": "not_reached"}
"""An entry a stopped batch, or composed call, never ran."""


def not_applied(reason: str, message: str, **details: Any) -> dict[str, Any]:
    """An entry that was not written, and why: a refused step, or the error a step's call returned."""
    return {"outcome": Outcome.NOT_APPLIED.value, "reason": reason, "message": message, **details}


def changed_before(error: BridgeError, **changed: Any) -> HostChanged:
    """A refusal that came after this call already changed host state: not applied, plus what did change."""
    refusal = error.error
    result = {"outcome": Outcome.NOT_APPLIED.value, "reason": refusal["reason"], "message": refusal["message"]}
    if "next" in refusal:
        result["next"] = refusal["next"]
    return HostChanged({**result, **changed})


def unknown_result(reason: str, message: str, next: str | None = None, **fields: Any) -> dict[str, Any]:
    if reason not in REASONS:
        raise KeyError(reason)
    result: dict[str, Any] = {"outcome": Outcome.UNKNOWN.value, "reason": reason, "message": message, **fields}
    if next:
        result["next"] = next
    return result
