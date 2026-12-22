# Subagents and scripting

Use read-only mode for parallel inspectors, keep one writer, validate batches offline, and catch `BridgeError` separately from `NotApplied` and `UnknownOutcome`.

## Read-only subagents and inspection

Multiple read-only inspectors can run safely alongside one writer when they never mutate Bitwig or move selection:

- CLI: `bitwig-agent --read-only song view --level=0` or `bitwig-agent --read-only tracks list`.
- MCP: launch `bitwig-agent-mcp --read-only` so write tools are hidden from MCP tool listing and refused with `refused`/`read_only`.
- Python: `bitwig_agent.connect(read_only=True)` (or `bitwig_agent.AsyncBitwig(read_only=True)`).

Read-only mode blocks all Bitwig-mutating calls, `batch`, `notes.get` (which can grab selection on non-native paths), `presets.audition`, `audio.capture`, `audio.route`, `grid.probe`, and live `project.analyzeTree` runs without an already-finished cached `run`. Offline local-file tools (`audio.excerpt`, `audio.ab`, `audio.exportReference`, `grid.render`) remain allowed unless `allow_local_files=False`.

## Offline batch validation and viewHash guards

Validate generated batches before touching Bitwig:

```sh
bitwig-agent batch --check @plan.jsonl
```

`--check` validates every call and checks arranger `clips.insert` overlaps offline without opening TCP (exit 0 when valid, exit 2 with refusal details on stderr). To guard a batch against concurrent project edits, pass `expectViewHash` from `song.view` level 0 (`bitwig-agent batch --expectViewHash="$HASH" @plan.jsonl`); a mismatch refuses the batch with `stale`/`target_changed` before dispatching any write.

## Thin Python API

Use `bitwig_agent.connect()` for sync scripts and `bitwig_agent.AsyncBitwig()` inside an existing event loop:

```python
import bitwig_agent

with bitwig_agent.connect() as bw:
    tracks = bw.tracks.list()
    bass = bitwig_agent.ref_of(tracks, "Bass")
    vh = bw.song.view(level=0)["source"]["viewHash"]
    with bw.batcher(expectViewHash=vh) as b:
        b.tracks.set(target=bass, mute=False)
        b.transport.set(tempo=120.0)
```

- Dotted namespaces keep exact protocol camelCase names; Python keywords use a trailing underscore (`bw.clips.import_(...)`, `from_=...`, `in_=...`).
- `bw.validate_batch(calls)` and `bitwig_agent.validate_batch(calls)` run offline preflight validation with zero TCP calls.
- `bitwig_agent.find_one(rows, name=...)` and `bitwig_agent.ref_of(result, name, key=...)` perform pure offline lookup and raise `LookupError` on missing or ambiguous names.
- Never catch `UnknownOutcome` as a retryable failure. `NotApplied` and `UnknownOutcome` do not inherit from `BridgeError`: on `UnknownOutcome`, stop, inspect the state named by `.next`, and never resend the write.
- A long-running job returns `RunningJob` (a `dict` subclass); follow it with `bw.wait(job)` rather than resending.
