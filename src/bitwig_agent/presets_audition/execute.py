"""presets.audition: put each preset on its own temporary track of the open project, play the same phrase and key sweep
on all of them, render every stem in one export.audio job, delete exactly the tracks the run inserted and measure.

Order of one run: the baseline (song.view's hash and the track ids), the tracks (`steps`), one export.audio, the
deletion, the same baseline again, the measurements (`measure`) and the equal-loudness copies (`match`). Each step is
written to manifest.json before the next starts. A render that outlives the call's budget returns its running job and
the runId; `run=` follows that job, deletes, measures and presents, and never inserts or renders again.
"""

from __future__ import annotations

import time
from typing import Any

from bitwig_agent.analysis import paging
from bitwig_agent.analysis_tree import cache, pool
from bitwig_agent.analysis_tree.execute import Host, export_params, files_by_source, tempo_args
from bitwig_agent.audio import pipewire
from bitwig_agent.core import jobs
from bitwig_agent.errors import NOT_REACHED, BridgeError, HostChanged, bridge_error, not_applied
from bitwig_agent.presets_audition import match, measure, plan, steps
from bitwig_agent.presets_audition.manifest import DISPATCHING, DONE, EXPORTING, RENDERED, WRITING, Manifest, unfinished
from bitwig_agent.protocol.base import SUCCEEDED
from bitwig_agent.protocol.presets import AUDITION_PAGE
from bitwig_agent.song import view as song_view

AUDITION = "audition"
RENDER = "render"
TAP = "post_fader"


class AuditionHost(Host):
    """The bridge client of one call; a render still running at the end of the budget is a running handle, not unknown."""

    run_id = ""

    def unfinished(self, handle: dict[str, Any]) -> dict[str, Any]:
        job = handle["job"]["id"]
        return {
            **handle,
            "runId": self.run_id,
            "message": f"The render ({job}) is still running; the tracks stay until it has ended.",
            "next": f"presets.audition run={self.run_id}",
        }


async def baseline(host: Host, timeout_ms: int) -> tuple[Any, dict[str, Any]]:
    """What song.view reads of the project: the song, the hash of the view and the ids of the tracks."""
    reading = await song_view.read(host, timeout_ms)
    view = song_view.build(reading, {})
    return reading.song, {
        "viewHash": view["source"]["viewHash"],
        "trackIds": sorted(r["ref"]["id"] for r in reading.song.track_rows),
    }


def refuse_non_instruments(items: list[dict[str, Any]]) -> None:
    bad = [i for i, item in enumerate(items) if item.get("deviceType", plan.INSTRUMENT) != plan.INSTRUMENT]
    if bad:
        raise bridge_error(
            "invalid_params", f"items {bad} are not instrument presets (deviceType); nothing was written."
        )


def shape(row: dict[str, Any]) -> dict[str, Any]:
    """A row as the result shows it: the plan's sweep facts in place of the plan."""
    out = {k: v for k, v in row.items() if k != "plan"}
    if row.get("plan"):
        sweep = row["plan"]
        out.update(
            {
                k: v
                for k, v in (
                    ("scanSource", sweep["source"]),
                    ("scanVelocity", sweep["scan_velocity"]),
                    ("scanDuration", sweep["scan_duration"]),
                )
                if v is not None
            }
        )
    return out


def present(manifest: Manifest, args: dict[str, Any], stored: bool) -> dict[str, Any]:
    shown, cut = paging.page([shape(r) for r in manifest.rows], args.get("offset", 0), args.get("limit", AUDITION_PAGE))
    return {
        **manifest.data["result"],
        "items": shown,
        **({"truncated": cut} if cut else {}),
        **({"stored": True} if stored else {}),
    }


def ready(manifest: Manifest) -> list[dict[str, Any]]:
    return [r for r in manifest.rows if r.get("outcome") == steps.READY]


async def measured(manifest: Manifest, files: dict[str, str]) -> None:
    """The measurements of every rendered stem, in the process pool, and the equal-loudness copies."""
    tasks = {}
    for row in ready(manifest):
        if row["track"]["id"] not in files:
            row.update(not_applied("not_rendered", "The export reported no file for this stem.", step="export.audio"))
            continue
        row["file"] = files[row["track"]["id"]]
        tasks[str(row["index"])] = (
            row["file"],
            measure.requests(row["plan"], manifest.data["tempo"], manifest.data["fileEnd"]),
        )
    by_index = {str(r["index"]): r for r in manifest.rows}
    async for key, found in pool.completed(measure.analyze_stem, tasks):
        by_index[key].update(measure.summarize(found), outcome="applied")
    if manifest.data["match"]:
        match.write_copies([r for r in manifest.rows if r.get("outcome") == "applied"])


