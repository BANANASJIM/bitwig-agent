"""A long job that outlives its wait is a running handle: not an outcome, not unknown. jobs.get waits for it and returns
the original call's result; every site that reads an envelope tells the three kinds apart."""

import json
from typing import Any

import pytest

from bitwig_agent.core import batch, composed, jobs
from bitwig_agent.core.invoke import Envelope, Error, FollowOptions, Result, Running, follow_running, invoke, wrap
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.frontends import cli
from bitwig_agent.frontends.mcp import envelope_result
from bitwig_agent.protocol import TOOLS

EXPORT: dict[str, Any] = {"method": "export.audio", "params": TOOLS["export.audio"].examples[0]}
WRITE: dict[str, Any] = {"method": "transport.set", "params": {"playing": False}}


def handle(phase="rendering", job="render:1"):
    progress = {"phase": phase, "elapsedMs": 5000}
    return {
        "job": {"id": job, "method": "export.audio", "state": "running", "progress": progress},
        "next": f"Follow it with jobs.get {job}; never resend it.",
    }


def ended(outcome="applied", state="completed"):
    result = {"outcome": outcome, "files": [], "job": {"id": "render:1", "method": "export.audio", "state": state}}
    if outcome == "applied":
        return {**result, "verification": "file_readback"}
    return {**result, "reason": "readback_mismatch", "next": "Inspect the files; never retry."}


async def call(name: str, args: dict[str, Any], client: Any) -> Envelope:
    return await invoke(name, args, client)


class Client:
    def __init__(self, *answers, by_method=None):
        self.answers = list(answers)
        self.by_method = by_method or {}
        self.calls = []

    async def call(self, method, params, timeout_ms=5000):
        self.calls.append((method, params, timeout_ms))
        answer = self.by_method.get(method) or (self.answers.pop(0) if len(self.answers) > 1 else self.answers[0])
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_only_a_job_in_state_running_is_a_handle():
    assert jobs.is_running(handle())
    assert not jobs.is_running(ended())
    assert not jobs.is_running(ended("unknown", state="unknown"))
    assert not jobs.is_running({"outcome": "unknown", "reason": "deadline", "job": "render:1"})
    assert isinstance(wrap(handle()), Running)
    assert isinstance(wrap(ended()), Result)


@pytest.mark.anyio
async def test_a_finished_job_returns_the_original_result_with_job_attached_in_one_call(clock):
    client = Client(ended())
    envelope = await call("jobs.get", {"id": "render:1"}, client)
    assert isinstance(envelope, Result)
    assert not envelope.failed
    assert envelope.result == ended()
    assert client.calls == [("jobs.get", {"id": "render:1"}, 60000)]


@pytest.mark.anyio
async def test_jobs_get_waits_through_running_and_dispatching_and_returns_when_the_job_ends(clock):
    client = Client(handle(), handle("dispatching"), ended())
    envelope = await call("jobs.get", {"id": "render:1"}, client)
    assert isinstance(envelope, Result)
    assert envelope.result["outcome"] == "applied"
    assert len(client.calls) == 3
    assert clock[0] == 2 * jobs.POLL_SECONDS


@pytest.mark.anyio
async def test_jobs_get_returns_the_handle_again_when_its_own_wait_runs_out(clock):
    client = Client(handle())
    envelope = await call("jobs.get", {"id": "render:1", "timeoutMs": 2500}, client)
    assert isinstance(envelope, Running)
    assert not envelope.failed
    assert envelope.result == handle()
    assert len(client.calls) == 3
    assert clock[0] == 2.5


@pytest.mark.anyio
async def test_jobs_get_waits_by_default_up_to_the_render_default(clock):
    envelope = await call("jobs.get", {"id": "render:1"}, Client(handle()))
    assert isinstance(envelope, Running)
    assert clock[0] == 180


@pytest.mark.anyio
async def test_a_job_the_host_never_saw_a_native_job_for_ends_unknown_and_stops(clock):
    client = Client(ended("unknown", state="unknown"))
    envelope = await call("jobs.get", {"id": "render:1"}, client)
    assert isinstance(envelope, Result)
    assert envelope.failed
    assert envelope.result["outcome"] == "unknown"
    assert len(client.calls) == 1
    assert cli.exit_code(envelope) == cli.EXIT_UNKNOWN


