import json
from pathlib import Path
from typing import Any

from bitwig_agent.protocol.base import timeout_ceiling, timeout_default, vocabulary
from bitwig_agent.protocol.clips import NEXT_ACTION_NAMES, bundle_clip_ops
from bitwig_agent.protocol.limits import bundle_limits
from bitwig_agent.protocol.refs import bundle_refs
from bitwig_agent.protocol.registry import TOOLS
from bitwig_agent.protocol.song import intent_schema


def export_bundle() -> dict[str, Any]:
    return {
        **vocabulary(),
        "limits": bundle_limits(),
        "refs": bundle_refs(),
        "clipOps": bundle_clip_ops(),
        "nextActions": list(NEXT_ACTION_NAMES),
        "songIntent": intent_schema(),
        "methods": {
            name: {
                "host": spec.host,
                "readOnly": spec.read_only,
                "projectWrite": spec.project_write,
                "requires": list(spec.requires),
                "inspect": spec.inspect,
                "defaultTimeoutMs": timeout_default(spec.host_model),
                "maxTimeoutMs": timeout_ceiling(spec.host_model),
                "description": spec.wire_description or spec.description,
                "inputSchema": spec.host_model.model_json_schema(),
            }
            for name, spec in TOOLS.items()
        },
    }


def write_bundle(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(export_bundle(), indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
