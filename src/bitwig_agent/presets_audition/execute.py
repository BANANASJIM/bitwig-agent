"""presets.audition: put each preset on its own temporary track of the open project, play the same phrase and key sweep
on all of them, render every stem in one export.audio job, delete exactly the tracks the run inserted and measure.

Order of one run: the baseline (song.view's hash and the track ids), the tracks (`steps`), one export.audio, the
deletion, the same baseline again, the measurements (`measure`) and the equal-loudness copies (`match`). Each write is
recorded in manifest.json before it is dispatched and settled after: a write left pending in a stored run is unknown
and is never done again. A render that outlives the call's budget returns its running job and the runId; `run=`
follows that job, deletes, measures and presents, and never inserts or renders again.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from bitwig_agent.analysis import paging
from bitwig_agent.analysis_tree import cache
from bitwig_agent.analysis_tree.execute import Host, export_params, files_by_source, measure_stems, tempo_args
from bitwig_agent.audio import checks, offline
from bitwig_agent.core import jobs
from bitwig_agent.errors import NOT_REACHED, BridgeError, HostChanged, bridge_error, not_applied, unknown_result
from bitwig_agent.presets_audition import blind, deliver, match, measure, phrase, plan, steps
from bitwig_agent.presets_audition.manifest import DISPATCHING, DONE, EXPORTING, RENDERED, WRITING, Manifest, finished
from bitwig_agent.protocol import invalid_params_message, validate_call
from bitwig_agent.protocol.base import SUCCEEDED, Outcome, Verification
from bitwig_agent.protocol.devices import TRACK_REF
from bitwig_agent.protocol.limits import MIN_TIMEOUT_MS
from bitwig_agent.protocol.presets import AUDITION_PAGE
from bitwig_agent.song import view as song_view

AUDITION = "audition"
RENDER = "render"
RETRY_RENDER = "render-retry"
TAP = "post_fader"
SEVERITY = list(Outcome)
COLD_SAMPLE_WAIT_SECONDS = 2.0
COLD_SAMPLE_RECOVERED = "Rendered silent on the first pass while Bitwig was still loading samples; recovered on retry."


class AuditionHost(Host):
    """The bridge client of one call. A render still running at the end of the budget is a running handle, not
    unknown; its job is written to the manifest the moment the export answers, before it is followed."""

    command = "presets.audition"
    directory_key = "directory"
    manifest: Manifest | None = None

    def remaining_ms(self) -> int:
        # Auditions must still be able to clean up temporary tracks after the render.
        return max(MIN_TIMEOUT_MS, super().remaining_ms())

    def dispatched(self, handle: dict[str, Any]) -> None:
        if self.manifest is not None and jobs.is_running(handle):
            self.manifest.data["job"] = handle["job"]
            self.manifest.stage(EXPORTING)

    def unfinished(self, handle: dict[str, Any]) -> dict[str, Any]:
        job = handle["job"]["id"]
        return {
            **super().unfinished(handle),
            "message": f"The render ({job}) is still running; the tracks stay until it has ended.",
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


def refuse_unplayable(line: plan.Timeline) -> None:
    """The notes every track will get, checked as clips.insert checks them, before anything is written."""
    try:
        validate_call("clips.insert", plan.clip_request(TRACK_REF, plan.item_plan(line, [])))
    except ValueError as exc:
        raise bridge_error("invalid_params", invalid_params_message("clips.insert", exc)) from exc


def shape(row: dict[str, Any]) -> dict[str, Any]:
    """A row as the result shows it: the plan's sweep facts in place of the plan, the item's own notes ahead of the
    measurement's warnings."""
    out = {k: v for k, v in row.items() if k not in ("plan", "ready", "pending", "notes")}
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
    if warnings := [*row.get("notes", ()), *row.get("warnings", ())]:
        out["warnings"] = warnings
    return out