async def finish(host: Host, manifest: Manifest, started: float) -> None:
    """After the render: delete the tracks, read the baseline again, measure; then the run is done."""
    data = manifest.data
    original: dict[str, Any] = {}
    keep = data["keep"]
    if not keep:
        await steps.delete_tracks(host, manifest)
        _, after = await baseline(host, host.timeout_ms)
        before = data["baseline"]
        original = {
            "viewHashBefore": before["viewHash"],
            "viewHashAfter": after["viewHash"],
            "equal": before["viewHash"] == after["viewHash"],
            "trackIdsEqual": before["trackIds"] == after["trackIds"],
            "projectModified": True,
        }
    await measured(manifest, data["files"])
    data["cost"] = accumulated(data.get("cost"), host, started)
    data["stage"] = DONE
    data["result"] = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": data["runId"],
        "folder": str(manifest.folder),
        "manifest": str(manifest.path),
        **({"original": original} if original else {"kept": [r["track"] for r in manifest.rows if "track" in r]}),
        "cleanup": steps.cleanup_state(manifest),
        "cost": data["cost"],
    }
    manifest.save()


def accumulated(before: dict[str, Any] | None, host: Host, started: float) -> dict[str, Any]:
    now = {
        "calls": host.reads + host.renders,
        "renders": host.renders,
        "renderWallSeconds": round(host.render_seconds, 1),
        "wallSeconds": round(time.monotonic() - started, 1),
    }
    return {k: round(now[k] + (before or {}).get(k, 0), 1) for k in now}


def conclude(manifest: Manifest, result: dict[str, Any]) -> dict[str, Any]:
    """The run ends without a render's stems: the host's own answer and what the run holds are its stored result."""
    manifest.data["result"] = {
        **result,
        "runId": manifest.data["runId"],
        "folder": str(manifest.folder),
        "manifest": str(manifest.path),
        "cleanup": steps.cleanup_state(manifest),
        "tracks": [r["track"] for r in manifest.rows if "track" in r],
    }
    manifest.stage(DONE)
    return {**manifest.data["result"], "items": [shape(r) for r in manifest.rows]}


async def failed_render(host: Host, manifest: Manifest, result: dict[str, Any], started: float) -> dict[str, Any]:
    """A render that ended without files, or a write that did not finish. An unknown ending may still be running or
    holding, so its tracks stay; any other ending deletes them."""
    for row in ready(manifest):
        row.update(not_applied("not_rendered", "The render did not produce this stem.", step="export.audio"))
    if result.get("outcome") != "unknown":
        await steps.delete_tracks(host, manifest)
    manifest.data["cost"] = accumulated(manifest.data.get("cost"), host, started)
    return conclude(manifest, {**result, "cost": manifest.data["cost"]})


async def render_and_finish(host: Host, manifest: Manifest, args: dict[str, Any], started: float) -> dict[str, Any]:
    data = manifest.data
    folder = manifest.folder / RENDER
    folder.mkdir(exist_ok=True)
    params = export_params([r["track"] for r in ready(manifest)], folder, 0, data["fileEnd"], TAP)
    manifest.stage(DISPATCHING)
    try:
        done = pipewire.require_success("export.audio", await host.call("export.audio", params, host.remaining_ms()))
    except HostChanged as stop:
        if jobs.is_running(stop.result):
            data["job"] = stop.result["job"]
            data["cost"] = accumulated(data.get("cost"), host, started)
            manifest.stage(EXPORTING)
            return {**stop.result, "folder": str(manifest.folder), "manifest": str(manifest.path)}
        return await failed_render(host, manifest, stop.result, started)
    except BridgeError as exc:
        return await failed_render(host, manifest, {**not_applied(exc.error["reason"], exc.error["message"])}, started)
    return await after_render(host, manifest, done, args, started)


async def after_render(
    host: Host, manifest: Manifest, done: dict[str, Any], args: dict[str, Any], started: float
) -> dict[str, Any]:
    by_source = files_by_source(done)
    manifest.data["files"] = {
        r["track"]["id"]: str(by_source[r["track"]["id"]]) for r in ready(manifest) if r["track"]["id"] in by_source
    }
    manifest.stage(RENDERED)
    await finish(host, manifest, started)
    cache.prune(manifest.folder.parent, manifest.folder, unfinished=unfinished)
    return present(manifest, args, stored=False)