@pytest.mark.anyio
async def test_a_job_that_ends_in_an_error_is_that_error_not_a_handle(clock):
    busy = BridgeError(bridge_error("busy", "A render is running.", "Follow it with jobs.get render:2.").error)
    envelope = await call("jobs.get", {"id": "render:1"}, Client(handle(), busy))
    assert isinstance(envelope, Error)
    assert envelope.error["reason"] == "busy"
    assert cli.exit_code(envelope) == cli.EXIT_ERROR
    gone = BridgeError(bridge_error("target_not_found", "No current job has id render:9.").error)
    envelope = await call("jobs.get", {"id": "render:9"}, Client(gone))
    assert isinstance(envelope, Error)
    assert envelope.error["reason"] == "target_not_found"


@pytest.mark.anyio
async def test_follow_waits_until_the_job_ends_and_leaves_a_finished_result_alone(clock):
    client = Client(handle(), ended())
    assert await jobs.follow(client, handle()) == ended()
    quiet = Client()
    assert await jobs.follow(quiet, ended()) == ended()
    assert quiet.calls == []


@pytest.mark.anyio
async def test_follow_stops_at_its_own_bound_and_not_once_acknowledged(clock):
    client = Client(handle())
    still = await jobs.follow(client, handle(), 2500)
    assert still == handle()
    assert clock[0] == 2.5
    acknowledged = handle()
    acknowledged["job"]["acknowledged"] = True
    quiet = Client(ended())
    assert await jobs.follow(quiet, acknowledged) == acknowledged
    assert quiet.calls == []


@pytest.mark.anyio
async def test_a_job_the_host_lost_is_unknown_and_stops():
    lost = {
        "outcome": "unknown",
        "reason": "not_observed",
        "next": "Inspect the files, arranger.list and status; never resend it.",
        "job": {"id": "render:abc:9", "state": "unknown"},
    }
    envelope = await call("jobs.get", {"id": "render:abc:9"}, Client(lost))
    assert isinstance(envelope, Result)
    assert envelope.failed
    assert cli.exit_code(envelope) == cli.EXIT_UNKNOWN


@pytest.mark.anyio
async def test_the_host_poll_may_wait_as_long_as_a_bounce_readback_takes(clock):
    client = Client(ended())
    await call("jobs.get", {"id": "render:1"}, client)
    assert client.calls[0][2] == 60000


@pytest.mark.anyio
async def test_a_write_that_outlives_its_wait_is_a_running_envelope_that_is_not_unknown():
    envelope = await call("export.audio", EXPORT["params"], Client(handle()))
    assert isinstance(envelope, Running)
    assert not envelope.failed
    assert "alternatives" not in envelope.result


@pytest.mark.anyio
async def test_a_write_with_no_native_job_is_still_unknown():
    unknown = {"outcome": "unknown", "reason": "job_failed", "message": "m", "next": "Inspect the files."}
    envelope = await call("export.audio", EXPORT["params"], Client(unknown))
    assert isinstance(envelope, Result)
    assert envelope.failed
    assert cli.exit_code(envelope) == cli.EXIT_UNKNOWN


def test_exit_code_four_is_running_and_the_table_says_so():
    assert cli.exit_code(Running(handle())) == cli.EXIT_RUNNING == 4
    assert cli.exit_code(Result({"outcome": "applied"})) == 0
    assert cli.exit_code(Result({"outcome": "not_applied"})) == 1
    assert any(line.startswith("4  still running") for line in cli.EXIT_TABLE)


def test_mcp_returns_the_handle_without_is_error_and_a_finished_unknown_with_it():
    running = envelope_result(Running(handle()))
    assert running.is_error is False
    assert running.structured_content == handle()
    unknown = envelope_result(Result(ended("unknown", state="unknown")))
    assert unknown.is_error is True
    assert envelope_result(Result(ended())).is_error is False


async def run_batch(script, calls):
    client = Client(by_method=script)
    emitted: list[Any] = []
    return client, emitted, await batch.run(calls, client, emitted.append)


