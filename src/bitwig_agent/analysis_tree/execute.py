"""project.analyzeTree: read the project, render the tree's stems in one export job, measure them, compare each node
with the range of its reference level and return ranked, paged findings.

Order of one run: reads (tracks, clips, notes, devices, tempo; nothing written), the roles and drum categories
(`classify`), the plan (`plan`), one export.audio of the mix, every group and every track over the span plus a tail
margin (only the span is analysed, so a tail ends after the section), the measurements through audio.analyze (the one
measurement path, `audio_compare`) and the findings (`findings`). With calibrate the job renders once to warm up the
engine (the first render after project.open differs from every later one) and discards it, then renders the stems
three times (A1, A2, A3): the three A/A pairs give each source its worst null residual and each measured field its
noise threshold, max(2 max|Ai - Aj|, resolution). With `since` the run compares each node's envelopes with those of an earlier run, field
by field, against that run's thresholds (or its own when it calibrates). Nothing is rendered twice for the earlier
side, but nothing of an earlier render is reused for this one: the fingerprint cannot see device parameters, so a
stem's render cannot be proved unchanged. Files and `tree.json` live in the run folder (`cache`).

A render still running when the call's budget is spent is a running handle `{job, runId, next}`, not a result: the run
folder keeps `pending.json` (`pending`: the arguments, the phase and job being waited on, the files of the renders
done), and `run=` follows that job (`Host.resumed`), goes on with the renders left and measures. The same project is
required (the fingerprint must match); a render dispatched without its job seen is never sent again.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import shutil
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bitwig_agent.analysis import paging
from bitwig_agent.analysis.sections import tempo_to_args
from bitwig_agent.analysis_tree import audio_compare, cache, classify, compare, findings, pending, plan, pool
from bitwig_agent.analysis_tree import reference as refs
from bitwig_agent.analysis_tree.pending import Pending
from bitwig_agent.analysis_tree.plan import Node
from bitwig_agent.analysis_tree.reference import Reference
from bitwig_agent.analysis_tree.taxonomy import Classified
from bitwig_agent.audio import checks, offline
from bitwig_agent.core import jobs
from bitwig_agent.core.fs import atomic_write_text
from bitwig_agent.errors import BridgeError, HostChanged, bridge_error, unknown_result
from bitwig_agent.project_analysis import acquire
from bitwig_agent.project_analysis.model import Song, beats, crop, marker_sections
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.audio import METER_MODES
from bitwig_agent.protocol.base import Outcome
from bitwig_agent.protocol.limits import LONG_TIMEOUT_MS, MIN_TIMEOUT_MS
from bitwig_agent.song import view as song_view

DEFAULT_MODES = ["loudness", "spectrum"]
MIN_BEATS_PER_BAR = 1.0
MAX_BEATS_PER_BAR = 32.0
FILE_TYPE = "flac"
BIT_DEPTH = 24
TREE = "tree.json"
RESULT = "result.json"
HEAVY = ("metrics", "thresholds", "sectionMetrics")


def finished_run(run: Path) -> bool:
    """A run folder of this analysis that completed: its result.json is the last file it writes."""
    return (run / RESULT).is_file()


def is_finished_run(args: Mapping[str, Any]) -> bool:
    run_id = args.get("run")
    if not isinstance(run_id, str):
        return False
    found = cache.find_run(cache.root(args.get("cacheDir")), run_id)
    return found is not None and finished_run(found)


def prune_default(args: dict[str, Any], project: Path, keep: Path) -> None:
    """Trim the default cache; a folder the caller named is never pruned."""
    if "cacheDir" not in args:
        cache.prune(project, keep, finished_run)


class Host:
    """The bridge client, counting what the run reads and renders. The request's timeoutMs is the wall budget of the
    whole call: each call waits as long as what is left allows, up to that method's own ceiling, and a render still
    running when it is spent (or acknowledged) ends the call as a running handle, which `run=` follows."""

    command = ""
    directory_key = "cacheDir"
    run_id = ""
    directory: str | None = None

    def __init__(self, client: Any, timeout_ms: int) -> None:
        self.client = client
        self.timeout_ms = timeout_ms
        self.until_ms = jobs.clock() * 1000 + timeout_ms
        self.reads = 0
        self.renders = 0
        self.render_seconds = 0.0
        self.budget_error: BridgeError | None = None

    def remaining_ms(self) -> int:
        return max(0, int(self.until_ms - jobs.clock() * 1000))

    def follow_with(self) -> str:
        return f"{self.command} run={self.run_id}" + (
            f" {self.directory_key}={self.directory}" if self.directory else ""
        )

    def unfinished(self, handle: dict[str, Any]) -> dict[str, Any]:
        """A render still running when the budget is spent: its handle with the run to follow it by."""
        job = handle["job"]["id"]
        why = (
            "was acknowledged" if handle["job"].get("acknowledged") else f"is still running after {self.timeout_ms} ms"
        )
        return {
            **handle,
            "runId": self.run_id,
            "message": f"The render ({job}) {why}; nothing was measured.",
            "next": self.follow_with(),
        }

    def dispatched(self, handle: dict[str, Any]) -> None:
        """Called with the render's first answer, before it is followed."""

    def lost(self, handle: dict[str, Any], exc: BridgeError) -> dict[str, Any]:
        """The result of a render whose job could not be followed after it was dispatched: it may still be running."""
        refusal = exc.error
        job = handle.get("job", {}).get("id", "the render")
        result = unknown_result(
            refusal["reason"],
            f"Following {job} ended {refusal['reason']} after the render was dispatched: {refusal['message']}",
            "Inspect status and the render's files; never resend the render.",
        )
        return {**result, "runId": self.run_id, "next": f"{result['next']} Then {self.follow_with()}."}

    async def settle(self, first: dict[str, Any]) -> dict[str, Any]:
        """A render's first answer followed to its end within what is left of the budget."""
        latest = first
        while jobs.is_running(latest):
            remaining = self.remaining_ms()
            if jobs.is_acknowledged(latest) or remaining < MIN_TIMEOUT_MS:
                raise HostChanged(self.unfinished(latest))
            try:
                latest = await self.client.call("jobs.get", {"id": first["job"]["id"]}, min(remaining, LONG_TIMEOUT_MS))
            except BridgeError as exc:
                raise HostChanged(self.lost(first, exc)) from exc
            if jobs.is_running(latest) and not jobs.is_acknowledged(latest):
                delay = min(jobs.POLL_SECONDS, self.until_ms / 1000 - jobs.clock())
                if delay <= 0:
                    raise HostChanged(self.unfinished(latest))
                await jobs.sleep(delay)
        return latest

    async def resumed(self, job: dict[str, Any]) -> dict[str, Any]:
        """The render of a stored run, found by its job and followed; it is never sent again."""
        began = time.monotonic()
        try:
            # An acknowledgement ended the previous wait. An explicit resume can poll again.
            return await self.settle({"job": {k: v for k, v in job.items() if k != "acknowledged"}})
        finally:
            self.render_seconds += time.monotonic() - began

    async def call(self, method: str, params: dict[str, Any], timeout_ms: int) -> Any:
        timeout_ms = min(TOOLS[method].bound(timeout_ms), self.remaining_ms())
        if timeout_ms < MIN_TIMEOUT_MS:
            err = bridge_error(
                "deadline",
                f"Too little time remains to start {method}.",
                self.follow_with() if self.run_id else "Increase timeoutMs.",
            )
            self.budget_error = err
            raise err
        if method != "export.audio":
            self.reads += 1
            return await self.client.call(method, params, timeout_ms)
        self.renders += 1
        began = time.monotonic()
        try:
            first = await self.client.call(method, params, timeout_ms)
            self.dispatched(first)
            return await self.settle(first)
        finally:
            self.render_seconds += time.monotonic() - began