async def start(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    started = time.monotonic()
    items = args["items"]
    refuse_non_instruments(items)
    host = AuditionHost(client, timeout_ms)
    song, before = await baseline(host, timeout_ms)
    transport = await host.call("transport.get", {}, timeout_ms)
    if transport.get("playing"):
        raise bridge_error(
            "not_ready", "The transport is playing; stop it before auditioning.", "transport.set playing=false"
        )
    line = plan.timeline(args, song.meter.beat_of(2) - song.meter.beat_of(1))
    project = cache.project_dir(cache.root(args.get("directory"), AUDITION), transport.get("projectName") or "project")
    project.mkdir(parents=True, exist_ok=True)
    run_id, folder = cache.new_run(project, cache.fingerprint(items, args.get("phrase"), args.get("scan"), before))
    host.run_id = run_id
    manifest = Manifest.create(
        folder,
        {
            "runId": run_id,
            "stage": WRITING,
            "baseline": before,
            "tempo": tempo_args(song),
            "keep": bool(args.get("keep")),
            "match": args.get("match", True),
            "items": [{"index": i, "requested": item, "outcome": "pending"} for i, item in enumerate(items)],
        },
    )
    position = args.get("position", "end")
    stop: dict[str, Any] | None = None
    for i in range(len(items)):
        try:
            await steps.build_item(host, manifest, i, line, position)
        except steps.Unfinished as unfinished_write:
            stop = unfinished_write.result
            row = manifest.rows[i]
            row.update(outcome="unknown", **{k: v for k, v in stop.items() if k in ("reason", "message", "next")})
            if "track" not in row:
                steps.cleanup_state(manifest)["leftovers"].append({"item": i, "reason": "insert_unknown"})
            for later in manifest.rows[i + 1 :]:
                later.update(NOT_REACHED)
            manifest.save()
            break
    files_end = max((r["plan"]["end"] for r in ready(manifest)), default=0.0) + line.tail
    manifest.data["fileEnd"] = files_end
    if stop is not None:
        return await failed_render(host, manifest, stop, started)
    if not ready(manifest):
        return await failed_render(
            host, manifest, not_applied("nothing_to_render", "No item has an instrument with its notes."), started
        )
    return await render_and_finish(host, manifest, args, started)


async def follow_render(host: Host, manifest: Manifest, args: dict[str, Any], started: float) -> dict[str, Any]:
    result = await jobs.get(host, {"id": manifest.data["job"]["id"]}, host.remaining_ms())
    if jobs.is_running(result):
        return {**host.unfinished(result), "folder": str(manifest.folder)}
    if result.get("outcome") not in SUCCEEDED:
        return await failed_render(host, manifest, result, started)
    return await after_render(host, manifest, result, args, started)


def abandoned(manifest: Manifest) -> dict[str, Any]:
    return conclude(
        manifest,
        {
            "outcome": "unknown",
            "reason": "not_observed",
            "message": "The run stopped as its render was dispatched; Bitwig may be rendering it.",
            "next": "status; tracks.list; delete the tracks of this run's manifest once no render is running",
        },
    )


async def resume(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    started = time.monotonic()
    found = cache.find_run(cache.root(args.get("directory"), AUDITION), args["run"])
    if found is None:
        raise bridge_error(
            "invalid_params", f"No stored run {args['run']}; its folder was pruned or directory differs."
        )
    manifest = Manifest.load(found)
    stage = manifest.data["stage"]
    if stage == DONE:
        return present(manifest, args, stored=True)
    host = AuditionHost(client, timeout_ms)
    host.run_id = manifest.data["runId"]
    if stage == EXPORTING:
        return await follow_render(host, manifest, args, started)
    if stage == DISPATCHING:
        return abandoned(manifest)
    if stage == RENDERED:
        await finish(host, manifest, started)
        return present(manifest, args, stored=False)
    await steps.delete_tracks(host, manifest)
    return conclude(
        manifest,
        not_applied(
            "interrupted", "The run stopped before its render; its tracks were deleted and nothing was rendered."
        ),
    )


async def audition(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    pipewire.load_analysis()
    return await (resume if "run" in args else start)(client, args, timeout_ms)