APPLIED = {"outcome": "applied", "verification": "api_readback"}


@pytest.mark.anyio
async def test_a_batch_stops_at_a_running_job_and_is_itself_a_handle():
    client, emitted, envelope = await run_batch(
        {"export.audio": handle(), "transport.set": APPLIED}, [WRITE, EXPORT, WRITE, WRITE]
    )
    assert isinstance(envelope, Running)
    assert [m for m, _, _ in client.calls] == ["transport.set", "export.audio"]
    assert "outcome" not in envelope.result
    assert envelope.result["job"] == handle()["job"]
    entries = envelope.result["entries"]
    assert entries[0] == APPLIED
    assert entries[1] == handle()
    assert entries[2:] == [{"outcome": "not_applied", "reason": "not_reached"}] * 2
    assert envelope.result["next"] == (
        "Call 2 (export.audio) stopped: Follow it with jobs.get render:1; never resend it. Calls 3-4 were not run."
    )
    assert len(emitted) == 4
    assert cli.exit_code(envelope) == 4


@pytest.mark.anyio
@pytest.mark.parametrize("calls", [[EXPORT], [WRITE, EXPORT]])
async def test_a_batch_whose_last_call_is_a_running_job_is_a_handle_not_an_applied_batch(calls):
    _, _, envelope = await run_batch({"export.audio": handle(), "transport.set": APPLIED}, calls)
    assert isinstance(envelope, Running)
    assert "outcome" not in envelope.result
    assert envelope.result["next"].startswith("Call " + str(len(calls)) + " (export.audio) stopped: Follow it")
    assert "not run" not in envelope.result["next"]


@pytest.mark.anyio
async def test_the_batch_method_through_invoke_returns_the_running_envelope():
    client = Client(by_method={"export.audio": handle()})
    envelope = await call("batch", {"calls": [EXPORT]}, client)
    assert isinstance(envelope, Running)
    assert envelope.result["entries"] == [handle()]


@pytest.mark.anyio
async def test_a_stopped_batch_reads_a_running_entry_without_an_outcome():
    result = batch.report([WRITE, WRITE], [Running(handle())])
    assert result["job"]["state"] == "running"
    assert "outcome" not in result


@pytest.fixture
def cli_host(host, monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", str(host.port))
    return host


def answers(host, by_method):
    host.reply = lambda request: {"id": request["id"], "result": by_method[request["method"]]}


@pytest.mark.anyio
async def test_the_cli_exits_four_for_a_running_job_and_prints_the_handle(cli_host):
    answers(cli_host, {"export.audio": handle()})
    out = await cli.execute(["export.audio", json.dumps(EXPORT["params"])])
    assert (out.code, json.loads(out.stdout), out.stderr) == (4, handle(), "")


@pytest.mark.anyio
async def test_the_cli_batch_stops_at_a_running_job_prints_not_reached_rows_and_exits_four(cli_host):
    answers(cli_host, {"export.audio": handle(), "transport.set": APPLIED})
    lines = [json.dumps(c) for c in (WRITE, EXPORT, WRITE)]
    out = await cli.execute(["batch"], stdin=lambda: "\n".join(lines))
    rows = [json.loads(line) for line in out.stdout.splitlines()]
    assert rows == [APPLIED, handle(), {"outcome": "not_applied", "reason": "not_reached"}]
    assert (out.code, out.stderr) == (4, "")
    assert [r["method"] for r in cli_host.requests] == ["transport.set", "export.audio"]


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("answer", "code"),
    [(ended(), 0), (ended("unknown", state="unknown"), 3), (ended("not_applied"), 1), (handle(), 4)],
)
async def test_the_cli_exit_code_of_jobs_get_is_the_original_calls(cli_host, answer, code):
    answers(cli_host, {"jobs.get": answer})
    out = await cli.execute(["jobs.get", "--id=render:1", "--timeoutMs=100"])
    assert (out.code, json.loads(out.stdout)) == (code, answer)


