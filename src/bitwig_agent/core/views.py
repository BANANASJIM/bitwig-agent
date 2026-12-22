"""Discovery data read from the method table; frontends only lay it out."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from bitwig_agent.client import package_version
from bitwig_agent.core import text_views
from bitwig_agent.core.mcp_schema import compact_description, slim_schema
from bitwig_agent.protocol import (
    TOOLS,
    ToolSpec,
    unknown_arguments_message,
    unknown_method_message,
)
from bitwig_agent.protocol.annotations import EDIT, OPEN_WORLD_EDIT, READ, Annotations, resolve
from bitwig_agent.protocol.base import PROTOCOL
from bitwig_agent.protocol.topics import TOPICS


@dataclass(frozen=True)
class ToolView:
    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: Annotations


HELP_NAME = "help"
HELP_DESCRIPTION = (
    "Guidance that spans tools. Without topic: the topic names and every tool. "
    "topic=<topic> returns that guide; topic=<tool name> returns the tool's description, examples and fields."
)
HELP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"topic": {"type": "string", "description": "A topic or a tool name; omit to list them."}},
    "additionalProperties": False,
}

CALL_NAME = "call"
CALL_DESCRIPTION = (
    "Invoke any exposed Bitwig Agent method by name (dotted or underscore spelling). "
    'Call help() to list methods and help(topic="<method>") for full contract.'
)
CALL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "method": {"type": "string", "minLength": 1},
        "params": {"type": "object"},
    },
    "required": ["method"],
    "additionalProperties": False,
}

DEFAULT_PROFILE = "all"
PROFILES = ("all", "compact", "core", "mix", "grid")

_UNIVERSAL_METHODS = frozenset({"status", "context.get", "ack", "batch", "jobs.get"})

PROFILE_METHODS: dict[str, frozenset[str]] = {
    "compact": _UNIVERSAL_METHODS
    | frozenset(
        {
            "tracks.list",
            "tracks.set",
            "devices.list",
            "parameters.list",
            "parameters.set",
            "arranger.list",
            "clips.insert",
            "notes.get",
            "notes.set",
            "transport.get",
            "transport.set",
            "export.audio",
            "audio.analyze",
            "song.view",
            "project.read",
            "project.save",
            "project.saveAs",
            "meters.get",
        }
    ),
    "core": _UNIVERSAL_METHODS
    | frozenset(
        {
            "transport.get",
            "transport.set",
            "tracks.list",
            "tracks.get",
            "tracks.set",
            "tracks.sends.set",
            "tracks.select",
            "tracks.insert",
            "tracks.group",
            "tracks.ungroup",
            "tracks.delete",
            "tracks.duplicate",
            "tracks.routing.get",
            "tracks.routing.set",
            "tracks.bounce",
            "meters.get",
            "playback.check",
            "arranger.list",
            "arranger.time",
            "launcher.list",
            "launcher.stop",
            "launcher.returnToArrangement",
            "scenes.list",
            "scenes.insert",
            "scenes.set",
            "scenes.launch",
            "scenes.delete",
            "markers.list",
            "markers.insert",
            "markers.set",
            "markers.delete",
            "clips.get",
            "clips.insert",
            "clips.import",
            "clips.set",
            "clips.delete",
            "clips.copy",
            "clips.move",
            "clips.launch",
            "clips.transpose",
            "clips.quantize",
            "notes.get",
            "notes.set",
            "devices.list",
            "devices.get",
            "devices.set",
            "devices.catalog",
            "devices.insert",
            "devices.delete",
            "devices.move",
            "devices.replace",
            "devices.remote.get",
            "devices.sidechain.get",
            "devices.sidechain.set",
            "chains.list",
            "chains.set",
            "chains.insert",
            "parameters.list",
            "parameters.set",
            "modulators.list",
            "modulators.get",
            "modulators.insert",
            "modulators.delete",
            "modulators.map",
            "modulators.unmap",
            "automation.lanes.list",
            "automation.points.get",
            "automation.points.set",
            "presets.search",
            "project.read",
            "project.save",
            "project.saveAs",
            "project.open",
            "project.activateEngine",
            "project.analyze",
            "export.midi",
            "export.audio",
            "audio.analyze",
            "audio.compare",
            "song.view",
            "song.diff",
        }
    ),
    "mix": _UNIVERSAL_METHODS
    | frozenset(
        {
            "tracks.list",
            "tracks.get",
            "tracks.set",
            "tracks.sends.set",
            "tracks.insert",
            "tracks.group",
            "tracks.ungroup",
            "tracks.delete",
            "tracks.routing.get",
            "tracks.routing.set",
            "tracks.bounce",
            "meters.get",
            "playback.check",
            "devices.list",
            "devices.get",
            "devices.set",
            "devices.catalog",
            "devices.insert",
            "devices.delete",
            "devices.move",
            "devices.replace",
            "devices.remote.get",
            "devices.sidechain.get",
            "devices.sidechain.set",
            "chains.list",
            "chains.set",
            "chains.insert",
            "parameters.list",
            "parameters.set",
            "automation.lanes.list",
            "automation.points.get",
            "automation.points.set",
            "transport.get",
            "transport.set",
            "export.audio",
            "audio.route",
            "audio.capture",
            "audio.analyze",
            "audio.compare",
            "audio.exportReference",
            "audio.excerpt",
            "audio.ab",
            "project.read",
            "project.save",
            "project.saveAs",
            "project.activateEngine",
            "project.analyze",
            "project.analyzeTree",
            "song.view",
            "song.diff",
            "presets.search",
            "presets.audition",
        }
    ),
    "grid": _UNIVERSAL_METHODS
    | frozenset(
        {
            "tracks.list",
            "tracks.get",
            "tracks.set",
            "tracks.insert",
            "tracks.delete",
            "devices.list",
            "devices.get",
            "devices.set",
            "devices.catalog",
            "devices.insert",
            "devices.delete",
            "devices.replace",
            "devices.remote.get",
            "devices.remote.define",
            "devices.remote.delete",
            "chains.list",
            "chains.set",
            "chains.insert",
            "parameters.list",
            "parameters.set",
            "modulators.list",
            "modulators.describe",
            "modulators.get",
            "modulators.insert",
            "modulators.delete",
            "modulators.steps.set",
            "modulators.map",
            "modulators.unmap",
            "grid.describe",
            "grid.export",
            "grid.apply",
            "grid.probe",
            "grid.render",
            "audio.route",
            "audio.capture",
            "audio.analyze",
            "audio.compare",
            "transport.get",
            "transport.set",
            "project.read",
            "project.save",
            "project.saveAs",
            "project.activateEngine",
        }
    ),
}


def version() -> str:
    return package_version()


def protocol() -> str:
    return PROTOCOL


_snapshot: dict[str, ToolSpec] = {}
_exposed_cache: dict[str, ToolSpec] = {}
_raw_schemas: dict[str, dict[str, Any]] = {}
_offered_views: dict[str, ToolView] = {}
_tools_cache: dict[tuple[bool, bool, str], tuple[ToolView, ...]] = {}
_fields_cache: dict[str, tuple[dict[str, Any], ...]] = {}
_field_types_cache: dict[str, dict[str, Any]] = {}


def _sync_cache() -> None:
    if len(_snapshot) == len(TOOLS) and all(_snapshot.get(k) is v for k, v in TOOLS.items()):
        return
    _snapshot.clear()
    _snapshot.update(TOOLS)
    _exposed_cache.clear()
    _exposed_cache.update({name: spec for name, spec in TOOLS.items() if spec.expose})
    _raw_schemas.clear()
    _offered_views.clear()
    _tools_cache.clear()
    _fields_cache.clear()
    _field_types_cache.clear()


def _exposed() -> dict[str, ToolSpec]:
    _sync_cache()
    return _exposed_cache


def _raw_schema(name: str) -> dict[str, Any]:
    _sync_cache()
    schema = _raw_schemas.get(name)
    if schema is None:
        schema = TOOLS[name].model.model_json_schema()
        _raw_schemas[name] = schema
    return schema


def _tool_view(name: str, spec: ToolSpec) -> ToolView:
    cached = _offered_views.get(name)
    if cached is None:
        cached = ToolView(
            name,
            _advertised(name, spec),
            _offered(name, _raw_schema(name)),
            resolve(name, spec.annotations),
        )
        _offered_views[name] = cached
    return cached


def names() -> list[str]:
    return list(_exposed())


def tool_name(method: str) -> str:
    """The name an MCP client sees: `_` for `.`, so strict clients that reject dots list every tool."""
    return method.replace(".", "_")


def canonical(name: str) -> str:
    """The method a name stands for, accepting the MCP spelling (`tracks_list`) or the method's own."""
    if name in TOOLS:
        return name
    method = name.replace("_", ".")
    return method if method in TOOLS else name


