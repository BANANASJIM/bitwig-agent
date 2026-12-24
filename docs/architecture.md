# Architecture and ownership

Bitwig Agent is a **thin, bounded control bridge**, not a music-planning service, autonomous session manager or complete project model. The agent chooses a plan within the user's permission, discovers current targets, issues a request and interprets the observed result. Bitwig owns project state and the audio engine. The bridge owns transport, validation, bounded observations and domain-specific admission/completion checks.

This guide describes the public Python/Java implementation. [PROTOCOL.md](../PROTOCOL.md) remains the detailed contract for fields, limits, side effects and recovery boundaries; [VERIFICATION.md](../VERIFICATION.md) describes evidence rather than architecture promises.

## Interfaces and process boundaries

| Boundary | Interface | Owner and responsibility |
|---|---|---|
| Human to agent | Task, scope and explicit permissions | Human owns acceptance and permission; agent owns planning and evidence interpretation |
| MCP client to Python adapter | MCP over stdio | Client launches `bitwig-agent-mcp`; adapter exposes the shared catalog and returns structured/text envelopes |
| CLI to Python client | `bitwig-agent` | Same catalog/validation, with offline help and host-facing calls; stdout data, stderr error, exit code from the outcome |
| Python to Java extension | One newline-delimited JSON request/response per loopback TCP connection | Correlation, bounds, deadlines and error/outcome preservation; no replay |
| Python to PipeWire on Linux | Local PipeWire and PulseAudio commands | `audio/pipewire.py` manages the saved route and recorder links. Commands run in worker threads. |
| Python to Core Audio on macOS | Private per-instance Unix socket and local helper | `audio/mac_app.py` builds, signs and launches the bundled `coreaudio.m` and serializes operations. `audio/coreaudio.py` checks the selected host and publishes verified files. The helper selects one child engine, owns a private process tap and starts a tap-only aggregate device during capture. |
| Network handler to controller host | Scheduled domain operation | Java validates and schedules; network threads do not operate the host model |
| Controller/private native model | Public Controller API or exact-version native adapters | Domain-specific target checks, observation and write admission; Bitwig remains the state authority |
| User to extension installation | `bitwig-agent-install` | Separate filesystem operation, matching release assets, checksum check and backup; not a DAW operation |

The extension binds `127.0.0.1:61172`; the Python client connects to IPv4 loopback. The endpoint is **unauthenticated**. Any local process able to connect can control the host. Refs and `expect` values protect against some stale targeting; they are not credentials. Do not expose or forward the port to a network. `BITWIG_AGENT_PORT` sets the port on both sides: the Python client connects to it and the Java listener binds it.

## Python ownership

