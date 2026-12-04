"""Discovery data read from the method table; frontends only lay it out."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from bitwig_agent.client import package_version
from bitwig_agent.core import text_views
from bitwig_agent.protocol import (
    TOOLS,
    ToolSpec,
    unknown_arguments_message,
    unknown_method_message,
)
from bitwig_agent.protocol.annotations import READ, Annotations, resolve
from bitwig_agent.protocol.limits import DESCRIPTION_LIMIT
from bitwig_agent.protocol.topics import TOPICS


@dataclass(frozen=True)
class ToolView:
    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: Annotations


HELP_NAME = "help"
HELP_DESCRIPTION = (
    "Guidance beyond a tool's short description. Without topic: the topic names and every tool. "
    "topic=<topic> returns that guide; topic=<tool name> returns the tool's full description and an example."
)
HELP_SCHEMA = {
    "type": "object",
    "properties": {"topic": {"type": "string", "description": "A topic or a tool name; omit to list them."}},
    "additionalProperties": False,
}


def version() -> str:
    return package_version()


def _exposed() -> dict[str, ToolSpec]:
    return {name: spec for name, spec in TOOLS.items() if spec.expose}


def names() -> list[str]:
    return list(_exposed())


def exists(name: str) -> bool:
    return name in _exposed()


def read_only(name: str) -> bool:
    return TOOLS[name].read_only


def records(name: str) -> str | None:
    """The top-level array of objects a read returns, when it has one: the key row output prints."""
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
    if key:
        properties["fields"] = {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "description": f'Only these {key} record fields, in order; dotted paths reach nested fields: ["ref.name"].',
        }
    return properties


def index(prefix: str = "") -> dict[str, dict[str, Any]]:
    return {
        name: {"description": spec.description, "readOnly": spec.read_only}
        for name, spec in _exposed().items()
        if not prefix or name.startswith(prefix)
    }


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
    return {"method": name, **spec.describe(), "requires": list(spec.requires)}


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
    schema = TOOLS[name].model.model_json_schema()
    required = set(schema.get("required", ()))
    return [
        {
            "name": key,
            "type": type_label(prop),
            "required": key in required,
            "description": prop.get("description", ""),
        }
        for key, prop in sorted(schema["properties"].items(), key=lambda item: item[0] == "timeoutMs")
    ]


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


HELP_POINTER = " Full guide: help {name}."
ADVERTISED_EXAMPLE_LIMIT = DESCRIPTION_LIMIT // 2
_SENTENCE_END = re.compile(r"(?<!e\.g)(?<!i\.e)\.\s+(?=[A-Z])")


def _lead(name: str, text: str, budget: int) -> str:
    """The leading whole sentences of text that fit budget."""
    lead = ""
    start = 0
    for match in _SENTENCE_END.finditer(text):
        sentence = text[start : match.end()].strip()
        if len(lead) + len(sentence) + 1 > budget:
            break
        lead = f"{lead} {sentence}".strip()
        start = match.end()
    if not lead:
        raise ValueError(f"No whole sentence of {name} fits {budget} characters: give it a summary")
    return lead


def _example(spec: ToolSpec) -> str:
    """The first example as advertised: left out when it is a ref chain too long to leave room for the summary."""
    text = json.dumps(spec.examples[0], ensure_ascii=False) if spec.examples[0] else ""
    return f" Example arguments: {text}" if text and len(text) <= ADVERTISED_EXAMPLE_LIMIT else ""


def _advertised(name: str, spec: ToolSpec) -> str:
    """What the agent reads with the tool: the description, or its summary and a help pointer, then the example."""
    example = _example(spec)
    pointer = HELP_POINTER.format(name=name)
    hidden = pointer if spec.examples[0] and not example else ""  # help shows the example that is not advertised
    if len(spec.description) + len(hidden) + len(example) <= DESCRIPTION_LIMIT:
        return spec.description + hidden + example
    budget = DESCRIPTION_LIMIT - len(pointer) - len(example)
    lead = spec.summary or _lead(name, spec.description, budget)
    if len(lead) > budget:
        raise ValueError(f"The summary of {name} is {len(lead)} characters, over its {budget} budget")
    return lead + pointer + example


def _offered(name: str, schema: dict[str, Any]) -> dict[str, Any]:
    """The schema an MCP client sees: no timeoutMs (the client keeps the wait), format and fields when they apply."""
    properties = {k: v for k, v in schema["properties"].items() if k != "timeoutMs"}
    schema = {**schema, "properties": {**properties, **shaping_schema(name)}}
    if "required" in schema:
        schema["required"] = [key for key in schema["required"] if key != "timeoutMs"]
    return schema


def tools() -> list[ToolView]:
    """What an MCP client is offered: the exposed methods, the timeout left to the client, and help."""
    views = [
        ToolView(
            name,
            _advertised(name, spec),
            _offered(name, spec.model.model_json_schema()),
            resolve(name, spec.annotations),
        )
        for name, spec in _exposed().items()
    ]
    return [*views, ToolView(HELP_NAME, HELP_DESCRIPTION, HELP_SCHEMA, READ)]


def instructions() -> str:
    return f"{TOPICS['loop']} Call help for more: {', '.join(TOPICS)}, or any tool name. A Poly Grid bass that works: help recipes."


def help(topic: str | None = None) -> dict[str, Any]:
    if topic is None:
        return {"topics": list(TOPICS), "tools": names()}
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
        "example": spec.examples[0],
        "requires": list(spec.requires),
        "readOnly": spec.read_only,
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
    kinds: dict[str, Any] = {}
    for key, prop in TOOLS[name].model.model_json_schema()["properties"].items():
        members = [*prop.get("anyOf", ()), *prop.get("oneOf", ())]
        has_string = any(member.get("type") == "string" for member in members)
        kinds[key] = prop.get("type") or (StringUnion(members) if has_string else None)
    return kinds


def unknown_field_message(name: str, key: str) -> str:
    return unknown_arguments_message(name, [key])