def _check_tool_names() -> None:
    clashes = [name for name in TOOLS if "_" in name]
    if clashes:
        raise RuntimeError(f"method names with `_` would collide with MCP tool names: {', '.join(clashes)}")


def _check_profiles() -> None:
    exposed = _exposed()
    for profile, methods in PROFILE_METHODS.items():
        missing = sorted(methods - set(exposed))
        if missing:
            raise RuntimeError(f"MCP profile {profile!r} names unexposed or unknown methods: {', '.join(missing)}")


_check_tool_names()
_check_profiles()


def resolve_profile(profile: str) -> str:
    if profile not in PROFILES:
        raise ValueError(f"Unknown MCP profile: {profile!r}. Choose one of: {', '.join(PROFILES)}.")
    return profile


def exists(name: str) -> bool:
    return name in _exposed()


LOCAL_FILE_TOOLS = frozenset({"audio.excerpt", "audio.ab", "audio.exportReference", "grid.render"})


def read_only(name: str) -> bool:
    return TOOLS[name].read_only


def read_only_allowed(name: str, *, allow_local_files: bool = True) -> bool:
    if name in LOCAL_FILE_TOOLS:
        return allow_local_files
    return read_only(name)


def records(name: str) -> str | None:
    """The (dotted) path of the array of objects a read returns, when it has one: what row output prints."""
    return TOOLS[name].records