def view(
    manifest: Manifest, result: dict[str, Any], reveal: bool, page: tuple[int, int] | None, **extra: Any
) -> dict[str, Any]:
    """A stored result with its rows: in a blind run in label order and without what names an item, until revealed."""
    blinded = manifest.data["blind"]
    ordered = sorted(manifest.rows, key=lambda r: r["label"]) if blinded else manifest.rows
    hidden = blinded and not reveal
    rows = [blind.row_view(r) if hidden else shape(r) for r in ordered]
    shown, cut = paging.page(rows, *(page or (0, len(rows) or 1)))
    body = {**result, "items": shown, **({"truncated": cut} if cut else {}), **extra}
    if not blinded:
        return body
    return blind.conceal(body, manifest) if hidden else {**body, "blind": True, "key": str(manifest.folder / blind.KEY)}


def present(manifest: Manifest, args: dict[str, Any], stored: bool) -> dict[str, Any]:
    return view(
        manifest,
        manifest.data["result"],
        bool(args.get("reveal")),
        (args.get("offset", 0), args.get("limit", AUDITION_PAGE)),
        **({"stored": True} if stored else {}),
    )


def ready(manifest: Manifest) -> list[dict[str, Any]]:
    return [r for r in manifest.rows if r.get("ready")]


def exported(manifest: Manifest) -> list[dict[str, Any]]:
    """The rows in the order their stems are exported: by label in a blind run, so the numbers of the files follow it."""
    rows = ready(manifest)
    return sorted(rows, key=lambda r: r["label"]) if manifest.data["blind"] else rows


def settle_ready(manifest: Manifest, ended: dict[str, Any]) -> None:
    """The rows that were set up but whose stem was never measured end as `ended`."""
    for row in ready(manifest):
        row.pop("ready")
        row.update(ended)


def tracks_left(manifest: Manifest, left: list[dict[str, Any]]) -> str:
    """The tracks of the unresolved cleanup entries, as a reader may be told of them: by name and id, in a blind run by
    item."""
    by_track = {r["track"]["id"]: r["index"] for r in manifest.rows if "track" in r}
    items = sorted({by_track[e["track"]["id"]] if "track" in e else e["item"] for e in left})
    if manifest.data["blind"]:
        return "items " + ", ".join(sorted(f"{manifest.rows[i]['label']:02d}" for i in items))
    tracks = (manifest.rows[i].get("track") for i in items)
    return ", ".join(
        f"{t['name']} ({t['id']})" if t else f"the track of item {i + 1} (never seen)"
        for i, t in zip(items, tracks, strict=True)
    )


def settled(manifest: Manifest, result: dict[str, Any]) -> dict[str, Any]:
    """A result raised to unknown when the cleanup left a temporary track in the project or cannot say it did not: the
    project is not as the call promised. `next` says where the tracks are; nothing is deleted again."""
    left = steps.unresolved(manifest)
    if not left:
        return result
    where = f"{blind.LEFT}{tracks_left(manifest, left)}. Nothing is deleted again."
    if result.get("outcome") == Outcome.UNKNOWN:
        return {**result, "next": result.get("next", where)}
    reasons = [e.get("reason", "not_observed") for e in left]
    own = f"{len(left)} temporary track{'s' if len(left) != 1 else ''} may still be in the project; see cleanup."
    return {
        **{k: v for k, v in result.items() if k not in ("verification", "message")},
        "outcome": Outcome.UNKNOWN.value,
        "reason": "not_observed" if "not_observed" in reasons else reasons[0],
        "message": f"{result['message']} {own}" if "message" in result else own,
        "next": where,
    }