class TreeHost(Host):
    """The host of a tree run: the job of a render still running is written to pending.json the moment the export
    answers, before it is followed."""

    command = "project.analyzeTree"
    state: Pending | None = None

    def dispatched(self, handle: dict[str, Any]) -> None:
        if self.state is not None and jobs.is_running(handle):
            self.state.running(handle["job"])


def tempo_args(song: Song) -> dict[str, Any]:
    """The tempo the project reads, as audio.analyze takes it."""
    if song.tempo is None:
        raise bridge_error("invalid_params", "The project tempo was not observed; the beat grid needs it.")
    return tempo_to_args(song.tempo)


def load_reference(args: dict[str, Any]) -> Reference | None:
    """The reference file, with the inline targets (ranges of the mix) over it."""
    try:
        return refs.from_request(args, level=plan.MIX)
    except (OSError, ValueError) as exc:
        raise bridge_error("invalid_params", f"reference: {exc}") from exc


@dataclass(frozen=True)
class Job:
    """One render job of the tree: its nodes, the rendered span in beats (tail included), the tap and the wait."""

    nodes: Sequence[Node]
    span: tuple[float, float]
    tap: str
    timeout_ms: int


def export_params(sources: Sequence[Any], folder: Path, start: float, end: float, tap: str) -> dict[str, Any]:
    """The one export.audio request of a run: FLAC 24-bit stems of the sources over the span, in this order."""
    return {
        "sources": list(sources),
        "directory": str(folder),
        "baseName": "stem",
        "start": start,
        "end": end,
        "fileType": FILE_TYPE,
        "bitDepth": BIT_DEPTH,
        "tap": tap,
    }


