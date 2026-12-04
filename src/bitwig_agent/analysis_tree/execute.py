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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bitwig_agent.analysis.sections import ConstantTempo, PiecewiseTempo
from bitwig_agent.analysis_tree import cache, classify, compare, findings, plan
from bitwig_agent.analysis_tree import reference as refs
from bitwig_agent.analysis_tree.plan import Node
from bitwig_agent.analysis_tree.reference import Reference
from bitwig_agent.analysis_tree.taxonomy import Classified
from bitwig_agent.audio import pipewire
from bitwig_agent.errors import bridge_error
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Song
from bitwig_agent.protocol import TOOLS, validate_call
from bitwig_agent.song import view as song_view

DEFAULT_MODES = ["loudness", "spectrum"]
FILE_TYPE = "flac"
BIT_DEPTH = 24
TREE = "tree.json"
RESULT = "result.json"


class Host:
    """The bridge client, counting what the run reads and renders. Each call waits as long as the call allows: the
    request's timeoutMs is for the render, a read keeps its method's own ceiling."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.reads = 0
        self.renders = 0
        self.render_seconds = 0.0

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> Any:
        if method != "export.audio":
            self.reads += 1
            return await self.client.call(method, params, min(timeout_ms, TOOLS[method].max_timeout_ms))
        self.renders += 1
        began = time.monotonic()
        try:
            return await self.client.call(method, params, timeout_ms)
        finally:
            self.render_seconds += time.monotonic() - began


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


@dataclass(frozen=True)
class Job:
    """One render job of the tree: its nodes, the rendered span in beats (tail included), the tap and the wait."""

    nodes: Sequence[Node]
    span: tuple[float, float]
    tap: str
    timeout_ms: int


async def render(host: Host, job: Job, folder: Path) -> dict[str, Path]:
    """One export.audio job of every node's source; the file of each node id, read back by the export."""
    folder.mkdir()
    params = {
        "sources": [n.source for n in job.nodes],
        "directory": str(folder),
        "baseName": "stem",
        "start": job.span[0],
        "end": job.span[1],
        "fileType": FILE_TYPE,
        "bitDepth": BIT_DEPTH,
        "tap": job.tap,
    }
    done = pipewire.require_success("export.audio", await host.call("export.audio", params, job.timeout_ms))
    by_source = {("master" if isinstance(f["source"], str) else f["source"]["id"]): f["file"] for f in done["files"]}
    return {n.id: Path(by_source["master" if n.ref is None else n.ref["id"]]) for n in job.nodes}


async def render_all(host: Host, job: Job, run: Path, calibrate: bool) -> tuple[dict[str, Path], dict[str, Any]]:
    """The stems and, with calibrate, the noise of each: a warm-up render first (discarded), then the stems twice."""
    if calibrate:
        await render(host, job, run / "warmup")
        shutil.rmtree(run / "warmup")  # the first render after project.open is its own regime
    files = await render(host, job, run / "render")
    if not calibrate:
        return files, {}
    from bitwig_agent.analysis_tree import noise as floors  # noqa: PLC0415 - numpy is the optional audio extra

    again = await render(host, job, run / "repeat")
    floor = {n.id: floors.null_residual(str(files[n.id]), str(again[n.id])) for n in job.nodes}
    shutil.rmtree(run / "repeat")
    return files, floor


async def analyze_modes(path: str, modes: list[str], measuring: dict[str, Any]) -> dict[str, Any]:
    """The audio.analyze envelope of each mode (the one measurement path), unchanged."""
    results = {}
    for mode in modes:
        params, _ = validate_call("audio.analyze", {**measuring, "path": path, "mode": mode})
        results[mode] = await pipewire.analyze(params)
    return results


async def measure(
    files: dict[str, Path], modes: list[str], measuring: dict[str, Any], project: Path
) -> tuple[dict[str, dict[str, Any]], int]:
    """The envelopes of each file, measured or taken from the metric cache; and how many came from it."""
    out, hits = {}, 0
    for node_id, path in files.items():
        key = cache.metric_key(cache.sha256(path), modes, measuring)
        found = cache.load_metric(project, key)
        hits += found is not None
        if found is not None:
            found = {mode: {**envelope, "path": str(path)} for mode, envelope in found.items()}  # this run's file
        else:
            found = await analyze_modes(str(path), modes, measuring)
            cache.store_metric(project, key, found)
        out[node_id] = found
    return out, hits