def text_views_of(name: str) -> tuple[str, ...]:
    """The named read-only text views a read declares (format=<view>)."""
    return TOOLS[name].views


JSON = "json"
RECORD_FORMATS = ("jsonl", "csv", "tsv")


def formats(name: str) -> tuple[str, ...]:
    """Every format a method's result takes: json, the record formats of a record list, its text views."""
    return (JSON, *(RECORD_FORMATS if records(name) else ()), *text_views_of(name))


def shapeable(name: str) -> bool:
    return formats(name) != (JSON,)


def takes_fields(name: str) -> bool:
    """Whether a `fields` projection applies: only a method with a record list has records to project."""
    return records(name) is not None


def shaping_schema(name: str) -> dict[str, Any]:
    """The JSON schema properties of format and fields for a method that takes them; {} otherwise."""
    if not shapeable(name):
        return {}
    key = records(name)
    described = [f"{view}: {text_views.summary(name, view)}" for view in text_views_of(name)]
    if key:
        described.insert(0, f"jsonl|csv|tsv: only the {key} records, as text")
    properties: dict[str, Any] = {
        "format": {
            "type": "string",
            "enum": list(formats(name)),
            "description": "json (default): the result object. " + ". ".join(described) + ".",
        }
    }
    if takes_fields(name):
        properties["fields"] = {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "description": f'Only these {key} record fields, in order; dotted paths reach nested fields: ["ref.name"].',
        }
    return properties


def effect(name: str) -> str:
    """How a call changes the project, as help labels it: read-only, writes, or state that leaves content alone."""
    hints = resolve(name, TOOLS[name].annotations)
    if hints.read_only:
        return "read-only"
    return "writes" if hints.destructive or not hints.idempotent else "changes state, not content"


def method(name: str) -> dict[str, Any]:
    if not exists(name):
        raise ValueError(unknown_method_message(name))
    spec = TOOLS[name]
    return {
        "method": name,
        **spec.describe(),
        "examples": _clone_json(list(spec.examples)),
        "requires": list(spec.requires),
    }