def files_by_source(done: dict[str, Any]) -> dict[str, Path]:
    """The file of each source an export.audio result reports: master, or the id of the track."""
    return {("master" if isinstance(f["source"], str) else f["source"]["id"]): Path(f["file"]) for f in done["files"]}


def stems_of(done: dict[str, Any], job: Job) -> dict[str, str]:
    """The file of each node id of an export.audio result, read back by the export."""
    by_source = files_by_source(done)
    return {n.id: str(by_source["master" if n.ref is None else n.ref["id"]]) for n in job.nodes}


async def render(host: Host, job: Job, folder: Path, phase: str, held: Pending) -> dict[str, str]:
    """One export.audio job of every node's source, the file of each node id. A phase a stored run began is followed
    by its job and never sent again; one begun without its job seen is unknown."""
    if held.data["phase"] == phase:
        if held.data["job"] is None:
            raise HostChanged(
                unknown_result(
                    "not_observed",
                    f"The {phase} render was dispatched and its job was never seen; Bitwig may be rendering it.",
                    "Inspect status and the render's files; never resend the render.",
                    runId=held.run_id,
                )
            )
        done = await host.resumed(held.data["job"])
    else:
        folder.mkdir(exist_ok=True)
        held.begin(phase)
        params = export_params([n.source for n in job.nodes], folder, job.span[0], job.span[1], job.tap)
        try:
            done = await host.call("export.audio", params, job.timeout_ms)
        except BridgeError:
            held.abort()
            raise
        if done.get("outcome") == Outcome.NOT_APPLIED:
            held.abort()
    files = stems_of(checks.require_success("export.audio", done), job)
    held.finish(phase, files)
    return files


async def render_all(
    host: Host, job: Job, run: Path, held: Pending, calibrate: bool
) -> tuple[dict[str, Path], list[dict[str, Path]]]:
    """The stems and, with calibrate, two repeat renders of them: a warm-up render first (discarded), then the stems
    three times. The repeats' folders (repeat1, repeat2) are the caller's to remove once they are measured. A phase the
    stored run already finished is not rendered again."""
    try:
        for phase in pending.phases(calibrate):
            if phase not in held.files:
                await render(host, job, run / phase, phase, held)
            if phase == pending.WARMUP:
                shutil.rmtree(run / phase, ignore_errors=True)
            held.carry(host.renders, host.render_seconds)
    finally:
        held.carry(host.renders, host.render_seconds)
    paths = {phase: {k: Path(v) for k, v in files.items()} for phase, files in held.files.items()}
    return paths[pending.STEMS], [paths[pending.repeat(i)] for i in range(1, pending.REPEATS + 1)] if calibrate else []


