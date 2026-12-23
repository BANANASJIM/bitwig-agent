from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import PurePath, PurePosixPath, PureWindowsPath
from typing import Annotated, Any, Literal, Self, get_args

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, model_validator
from pydantic.config import JsonDict

from bitwig_agent.protocol.annotations import Annotations
from bitwig_agent.protocol.limits import (
    DEFAULT_TIMEOUT_MS,
    LONG_TIMEOUT_MS,
    MAX_TIMEOUT_MS,
    MIN_TIMEOUT_MS,
)

PROTOCOL = "0.5"


class Outcome(StrEnum):
    """What a write did, in rising severity: a result's outcome is the worst of its entries."""

    ALREADY_MATCHED = "already_matched"
    APPLIED = "applied"
    SENT = "sent"
    NOT_APPLIED = "not_applied"
    UNKNOWN = "unknown"


class Verification(StrEnum):
    """How a result was confirmed: the `verification` field of a result."""

    NATIVE_READBACK = "native_readback"
    API_READBACK = "api_readback"
    FILE_READBACK = "file_readback"
    SYSTEM_READBACK = "system_readback"


SUCCEEDED = frozenset({Outcome.ALREADY_MATCHED, Outcome.APPLIED, Outcome.SENT})


def _has_outcome(node: Any) -> bool:
    if isinstance(node, dict):
        return "outcome" in node or any(_has_outcome(v) for v in node.values())
    return isinstance(node, list) and any(_has_outcome(v) for v in node)


def leaf_rule_holds(node: Any) -> bool:
    """Every applied object with no outcome-bearing child names its verification (ack's release is the one exception)."""
    if isinstance(node, list):
        return all(leaf_rule_holds(v) for v in node)
    if not isinstance(node, dict):
        return True
    if not all(leaf_rule_holds(v) for v in node.values()):
        return False
    leaf = node.get("outcome") == Outcome.APPLIED and not any(_has_outcome(v) for v in node.values())
    return not leaf or "verification" in node or "released" in node


def worst(outcomes: Iterable[str]) -> Outcome:
    """The outcome of a result composed of entries: the most severe one."""
    return max(map(Outcome, outcomes), key=list(Outcome).index)


def shared_verification(entries: Iterable[Mapping[str, Any]]) -> Verification | None:
    """The leaf rule for a result composed of others: the one verification all its applied entries name, else none
    (an applied entry without one, a multi-field result whose fields disagree, agrees with nothing)."""
    seen = {
        Verification(e["verification"]) if "verification" in e else None
        for e in entries
        if e.get("outcome") == Outcome.APPLIED
    }
    return seen.pop() if len(seen) == 1 else None


class ErrorCode(StrEnum):
    """An error always means nothing changed; the code says what the caller can do about it."""

    INVALID_PARAMS = "invalid_params"
    STALE = "stale"
    CONFLICT = "conflict"
    PENDING = "pending"
    UNSAFE_STATE = "unsafe_state"
    UNAVAILABLE = "unavailable"
    REFUSED = "refused"
    INCOMPATIBLE = "incompatible"
    UNKNOWN_METHOD = "unknown_method"
    INTERNAL = "internal"