def type_label(prop: dict[str, Any]) -> str:
    """A short, human-readable type of one JSON schema property."""
    if "enum" in prop:
        return "|".join(str(value) for value in prop["enum"])
    if "$ref" in prop:
        return str(prop["$ref"]).rsplit("/", 1)[-1]
    for union in ("anyOf", "oneOf"):
        if union in prop:
            return " | ".join(dict.fromkeys(type_label(branch) for branch in prop[union]))
    if prop.get("type") == "array":
        return f"array<{type_label(prop.get('items', {}))}>"
    return str(prop.get("type", "any"))


def fields(name: str) -> list[dict[str, Any]]:
    """Top-level arguments of one method: name, type label, required, description."""
    _sync_cache()
    cached = _fields_cache.get(name)
    if cached is None:
        schema = _raw_schema(name)
        required = set(schema.get("required", ()))
        cached = tuple(
            {
                "name": key,
                "type": type_label(prop),
                "required": key in required,
                "description": prop.get("description", ""),
            }
            for key, prop in sorted(schema["properties"].items(), key=lambda item: item[0] == "timeoutMs")
        )
        _fields_cache[name] = cached
    return [dict(item) for item in cached]


def _members(label: str) -> list[str]:
    return [member.strip() for member in label.split(" | ")]


def is_ref_type(label: str) -> bool:
    """Whether a field type label names only refs (TrackRef, TrackDeviceRef | ChainDeviceRef, ...)."""
    return all(member.endswith("Ref") for member in _members(label))


def subject(name: str) -> str | None:
    """The one required field that is a single ref (what the method acts on); None when there is not exactly one."""
    refs = [f["name"] for f in fields(name) if f["required"] and is_ref_type(f["type"])]
    return refs[0] if len(refs) == 1 else None


ENUM_WIDTH = 24
KIND_WORD = re.compile(r"[A-Z][a-z]+")


def _placeholder(name: str) -> str:
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name).upper()


def _value_label(field: dict[str, Any]) -> str:
    """A short placeholder for one required field: the ref kind (CLIP), true|false, a short enum, else the field name."""
    label = field["type"]
    if label == "boolean":
        return "true|false"
    if "|" in label and not any(member.endswith("Ref") for member in _members(label)):
        short = len(label) <= ENUM_WIDTH and label.replace("|", "").isalnum()
        return label.replace(" | ", "|") if short else _placeholder(field["name"])
    inner = label[len("array<") : -1] if label.startswith("array<") else label
    kinds = list(
        dict.fromkeys(
            KIND_WORD.findall(member.removesuffix("Ref"))[-1].upper()
            for member in _members(inner)
            if member.endswith("Ref") and KIND_WORD.findall(member.removesuffix("Ref"))
        )
    )
    if kinds:
        text = "|".join([*kinds, *(["OBJECT"] if not all(m.endswith("Ref") for m in _members(inner)) else [])])
        return f"[{text}]" if inner != label else text
    return _placeholder(field["name"])


def usage(name: str) -> str:
    """One line for the method index: the command words and every required field, e.g. `clips launch --target=CLIP`."""
    required = [f for f in fields(name) if f["required"]]
    return " ".join([name.replace(".", " "), *(f"--{f['name']}={_value_label(f)}" for f in required)])


def _advertised(name: str, spec: ToolSpec) -> str:
    return compact_description(name, spec.description)