def analyze_modes(path: str, modes: list[str], requests: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """The audio.analyze envelope of each request with its own arguments, as a pool worker measures one file; a request
    is named by its mode, or by `mode:label` where one mode is asked twice."""
    if not modes:
        return {}
    source = offline.load_source_sync(path)
    return {
        mode: offline.analyze_source_sync(
            source,
            audio_compare.analyze_params({**requests[mode], "path": path, "mode": mode.partition(":")[0]}),
        )
        for mode in modes
    }


async def measure_stems(
    stems: Mapping[str, tuple[Path, Mapping[str, Mapping[str, Any]]]], project: Path
) -> tuple[dict[str, dict[str, Any]], int]:
    """The envelopes of each file with the arguments of each of its modes, from the metric cache or a pool worker, and
    how many came from the cache."""
    unique_paths = list(dict.fromkeys(path for path, _ in stems.values()))
    hashes = await asyncio.gather(*(asyncio.to_thread(cache.sha256, path) for path in unique_paths))
    digests = dict(zip(unique_paths, hashes, strict=True))
    out: dict[str, dict[str, Any]] = {}
    keys, tasks = {}, {}
    for node_id, (path, requests) in stems.items():
        modes = list(requests)
        key = cache.metric_key(digests[path], modes, requests)
        found = cache.load_metric(project, key)
        if found is not None:
            out[node_id] = {mode: {**envelope, "path": str(path)} for mode, envelope in found.items()}
        else:
            keys[node_id], tasks[node_id] = key, (str(path), modes, requests)
    async with contextlib.aclosing(pool.completed(analyze_modes, tasks)) as finished:
        async for node_id, found in finished:
            cache.store_metric(project, keys[node_id], found)
            out[node_id] = found
    return {node_id: out[node_id] for node_id in stems}, len(stems) - len(tasks)


def _requests(modes: list[str], measuring: dict[str, Any]) -> dict[str, dict[str, Any]]:
    without_meter = {k: v for k, v in measuring.items() if k != "beatsPerBar"}
    return {mode: measuring if mode in METER_MODES else without_meter for mode in modes}


async def measure(
    files: dict[str, Path], modes: list[str], measuring: dict[str, Any], project: Path
) -> tuple[dict[str, dict[str, Any]], int]:
    requests = _requests(modes, measuring)
    return await measure_stems({node_id: (path, requests) for node_id, path in files.items()}, project)


async def measure_all(
    files: dict[str, Path],
    modes: list[str],
    measuring: dict[str, Any],
    section_measuring: dict[str, Any] | None,
    project: Path,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], int]:
    if section_measuring is None:
        envelopes, hits = await measure(files, modes, measuring, project)
        return envelopes, {}, hits
    requests = {
        **_requests(modes, measuring),
        **{f"{mode}:sections": args for mode, args in _requests(modes, section_measuring).items()},
    }
    combined, hits = await measure_stems({node_id: (path, requests) for node_id, path in files.items()}, project)
    whole = {node_id: {mode: env[mode] for mode in modes} for node_id, env in combined.items()}
    sectioned = {node_id: {mode: env[f"{mode}:sections"] for mode in modes} for node_id, env in combined.items()}
    return whole, sectioned, hits


def calibration(
    files: dict[str, Path],
    again: list[dict[str, Path]],
    measured: dict[str, compare.Measured],
    repeated: list[dict[str, compare.Measured]],
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, float]]]:
    """What the renders of the same state say of each node: the null residual {exact, nullDb, residualDb} of its
    worst pair and its noise threshold per measured field, over all pairs."""
    from bitwig_agent.analysis_tree import noise as floors  # noqa: PLC0415 - numpy is the optional audio extra

    return (
        {n: floors.worst_null_residual([str(files[n]), *(str(a[n]) for a in again)]) for n in files},
        {n: compare.noise_floors([measured[n], *(r[n] for r in repeated)]) for n in files},
    )


def load_since(args: dict[str, Any]) -> dict[str, Any]:
    """tree.json of the run `since` names, and the arguments it fixes (span, modes, tap) filled in where the call
    gave none; a call that gives another is refused: two spans are not comparable."""
    found = cache.find_run(cache.root(args.get("cacheDir")), args["since"])
    if found is None:
        raise bridge_error(
            "invalid_params", f"No stored run {args['since']}; its folder was pruned or cacheDir differs."
        )
    if not finished_run(found) or not (found / TREE).is_file():
        cache_dir = args.get("cacheDir")
        follow = f"project.analyzeTree run={args['since']}" + (f" cacheDir={cache_dir}" if cache_dir else "")
        raise bridge_error(
            "invalid_params",
            f"Run {args['since']} has not finished yet; finish it before comparing with since.",
            follow,
        )
    tree: dict[str, Any] = json.loads((found / TREE).read_text(encoding="utf-8"))
    return tree


def inherit(args: dict[str, Any], before: dict[str, Any]) -> dict[str, Any]:
    fixed = {
        "start": before["span"]["start"],
        "end": before["span"]["end"],
        "modes": before["modes"],
        "tap": before["tap"],
        "tailBeats": before["span"]["tailBeats"],
        "prerollBeats": before["span"].get("prerollBeats", 0.0),
        "includeReturns": before.get("includeReturns", False),
    }
    for key, value in fixed.items():
        if key in args and (sorted(args[key]) if key == "modes" else args[key]) != (
            sorted(value) if key == "modes" else value
        ):
            raise bridge_error(
                "invalid_params", f"since: run {args['since']} measured {key} {value}; {args[key]} is not comparable."
            )
    merged = {**fixed, **args}
    if unmeasured := [name for name in merged.get("targets", ()) if name.split(".")[0] not in merged["modes"]]:
        raise bridge_error(
            "invalid_params", f"targets {unmeasured} are not fields of the measured modes {merged['modes']}"
        )
    return merged