def verdict(manifest: Manifest) -> dict[str, Any]:
    """The outcome of the call: the worst of its rows' outcomes and of its cleanup, with the verification of an applied
    one and the reason of the first row of a worse one."""
    rows = manifest.rows
    worst = max((r["outcome"] for r in rows), key=lambda o: SEVERITY.index(Outcome(o)))
    if worst == Outcome.APPLIED:
        return settled(manifest, {"outcome": worst, "verification": Verification.FILE_READBACK.value})
    first = next(r for r in rows if r["outcome"] == worst)
    return settled(
        manifest,
        {
            "outcome": worst,
            "reason": first.get("reason", "not_observed"),
            "message": f"{sum(r['outcome'] == worst for r in rows)} of {len(rows)} items ended {worst}; see items.",
        },
    )


async def measured(manifest: Manifest, files: dict[str, str]) -> None:
    """The measurements of every rendered stem, through the metric cache and the process pool, the stems cut where
    their release ended and the equal-loudness copies."""
    stems, rendered = {}, {}
    for row in ready(manifest):
        if row["track"]["id"] not in files:
            row.pop("ready")
            row.update(not_applied("not_rendered", "The export reported no file for this stem.", step="export.audio"))
            continue
        key = str(row["index"])
        rendered[key] = Path(files[row["track"]["id"]])
        stems[key] = (rendered[key], measure.requests(row["plan"], manifest.data["tempo"], manifest.data["tailBeats"]))
    found, _ = await measure_stems(stems, manifest.folder.parent)
    by_index = {str(r["index"]): r for r in manifest.rows}
    done = []
    for key, envelopes in found.items():
        row = by_index[key]
        row.pop("ready")
        row.update(measure.summarize(envelopes), outcome=Outcome.APPLIED.value)
        if notes := measure.warnings(row, manifest.data["tailBeats"]):
            row["warnings"] = notes
        row["verification"] = Verification.FILE_READBACK.value
        done.append(row)
    deliver.write(done, rendered, manifest.folder, manifest.data["blind"])
    if manifest.data["match"]:
        match.write_copies(done)


async def finish(host: Host, manifest: Manifest, started: float) -> None:
    """After the render: delete the tracks, read the baseline again, measure; then the run is done."""
    data = manifest.data
    original: dict[str, Any] = {}
    if not data["keep"]:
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
        **verdict(manifest),
        "runId": data["runId"],
        "folder": str(manifest.folder),
        "manifest": str(manifest.path),
        **({"original": original} if original else {"kept": [r["track"] for r in manifest.rows if "track" in r]}),
        "cleanup": steps.cleanup_state(manifest),
        "cost": data["cost"],
        **({"warnings": data["warnings"]} if data["warnings"] else {}),
    }
    manifest.save()
    if data["blind"]:
        blind.write_key(manifest)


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
    if result.get("outcome") == Outcome.UNKNOWN:
        steps.record_leftovers(manifest, steps.reason_of(result))
    manifest.data["result"] = {
        **settled(manifest, result),
        "runId": manifest.data["runId"],
        "folder": str(manifest.folder),
        "manifest": str(manifest.path),
        "cleanup": steps.cleanup_state(manifest),
        "tracks": [r["track"] for r in manifest.rows if "track" in r],
    }
    manifest.stage(DONE)
    return view(manifest, manifest.data["result"], False, None)


def unrendered(result: dict[str, Any]) -> dict[str, Any]:
    """How a set-up row ends when its render did not: unknown with the render's own reason, else not rendered."""
    if result.get("outcome") == Outcome.UNKNOWN:
        return {"outcome": result["outcome"], "reason": steps.reason_of(result), "message": steps.message_of(result)}
    return not_applied("not_rendered", "The render did not produce this stem.", step="export.audio")


async def failed_render(host: Host, manifest: Manifest, result: dict[str, Any], started: float) -> dict[str, Any]:
    """A render that ended without files, or a write that did not finish. An unknown ending may still be running or
    holding, so its tracks stay; any other ending deletes them."""
    settle_ready(manifest, unrendered(result))
    if result.get("outcome") != Outcome.UNKNOWN:
        await steps.delete_tracks(host, manifest)
    manifest.data["cost"] = accumulated(manifest.data.get("cost"), host, started)
    return conclude(manifest, {**result, "cost": manifest.data["cost"]})