def _offered(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """The schema an MCP client sees: no timeoutMs (the client keeps the wait), format and fields when they apply."""
    properties = {k: v for k, v in schema["properties"].items() if k != "timeoutMs"}
    schema = {**schema, "properties": {**properties, **shaping_schema(name)}}
    if "required" in schema:
        schema["required"] = [key for key in schema["required"] if key != "timeoutMs"]
    return slim_schema(schema)


def _call_annotations(*, read_only: bool, allow_local_files: bool) -> Annotations:
    if not read_only:
        return OPEN_WORLD_EDIT
    return EDIT if allow_local_files else READ


def _clone_json(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _clone_json(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_clone_json(item) for item in value]
    return value


def _full_schema(name: str, schema: dict[str, Any], *, include_timeout: bool = True) -> dict[str, Any]:
    result: dict[str, Any] = _clone_json(schema)
    properties = result["properties"]
    if not include_timeout:
        properties.pop("timeoutMs", None)
    shaping = shaping_schema(name)
    if shaping:
        properties.update(_clone_json(shaping))
    if not include_timeout and "required" in result:
        result["required"] = [key for key in result["required"] if key != "timeoutMs"]
    return result


def tools(
    *,
    read_only: bool = False,
    allow_local_files: bool = True,
    profile: str = DEFAULT_PROFILE,
) -> list[ToolView]:
    selected = resolve_profile(profile)
    exposed = _exposed()
    cache_key = (read_only, allow_local_files, selected)
    cached = _tools_cache.get(cache_key)
    if cached is None:
        allowed = PROFILE_METHODS.get(selected)
        built = [
            _tool_view(name, spec)
            for name, spec in exposed.items()
            if (allowed is None or name in allowed)
            and (not read_only or read_only_allowed(name, allow_local_files=allow_local_files))
        ]
        if selected != DEFAULT_PROFILE:
            built.append(
                ToolView(
                    CALL_NAME,
                    CALL_DESCRIPTION,
                    CALL_SCHEMA,
                    _call_annotations(read_only=read_only, allow_local_files=allow_local_files),
                )
            )
        built.append(ToolView(HELP_NAME, HELP_DESCRIPTION, HELP_SCHEMA, READ))
        cached = tuple(built)
        _tools_cache[cache_key] = cached
    return [ToolView(view.name, view.description, _clone_json(view.input_schema), view.annotations) for view in cached]


def instructions() -> str:
    return f"{TOPICS['loop']} Call help for more: {', '.join(TOPICS)}, or any tool name. A Poly Grid bass that works: help recipes."


def help(topic: str | None = None, *, include_timeout: bool = True) -> dict[str, Any]:
    if topic is None:
        return {"topics": list(TOPICS), "tools": names()}
    topic = canonical(topic)
    if topic in TOPICS:
        return {"topic": topic, "text": TOPICS[topic]}
    if not exists(topic):
        raise ValueError(
            f"Unknown topic or tool: {topic}. Topics: {', '.join(TOPICS)}; call help without topic for all."
        )
    spec = TOOLS[topic]
    return {
        "tool": topic,
        "description": spec.description,
        "example": _clone_json(spec.examples[0]),
        "requires": list(spec.requires),
        "readOnly": spec.read_only,
        "inputSchema": _full_schema(topic, _raw_schema(topic), include_timeout=include_timeout),
    }


STRING_UNION = "string_union"


class StringUnion(str):
    """The kind of a union with a string member; scalars are the JSON types its other members take."""

    scalars: frozenset[str]

    def __new__(cls, members: list[dict[str, Any]]) -> StringUnion:
        kind = super().__new__(cls, STRING_UNION)
        kind.scalars = frozenset(m["type"] for m in members if m.get("type") in ("boolean", "integer", "number"))
        return kind

    def admits(self, value: Any) -> bool:
        """Whether a decoded JSON scalar is of a type this union takes (a number takes integers too)."""
        kind = {bool: "boolean", int: "integer", float: "number"}[type(value)]
        return kind in self.scalars or (kind == "integer" and "number" in self.scalars)


def field_types(name: str) -> dict[str, Any]:
    """Field name to its JSON schema type: a StringUnion for a union with a string member, None for other unions."""
    if not exists(name):
        raise ValueError(unknown_method_message(name))
    cached = _field_types_cache.get(name)
    if cached is None:
        kinds: dict[str, Any] = {}
        for key, prop in _raw_schema(name)["properties"].items():
            members = [*prop.get("anyOf", ()), *prop.get("oneOf", ())]
            has_string = any(member.get("type") == "string" for member in members)
            kinds[key] = prop.get("type") or (StringUnion(members) if has_string else None)
        _field_types_cache[name] = kinds
        cached = kinds
    return dict(cached)


def unknown_field_message(name: str, key: str) -> str:
    return unknown_arguments_message(name, [key])
