from __future__ import annotations

from typing import Any

from pydantic import Field

from bitwig_agent.protocol.annotations import EDIT
from bitwig_agent.protocol.base import Nonempty, StatusArgs, StrictModel, ToolSpec, omitted
from bitwig_agent.protocol.tracks import EXAMPLE_TRACK

MAX_CALLS = 1024
"""One call per track of a full track window (a whole-project mix change) fits in one batch."""


class BatchCall(StrictModel):
    method: Nonempty = Field(description="A write method, e.g. tracks.set.")
    params: dict[str, Any] = omitted(description="That method's arguments; omit for none. MCP takes no timeoutMs here.")


class BatchArgs(StatusArgs):
    calls: list[BatchCall] = Field(
        min_length=1,
        max_length=MAX_CALLS,
        description="The calls, run in this order. Each is a write; never batch, a read or ack.",
    )
    expectViewHash: Nonempty = omitted(
        description=(
            "Optional source.viewHash from an earlier song.view (level 0). Checked before any write runs; a "
            "mismatch refuses the batch with stale/target_changed and observed.viewHash."
        )
    )


BATCH_DESCRIPTION = (
    "Run several writes in order as one call: calls=[{method, params}]. Every call is validated first; if any is "
    "refused nothing runs and the error's entries has one row per call (the refusal, or not_applied/not_reached). "
    "Arranger clips.insert calls in the same batch are also checked against each other before dispatch, reporting "
    "every overlapping clip in one conflict/overlap refusal. "
    "When expectViewHash is given, song.view (level 0) is read before dispatch and a mismatch refuses the batch "
    "with stale/target_changed without running any write. "
    "Then they run in order, continue past applied, already_matched and sent, and stop at the first error or other "
    "outcome. The result has exactly one entry per call, in order: each call's own result, an error as not_applied "
    "with its reason and error, and not_applied/not_reached for every call after the stop. outcome is the worst "
    "entry and verification follows the leaf rule (repeated only when every applied entry names the same one); a stop carries reason and next (resend only the calls not done; never an unknown one); when the stopping entry has its own next (a composed call whose first step already applied), the batch next quotes it instead of telling you to resend. Reads, ack and "
    "batch cannot be batched. Later calls cannot use refs an earlier call returns: send those in a second batch."
)

SPECS: dict[str, ToolSpec] = {
    "batch": ToolSpec(
        BatchArgs,
        BATCH_DESCRIPTION,
        False,
        examples=(
            {
                "calls": [
                    {"method": "tracks.set", "params": {"target": EXAMPLE_TRACK, "mute": True}},
                    {"method": "transport.set", "params": {"tempo": 120.0}},
                ]
            },
        ),
        host=False,
        annotations=EDIT,
    ),
}