def tree_rows(
    nodes: Sequence[Node],
    envelopes: dict[str, dict[str, Any]],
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
            "metrics": envelopes[n.id],
            "values": compare.measurements(envelopes[n.id]).values.get(None, {}),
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


def classified(song: Song, args: dict[str, Any]) -> tuple[dict[str, classify.Role], dict[str, Classified]]:
    members = classify.members(song)
    overrides = args.get("overrides", ())
    roles = classify.classify(members, {o["track"]["id"]: o["role"] for o in overrides if "role" in o})
    return roles, classify.drum_categories(
        members, roles, {o["track"]["id"]: o["category"] for o in overrides if "category" in o}
    )


def present(run: Path, args: dict[str, Any], stored: bool) -> dict[str, Any]:
    """A stored run (result.json and tree.json) as the call's result, its findings and nodes paged as asked."""
    result = json.loads((run / RESULT).read_text(encoding="utf-8"))
    rows = json.loads((run / TREE).read_text(encoding="utf-8"))["nodes"]
    shown, cut = findings.page(result.pop("ranked"), args.get("offset", 0), args.get("limit", compare.DEFAULT_LIMIT))
    listed, listed_cut = findings.page(
        [{k: v for k, v in r.items() if k not in ("values", "metrics")} for r in rows],
        args.get("nodeOffset", 0),
        args.get("nodeLimit", 20),
    )
    return {
        **result,
        "findings": shown,
        **({"truncated": cut} if cut else {}),
        "tree": {
            "path": str(run / TREE),
            "total": len(rows),
            "nodes": listed,
            **({"truncated": listed_cut} if listed_cut else {}),
        },
        **({"stored": True} if stored else {}),
    }


def stored_run(args: dict[str, Any]) -> dict[str, Any]:
    """The paged result of an earlier run: nothing is read from Bitwig or rendered again."""
    found = cache.find_run(cache.root(args.get("cacheDir")), args["run"])
    if found is None:
        raise bridge_error("invalid_params", f"No stored run {args['run']}; its folder was pruned or cacheDir differs.")
    return present(found, args, stored=True)


async def analyze_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if "run" in args:
        return stored_run(args)
    started = time.monotonic()
    pipewire.load_analysis()  # the audio extra, before anything is rendered
    host = Host(client)
    modes = args.get("modes", DEFAULT_MODES)
    reference = load_reference(args)
    song = await acquire.from_host(host, timeout_ms, include_muted=True, inputs=frozenset({"devices"}))
    start, end = float(args.get("start", song.start)), float(args.get("end", song.end))
    tail = float(args.get("tailBeats", song.meter.beat_of(2) - song.meter.beat_of(1)))
    roles, categories = classified(song, args)
    only = frozenset(t["id"] for t in args["tracks"]) if "tracks" in args else None
    planned = plan.plan(song, roles, categories, (start, end), only)

    measuring = {**tempo_args(song), "offsetBeats": start, "endBeat": end}
    name = (await host.call("status", {}, timeout_ms)).get("projectName") or "project"
    view_hash = (await song_view.handle(host, {}, timeout_ms))["source"]["viewHash"]
    project = cache.project_dir(cache.root(args.get("cacheDir")), name)
    project.mkdir(parents=True, exist_ok=True)
    fingerprint = cache.fingerprint(song, start, end, tail, args.get("tap"), modes, measuring)
    run_id, run = cache.new_run(project, fingerprint)
    job = Job(planned.nodes, (start, end + tail), args.get("tap", "post_fader"), timeout_ms)
    files, noise = await render_all(host, job, run, bool(args.get("calibrate")))

    envelopes, hits = await measure(files, modes, measuring, project)
    measured = {k: compare.measurements(v) for k, v in envelopes.items()}
    label = reference.source.label if reference is not None else "none"
    done = {n.id: findings.node_result(n, measured[n.id], reference, label) for n in planned.nodes}
    ranked = compare.rank([f for n in planned.nodes for f in done[n.id]["findings"]])
    rows = tree_rows(planned.nodes, envelopes, done, files, noise)
    span = {"start": start, "end": end, "tailBeats": tail}
    (run / TREE).write_text(
        json.dumps(
            {
                "runId": run_id,
                "fingerprint": fingerprint,
                "viewHash": view_hash,
                "span": span,
                "modes": modes,
                "reference": label,
                "nodes": rows,
            }
        ),
        encoding="utf-8",
    )
    assert song.tempo is not None  # tempo_args refused a project without one
    seconds = song.tempo.seconds(job.span[1]) - song.tempo.seconds(job.span[0])
    (run / RESULT).write_text(
        json.dumps(
            {
                "outcome": "applied",
                "verification": "file_readback",
                "runId": run_id,
                "fingerprint": fingerprint,
                "viewHash": view_hash,
                "span": span,
                "summary": {
                    "nodes": len(planned.nodes),
                    "compared": sum(1 for n in planned.nodes if sum(done[n.id]["summary"].values())),
                    "fields": findings.summary(done),
                    "skipped": len(planned.skipped),
                },
                "cost": {
                    "jobs": host.renders,
                    "renderedSeconds": round(host.renders * seconds, 1),
                    "renderWallSeconds": round(host.render_seconds, 1),
                    "wallSeconds": round(time.monotonic() - started, 1),
                    "reads": host.reads,
                    "cacheHits": hits,
                    "writes": 0,
                },
                "ranked": ranked,
                "unknown": list(song.source.get("unknown", ())),
                "skipped": list(planned.skipped),
                **({"noise": noise} if noise else {}),
            }
        ),
        encoding="utf-8",
    )
    cache.prune(project, run)
    return present(run, args, stored=False)