_REASONS_BY_CODE: dict[ErrorCode, tuple[str, ...]] = {
    ErrorCode.INVALID_PARAMS: (
        "invalid_params",
        "invalid_request",
        "invalid_target",
        "kind_mismatch",
        "unsupported_scope",
        "unsupported_unit",
        "unknown_name",
        "ambiguous_name",
        "out_of_bounds",
        "invalid_file",
        "no_notes",
        "unverifiable_clip",
        "not_instrument",
        "sends_not_supported",
        "nothing_to_render",
    ),
    ErrorCode.STALE: ("target_not_found", "target_changed", "unknown_hold"),
    ErrorCode.CONFLICT: (
        "target_exists",
        "overlap",
        "limit_reached",
        "readback_mismatch",
        "side_effect",
        "not_reached",
        "not_rendered",
        "interrupted",
    ),
    ErrorCode.PENDING: ("busy", "unresolved"),
    ErrorCode.UNSAFE_STATE: (
        "unsafe_state",
        "engine_inactive",
        "unsaved_changes",
        "not_isolated",
        "no_input",
        "dialog_open",
    ),
    ErrorCode.UNAVAILABLE: (
        "not_ready",
        "native_unavailable",
        "outside_window",
        "deadline",
        "transport",
        "not_observed",
        "unsupported_platform",
    ),
    ErrorCode.REFUSED: (
        "host_refused",
        "routing_cycle",
        "needs_confirmation",
        "path_not_allowed",
        "job_failed",
        "cancelled",
        "read_only",
    ),
    ErrorCode.INCOMPATIBLE: ("protocol_mismatch", "host_mismatch"),
    ErrorCode.UNKNOWN_METHOD: ("unknown_method",),
    ErrorCode.INTERNAL: ("internal",),
}
REASONS: dict[str, ErrorCode] = {reason: code for code, names in _REASONS_BY_CODE.items() for reason in names}
"""The closed reason list: each reason belongs to one error code and also explains a result entry."""


class InputError(ValueError):
    """A call's own input is wrong: the one ValueError a handler raises that is invalid_params, not a toolkit failure."""

    reason = "invalid_params"
    next: str | None = None


class ReasonError(InputError):
    """A validator's refusal with an invalid_params reason more specific than invalid_params, and maybe a next."""

    def __init__(self, reason: str, message: str, next: str | None = None):
        if REASONS[reason] is not ErrorCode.INVALID_PARAMS:
            raise ValueError(f"{reason} is not an invalid_params reason")
        super().__init__(message)
        self.reason = reason
        self.next = next


def vocabulary() -> dict[str, Any]:
    return {
        "protocol": PROTOCOL,
        "outcomes": [o.value for o in Outcome],
        "errorCodes": [c.value for c in ErrorCode],
        "verifications": [v.value for v in Verification],
        "reasons": {reason: code.value for reason, code in REASONS.items()},
    }


