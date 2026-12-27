import difflib
import re
import typing
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from bitwig_agent.protocol.base import ReasonError
from bitwig_agent.protocol.refs import READS, LauncherClipRef
from bitwig_agent.protocol.registry import TOOLS

# Names an agent tends to guess (often the output-side name) -> the accepted input field(s). Hint only, never an alias:
# one spelling per field keeps the strict contract identical for MCP, CLI, TCP and Java, and a wrong guess costs a
# retry instead of a mis-dispatched write (offset/limit are also real fields of other tools).
SYNONYMS = {
    "offset": ("moduleOffset",),
    "limit": ("moduleLimit",),
    "bpm": ("tempo",),
    "instanceId": ("moduleId", "targetModuleId", "sourceModuleId"),
    "moduleInstanceId": ("moduleId",),
    "instanceIds": ("moduleIds",),
    "outputPath": ("outPath",),
    "path": ("outPath",),
    "parent": ("target", "to"),
    "device": ("deviceName",),
}


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    """Every pydantic model reachable through Optional/Union/list/dict/Annotated wrappers of one annotation."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    return [m for arg in typing.get_args(annotation) for m in _models_in(arg)]


_WRAPPER_RE = re.compile(r"function-(?:after|before|wrap|plain)\[[^,\[\]]+,\s*([^\[\]]+)\]")
_TAGGED_UNION_RE = re.compile(r"tagged-union\[([^\[\]]+)\]")


def _clean_text(text: str) -> str:
    while True:
        cleaned = _WRAPPER_RE.sub(r"\1", text)
        cleaned = _TAGGED_UNION_RE.sub(lambda match: "|".join(p.strip() for p in match.group(1).split(",")), cleaned)
        if cleaned == text:
            return text
        text = cleaned


def _clean_part(part: Any) -> Any:
    return _clean_text(part) if isinstance(part, str) else part


def _clean_loc(loc: Sequence[Any]) -> tuple[Any, ...]:
    return tuple(_clean_part(part) for part in loc)


def _branch_names(part: str) -> set[str]:
    cleaned = _clean_text(part)
    if cleaned.startswith("list[") and cleaned.endswith("]"):
        cleaned = cleaned[5:-1]
    return set(cleaned.split("|"))


def _wire_name(name: str, field: Any) -> str:
    return field.alias if isinstance(field.alias, str) else name


def _field_for(model: type[BaseModel], key: str) -> Any | None:
    if key in model.model_fields:
        return model.model_fields[key]
    return next((field for field in model.model_fields.values() if field.alias == key), None)


def _models_at(method: str, parent: tuple[Any, ...]) -> list[type[BaseModel]]:
    models = [TOOLS[method].model]
    for part in parent:
        if isinstance(part, int):
            continue
        matched = [
            m
            for model in models
            if (field := _field_for(model, str(part))) is not None
            for m in _models_in(field.annotation)
        ]
        if matched:
            models = matched
        else:
            branches = _branch_names(str(part))
            models = [model for model in models if {model.__name__, getattr(model, "TAG", None)} & branches] or models
    return models


def _fields_at(method: str, parent: tuple[Any, ...]) -> list[str]:
    models = _models_at(method, parent)
    return list(
        dict.fromkeys(
            _wire_name(name, field)
            for model in models
            for name, field in model.model_fields.items()
            if name != "timeoutMs"
        )
    )


def _path(loc: tuple[Any, ...]) -> str:
    return "".join(
        f"[{p}]" if isinstance(p, int) else (f".{p}" if i else str(p)) for i, p in enumerate(_clean_loc(loc))
    )


def _suggest(key: str, fields: list[str]) -> list[str]:
    candidates = [name for name in fields if name != key]
    close = difflib.get_close_matches(key, candidates, n=1, cutoff=0.5)
    return close or [name for name in candidates if key.lower() in name.lower()][:1]


def unknown_arguments_message(method: str, keys: Sequence[str | tuple[Any, ...]]) -> str:
    """Name the accepted fields and the closest match, so a mistyped field is fixable in one retry.
    A key is a top-level name or the full pydantic loc (tuple) of a nested one: the full path and the siblings at that level are named."""
    top = _fields_at(method, ())
    hints, accepted = [], []
    for key in keys:
        loc = (key,) if isinstance(key, str) else tuple(key)
        if len(loc) == 1:
            close = [name for name in SYNONYMS.get(loc[0], ()) if name in top]
            if close:
                hints.append(f"{loc[0]} (use {' or '.join(close)}; no alias is accepted)")
            else:
                close = _suggest(loc[0], top)
                hints.append(f"{loc[0]} (did you mean {close[0]}?)" if close else loc[0])
            if top:
                accepted.append(f"Accepted: {', '.join(top)}")
            continue
        siblings = _fields_at(method, loc[:-1])
        close = _suggest(str(loc[-1]), siblings)
        hints.append(f"{_path(loc)} (did you mean {close[0]}?)" if close else _path(loc))
        level = _path(tuple(p for p in loc[:-1]))
        level = re.sub(r"\[\d+\]", "[]", level)
        accepted.append(f"Accepted at {level}: {', '.join(siblings)}")
    tail = "; ".join(dict.fromkeys(accepted))
    return f"Unknown argument for {method}: {', '.join(hints)}." + (f" {tail}" if tail else "")


def _problem(method: str, error: Any) -> str:
    loc, text = _clean_loc(error["loc"]), str(error["msg"]).removeprefix("Value error, ")
    if error.get("type") == "value_error" and loc and text.startswith(f"{loc[0]}."):
        return text
    return f"{_path(loc) or method}: {error['msg']}"


def _kinds(tags: Sequence[str]) -> str:
    return " or ".join(f"{tag} (read with {READS[tag]})" for tag in tags)


def _or_fields(method: str, field: tuple[Any, ...]) -> str:
    """The other shapes a field takes besides a ref (clips.insert to: an arranger {track, start})."""
    others = [m for m in _models_at(method, field) if "kind" not in m.model_fields]
    return "".join(
        f", or an object with {', '.join(_wire_name(n, f) for n, f in m.model_fields.items())}" for m in others
    )


ARRANGER_CLIP_HINTS: dict[str, str] = {
    "clips.get": (
        "clips.get takes a launcher clip ref (with slot), not an arranger clip ref; "
        "use arranger.list for clip metadata and notes.get for notes"
    ),
    "clips.launch": (
        "clips.launch is launcher-only and takes a launcher clip ref (with slot), not an arranger clip ref; "
        "use transport.set to play the arranger"
    ),
    "clips.duplicate": (
        "clips.duplicate takes a launcher clip ref (with slot), not an arranger clip ref; "
        "use clips.copy for an arranger clip"
    ),
}


def _field_loc(method: str, loc: tuple[Any, ...]) -> tuple[Any, ...]:
    return loc[:-1] if loc[-2] in _fields_at(method, loc[:-2]) else loc[:-2]


def _arranger_for_launcher(method: str, error: Any, loc: tuple[Any, ...]) -> tuple[tuple[Any, ...], str] | None:
    if error["type"] != "missing" or loc[-1:] != ("slot",) or len(loc) <= 1:
        return None
    inp = error.get("input")
    field = _field_loc(method, loc)
    if (
        not field
        or LauncherClipRef not in _models_at(method, field)
        or not isinstance(inp, Mapping)
        or inp.get("kind") != "clip"
        or "slot" in inp
        or not ("lane" in inp or "start" in inp)
    ):
        return None
    hint = ARRANGER_CLIP_HINTS.get(
        method,
        f"expected a ref of kind {_kinds(['clip:launcher'])}; got a clip:arranger ref",
    )
    return field, f"{_path(field)}: {hint}"


def _wrong_ref(method: str, error: Any) -> tuple[tuple[Any, ...], str] | None:
    """A ref of the wrong kind: the field it was passed in and a message naming the kind it takes and the read that
    returns it. The loc is the field's own (union-member names dropped) so the member errors under it are replaced."""
    loc, ctx = tuple(error["loc"]), error.get("ctx") or {}
    if error["type"] == "union_tag_invalid":
        tags = re.findall(r"'([^']+)'", ctx.get("expected_tags", ""))
        if loc and tags and all(tag in READS for tag in tags) and ctx.get("tag"):
            return loc, f"{_path(loc)}: expected a ref of kind {_kinds(tags)}; got a {ctx['tag']} ref"
    elif error["type"] == "literal_error" and loc[-1:] == ("kind",) and len(loc) > 1 and "input" in error:
        tag = str(ctx.get("expected", "")).strip("'")
        field = _field_loc(method, loc)
        if tag in READS and field:
            return (
                field,
                f"{_path(field)}: expected a ref of kind {_kinds([tag])}{_or_fields(method, field)}; got a {error['input']} ref",
            )
    return _arranger_for_launcher(method, error, loc)