def since_runs(
    earlier: dict[str, Any] | None, stems: Stems, nodes: Sequence[Node]
) -> tuple[dict[str, compare.Runs], dict[str, bool]]:
    """For each node of both runs: its earlier measurements and the noise floors its change is judged by (this run's
    own calibration, else the earlier run's), and whether the renders those floors come from were identical."""
    if earlier is None:
        return {}, {}
    rows = {r["identity"]: r for r in earlier["nodes"] if "identity" in r}  # by track identity, never by display id
    match = {n.id: rows[n.identity] for n in nodes if n.identity in rows}
    runs = {
        n: compare.Runs(compare.measurements(row["metrics"]), floors=stems.thresholds.get(n, row.get("thresholds")))
        for n, row in match.items()
    }
    exact = {n: (stems.noise.get(n) or match[n].get("noise") or {}).get("exact", False) for n in runs}
    return runs, exact


def comparison(
    earlier: dict[str, Any], view_hash: str, nodes: Sequence[Node], sinces: dict[str, compare.Runs], calibrated: bool
) -> dict[str, Any]:
    """Where the noise came from, whether the project data song.view reads changed, and which nodes both runs have."""
    there = {r["identity"] for r in earlier["nodes"] if "identity" in r}
    here = {n.identity for n in nodes}
    return {
        "since": earlier["runId"],
        "viewHash": {"before": earlier["viewHash"], "after": view_hash, "equal": earlier["viewHash"] == view_hash},
        "noise": "calibrate"
        if calibrated
        else "since"
        if any(r.floors is not None for r in sinces.values())
        else "none",
        "nodes": {
            "compared": len(sinces),
            "onlyBefore": [r["id"] for r in earlier["nodes"] if r.get("identity") not in here],
            "onlyAfter": [n.id for n in nodes if n.identity not in there],
        },
    }


@dataclass(frozen=True)
class Stems:
    files: dict[str, Path]
    envelopes: dict[str, dict[str, Any]]
    noise: dict[str, dict[str, Any]]
    thresholds: dict[str, dict[str, float]]
    section_envelopes: dict[str, dict[str, Any]] | None = None
    section_values: dict[str, dict[str, compare.Values]] | None = None


