from __future__ import annotations

from bitwig_agent.protocol.annotations import STEER
from bitwig_agent.protocol.base import Nonempty, StatusArgs, ToolSpec, long_timeout
from bitwig_agent.protocol.limits import RENDER_DEFAULT_TIMEOUT_MS, RENDER_TIMEOUT_MS


class IdArgs(StatusArgs):
    id: Nonempty


class JobsGetArgs(IdArgs):
    timeoutMs: int = long_timeout(RENDER_DEFAULT_TIMEOUT_MS, RENDER_TIMEOUT_MS)


class JobsHostArgs(IdArgs):
    timeoutMs: int = long_timeout()


class AckArgs(IdArgs):
    # A Grid device hold re-reads the whole graph before it is released.
    timeoutMs: int = long_timeout()


ACK_DESCRIPTION = (
    "Release one unresolved hold after you have inspected the state it covers. A write whose outcome is unknown "
    "leaves a hold that refuses further writes in its domain (the refusal's next names the id; status lists every "
    "hold). ack does not undo or repeat anything; it records that you looked. A Grid device hold (id grid:...) "
    "first re-reads the device graph and stays if it is inconsistent. In-flight holds (ackable=false) are refused "
    "as busy. A long job's hold becomes ackable once its request returned: ack then gives the job up so the domain "
    "admits writes again while the native work may still finish (jobs.get keeps reporting it, acknowledged:true). "
    'Result {outcome:"applied", id, released}; a Grid device hold returns {outcome:"applied", recorded?, found {moduleCount, modulesBefore?, connectionCount, module?}, next, target} instead, and an inconsistent graph is readback_mismatch with the hold kept; an unknown id is stale/unknown_hold. Holds live in the extension\'s memory: reloading it clears them without settling the pending native work, except Grid device holds, which survive a reload until acked.'
)
JOBS_GET_DESCRIPTION = (
    "Follow a long job (export.audio, tracks.bounce, project.save, project.saveAs) that outlived its wait: that call returned "
    '{job:{id, method, state:"running", progress}, next}, which is not an error and not unknown. jobs.get waits up to '
    "timeoutMs (default "
    + str(RENDER_DEFAULT_TIMEOUT_MS)
    + ", up to "
    + str(RENDER_TIMEOUT_MS)
    + "; one read already in flight may finish after that) and returns as soon as the job ends. Still running: the same handle again, job.progress {phase, elapsedMs}; "
    "call jobs.get again. Ended: the original call's own result at the top level (outcome, verification, files or "
    "tracks, reason, message, next, elapsedMs...), verified now, with job {id, method, state, acknowledged?} attached, so its outcome and exit code "
    "mean what the original call's would have. state unknown (dispatched, but Bitwig showed no job) is outcome "
    "unknown: inspect the real state, never retry. Only the current job of its kind is known: an id this host "
    "session never issued or a replaced job (the extension restarted, or a later job took over) is also outcome "
    "unknown, reason not_observed, state unknown: inspect the files or arranger.list and status, never resend; a "
    "malformed id is target_not_found. A bounce whose first verification is unknown refuses further bounces until you inspect "
    "arranger.list and ack the hold. A bounce not yet decided after Bitwig finished it keeps answering running (phase verifying) until the arranger readback shows the clip or the apply grace passes. phase is dispatching, rendering, saving or verifying. A batch stops at a running handle. Read-only."
)
JOBS_GET_HOST_DESCRIPTION = (
    "State of the current long job, at once: {job:{id, method, state:running, progress}, next} while it runs, else the "
    "original call's result evaluated now with job {id, method, state, acknowledged?} attached."
)

SPECS: dict[str, ToolSpec] = {
    "ack": ToolSpec(AckArgs, ACK_DESCRIPTION, False, examples=({"id": "routing.quarantine"},), annotations=STEER),
    "jobs.get": ToolSpec(
        JobsGetArgs,
        JOBS_GET_DESCRIPTION,
        True,
        examples=({"id": "render:a1b2c3:1"},),
        wire=JobsHostArgs,
        wire_description=JOBS_GET_HOST_DESCRIPTION,
    ),
}