| Public source | Responsibility |
|---|---|
| [`protocol/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/protocol) | One module per domain: strict typed request models with cross-field constraints plus that domain's catalog entries (descriptions, examples, read-only hints); the registry and validation are used by both adapters |
| [`client.py`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/client.py) | `HostClient` protocol, `is_read_only()` query, bounded strict JSON, one-shot loopback requests, unique correlation IDs, response validation and conservative outcomes |
| [`core/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/core) | The one call path and discovery data both front ends use: `invoke` validates, dispatches to the host client or a composed handler and wraps the outcome in an envelope; `views` reads the method table; `composed` maps the client-side tool names to their handlers; `batch` runs several calls through `invoke` under the batch rule (the `batch` method of both front ends); `jobs` follows a long job for `jobs.get` and for composed tools that render; `shaping` and `rows` give the row output (`format`, `fields`) of every method whose spec declares a record list |
| Composed tools: [`grid/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/grid), [`audio/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/audio), [`project_analysis/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/project_analysis), [`song/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/song), [`analysis_tree/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/analysis_tree), [`presets_audition/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/presets_audition), `presets.py`, `configured_insert.py`, `device_catalog.py`, `file_import.py`, `modulator_docs.py`, `diagnostics.py` | Client-side tools registered in `composed.HANDLERS`: they call the host through `HostClient` (`BridgeClient`) or read the local Bitwig install and audio files, and never touch the host model directly. `song` depends inward on `project_analysis` and `analysis/`, never the reverse; ranges in `analysis_tree` are files, never genre defaults. `presets_audition` (`presets.audition`) depends inward on `analysis_tree` (its bridge `Host`, the export request, the stem measurement and the run folders), `song` (the baseline view) and `analysis/`; `analysis_tree` imports nothing of it. Each package's modules and their roles are in its module docstrings |
| [`analysis/`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/analysis) | The analysis core every analysis tool shares, stdlib only: sections and spans (in beats or seconds, with a tempo map and a meter), the `Metric` protocol with one `REGISTRY` and one result envelope, and pitch/key helpers. Two domains plug in below it: `audio/` (metrics registered as `audio.<mode>`, scope span) and `project_analysis/` (the arrangement read into a neutral song model; metrics registered as `project.<name>`, scope whole). Adding a metric: write a module with a pure `compute` and its `Metric` (with `resolution` for every field that is a measurement: `audio.compare` compares exactly the fields declared there), register it (`_register` in `audio/analysis.py`; `MODULES` in `project_analysis/metrics/__init__.py`), add its name to the tool's protocol list in `protocol/analysis.py` (`tests/test_analysis_registry.py` fails until registry and protocol agree), test the compute on hand-built input, and describe it in PROTOCOL.md and the CHANGELOG. Loading, sections and the envelope stay untouched. `paging` is the one `offset`/`limit` page helper that `song/` and `analysis_tree/` both import, so neither depends on the other for it |
| [`frontends/mcp.py`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/frontends/mcp.py) | MCP tool discovery and invocation over stdio (`bitwig-agent-mcp`, optional `--read-only`); the exposed methods plus `help`; the result (or error) object is the structured content and its text |
| [`frontends/cli.py`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/frontends/cli.py) | CLI argument parsing, help layout, `--read-only`, `bitwig-agent batch --check`, and exit codes on top of `core` (`bitwig-agent`) |
| [`frontends/python.py`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/frontends/python.py) | Thin sync/async Python API (`Bitwig`, `AsyncBitwig`, `connect`, `batcher`, offline `validate_batch`, `find_one`, `ref_of`) over `core`, with generated typing stubs in `frontends/_namespaces.pyi` |
| [`install.py`](https://github.com/BANANASJIM/bitwig-agent/blob/main/src/bitwig_agent/install.py) | Release-version extension download/copy, integrity check, backups and printed MCP configuration |

For live audio, `audio/live.py` selects one driver per request. Capture and Grid probes share transport, solo, cleanup and result handling. A probe checks the source before editing cables. PipeWire checks again when recording begins, while Core Audio holds its prepared tap across the edits. `audio/checks.py` validates readiness, capture targets and host results. `audio/offline.py` loads optional dependencies and analyzes files without either live driver.

A composed tool is a handler `(client, args, timeoutMs)` that calls host methods by name through the bridge client, so the extension validates, admits and refuses each of those calls as it would an outside caller's, and its own result follows the same outcome rules ([PROTOCOL.md](../PROTOCOL.md#results-errors-and-recovery)). The tools that render (`project.analyzeTree`, `presets.audition`) share one pattern: `analysis_tree.execute.Host` spends the request's `timeoutMs` as the budget of the whole call and follows the render with `core/jobs`; one `export.audio` job renders every stem; each file is measured through `audio.analyze` in a process pool with a metric cache (`analysis_tree.pool`, `analysis_tree.cache`); and each run gets a folder with a `runId` that `run=` pages or resumes without rendering again. `presets.audition` also writes each step to its run's `manifest.json` before dispatching it, so a stored run never repeats a write whose outcome it did not see. A spec's `records` names the rows (`tree.nodes`, `items`) that row output prints.

Known couplings in the composed tools (follow-up; no test enforces the direction yet):

- `presets_audition` imports the shared render-and-measure helpers (`Host`, `export_params`, `files_by_source`, `measure_stems`, `tempo_args`) from `analysis_tree.execute`, the `project.analyzeTree` handler module, rather than from a module both tools own; it keeps its run folders through `analysis_tree.cache` with its own `audition` root.
- `presets_audition.steps` uses `project_analysis.metrics.mixer.silent` to tell whether a send is active.

The catalog is not a planner. Tool examples are schema examples, not live target IDs. Tool annotations are hints, not authority or a proof that a call has no side effects. For example, `clips.insert` selects a clip (and so does `notes.get` without the native note binding).

Python rejects invalid arguments before dispatch, including unknown fields and inappropriate value types. Java independently validates the transport and domain request; calling TCP directly does not remove host-side checks. The maintained Python dependency range is Python 3.11+, `mcp>=2.3.0,<3`, `pydantic>=2.12,<3` and `wcwidth>=0.3,<1` (display width of names in the text views); the source lockfile selects exact development versions. The adapter uses the SDK 2 low-level constructor handlers and explicit result models. SDK attributes use snake_case; MCP wire fields retain their camelCase aliases, and the shared validator—not SDK convenience wrapping—owns argument validation. Package dependency resolution and native host compatibility are different concerns.

## Java ownership

The main sources are under [`extension/src/main/java/dev/bitwigagent`](https://github.com/BANANASJIM/bitwig-agent/tree/main/extension/src/main/java/dev/bitwigagent).

| Package (`dev.bitwigagent.…`) | Owns |
|---|---|
| (root) | Composition only: `BitwigAgentExtension`, its definition and `HostBridge` wire services, modules and adapters |
| `rpc` | `RpcServer`: framing, bounds, admission; imports only `core` |
| `core` | Shared mechanisms: method specs and schema validation, refs, errors and outcomes, params and results, batch, scheduling, holds, value/match/position rules, display solving |
| `host` | Shared host observations and services: track window and refs, project state, transport safety, selection lease, device sources, request snapshots |
| `grid`, `device`, `launcher`, `arranger`, `mix`, `project`, `render`, `routing`, `automation`, `transport`, `actions`, `recovery` | Domain modules and their host-free rules, one package per domain |
| `nativehost` | Version-gated native bindings: the only package that reflects into the host; host names come from the selected version's name table; `NativePorts` builds every adapter |

Tests mirror these packages. Domain packages mirror the Python `protocol/` modules, grouped as `device` (devices, chains, parameters, modulators), `launcher` (launcher, scenes, clips, notes), `arranger` (arranger, markers), `mix` (tracks, meters) and `project` (status, context, project).

Java `core` holds the extension's shared protocol mechanisms; Python `core` is the front-end-independent invoke/views layer.

Known couplings (follow-up; `tests/test_java_packages.py` is tightened once they are gone):

- `nativehost` adapters still import domain types (for example `NativeRoutingAccess` uses `routing.RoutingPort` records and `routing.RoutingEntry`), but build no JSON and call no domain rules; `NativeAutomationAccess` reads and writes points and lists a track's lanes (it imports `host.DeviceSources` to resolve device parameters).
- `core.HostOperation` implements `rpc.RpcServer.Expiring`.
- `core.Results` takes `host.ProjectState.Readiness`.
- `host.DeviceSources` calls `device.NativeChains.nested`.
- `nativehost.NativeGridInsertionAccess` checks the origin of the root `BitwigAgentExtension`.
- `launcher` and `arranger` import each other, and so do `grid` and `device`.

Responsibilities by class:

- `BitwigAgentExtension` creates the bridge/listener, forwards controller flushes and closes services on exit.
- `RpcServer` owns transport framing, admission, async reply dispatch (`workers` and `replies` pools sized to `MAX_IN_FLIGHT = 16`), and bounded response delivery (oversized responses report `out_of_bounds`). It does not own project state, selection or domain business logic.
- `core.MethodSpecs` reads the `protocol.json` bundle generated from the Python `protocol/` package (method names, timeouts, write/engine flags). `HostBridge` registers each `HostModule` by method name, fails at start-up if the bundle and the registered handlers differ, checks every request against the method's exported JSON Schema (`core.SchemaValidator`, which also fills schema defaults and refuses to load a schema using a keyword it does not implement), routes validation to the owning module and schedules each `HostOperation` through the `Scheduler`. Each module still validates its own parameters in `HostModule.validate`.
- Shared host state is split by job, and `HostBridge` passes each module only the services it uses:
  - `Scheduler` owns the one clock, deadlines, `schedule`, `poll`, and `runNative`/`afterNative` document-thread marshaling (with `RpcException.isBindingUnavailable()` for missing bindings), so no module times its own loop.
  - `TrackWindow` owns the fixed track, device and parent banks and slot lookup by track id.
  - `ProjectState` owns project readiness, the modified flag and the audio engine.
  - `TransportSafety` owns the single rule set for recording, automation-write and playing state, including the `transport.set` recording guard. A method's required transport state is declared in its `requires` (`notRecording`, `stopped`, `projectReady`, `engine`) and admitted in `HostBridge.preflight`, before the module runs, from the enqueue observation and the current one (`HostOperation.transport` carries it). Modules do not admit again: `TransportSafety.recheck(op)` re-checks the declared state in flight and fails as an internal error for a method that declares none, so a module guard always has its declaration; `TransportSafety.atLeast(op, level)` is the request-dependent stricter case (`clips.set` Next Action, display solves, arranger targets).
  - `SelectionLease` owns the editor selection that launcher cursor operations bind, and `LauncherStructureLock` says what pins launcher slot rows.
  - `nativehost.NativePorts` is the one place native adapters are built: a `core.PortHandle` per port (the domain module's `Access` interface), which binds on first use and keeps the binding or its `native_unavailable` refusal; a cancelled request is not kept. Domain packages never import `nativehost` (`tests/test_java_packages.py`); tests pass `PortHandle.of(fake)`.
  - `Holds` owns every unresolved or in-flight write: `status` lists them, writes in the domain are refused while one stands, and `AckModule` (`ack`) releases an unresolved one. `JobsModule` (`jobs.get`) reports at once the long jobs that in-flight holds stand for; the client's `core/jobs` waits on it, so `jobs.get` is a composed method.
- `HostOperation` tracks deadlines and turns a failure after dispatch into an unknown result. Host API work crosses the scheduler boundary rather than running on the network thread.
- The device domain is split by what it proves. `DeviceListModule` lists a track's or a chain's devices; `DeviceChainModule` lists chains and owns the observed-delta verification of `devices.insert`/`delete`/`move` for a root chain and for a layer chain (`DeviceChainEdit` is the pure rule set); `DeviceModule` reads, bypasses and selects one device; `RemoteModule` owns each root device's own Remote Controls page (`devices.remote.get`, the internal page switch and the control write that `parameters.set` routes to it), receiving its native value and page collaborators by constructor injection (`NativeValues`, `HostModule nativePages`); `ParameterModule` lists and writes direct parameters.
- `DeviceSources` owns fixed root device addresses and continuity observations, resolves root device refs, and (`DeviceSources.Native`) corroborates a root device's native owner. `NativeChains` resolves chain refs and devices inside chains on the document thread for each request (walk from the verified root, chain by UUID, device by index, ref compared there; `NativeChainAccess` holds the descriptors), and `NativeChainEdits` inserts, deletes and moves inside a chain, proving each edit by the chain's device objects. `ParameterModule` owns continuously observed source-specific direct-parameter data and writes one parameter by ref; no request depends on another, so there is no shared binding. Its `DirectParameterValueDisplayObserver` per device proxy observes no parameter at rest: a list asks for the ids it returns and a `{display}` write for the one it solves, and each stops observing when its request ends.
- Refs (protocol 0.5): `core.Refs` builds every kind and compares a requested ref with the one found at its location, by the field roles the Python `protocol/refs.py` exports in the bundle. `TrackRefs`, `DeviceSources` and `ParameterResolver` (one branch per parameter owner: device, Remote Controls page, modulator, Grid module, track) locate the object, comparing every ancestor device before looking below it; a ref that locates nothing is `target_not_found` with `next` naming the read for its variant. Grid module and modulator parameters are bound on the document thread through `ParameterResolver.ModuleOwners` (implemented by `GridSnapshotReader` and `ModulatorEditor`). Native readers capture a device from its resolved `DeviceSources.Source`, never from a separately passed track id. A `RequestSnapshot` taken right before dispatch turns a later change into `target_changed` (an error before dispatch, an unknown result after). `Positions` resolves `"start"`/`"end"`/`{before}`/`{after}` to an index; `ValueInput`, `ValueMatch` and `Batch` are the shared write-value, match and batch rules.
- Discovery (`status`, which collects each module's `HostModule.status` section and, with `detail:"full"`, the implemented surface), track and device lists, Actions, transport, mix, devices and Launcher/MIDI have separate domain modules and observations. Their result semantics differ: a dispatch-only Action is not equivalent to an acknowledged parameter change.
- `GridModule` routes requests through a typed `ROUTES` dispatch table and separates target/RPC guards from bounded graph serialization and scalar, boolean-panel and topology writers. `GridTopologyQuarantine` serializes native topology lifetimes and keeps one quarantine record per Grid device, released only by `ack` after a graph re-check.
- `ProjectModule` owns `project.save` (the save pipeline on the project's own file, with or without `collect`, falling back to the public Save action when the native pipeline is unavailable) and `project.saveAs`; `ProjectSaveAsPlan` mirrors the native folder rules host-free and `NativeProjectSaveAsAccess` calls the dialog-free save pipeline with a completion callback.
- `MidiExportModule` owns `export.midi`: it refuses an existing path or a missing folder, starts Bitwig's Export MIDI job through `NativeMidiExportAccess` and reads the file back with its own `ByteBuffer` SMF parser (`MidiFileReadback`, no `java.desktop` dependency); `NativeProjectWindow` resolves the project window both native file pipelines take.
- `device.PresetSaveModule` owns `presets.save`: it resolves the device through `NativeChains`, fills the preset document's metadata, refuses an existing path or an unwritable folder, starts Bitwig's save job through `NativePresetAccess` and polls the document until the job has ended.
- `device.SamplerModule` owns `devices.sampler.get`, the slice edits, `devices.sampler.slicing.set`, `devices.sampler.load` and `devices.sampler.set` (a sample's root key, key tracking and slice trigger, as `Tuning`): it resolves the device through `NativeChains`, reads the Sampler's sample resource through `NativeSamplerAccess` (plain slices, zones and sample records), checks each slice edit against `SliceEdit`, the host-free rule for the slice starts the edit must leave, and computes slicing changes as `SlicingSettings` (the mode and each mode's own setting, also used by `clips.slice to:slicedSampler`). `ZoneEdit` owns `devices.sampler.zones.set`: the zone compare-and-set and its range rules.
- `RenderModule` owns `export.audio` and `tracks.bounce` (followed with `jobs.get`); `RenderPlan` names the output files and checks their headers host-free, and `NativeRenderAccess` starts the native render jobs and exposes their completion latch, binding audio export lazily (`NativeExportCall`) so bounce still works if export does not bind (bounce readback reuses `NativeArrangerAccess`).
- `MixModule` owns `tracks.get/set/select/sends.set` and the `brief` row `context.get` uses, delegating field definitions and readback state to `MixField` and `MixState`; `TrackLifecycleModule` owns `tracks.insert/duplicate/group/delete` with a unified `attributeTrack` observation loop (a named group is created and named inside one native transaction, so one Undo; `tracks.insert` also takes an anchor inside a group and puts the track into it, attributed `inside_group`); `TrackParents` and `NativeTrackParentsAccess` read the native parent of the groups the public proxies cannot place, before every request that reads the track tree (`trackParents` in `protocol.json`); `MeterModule` owns `meters.get`; `AutomationModule` owns `automation.points.get/set`, `automation.clips.insert` and `automation.lanes.list`, and resolves its parameter ref (a track's volume or pan, a device's direct parameter, or a Grid module parameter) through `ParameterResolver`; `AutomationPlan` is the pure planner its port runs inside the native transaction (compat layer §2.2 rule 6).
- Routing is split in three (compat-layer slice C5). `routing.RoutingPort` returns domain records (`TrackRouting`, `Chooser`, `Choice`, `Component`, `Change`, `Edit`). `RoutingModel` holds the domain rules: kinds, the write plan (expect, kind admission, self-routing and same-track pair cycle rules), outcomes and result shapes. `RoutingModule` owns `tracks.routing.*` and `devices.sidechain.*` orchestration (bank/device targets, holds, quarantine) and writes provenance once from `RoutingPort.provenance()` (`core.NativeProvenance`). The adapter `nativehost.NativeRoutingAccess` resolves entries to host objects, keeps Bitwig's own accepts check (returned as `Edit.rejected`, which the domain maps to `routing_cycle`), runs the domain plan inside `edit(plan)` and reads every write back by identity; `nativehost.NativeHardwareInputs` binds the hardware input keys lazily on first use. Hardware audio buses and controller note inputs are input entries by stable id; the required transport state of the writes is declared in `requires`.
- `ClipModule.record()` starts a launcher slot recording (`clips.record`): it requires the track observed armed and an active engine, and is allowed while recording is on.
- `LaunchClock` (launcher) schedules `clips.launch`, `scenes.launch` and `launcher.stop` with `at`: it checks the request against the observed play position, tempo, time signature and default launch quantization before anything is sent, sends half a quantization step before the beat and hands the module's observation over once the beat has passed. The modules own what is sent and what is read back. Launches are allowed while recording, so Global Record captures a launcher performance.
- `ModulatorModule` answers `modulators.list`/`get` from `ModulatorEditor` (typed rows with refs) and `ModulatorSnapshotReader` (bounded, nonloading string-panel rows). They share root target/read-context machinery, not Grid write authority.
- `ModulatorEditModule` (RPC boundary), `ModulatorEditor` (ref resolution, `expect`, dispatch, readback) and `NativeModulatorEditAccess` (descriptors) own device-modulator edits, including the control writes `parameters.set` routes to them and `modulators.steps.set`, which writes a Steps modulator's values through the Grid steps array binding (`NativeStepArrayAccess`). They reuse the Grid parameter reader for typed values and Grid targets, and the Grid parameter/topology context checks, but not Grid write authority or topology quarantine.

`NativeTrackResolver` maps a public track proxy to its native track model and identity for the render and automation accessors. `NativeHost` is the gate `NativePorts` opens on the first request that needs native access. It selects the `shared/host.json` entry for the exact host version, checks the loaded JAR CodeSource/hash/ClassLoader against it, and resolves every binding through that entry's name table (`shared/names_<version>.json`: semantic keys such as `app.singleton` mapped to obfuscated host classes and to members with their JVM descriptors) before private dispatch. Binding code names host symbols only by those keys; the descriptors are checked against the code's types offline (the real-jar port test), not at runtime. A key an entry lacks (or marks explicitly absent via `NativeHost.Access.decidedAbsent()`) fails only the features that use it; keys added after an entry shipped are resolved on first use (`LazyBinding`), not in an adapter's constructor, and structural host differences across versions are isolated in dual-version adapters (`NativeEditorContext`, `NativeSampleRange`, `NativeExpressionKinds`, `NativeExportCall`, `NativeSelectionCommands`, `NativeModulationMap`). Native target/read-context helpers corroborate ownership and lifecycle. Grid and modulator availability remains independently reported; successful read binding does not enable a writer.

Each supported host has one unnamed-package insertion class, `extension/src/host/<version>/BitwigAgentGridInsertion_<version>.java`, compiled against that version's jar (the build checks the jar's SHA-256 against `host.json`). The unnamed package is intentional: the native superclass is in that package and the loader expects the exact per-version class name. It is a narrow insertion boundary, not another transport, planner or generic transaction framework.

## Request lifecycle and outcomes

1. The agent inspects the installed method schema and obtains fresh discovery/target data. The user, not a token or tool description, supplies authorization.
2. Python validates and creates a bounded JSON request with a unique `id` and `timeoutMs`. IDs correlate replies; they are not persistent idempotency keys.
3. The loopback transport admits the request and Java validates/routes it. Host work is scheduled with a monotonic deadline; deferred mutations check that deadline too.
4. The domain rechecks the relevant target, context and safety observations. If eligible, it dispatches the operation and observes the method-specific evidence.
5. The reply is a result or an error. A preflight refusal changes nothing. A toolkit failure during a write may leave an `unknown` outcome (CLI exit 3). MCP sets `isError` for errors, `unknown` and `not_applied`. Read the reply before deciding what to do.

Outcomes, errors, holds and recovery are defined once in [PROTOCOL.md](../PROTOCOL.md#results-errors-and-recovery); a transport timeout after a write's dispatch is an `unknown` result, never "failed, therefore retry."

The deadline is not cancellation or rollback. The client adds a short response-delivery grace without extending/replaying the host request. It never retries automatically. One call can have several native effects, and undo-aware native dispatch does not establish one-call/one-Undo grouping.

On uncertainty, stop the writer, retain the response and ownership record, and reconcile through authorized inspection. Never repeat an unknown write through the API or GUI. An unknown write may leave a hold that is released by `ack` after inspection, never by a restart (which proves no rollback); native topology lifetimes have specific rules. Topology admission can survive extension classloader replacement in the same JVM. Follow the exact [protocol recovery boundaries](../PROTOCOL.md#grid-concepts), not an improvised reset.

## What a target means

A target is a structured ref taken from a read: it holds the fields that locate the object and the ones the host compares with what it finds there, ancestors included (`bitwig-agent help refs`; the field roles are in `protocol/refs.py`). Optional `expect` values compare current values before a write. A mismatch is `stale` and nothing is written. These checks reject important stale-target cases, but are not persistent physical identity, a project revision lock or atomic exclusion of all host/user activity.

Names can change, same-metadata replacement can be ambiguous, and module/modulator UUIDs can change on reopen. Reacquire all relevant bindings when targets or project lifetimes change. `null`/unreadable/unsupported data is unknown, never an empty collection, zero, false or permission by default.

## Bounded coverage and compatibility

- Track and scene windows come from `src/bitwig_agent/protocol/limits.py` through the protocol bundle; root devices are 16 per track and sends 32. Chains of layer devices are not observed through proxies: `NativeChains` walks them in the native document from a verified root device on every request. `project.read` pages track rows (`offset`/`limit`); other reads keep their own windows.
- A Grid page's `window.complete` is page coverage. Whole-result coverage may still be partial, and stored connections are not proof of the active DSP graph.
- With the native note binding, `notes.get` reads a clip's note rows exactly and selects nothing. The public fallback reads the 1/128-beat note grid of the selected clip (`exact:false`, one onset per cell); its grid settling is not a general acknowledgement barrier.
- String panels are written only through `grid.apply` (Grid modules, e.g. Comment TEXT). Arranger clips (`arranger.list` and the arranger forms of `clips.*`), automation points on the arranger and in automation clips, a clip's own included (`automation.points.*`, `automation.clips.insert`) and track routing/device sidechains (`tracks.routing.*`, `devices.sidechain.*`, bank tracks only; hardware inputs by id, hardware outputs deferred) use version-gated native access; dedicated master/cue tools are outside the structured surface.
- Version `0.10.1` maps private access by the loaded JAR’s SHA-256 in `shared/host.json`. Linux has entries for Bitwig Studio 6.1.4, 6.1.7 and 6.1.10. Windows and macOS have separate entries for 6.1.10 only. All use API 25. Other builds fail closed. The native harness checks Linux. See [Apple Silicon smoke tests](../VERIFICATION.md#macos-smoke-tests) for macOS coverage.

The agent can explicitly use separately authorized Computer Use for an unsupported operation, but there is no implicit GUI fallback.

## Repository map

| Path | Responsibility |
|---|---|
| `src/bitwig_agent/` | Protocol and catalog, transport client, core call path, composed tools, MCP and CLI front ends, release installer |
| `extension/src/main/java/dev/bitwigagent/` | Composition root; `rpc`, `core`, `host`, domain packages and `nativehost` native adapters |
| `extension/src/test/`, `tests/` | Simulated-host Java checks and host-free Python regressions |
| `scripts/` | Source builds/checks and offline evidence helpers |
| `examples/` | Client configuration and explicit opt-in music recipes |
| `docs/` | Public architecture, installation navigation and packaging guides |
| `packaging/aur/` | Reviewed AUR recipe and synchronized `.SRCINFO` |
| `skills/bitwig-agent/` | Copyable Agent Skills instructions, focused references and MIT license |

## Layers

```mermaid
flowchart LR
    subgraph Python
        P[protocol/] --> C[client.py]
        P --> CO[core/]
        C --> CO
        T[composed tools] --> CO
        CO --> F[frontends/mcp, frontends/cli, frontends/python]
    end
    subgraph Java
        R[rpc] --> H[HostBridge]
        M[core] --> H
        H --> D[domain packages]
        D --> HS[host]
        D --> N[nativehost]
    end
    C -- "loopback TCP" --> R
```

Enforced by tests: `protocol/` imports only the standard library, pydantic and itself; front ends import only `core` among internal modules. Java layering is by package (`tests/test_java_packages.py`): the root holds only composition, `rpc` imports only `core`, only `nativehost` reflects into the host, and the unnamed package holds only the per-version `BitwigAgentGridInsertion_<version>` classes; javac enforces package-private boundaries.

## Evidence is layered

Schema validation, package consumption, MCP startup, host connectivity, dispatch, model readback, GUI observation, audio rendering/listening, Undo/Redo and save/reopen are distinct observations. None automatically promotes the next layer to passed. The bridge intentionally reports bounded results rather than claiming a plan is musically correct or persisted. The human still owns acceptance.