def tree_rows(
    nodes: Sequence[Node],
    stems: Stems,
    done: dict[str, Any],
    moved: dict[str, list[dict[str, Any]]],
    sections: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    children: dict[str, list[str]] = {}
    for n in nodes:
        if n.parent:
            children.setdefault(n.parent, []).append(n.id)
    rows = []
    for n in nodes:
        row: dict[str, Any] = {
            "id": n.id,
            "identity": n.identity,
            "kind": n.kind,
            "label": n.label,
            "refs": {"track": n.ref} if n.ref else {"source": "master"},
            "parent": n.parent,
            "children": children.get(n.id, []),
            "level": n.level,
            "file": str(stems.files[n.id]),
            "findings": len(done[n.id]["findings"]),
            "metrics": stems.envelopes[n.id],
            "values": compare.measurements(stems.envelopes[n.id]).values.get(None, {}),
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
        if n.id in stems.noise:
            row["noise"] = stems.noise[n.id]
            row["thresholds"] = stems.thresholds[n.id]
        if "quiet" in done[n.id]:
            node_compare: dict[str, Any] = {"quiet": done[n.id]["quiet"], "changed": len(moved[n.id])}
            if raw_deltas := done[n.id].get("rawDeltas"):
                node_compare["rawChanges"] = {d["field"]: d["delta"] for d in raw_deltas}
            row["compare"] = node_compare
        if sections is not None and stems.section_values is not None:
            by_sec = stems.section_values.get(n.id, {})
            row["sections"] = {
                str(s["name"]): {"startBeat": s["start"], "endBeat": s["end"], "values": by_sec.get(str(s["name"]), {})}
                for s in sections
            }
        if stems.section_envelopes is not None and n.id in stems.section_envelopes:
            row["sectionMetrics"] = stems.section_envelopes[n.id]
        rows.append(row)
    return rows


def classified(
    song: Song, args: dict[str, Any], *, include_returns: bool = False
) -> tuple[dict[str, classify.Role], dict[str, Classified]]:
    members = classify.members(song, include_returns=include_returns)
    overrides = args.get("overrides", ())
    roles = classify.classify(members, {o["track"]["id"]: o["role"] for o in overrides if "role" in o})
    return roles, classify.drum_categories(
        members, roles, {o["track"]["id"]: o["category"] for o in overrides if "category" in o}
    )


MAX_SECTION_NAME = 64
MAX_TREE_SECTIONS = 128


def _unique_section_name(raw: Any, index: int, used: set[str]) -> str:
    base = str(raw).strip() or f"section-{index}"
    name = base[:MAX_SECTION_NAME]
    count = 1
    while name in used:
        count += 1
        suffix = f"#{count}"
        name = f"{base[: MAX_SECTION_NAME - len(suffix)]}{suffix}"
    used.add(name)
    return name


def resolve_sections(song: Song, start: float, end: float, spec: Any) -> list[dict[str, Any]] | None:
    if spec is None:
        return None
    if spec == "markers":
        used: set[str] = set()
        resolved = []
        for idx, sec in enumerate(marker_sections(crop(song, start, end)), 1):
            sec_start, sec_end = beats(sec)
            resolved.append({"name": _unique_section_name(sec.name, idx, used), "start": sec_start, "end": sec_end})
        if len(resolved) > MAX_TREE_SECTIONS:
            raise bridge_error(
                "invalid_params",
                f'sections="markers" resolved {len(resolved)} sections; at most {MAX_TREE_SECTIONS} are supported.',
            )
        return resolved
    resolved = []
    for item in spec:
        sec_start, sec_end = float(item["start"]), float(item["end"])
        if sec_start < start or sec_end > end:
            raise bridge_error(
                "invalid_params",
                f"section {item['name']!r} ({sec_start:g}..{sec_end:g}) lies outside start..end ({start:g}..{end:g}).",
            )
        resolved.append({"name": str(item["name"]), "start": sec_start, "end": sec_end})
    return resolved


def present_data(
    run: Path,
    result_doc: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    args: Mapping[str, Any],
    stored: bool,
) -> dict[str, Any]:
    result = {k: v for k, v in result_doc.items() if k != "ranked"}
    shown, cut = paging.page(result_doc["ranked"], args.get("offset", 0), args.get("limit", compare.DEFAULT_LIMIT))
    if "compare" in result:
        comp = result["compare"]
        changes, changes_cut = paging.page(
            comp["changes"], args.get("offset", 0), args.get("limit", compare.DEFAULT_LIMIT)
        )
        paged_comp = {
            **{k: v for k, v in comp.items() if k not in {"changes", "rawChanges"}},
            "changes": changes,
            **({"truncated": changes_cut} if changes_cut else {}),
        }
        if "rawChanges" in comp:
            raw_page, raw_cut = paging.page(
                comp["rawChanges"], args.get("offset", 0), args.get("limit", compare.DEFAULT_LIMIT)
            )
            paged_comp["rawChanges"] = raw_page
            if raw_cut:
                paged_comp["rawChangesTruncated"] = raw_cut
        result["compare"] = paged_comp
    listed, listed_cut = paging.page(
        [{k: v for k, v in r.items() if k not in HEAVY} for r in rows],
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


def present(run: Path, args: dict[str, Any], stored: bool) -> dict[str, Any]:
    """A stored run (result.json and tree.json) as the call's result, its findings and nodes paged as asked."""
    result = json.loads((run / RESULT).read_text(encoding="utf-8"))
    rows = json.loads((run / TREE).read_text(encoding="utf-8"))["nodes"]
    return present_data(run, result, rows, args, stored)


def find(args: dict[str, Any]) -> Path:
    found = cache.find_run(cache.root(args.get("cacheDir")), args["run"])
    if found is None:
        raise bridge_error("invalid_params", f"No stored run {args['run']}; its folder was pruned or cacheDir differs.")
    return found


async def open_run(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """The paged result of an earlier run: nothing is read from Bitwig or rendered again. A run that never finished its
    renders is followed instead: its job is read, and what is left of the run is done without sending a render again."""
    found = find(args)
    if (found / RESULT).is_file():
        return present(found, args, stored=True)
    with cache.exclusive(found, f"project.analyzeTree run={args['run']}"):
        if (found / RESULT).is_file():
            return present(found, args, stored=True)
        held = Pending.load(found)
        if held is None:
            raise bridge_error("invalid_params", f"Run {args['run']} has no result and no render to follow.")
        await asyncio.to_thread(offline.load_analysis)
        paging_args = {k: v for k, v in args.items() if k != "run"}
        return await analyze(client, {**held.data["args"], **paging_args}, timeout_ms, held)


async def analyze_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if "run" in args:
        return await open_run(client, args, timeout_ms)
    await asyncio.to_thread(offline.load_analysis)
    return await analyze(client, args, timeout_ms, None)


async def analyze(client: Any, args: dict[str, Any], timeout_ms: int, held: Pending | None) -> dict[str, Any]:
    started = time.monotonic()
    asked = args
    earlier = load_since(args) if "since" in args else None
    if earlier is not None:
        args = inherit(args, earlier)
    host = TreeHost(client, timeout_ms)
    if held is not None:
        host.run_id, host.directory, host.state = held.run_id, args.get("cacheDir"), held
    modes = args.get("modes", DEFAULT_MODES)
    reference = load_reference(args)
    song = await acquire.from_host(host, timeout_ms, include_muted=True, inputs=frozenset({"devices"}))
    if host.budget_error is not None:
        raise host.budget_error
    start, end = float(args.get("start", song.start)), float(args.get("end", song.end))
    beats_per_bar = song.meter.beat_of(2) - song.meter.beat_of(1)
    tail = float(args.get("tailBeats", beats_per_bar))
    preroll = float(args.get("prerollBeats", 0.0))
    render_start = max(0.0, start - preroll)
    include_returns = bool(args.get("includeReturns", False))
    resolved_sections = resolve_sections(song, start, end, args.get("sections"))
    roles, categories = classified(song, args, include_returns=include_returns)
    only = frozenset(t["id"] for t in args["tracks"]) if "tracks" in args else None
    planned = plan.plan(song, roles, categories, (start, end), only)

    measuring = {
        **tempo_args(song),
        **({"beatsPerBar": beats_per_bar} if MIN_BEATS_PER_BAR <= beats_per_bar <= MAX_BEATS_PER_BAR else {}),
        "offsetBeats": render_start,
        **({"startBeat": start} if render_start < start else {}),
        "endBeat": end,
    }
    name = None if held else (await host.call("status", {}, timeout_ms)).get("projectName") or "project"
    view_hash = await song_view.view_hash_for(song, host, timeout_ms)
    if host.budget_error is not None:
        raise host.budget_error
    fingerprint = cache.fingerprint(
        song, start, end, tail, preroll, args.get("tap"), modes, measuring, include_returns, resolved_sections
    )
    if held is None:
        project = cache.project_dir(cache.root(args.get("cacheDir")), name or "project")
        project.mkdir(parents=True, exist_ok=True)
        run_id, run = cache.new_run(project, fingerprint)
        held = Pending.create(run, run_id, asked, fingerprint)
    else:
        project, run, run_id = held.run.parent, held.run, held.run_id
        if held.data["fingerprint"] != fingerprint:
            raise bridge_error(
                "target_changed",
                f"The project changed after the render of run {run_id} was dispatched, so its stems no longer match the "
                "tree read now; nothing was measured.",
                "Call project.analyzeTree again; a new run renders again.",
            )
        host.renders, host.render_seconds = held.data["cost"]["renders"], held.data["cost"]["seconds"]
    host.run_id, host.directory, host.state = run_id, args.get("cacheDir"), held
    job = Job(planned.nodes, (render_start, end + tail), args.get("tap", "post_fader"), timeout_ms)
    files, again = await render_all(host, job, run, held, bool(args.get("calibrate")))
    seen = Seen(
        args,
        earlier,
        reference,
        song,
        planned,
        measuring,
        view_hash,
        fingerprint,
        (start, end, tail, preroll),
        held,
        include_returns,
        resolved_sections,
    )
    return await report(host, seen, job, (files, again), started)


@dataclass(frozen=True)
class Seen:
    args: dict[str, Any]
    earlier: dict[str, Any] | None
    reference: Reference | None
    song: Song
    planned: plan.Plan
    measuring: dict[str, Any]
    view_hash: str
    fingerprint: str
    span: tuple[float, float, float, float]
    held: Pending
    include_returns: bool = False
    sections: list[dict[str, Any]] | None = None


def boundary_warnings(song: Song, planned: plan.Plan, start: float, preroll: float) -> list[str]:
    if preroll > 0:
        return []
    crossing = plan.crossing_tracks(song, planned, start)
    if not crossing:
        return []
    return [
        f"Notes or clips start before beat {start:g} and overlap the span on {', '.join(crossing)}; "
        "pass prerollBeats so they ring into the measured span."
    ]


async def report(
    host: Host,
    seen: Seen,
    job: Job,
    renders: tuple[dict[str, Path], list[dict[str, Path]]],
    started: float,
) -> dict[str, Any]:
    args, earlier, reference, song, planned = seen.args, seen.earlier, seen.reference, seen.song, seen.planned
    measuring, view_hash, fingerprint = seen.measuring, seen.view_hash, seen.fingerprint
    held = seen.held
    run, run_id, project = held.run, held.run_id, held.run.parent
    files, again = renders
    modes = args.get("modes", DEFAULT_MODES)
    start, end, tail, preroll = seen.span
    section_measuring = (
        None
        if seen.sections is None
        else {
            **{k: v for k, v in measuring.items() if k not in ("startBeat", "endBeat")},
            "sections": [{"name": s["name"], "startBeat": s["start"], "endBeat": s["end"]} for s in seen.sections],
        }
    )
    envelopes, section_envelopes, hits = await measure_all(files, modes, measuring, section_measuring, project)
    measured = {k: compare.measurements(v) for k, v in envelopes.items()}
    section_values = (
        {
            node_id: {k: v for k, v in compare.measurements(env).values.items() if k is not None}
            for node_id, env in section_envelopes.items()
        }
        if section_envelopes
        else None
    )
    contrast = (
        compare.section_contrast(seen.sections, section_values)
        if seen.sections is not None and section_values is not None
        else None
    )
    noise: dict[str, dict[str, Any]] = {}
    thresholds: dict[str, dict[str, float]] = {}
    if again:
        repeated = []
        for render_files in again:
            repeats, more = await measure(render_files, modes, measuring, project)
            hits += more
            repeated.append({k: compare.measurements(v) for k, v in repeats.items()})
        noise, thresholds = await asyncio.to_thread(calibration, files, again, measured, repeated)
    label = reference.source.label if reference is not None else "none"
    stems = Stems(files, envelopes, noise, thresholds, section_envelopes or None, section_values)
    sinces, exact = since_runs(earlier, stems, planned.nodes)
    done = {n.id: findings.node_result(n, measured[n.id], reference, label, sinces.get(n.id)) for n in planned.nodes}
    ranked = compare.rank([f for n in planned.nodes for f in done[n.id]["findings"]])
    moved = {n: findings.changed_fields(n, done[n], measured[n].units, exact[n]) for n in sinces}
    changes = findings.rank_changes([row for rows in moved.values() for row in rows])
    raw_moved = {n: findings.raw_changes(n, done[n]) for n in sinces}
    raw_changes = findings.rank_raw_changes([row for rows in raw_moved.values() for row in rows])
    rows = tree_rows(planned.nodes, stems, done, moved, seen.sections)
    span = {"start": start, "end": end, "tailBeats": tail, **({"prerollBeats": preroll} if preroll else {})}
    warnings = boundary_warnings(song, planned, start, preroll)
    tap = job.tap
    section_fields: dict[str, Any] = (
        {"sections": seen.sections, "sectionContrast": contrast} if seen.sections is not None else {}
    )
    tree_doc = {
        "runId": run_id,
        "fingerprint": fingerprint,
        "viewHash": view_hash,
        "span": span,
        "modes": modes,
        "tap": tap,
        "includeReturns": seen.include_returns,
        "since": args.get("since"),
        "reference": label,
        **section_fields,
        "nodes": rows,
    }
    atomic_write_text(run / TREE, json.dumps(tree_doc))
    assert song.tempo is not None
    seconds = song.tempo.seconds(job.span[1]) - song.tempo.seconds(job.span[0])
    compare_doc: dict[str, Any] = {}
    if earlier is not None:
        comp_meta = comparison(earlier, view_hash, planned.nodes, sinces, bool(noise))
        raw_fields: dict[str, Any] = (
            {"noiseModel": None if comp_meta["noise"] == "none" else "partial", "rawChanges": raw_changes}
            if comp_meta["noise"] == "none" or raw_changes
            else {}
        )
        compare_doc = {
            "compare": {
                **comp_meta,
                "summary": findings.verdict_counts({n: done[n] for n in sinces}, changes),
                "changes": changes,
                **raw_fields,
            }
        }
    result_doc = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": run_id,
        "fingerprint": fingerprint,
        "viewHash": view_hash,
        "span": span,
        **section_fields,
        "summary": {
            "nodes": len(planned.nodes),
            "compared": sum(1 for n in planned.nodes if n.id in sinces or sum(done[n.id]["summary"].values())),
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
        **({"warnings": warnings} if warnings else {}),
        **({"noise": noise} if noise else {}),
        **compare_doc,
    }
    atomic_write_text(run / RESULT, json.dumps(result_doc))
    held.close()
    for i in range(1, len(again) + 1):
        shutil.rmtree(run / pending.repeat(i), ignore_errors=True)
    prune_default(args, project, run)
    return present_data(run, result_doc, rows, args, stored=False)