def invalid_params_message(method: str, exc: Exception) -> str:
    """Compact validation text: unknown fields get the closest accepted name at their own level; no pydantic URLs or input echoes."""
    errors = getattr(exc, "errors", None)
    if method not in TOOLS or not callable(errors):
        return str(exc)
    items = errors(include_url=False)
    wrong = [found for e in items if (found := _wrong_ref(method, e))]
    if wrong:
        fields = {field for field, _ in wrong}
        items = [e for e in items if not any(tuple(e["loc"][: len(f)]) == f for f in fields)]
    unknown = [tuple(e["loc"]) for e in items if e.get("type") == "extra_forbidden" and e.get("loc")]
    parts = [unknown_arguments_message(method, unknown)] if unknown else []
    parts += list(dict.fromkeys(message for _, message in wrong))
    parts += [_problem(method, e) for e in items if e.get("type") != "extra_forbidden"]
    return "; ".join(parts) or str(exc)


def invalid_params_reason(exc: Exception) -> tuple[str, str | None]:
    """The invalid_params reason a validator named (e.g. unsupported_scope) and its next method; else invalid_params."""
    errors = getattr(exc, "errors", None)
    for error in errors(include_url=False, include_input=False) if callable(errors) else ():
        refusal = (error.get("ctx") or {}).get("error")
        if isinstance(refusal, ReasonError):
            return refusal.reason, refusal.next
    return "invalid_params", None