def listing(manifest: Manifest, result: dict[str, Any]) -> dict[str, Any]:
    """A result of a run that stays open: where it is stored, without ending it."""
    body = {**result, "runId": manifest.data["runId"], "folder": str(manifest.folder), "manifest": str(manifest.path)}
    return blind.conceal(body, manifest) if manifest.data["blind"] else body


def _is_all_zero(path: Path) -> bool:
    try:
        return bool(offline.load_audio_module("source").is_all_zero(path))
    except (OSError, RuntimeError, ValueError):
        return False


def _cold_silent_rows(manifest: Manifest) -> list[dict[str, Any]]:
    """File-preset rows whose first render pass produced strictly all-zero audio (typical of cold async sample loads)."""
    files = manifest.data.get("files", {})
    out = []
    for row in exported(manifest):
        insert = (row.get("requested") or {}).get("insert")
        tid = row["track"]["id"]
        if (
            isinstance(insert, dict)
            and insert.get("kind") == "file"
            and tid in files
            and _is_all_zero(Path(files[tid]))
        ):
            out.append(row)
    return out


async def _complete_rendered(host: Host, manifest: Manifest, args: dict[str, Any], started: float) -> dict[str, Any]:
    manifest.stage(RENDERED)
    await finish(host, manifest, started)
    if manifest.data["directory"] is None:
        cache.prune(manifest.folder.parent, manifest.folder, finished)
    return present(manifest, args, stored=False)


async def _finish_after_retry_failure(
    host: Host, manifest: Manifest, args: dict[str, Any], started: float, detail: str
) -> dict[str, Any]:
    """Preserve usable first-pass stems and finish cleanup when the optional cold-sample retry fails."""
    manifest.data["warnings"] = [
        *manifest.data["warnings"],
        f"Cold-sample retry failed ({detail}); kept first-pass renders.",
    ]
    return await _complete_rendered(host, manifest, args, started)