Nonempty = Annotated[str, Field(min_length=1, max_length=4096)]
Uuid = Annotated[str, Field(pattern=r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")]


UnitValue = Annotated[float, Field(ge=0, le=1)]


def only_true(value: object) -> object:
    if value is not True:
        raise ValueError("must be true")
    return value


OnlyTrue = Annotated[Literal[True], BeforeValidator(only_true)]
"""A switch that only turns something on: true, never 1."""
MAX_BEAT = 4194304
FIRST_PRINTABLE_ASCII = 32
DELETE_CHARACTER = 127
LAST_C1_CONTROL = 159


def utf16_units(text: str) -> int:
    """Java String.length: UTF-16 code units, not code points."""
    return len(text.encode("utf-16-le", errors="surrogatepass")) // 2


def has_control_character(text: str) -> bool:
    return any(ord(c) < FIRST_PRINTABLE_ASCII or DELETE_CHARACTER <= ord(c) <= LAST_C1_CONTROL for c in text)


def drop_default(schema: JsonDict) -> None:
    schema.pop("default", None)


def omitted(**kwargs: Any) -> Any:
    """Absent is allowed; explicit null is not part of the wire contract."""
    return Field(default=None, json_schema_extra=drop_default, **kwargs)


def validate_local_path(value: str) -> PurePath:
    if not value.startswith("//") and not has_control_character(value):
        for flavour in (PurePosixPath, PureWindowsPath):
            path = flavour(value)
            if path.is_absolute() and str(path) == value and ".." not in path.parts:
                return path
    raise ValueError("path must be an absolute normalized path without control characters")


def local_path(value: str) -> str:
    validate_local_path(value)
    return value


LocalPath = Annotated[str, AfterValidator(local_path)]
SNAPSHOT_FILE_DESCRIPTION = (
    "A saved project.read result (one page or a list of pages, JSON) to read instead of the open project: no host is "
    "needed."
)


def union_metadata(annotation: Any) -> tuple[Any, ...]:
    """Constraints on the members of an optional or union annotation, which pydantic does not hoist into field.metadata."""
    return tuple(
        constraint
        for member in get_args(annotation)
        for annotated in getattr(member, "__metadata__", ())
        for constraint in getattr(annotated, "metadata", ())
    )


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_host_string_lengths(self) -> Self:
        # Java String.length counts UTF-16 units, unlike JSON Schema maxLength.
        for key, field in type(self).model_fields.items():
            value = getattr(self, key)
            if isinstance(value, str):
                length = utf16_units(value)
                for constraint in (*field.metadata, *union_metadata(field.annotation)):
                    limit = getattr(constraint, "max_length", None)
                    if limit is not None and length > limit:
                        raise ValueError(f"{key} exceeds {limit} UTF-16 code units")
        return self


def long_timeout(default: int = DEFAULT_TIMEOUT_MS, ceiling: int = LONG_TIMEOUT_MS) -> Any:
    return Field(default=default, ge=MIN_TIMEOUT_MS, le=ceiling)


class StatusArgs(StrictModel):
    timeoutMs: int = Field(default=DEFAULT_TIMEOUT_MS, ge=MIN_TIMEOUT_MS, le=MAX_TIMEOUT_MS)


TRACK = "12345678-1234-1234-1234-123456789abc"


PROJECT_READY = ("projectReady",)
ENGINE = ("engine",)
NOT_RECORDING = ("notRecording",)
"""Recording and arranger automation write observed off, at enqueue and at dispatch; playback may run."""
STOPPED = ("stopped",)
"""NOT_RECORDING and the transport observed stopped."""


def accepts(model: type[BaseModel], arguments: dict[str, Any]) -> bool:
    try:
        model.model_validate(arguments)
    except ValueError:  # pydantic's ValidationError
        return False
    return True


def timeout_default(model: type[BaseModel]) -> int:
    return int(model.model_fields["timeoutMs"].default)


def timeout_ceiling(model: type[BaseModel]) -> int:
    for constraint in model.model_fields["timeoutMs"].metadata:
        if getattr(constraint, "le", None) is not None:
            return int(constraint.le)
    return MAX_TIMEOUT_MS


@dataclass(frozen=True)
class ToolSpec:
    model: type[BaseModel]
    description: str
    read_only: bool
    examples: tuple[dict[str, Any], ...] = ({},)
    requires: tuple[str, ...] = ()
    host: bool = True
    expose: bool = True
    annotations: Annotations | None = None
    records: str | None = None
    views: tuple[str, ...] = ()
    """Named read-only text views of the result (format=<name>), rendered client-side from the same records."""
    inspect: str | None = None
    """The read method that shows the state this write acted on; the registry fills it for every host write."""
    wire: type[BaseModel] | None = None
    """The host's own arguments when model adds fields the client composes from other calls (devices.insert params)."""
    wire_description: str | None = None
    """The host's own description when wire is set: the bundle never describes the composed fields."""
    track_parents: bool = False

    @property
    def host_model(self) -> type[BaseModel]:
        """What the extension validates and receives: the bundle schema and every request to the host."""
        return self.wire or self.model

    @property
    def host_examples(self) -> tuple[dict[str, Any], ...]:
        """The examples the host itself accepts: those without the client-composed fields or values."""
        if self.wire is None:
            return self.examples
        return tuple(example for example in self.examples if accepts(self.wire, example))

    @property
    def project_write(self) -> bool:
        return PROJECT_READY[0] in self.requires

    @property
    def max_timeout_ms(self) -> int:
        return timeout_ceiling(self.model)

    def bound(self, timeout_ms: int) -> int:
        """The wait a child read of a longer call may use: the call's, up to this method's own ceiling."""
        return min(timeout_ms, self.max_timeout_ms)

    def describe(self) -> dict[str, Any]:
        return {
            "description": self.description,
            "readOnly": self.read_only,
            "inputSchema": self.model.model_json_schema(),
            "examples": list(self.examples),
        }
