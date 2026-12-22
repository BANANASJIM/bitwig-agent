from __future__ import annotations

import keyword
from pathlib import Path
from typing import Any

from bitwig_agent.protocol.registry import TOOLS

DEFAULT_OUT = Path(__file__).resolve().parents[1] / "frontends" / "_namespaces.pyi"

_PRIMITIVES = {
    "string": "str",
    "integer": "int",
    "number": "float",
    "boolean": "bool",
    "null": "None",
    "object": "Mapping[str, Any]",
}


def py_ident(name: str) -> str:
    return f"{name}_" if keyword.iskeyword(name) else name


def _class_name(prefix: str, *, async_mode: bool) -> str:
    camel = "".join(part[0].upper() + part[1:] for part in prefix.split("."))
    return f"_{'Async' if async_mode else 'Sync'}{camel}Namespace"


def _literal_expr(values: list[Any]) -> str | None:
    if not values:
        return None
    parts: list[str] = []
    has_none = False
    for value in values:
        if value is None:
            has_none = True
        elif isinstance(value, (str, int, bool)):
            parts.append(repr(value))
        else:
            return None
    out = [f"Literal[{', '.join(parts)}]"] if parts else []
    if has_none:
        out.append("None")
    return " | ".join(out) if out else None


def _ref_type(ref: str, defs: dict[str, Any], seen: frozenset[str]) -> str:
    name = ref.rsplit("/", 1)[-1]
    target = defs.get(name)
    if name in seen or not isinstance(target, dict):
        return "Any"
    if target.get("type") == "object" or "properties" in target:
        return "Mapping[str, Any]"
    return _schema_type(target, defs, seen | {name})


def _union_type(branches: list[Any], defs: dict[str, Any], seen: frozenset[str]) -> str:
    mapped = list(dict.fromkeys(_schema_type(branch, defs, seen) for branch in branches if isinstance(branch, dict)))
    if not mapped or "Any" in mapped:
        return "Any"
    return " | ".join(mapped)


def _schema_type(prop: dict[str, Any], defs: dict[str, Any], seen: frozenset[str] = frozenset()) -> str:
    if "const" in prop:
        return _literal_expr([prop["const"]]) or "Any"
    if isinstance(prop.get("enum"), list):
        literal = _literal_expr(prop["enum"])
        if literal is not None:
            return literal
    if "$ref" in prop:
        return _ref_type(str(prop["$ref"]), defs, seen)
    union = prop.get("anyOf") or prop.get("oneOf")
    if isinstance(union, list):
        return _union_type(union, defs, seen)
    kind = prop.get("type")
    if kind == "array":
        items = prop.get("items")
        inner = _schema_type(items, defs, seen) if isinstance(items, dict) else "Any"
        return f"Sequence[{inner}]"
    return _PRIMITIVES.get(str(kind), "Any")


def _method_lines(method: str, name: str, *, async_mode: bool) -> list[str]:
    schema = TOOLS[method].model.model_json_schema()
    defs = schema.get("$defs", {})
    props = sorted(schema.get("properties", {}).items(), key=lambda item: (item[0] == "timeoutMs", item[0]))
    prefix = "async def" if async_mode else "def"
    ident = py_ident(name)
    if not props:
        return [f"    {prefix} {ident}(self, _params: Mapping[str, Any] | None = None, /) -> dict[str, Any]: ..."]
    lines = [
        f"    {prefix} {ident}(",
        "        self,",
        "        _params: Mapping[str, Any] | None = None,",
        "        /,",
        "        *,",
        *(f"        {py_ident(key)}: {_schema_type(prop, defs)} = ...," for key, prop in props),
        "    ) -> dict[str, Any]: ...",
    ]
    return lines


def _namespace_tree() -> tuple[dict[str, list[str]], dict[str, list[tuple[str, str]]]]:
    sub_namespaces: dict[str, set[str]] = {"": set()}
    methods: dict[str, list[tuple[str, str]]] = {"": []}
    for method, spec in TOOLS.items():
        if not spec.expose:
            continue
        parts = method.split(".")
        for i in range(len(parts) - 1):
            parent = ".".join(parts[:i])
            child = ".".join(parts[: i + 1])
            sub_namespaces.setdefault(parent, set()).add(child)
            sub_namespaces.setdefault(child, set())
            methods.setdefault(child, [])
        parent = ".".join(parts[:-1])
        methods.setdefault(parent, []).append((parts[-1], method))
    ordered_subs = {k: sorted(v) for k, v in sub_namespaces.items()}
    ordered_methods = {k: sorted(v) for k, v in methods.items()}
    return ordered_subs, ordered_methods


def render_stubs() -> str:
    subs, methods = _namespace_tree()
    prefixes = sorted((p for p in subs if p), key=lambda p: (-p.count("."), p))
    lines = [
        "from __future__ import annotations",
        "",
        "from collections.abc import Mapping, Sequence",
        "from typing import Any, Literal",
    ]
    for async_mode in (False, True):
        for prefix in prefixes:
            lines.append("")
            lines.append(f"class {_class_name(prefix, async_mode=async_mode)}:")
            lines.extend(
                f"    {py_ident(child.rsplit('.', 1)[-1])}: {_class_name(child, async_mode=async_mode)}"
                for child in subs[prefix]
            )
            for verb, method in methods[prefix]:
                lines.extend(_method_lines(method, verb, async_mode=async_mode))
        root_name = "_AsyncNamespaces" if async_mode else "_SyncNamespaces"
        lines.append("")
        lines.append(f"class {root_name}:")
        lines.extend(f"    {py_ident(child)}: {_class_name(child, async_mode=async_mode)}" for child in subs[""])
        for verb, method in methods[""]:
            lines.extend(_method_lines(method, verb, async_mode=async_mode))
    return "\n".join(lines) + "\n"


def write_stubs(out: Path = DEFAULT_OUT) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_stubs(), encoding="utf-8")
    return out
