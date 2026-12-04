"""project.analyzeTree: read the project, render the tree's stems in one export job, measure them, compare each node
with the range of its reference level and return ranked, paged findings.

Order of one run: reads (tracks, clips, notes, devices, tempo; nothing written), the roles and drum categories
(`classify`), the plan (`plan`), one export.audio of the mix, every group and every track over the span plus a tail
margin (only the span is analysed, so a tail ends after the section), the measurements through audio.analyze (the one
measurement path, `audio_compare`) and the findings (`findings`). With calibrate the job renders once to warm up the
engine (the first render after project.open differs from every later one) and discards it, then twice more: the
second render is the noise floor of each source. Files and `tree.json` live in the run folder (`cache`).
"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bitwig_agent.analysis.sections import ConstantTempo, PiecewiseTempo
from bitwig_agent.analysis_tree import cache, classify, compare, findings, plan
from bitwig_agent.analysis_tree import reference as refs
from bitwig_agent.analysis_tree.audio_compare import _measure
from bitwig_agent.analysis_tree.compare import Measured
from bitwig_agent.analysis_tree.plan import Node
from bitwig_agent.analysis_tree.reference import Reference
from bitwig_agent.audio import pipewire
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Song

DEFAULT_MODES = ["loudness", "spectrum"]
FILE_TYPE = "flac"
BIT_DEPTH = 24


class Host:
    """The bridge client, counting what the run reads and renders."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.reads = 0
        self.renders = 0

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> Any:
        if method == "export.audio":
            self.renders += 1
        else:
            self.reads += 1
        return await self.client.call(method, params, timeout_ms)


def tempo_args(song: Song) -> dict[str, Any]:
    """The tempo the project reads, as audio.analyze takes it."""
    if isinstance(song.tempo, ConstantTempo):
        return {"bpm": song.tempo.bpm}
    if isinstance(song.tempo, PiecewiseTempo):
        return {"tempoChanges": [list(c) for c in song.tempo.changes]}
    raise bridge_error("invalid_params", "The project tempo was not observed; the beat grid needs it.")


def load_reference(args: dict[str, Any]) -> Reference | None:
    """The reference file, with the inline targets (ranges of the mix) over it."""
    try:
        loaded = refs.load(args["reference"]) if "reference" in args else None
        if "targets" in args:
            request = refs.from_targets(args["targets"], level=plan.MIX)
            if loaded is None:
                return request
            loaded.levels.setdefault(plan.MIX, {}).update(request.levels[plan.MIX])
        return loaded
    except (OSError, ValueError) as exc:
        raise bridge_error("invalid_params", f"reference: {exc}") from exc


async def render(
    host: Host, nodes: Sequence[Node], folder: Path, span: tuple[float, float], args: dict[str, Any], timeout_ms: int
) -> dict[str, Path]:
    """One export.audio job of every node's source; the file of each node id, read back by the export."""
    folder.mkdir()
    params = {
        "sources": [n.source for n in nodes],
        "directory": str(folder),
        "baseName": "stem",
        "start": span[0],
        "end": span[1],
        "fileType": FILE_TYPE,
        "bitDepth": BIT_DEPTH,
        "tap": args.get("tap", "post_fader"),
    }
    done = pipewire.require_success("export.audio", await host.call("export.audio", params, timeout_ms))
    by_source = {("master" if isinstance(f["source"], str) else f["source"]["id"]): f["file"] for f in done["files"]}
    return {n.id: Path(by_source["master" if n.ref is None else n.ref["id"]]) for n in nodes}


async def measure(
    files: dict[str, Path], modes: list[str], measuring: dict[str, Any], project: Path
) -> tuple[dict[str, Measured], int]:
    """Each file measured by audio.analyze, or taken from the metric cache; and how many came from it."""
    out, hits = {}, 0
    for node_id, path in files.items():
        key = cache.metric_key(cache.sha256(path), modes, measuring)
        found = cache.load_metric(project, key)
        hits += found is not None
        if found is None:
            found = await _measure(str(path), modes, measuring)
            cache.store_metric(project, key, found)
        out[node_id] = found
    return out, hits


def tree_rows(
    nodes: Sequence[Node],
    measured: dict[str, Measured],
    done: dict[str, Any],
    files: dict[str, Path],
    noise: dict[str, Any],
) -> list[dict[str, Any]]:
    children: dict[str, list[str]] = {}
    for n in nodes:
        if n.parent:
            children.setdefault(n.parent, []).append(n.id)
    rows = []
    for n in nodes:
        row: dict[str, Any] = {
            "id": n.id,
            "kind": n.kind,
            "label": n.label,
            "refs": {"track": n.ref} if n.ref else {"source": "master"},
            "parent": n.parent,
            "children": children.get(n.id, []),
            "level": n.level,
            "file": str(files[n.id]),
            "findings": len(done[n.id]["findings"]),
            "values": measured[n.id].values.get(None, {}),
        }
        if n.role is not None:
            row["role"] = {
                "role": n.role.role,
                "confidence": n.role.confidence,
                "source": n.role.source,
                "group": n.role.group,
            }
        if n.category is not None:
            row["category"] = {"category": n.category.category, "confidence": n.category.confidence}
        if n.id in noise:
            row["noise"] = noise[n.id]
        rows.append(row)
    return rows