@pytest.mark.anyio
async def test_follow_returns_at_once_when_an_ack_arrives_mid_poll(clock):
    acknowledged = handle()
    acknowledged["job"]["acknowledged"] = True
    client = Client(handle(), acknowledged, ended())
    assert await jobs.follow(client, handle()) == acknowledged
    assert len(client.calls) == 2
    assert {method for method, _, _ in client.calls} == {"jobs.get"}
    assert clock[0] == jobs.POLL_SECONDS


@pytest.mark.anyio
async def test_an_explicit_jobs_get_still_reports_an_acknowledged_job(clock):
    acknowledged = handle()
    acknowledged["job"]["acknowledged"] = True
    client = Client(acknowledged, ended())
    envelope = await call("jobs.get", {"id": "render:1"}, client)
    assert isinstance(envelope, Result)
    assert len(client.calls) == 2


def test_resume_helpers_identify_composed_runs_and_extract_allowed_args():
    run_id = "20261222T010203000000Z-deadbeef"
    tree_running = {
        "job": {"id": "render:1", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/my cache",
    }
    audition_running = {
        "job": {"id": "render:2", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"presets.audition run={run_id} directory=/tmp/aud",
    }
    assert jobs.resume_method(tree_running) == "project.analyzeTree"
    assert jobs.resume_method(audition_running) == "presets.audition"
    assert jobs.resume_method(tree_running, "project.analyzeTree") == "project.analyzeTree"
    assert jobs.resume_method({"job": {"id": "render:1", "state": "running"}}) is None
    assert jobs.resume_method({"runId": "", "next": "project.analyzeTree run="}) is None
    assert jobs.resume_method({"runId": run_id, "next": "jobs.get render:1"}) is None
    assert jobs.resume_args("project.analyzeTree", tree_running) == {"run": run_id, "cacheDir": "/tmp/my cache"}
    assert jobs.resume_args("project.analyzeTree", tree_running, {"limit": 5, "start": 0}) == {
        "run": run_id,
        "limit": 5,
        "cacheDir": "/tmp/my cache",
    }
    assert jobs.resume_args("presets.audition", audition_running, {"reveal": True, "items": []}) == {
        "run": run_id,
        "reveal": True,
        "directory": "/tmp/aud",
    }


@pytest.mark.anyio
async def test_jobs_poll_clamps_rpc_timeout_to_remaining_budget(clock):
    client = Client(handle())
    envelope = await call("jobs.get", {"id": "render:1", "timeoutMs": 2500}, client)
    assert isinstance(envelope, Running)
    assert [timeout_ms for _, _, timeout_ms in client.calls] == [2500, 1500, 500]

    clock[0] = 0.0
    sub_min = Client(handle())
    envelope2 = await call("jobs.get", {"id": "render:1", "timeoutMs": 2050}, sub_min)
    assert isinstance(envelope2, Running)
    assert [timeout_ms for _, _, timeout_ms in sub_min.calls] == [2050, 1049, 100]
    assert clock[0] == pytest.approx(2.05)


@pytest.mark.anyio
async def test_jobs_poll_does_not_issue_extra_request_after_deadline(monkeypatch):
    now = [0.0]

    async def exact_sleep(seconds: float) -> None:
        now[0] += seconds

    monkeypatch.setattr(jobs, "clock", lambda: now[0])
    monkeypatch.setattr(jobs, "sleep", exact_sleep)

    client = Client(handle("rendering"), handle("rendering"), handle("verifying"), bridge_error("deadline", "too late"))
    envelope = await call("jobs.get", {"id": "render:1", "timeoutMs": 2500}, client)
    assert isinstance(envelope, Running)
    assert envelope.result == handle("verifying")
    assert len(client.calls) == 3

    now[0] = 0.0

    async def oversleep(seconds: float) -> None:
        now[0] += seconds + 0.5

    monkeypatch.setattr(jobs, "sleep", oversleep)
    overslept = Client(handle("rendering"), bridge_error("deadline", "should not run"))
    res = await jobs.follow(overslept, handle("rendering"), 1200)
    assert res == handle("rendering")
    assert len(overslept.calls) == 1

    now[0] = 0.0

    async def almost_deadline(seconds: float) -> None:
        now[0] += max(0.0, seconds - 0.0002)

    monkeypatch.setattr(jobs, "sleep", almost_deadline)
    early = Client(handle("rendering"), bridge_error("deadline", "should not run"))
    res2 = await jobs.follow(early, handle("rendering"), 500)
    assert res2 == handle("rendering")
    assert len(early.calls) == 1


@pytest.mark.anyio
async def test_follow_running_returns_error_envelope_on_invalid_port(monkeypatch):
    monkeypatch.setenv("BITWIG_AGENT_PORT", "99999")
    envelope = await follow_running(Running(handle()))
    assert isinstance(envelope, Error)
    assert envelope.usage is True
    assert envelope.error["code"] == "invalid_params"


@pytest.mark.anyio
async def test_resume_loop_sleeps_remaining_poll_interval_when_clock_advances_slightly(monkeypatch):
    run_id = "20261222T010203000000Z-deadbeef"
    running: dict[str, Any] = {
        "job": {"id": "render:1", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/tree",
    }
    done: dict[str, Any] = {"runId": run_id, "findings": [], "nodes": []}
    now = [0.0]
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(jobs, "clock", lambda: now[0])
    monkeypatch.setattr(jobs, "sleep", fake_sleep)

    replies = iter([running, done])

    async def slightly_advancing(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        now[0] += 0.01
        return next(replies)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", slightly_advancing)
    fake_client: Any = Client()
    settled = await follow_running(
        Running(running),
        FollowOptions(method="project.analyzeTree", client=fake_client, timeout_ms=5000),
    )
    assert isinstance(settled, Result)
    assert settled.result == done
    assert sleeps == [pytest.approx(jobs.POLL_SECONDS - 0.01)]

    now[0] = 0.0
    sleeps.clear()

    async def past_budget(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        now[0] += 10.0
        return running

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", past_budget)
    expired = await follow_running(
        Running(running),
        FollowOptions(method="project.analyzeTree", client=fake_client, timeout_ms=1000),
    )
    assert isinstance(expired, Running)
    assert sleeps == []


def test_batch_running_helpers_preserve_composed_run_metadata():
    run_id = "20261222T010203000000Z-deadbeef"
    audition_running: dict[str, Any] = {
        "job": {"id": "render:2", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"presets.audition run={run_id} directory=/tmp/my dir",
    }
    calls = [
        WRITE,
        {"method": "presets.audition", "params": {"directory": "/tmp/my dir", "limit": 5, "items": []}},
        WRITE,
    ]
    reported = batch.report(
        calls,
        [
            Result(APPLIED),
            Running(audition_running),
            Result({"outcome": "not_applied", "reason": "not_reached"}),
        ],
    )
    assert reported["runId"] == run_id
    assert reported["job"] == audition_running["job"]
    assert jobs.running_batch_index(reported) == 1
    assert jobs.running_batch_index(audition_running) is None
    assert jobs.running_batch_index({"entries": [APPLIED]}) is None
    assert jobs.resume_method(reported) == "presets.audition"
    assert jobs.resume_method(reported, "batch") == "presets.audition"
    assert jobs.resume_args("presets.audition", reported) == {"run": run_id, "directory": "/tmp/my dir"}
    assert jobs.resume_args("presets.audition", reported, {"calls": calls}) == {
        "run": run_id,
        "directory": "/tmp/my dir",
        "limit": 5,
    }
    assert jobs.batch_entry_method(reported, 1, {"calls": calls}) == "presets.audition"
    assert jobs.batch_entry_method(reported, 1) == "presets.audition"

    no_entry_next = {
        "job": audition_running["job"],
        "runId": run_id,
        "next": "Call 1 (presets.audition) stopped: still running",
        "entries": [{"job": audition_running["job"], "runId": run_id}],
    }
    assert jobs.resume_method(no_entry_next) == "presets.audition"
    assert jobs.batch_entry_method(no_entry_next, 0) == "presets.audition"

    raw_batch = {
        "job": handle()["job"],
        "next": "Call 1 (export.audio) stopped: Follow it with jobs.get render:1.",
        "entries": [handle()],
    }
    assert jobs.resume_method(raw_batch) is None
    assert jobs.batch_entry_method(raw_batch, 0) == "export.audio"
    bare_job_batch = {"job": {"id": "render:1", "method": "export.audio", "state": "running"}, "entries": [handle()]}
    assert jobs.batch_entry_method(bare_job_batch, 0) == "export.audio"
    no_method_batch = {
        "job": {"id": "j:1", "state": "running"},
        "entries": [{"job": {"id": "j:1", "state": "running"}}],
    }
    assert jobs.batch_entry_method(no_method_batch, 0) == "call"


@pytest.mark.anyio
async def test_follow_running_on_batch_reports_on_step_and_handles_acknowledged_and_error(monkeypatch, clock):
    run_id = "20261222T010203000000Z-feedface"
    tree_running: dict[str, Any] = {
        "job": {"id": "render:9", "method": "export.audio", "state": "running"},
        "runId": run_id,
        "next": f"project.analyzeTree run={run_id} cacheDir=/tmp/tree",
    }
    tree_done: dict[str, Any] = {
        "outcome": "applied",
        "verification": "file_readback",
        "runId": run_id,
        "nodes": [],
    }
    calls = [WRITE, {"method": "project.analyzeTree", "params": {"cacheDir": "/tmp/tree"}}, WRITE]
    batch_running = batch.report(
        calls,
        [Result(APPLIED), Running(tree_running), Result({"outcome": "not_applied", "reason": "not_reached"})],
    )

    replies = iter([tree_running, tree_done])

    async def fake_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        return next(replies)

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", fake_tree)
    steps: list[Envelope] = []
    settled = await follow_running(
        Running(batch_running),
        FollowOptions(method="batch", params={"calls": calls}, client=Client(), on_step=steps.append),
    )
    assert isinstance(settled, Result)
    assert settled.result["outcome"] == "not_applied"
    assert settled.result["reason"] == "not_reached"
    assert settled.result["entries"] == [APPLIED, tree_done, {"outcome": "not_applied", "reason": "not_reached"}]
    assert len(steps) == 2
    assert isinstance(steps[0], Running)
    assert steps[0].result["runId"] == run_id
    assert isinstance(steps[1], Result)
    assert steps[1].result == settled.result

    async def err_tree(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
        raise bridge_error("invalid_params", "No stored run.")

    monkeypatch.setitem(composed.HANDLERS, "project.analyzeTree", err_tree)
    err_steps: list[Envelope] = []
    errored = await follow_running(
        Running(batch_running),
        FollowOptions(client=Client(), on_step=err_steps.append),
    )
    assert isinstance(errored, Error)
    assert errored.error["reason"] == "invalid_params"
    assert len(err_steps) == 1
    assert isinstance(err_steps[0], Error)

    acked_entry = {**tree_running, "job": {**dict(tree_running["job"]), "acknowledged": True}}
    acked_batch = {
        **batch_running,
        "entries": [APPLIED, acked_entry, {"outcome": "not_applied", "reason": "not_reached"}],
    }
    res_acked = await follow_running(Running(acked_batch), FollowOptions(client=Client()))
    assert isinstance(res_acked, Running)
    assert res_acked.result["job"]["acknowledged"] is True


@pytest.mark.anyio
@pytest.mark.parametrize(
    "terminal",
    [
        {"job": {"id": "render:1", "method": "export.audio", "state": "completed"}},
        {"outcome": "bogus", "job": {"id": "render:1", "method": "export.audio", "state": "completed"}},
        {"outcome": [], "job": {"id": "render:1", "method": "export.audio", "state": "completed"}},
    ],
)
async def test_follow_running_batch_fails_closed_when_terminal_job_lacks_valid_outcome(clock, terminal):
    batch_running = batch.report([WRITE, EXPORT], [Result(APPLIED), Running(handle())])
    settled = await follow_running(Running(batch_running), FollowOptions(client=Client(terminal)))
    assert isinstance(settled, Result)
    assert settled.failed is True
    assert settled.result["outcome"] == "unknown"
    assert settled.result["reason"] == "transport"
    assert "Never resend it." in settled.result["next"]
    assert settled.result["entries"][0] == APPLIED
    assert settled.result["entries"][1]["outcome"] == "unknown"
    assert settled.result["entries"][1]["reason"] == "transport"
    assert settled.result["entries"][1]["job"] == terminal["job"]