async def render_and_finish(
    host: AuditionHost,
    manifest: Manifest,
    args: dict[str, Any],
    started: float,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    data = manifest.data
    is_retry = rows is not None
    folder = manifest.folder / (RENDER if not is_retry else RETRY_RENDER)
    folder.mkdir(exist_ok=True)
    targets = exported(manifest) if rows is None else rows
    params = export_params([r["track"] for r in targets], folder, 0, data["fileEnd"], TAP)
    manifest.stage(DISPATCHING)
    host.manifest = manifest
    try:
        raw = await host.call("export.audio", params, host.remaining_ms())
    except HostChanged as stop:
        data["cost"] = accumulated(data.get("cost"), host, started)
        manifest.save()
        return listing(manifest, stop.result)
    except BridgeError as exc:
        if is_retry:
            return await _finish_after_retry_failure(host, manifest, args, started, exc.error["message"])
        return await failed_render(host, manifest, not_applied(exc.error["reason"], exc.error["message"]), started)
    try:
        done = checks.require_success("export.audio", raw)
    except HostChanged as stop:
        if is_retry and stop.result.get("outcome") != Outcome.UNKNOWN:
            return await _finish_after_retry_failure(host, manifest, args, started, steps.message_of(stop.result))
        return await failed_render(host, manifest, stop.result, started)
    return await after_render(host, manifest, done, args, started)


async def after_render(
    host: Host, manifest: Manifest, done: dict[str, Any], args: dict[str, Any], started: float
) -> dict[str, Any]:
    data = manifest.data
    by_source = files_by_source(done)
    files = dict(data.get("files", {}))
    for r in ready(manifest):
        tid = r["track"]["id"]
        if tid in by_source:
            files[tid] = str(by_source[tid])
    data["files"] = files
    data["warnings"] = [*data["warnings"], *done.get("warnings", ())]
    if data.get("sampleLoadRetried"):
        for r in ready(manifest):
            tid = r["track"]["id"]
            if (
                tid in data.get("retryTracks", ())
                and tid in files
                and not await asyncio.to_thread(_is_all_zero, Path(files[tid]))
            ):
                r.setdefault("notes", []).append(COLD_SAMPLE_RECOVERED)
    elif isinstance(host, AuditionHost):
        silent_rows = await asyncio.to_thread(_cold_silent_rows, manifest)
        if silent_rows and host.remaining_ms() > int(COLD_SAMPLE_WAIT_SECONDS * 1000) + 1000:
            if COLD_SAMPLE_WAIT_SECONDS > 0:
                await asyncio.sleep(COLD_SAMPLE_WAIT_SECONDS)
            data["sampleLoadRetried"] = True
            data["retryTracks"] = [r["track"]["id"] for r in silent_rows]
            data.pop("job", None)
            manifest.stage(RENDERED)
            return await render_and_finish(host, manifest, args, started, rows=silent_rows)
    return await _complete_rendered(host, manifest, args, started)


async def start(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    started = time.monotonic()
    items = args["items"]
    refuse_non_instruments(items)
    host = AuditionHost(client, timeout_ms)
    host.directory = args.get("directory")
    song, before = await baseline(host, timeout_ms)
    clip_phrase = isinstance(args.get("phrase"), dict)
    phrase_notes, phrase_beats, phrase_warnings = (
        await phrase.read_clip(host, args["phrase"]) if clip_phrase else ([], 0.0, [])
    )
    if clip_phrase:
        args = {**args, "phrase": phrase_notes}
    line = plan.timeline(args, song.meter.beat_of(2) - song.meter.beat_of(1), phrase_beats)
    refuse_unplayable(line)
    await checks.require_ready(host, timeout_ms, "audition")
    transport = await host.call("transport.get", {}, timeout_ms)
    if transport.get("playing"):
        raise bridge_error(
            "not_ready", "The transport is playing; stop it before auditioning.", "transport.set playing=false"
        )
    project = cache.project_dir(cache.root(args.get("directory"), AUDITION), transport.get("projectName") or "project")
    project.mkdir(parents=True, exist_ok=True)
    run_id, folder = cache.new_run(project, cache.fingerprint(items, args.get("phrase"), args.get("scan"), before))
    with cache.exclusive(folder, f"presets.audition run={run_id}"):
        host.run_id = run_id
        blinded = bool(args.get("blind"))
        numbers = blind.labels(run_id, len(items)) if blinded else []
        manifest = Manifest.create(
            folder,
            {
                "runId": run_id,
                "stage": WRITING,
                "directory": args.get("directory"),
                "baseline": before,
                "tempo": tempo_args(song),
                "keep": bool(args.get("keep")),
                "match": args.get("match", True),
                "blind": blinded,
                "tailBeats": line.tail,
                "warnings": phrase_warnings,
                "items": [
                    {"index": i, "requested": item, **({"label": numbers[i]} if blinded else {}), **NOT_REACHED}
                    for i, item in enumerate(items)
                ],
            },
        )
        if blinded:
            blind.write_key(manifest)
        setup = steps.Setup(
            line,
            args.get("position", "end"),
            args.get("automation", steps.STATIC),
            {r["ref"]["id"].lower(): r for r in song.track_rows},
        )
        stop: dict[str, Any] | None = None
        for i in range(len(items)):
            try:
                await steps.build_item(host, manifest, i, setup)
            except steps.Unfinished as unfinished_write:
                stop = unfinished_write.result
                break
        manifest.data["fileEnd"] = max((r["plan"]["end"] for r in ready(manifest)), default=0.0) + line.tail
        if stop is not None:
            settle_ready(manifest, not_applied("not_rendered", "A write did not finish; nothing was rendered."))
            return await failed_render(host, manifest, stop, started)
        if not ready(manifest):
            return await failed_render(
                host, manifest, not_applied("nothing_to_render", "No item has an instrument with its notes."), started
            )
        return await render_and_finish(host, manifest, args, started)


async def follow_render(host: Host, manifest: Manifest, args: dict[str, Any], started: float) -> dict[str, Any]:
    began = time.monotonic()
    try:
        result = await jobs.get(host, {"id": manifest.data["job"]["id"]}, host.remaining_ms())
    except BridgeError as exc:
        return listing(
            manifest,
            {
                **unknown_result(exc.error["reason"], exc.error["message"]),
                "next": "Inspect status; the run's tracks stay.",
            },
        )
    finally:
        host.render_seconds += time.monotonic() - began
    if jobs.is_running(result):
        manifest.data["cost"] = accumulated(manifest.data.get("cost"), host, started)
        manifest.save()
        running = {**host.unfinished(result), "folder": str(manifest.folder)}
        return blind.conceal(running, manifest) if manifest.data["blind"] else running
    if result.get("outcome") not in SUCCEEDED:
        if (
            manifest.data.get("sampleLoadRetried")
            and manifest.data.get("files")
            and result.get("outcome") != Outcome.UNKNOWN
        ):
            return await _finish_after_retry_failure(host, manifest, args, started, steps.message_of(result))
        return await failed_render(host, manifest, result, started)
    return await after_render(host, manifest, result, args, started)


def abandoned(manifest: Manifest) -> dict[str, Any]:
    ended = {
        "outcome": Outcome.UNKNOWN.value,
        "reason": "not_observed",
        "message": "The run stopped as its render was dispatched; Bitwig may be rendering it.",
    }
    settle_ready(manifest, ended)
    return conclude(
        manifest,
        {**ended, "next": "status; tracks.list; delete the tracks of this run's manifest once no render is running"},
    )


async def resume(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    found = cache.find_run(cache.root(args.get("directory"), AUDITION), args["run"])
    if found is None:
        raise bridge_error(
            "invalid_params", f"No stored run {args['run']}; its folder was pruned or directory differs."
        )
    with cache.exclusive(found, f"presets.audition run={args['run']}"):
        return await resume_locked(client, args, timeout_ms, found)


async def resume_locked(client: Any, args: dict[str, Any], timeout_ms: int, found: Path) -> dict[str, Any]:
    started = time.monotonic()
    manifest = Manifest.load(found)
    if args.get("reveal") and not manifest.data["blind"]:
        raise bridge_error("invalid_params", "reveal applies to a blind audition; this run was not blind.")
    stage = manifest.data["stage"]
    if stage == DONE:
        return present(manifest, args, stored=True)
    host = AuditionHost(client, timeout_ms)
    host.run_id = manifest.data["runId"]
    host.directory = manifest.data["directory"]
    host.manifest = manifest
    settled = steps.settle_pending(manifest)
    if stage == EXPORTING:
        return await follow_render(host, manifest, args, started)
    if stage == DISPATCHING:
        return abandoned(manifest)
    if stage == RENDERED:
        await finish(host, manifest, started)
        return present(manifest, args, stored=False)
    if settled:
        settle_ready(
            manifest,
            {
                "outcome": Outcome.UNKNOWN.value,
                "reason": "not_observed",
                "message": "The run stopped before its render.",
            },
        )
        return conclude(
            manifest,
            unknown_result(
                "not_observed",
                "The run stopped while a write was in flight; its tracks stay.",
                "Inspect tracks.list; the manifest lists this run's tracks and the write that was left.",
            ),
        )
    await steps.delete_tracks(host, manifest)
    settle_ready(manifest, not_applied("not_rendered", "The run stopped before its render."))
    return conclude(
        manifest,
        not_applied(
            "interrupted", "The run stopped before its render; its tracks were deleted and nothing was rendered."
        ),
    )


async def audition(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    await asyncio.to_thread(offline.load_analysis)
    return await (resume if "run" in args else start)(client, args, timeout_ms)