async def analyze_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    started = time.monotonic()
    pipewire.load_analysis()  # the audio extra, before anything is rendered
    host = Host(client)
    modes = args.get("modes", DEFAULT_MODES)
    reference = load_reference(args)
    song = await acquire.from_host(host, timeout_ms, include_muted=True, inputs=frozenset({"devices"}))
    start = float(args.get("start", song.start))
    end = float(args.get("end", song.end))
    bar = song.meter.beat_of(2) - song.meter.beat_of(1)
    tail = float(args.get("tailBeats", bar))
    members = classify.members(song)
    role_of = {o["track"]["id"]: o["role"] for o in args.get("overrides", ()) if "role" in o}
    category_of = {o["track"]["id"]: o["category"] for o in args.get("overrides", ()) if "category" in o}
    roles = classify.classify(members, role_of)
    categories = classify.drum_categories(members, roles, category_of)
    only = frozenset(t["id"] for t in args["tracks"]) if "tracks" in args else None
    planned = plan.plan(song, roles, categories, start, end, only)

    measuring = {**tempo_args(song), "offsetBeats": start, "endBeat": end}
    status = await host.call("status", {}, timeout_ms)
    project = cache.project_dir(cache.root(args.get("cacheDir")), status.get("projectName") or "project")
    project.mkdir(parents=True, exist_ok=True)
    fingerprint = cache.fingerprint(song, start, end, tail, args.get("tap"), modes, measuring)
    run_id, run = cache.new_run(project, fingerprint)

    span = (start, end + tail)
    calibrate = bool(args.get("calibrate"))
    if calibrate:
        warm = await render(host, planned.nodes, run / "warmup", span, args, timeout_ms)
        shutil.rmtree(run / "warmup")  # discarded: the first render after project.open is its own regime
        del warm
    files = await render(host, planned.nodes, run / "render", span, args, timeout_ms)
    noise: dict[str, Any] = {}
    if calibrate:
        from bitwig_agent.analysis_tree import noise as floors  # noqa: PLC0415 - numpy is the optional audio extra

        again = await render(host, planned.nodes, run / "repeat", span, args, timeout_ms)
        noise = {n.id: floors.null_residual(str(files[n.id]), str(again[n.id])) for n in planned.nodes}
        shutil.rmtree(run / "repeat")

    measured, hits = await measure(files, modes, measuring, project)
    label = reference.source.label if reference is not None else "none"
    done = {n.id: findings.node_result(n, measured[n.id], reference, label) for n in planned.nodes}
    ranked = compare.rank([f for n in planned.nodes for f in done[n.id]["findings"]])
    shown, cut = findings.page(ranked, args.get("offset", 0), args.get("limit", compare.DEFAULT_LIMIT))

    rows = tree_rows(planned.nodes, measured, done, files, noise)
    tree_path = run / "tree.json"
    tree_path.write_text(
        json.dumps(
            {
                "runId": run_id,
                "fingerprint": fingerprint,
                "span": {"start": start, "end": end, "tailBeats": tail},
                "modes": modes,
                "reference": label,
                "units": next(iter(measured.values())).units,
                "nodes": rows,
            }
        ),
        encoding="utf-8",
    )
    listed, listed_cut = findings.page(
        [{k: v for k, v in r.items() if k != "values"} for r in rows],
        args.get("nodeOffset", 0),
        args.get("nodeLimit", 20),
    )
    cache.prune(project, run)
    seconds = song.tempo.seconds(span[1]) - song.tempo.seconds(span[0]) if song.tempo else 0.0
    unknown = list(song.source.get("unknown", ()))
    result: dict[str, Any] = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": run_id,
        "fingerprint": fingerprint,
        "span": {"start": start, "end": end, "tailBeats": tail},
        "summary": {
            "nodes": len(planned.nodes),
            "compared": sum(
                1 for n in planned.nodes if done[n.id]["summary"] != dict.fromkeys(done[n.id]["summary"], 0)
            ),
            "fields": findings.summary(done),
            "skipped": len(planned.skipped),
        },
        "cost": {
            "jobs": host.renders,
            "renderedSeconds": round(host.renders * seconds, 1),
            "wallSeconds": round(time.monotonic() - started, 1),
            "reads": host.reads,
            "cacheHits": hits,
            "writes": 0,
        },
        "findings": shown,
        "unknown": unknown,
        "skipped": list(planned.skipped),
        "tree": {"path": str(tree_path), "total": len(rows), "nodes": listed},
    }
    if cut:
        result["truncated"] = cut
    if listed_cut:
        result["tree"]["truncated"] = listed_cut
    if noise:
        result["noise"] = {k: v for k, v in noise.items()}
    return result
