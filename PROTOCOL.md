# Local bridge protocol v1 (implementation contract)

This is the implementation reference, not a tutorial or a host-acceptance report. Use [README](README.md) to start and [VERIFICATION](VERIFICATION.md) for reproducible checks and coverage limits.

**Contents**

- [Results, errors and recovery](#results-errors-and-recovery)
- [Discovery and direct parameters](#core-discovery-and-direct-parameters)
- [Chains and the devices inside them](#chains-and-the-devices-inside-them)
- [Domain controls](#domain-controls)
- [Notes: one record, one range rule](#notes-one-record-one-range-rule)
- [Track tree and grouping](#track-tree-and-grouping)
- [Arranger clips](#arranger-clips-version-gated)
- [Grid concepts](#grid-concepts)
- [Architecture and evidence boundary](#architecture-and-evidence-boundary)
- [Method reference](#method-reference): every exposed method, generated from the method table

The MCP adapter connects to IPv4 loopback `127.0.0.1:61172` by default. Both the extension host process and client may set `BITWIG_AGENT_PORT` to the same alternate port; the extension reads it during initialization, validates ASCII decimal `1..65535`, and still binds only `127.0.0.1`. One UTF-8 JSON request and one JSON response per TCP connection, each terminated by newline. This is internal transport, not an extra agent orchestration protocol. No automatic retries. Requests and responses share one 16 MiB cap (so whatever `notes.get` returns, `notes.set` can send back); a response over the cap is, for a write, an unknown result with reason `out_of_bounds` (a read gets an `invalid_params`/`out_of_bounds` error; a client-side transport overflow still reports `transport`).

The TCP endpoint is unauthenticated. Any local process able to connect can invoke tools; use only in a trusted local environment and never expose or forward this port to a network. Context tokens and target guards are not authentication.

Request:

```json
{"id":"client-generated-unique-id","protocol":"0.5","method":"status","params":{},"timeoutMs":5000}
```

`id` is a nonempty string (maximum 128 characters), `method` a known method, `params` an object, `timeoutMs` an integer within the method's own range: every entry of the [method reference](#method-reference) lists the default and ceiling of its `timeoutMs`. A long job (`export.audio`, `tracks.bounce`, `project.saveAs`, and `project.save` on the native save pipeline) that outlives its timeout returns a running handle to follow with `jobs.get` (see Long jobs); when `project.save` falls back to the public Save action without the native save binding, an unobserved completion returns `unknown` / `not_observed` to inspect rather than a running handle; any other write that outlives it is `unknown` / `deadline`. Reject invalid input before scheduling work. The host adapter checks the monotonic deadline immediately before each mutation, including deferred callbacks. A dispatched host action cannot necessarily be cancelled.

Response:

```json
{"id":"client-generated-unique-id","result":{"outcome":"applied"}}
```

or

```json
{"id":"client-generated-unique-id","error":{"code":"stale","reason":"target_changed","message":"Another device is at this position than the one read.","next":"Re-list the devices."}}
```

The client checks response correlation. A lost connection or an unknown result must not become an automatic replay; see [Results, errors and recovery](#results-errors-and-recovery). `id` correlates requests; it is not a persistent deduplication key. A result describes actual observation/verification scope, not universal success.

MCP (`bitwig-agent-mcp`) offers the methods whose table row has `expose` true, plus a `help` tool (topics, and a method's full description and example); an `expose:false` method is neither listed nor callable from MCP or the CLI. A call returns the result object (or, on error, the error object) as both `structuredContent` and JSON text, without an outer `result` or `error` wrapper; `isError` is true for every error and for outcome `not_applied` or `unknown`. MCP `tools/list` advertises compact descriptions and slimmed input schemas (call `help` with `topic="<method>"` for the full description and examples); subset profiles (`--profile=compact|core|mix|grid`) stay under 128 tools with a generic `call` tool, and `--read-only` filters out write tools; `timeoutMs` is not in the MCP input schema and MCP rejects it (each method's default applies; `meters.get` defaults to its longest window plus 300 ms); annotations come from the method's verb. An unknown or unexposed tool name is a JSON-RPC invalid-params error. Text uses compact separators without dropping values, nulls, outcomes or error fields; whitespace is not a protocol contract. The toolkit does not route to the GUI automatically. An agent may explicitly use Computer Use for unsupported operations, but must inspect uncertain writes rather than blindly repeat them through another interface.

Version `0.2.0` uses MCP SDK 2.3+. Expected bridge and argument-validation failures remain error-flagged tool results with the envelopes above. An unexpected uncaught adapter exception instead surfaces as an MCP JSON-RPC error under SDK 2, not a fabricated tool result or acknowledgement. Such a protocol error is not permission to retry: the host operation may already have run.

The registry includes `grid.*` and read-only `modulators.*` methods across discovery, flat and one-hop layer direct parameters, Actions, transport, tracks, devices/Remote Controls, launcher, MIDI and version-gated Grid inspection/scalar and boolean-panel writes/module insertion/move/selective delete/raw custom-name CAS/single-input cable editing. Existing request shapes remain unchanged. `status` with `detail:"full"` describes implemented domains and limits, not host acceptance. `bitwig-agent --help`, `bitwig-agent <resource> --help` and `bitwig-agent help METHOD` expose the Python registry offline; the Java/MCP fixture checks transported schemas against the host registry. This is not complete Bitwig interface coverage.

Java transport boundary (Gson): `RpcServer.Handler.handle(String method, JsonObject params, long deadlineNanos)` returns `CompletableFuture<JsonObject>` containing the **result** object. Handler must enqueue work for the host and never call host model APIs from the network thread. Transport does not implement retries, host state, selection or business logic. Transport errors are envelopes; host method rejections may complete exceptionally using the shared `RpcException` type carrying `reason` (its `code` is derived), `message`, optional `next` and the unknown flag.

## Results, errors and recovery

Every request carries `"protocol":"0.5"`; a host built for another version answers `incompatible` / `protocol_mismatch`. A reply is a result or an error, never both.

**Outcomes.** A write result carries `outcome`; a read carries none. In rising severity:

| Outcome | Meaning |
|---|---|
| `already_matched` | Nothing was written: the observed state already satisfied the request. |
| `applied` | Written and observed. |
| `sent` | Dispatched once. The method has no observer, or only observed a queue; the effect is not established. |
| `not_applied` | Not written (for example an earlier entry failed); `reason` says why. A composed method's can follow an `applied` entry: `devices.insert {params}` with a failed parameter is `not_applied` with `created: true`. |
| `unknown` | May or may not have changed. Stop and inspect; never retry. |

The top-level `outcome` is the worst entry. A field or batch entry is `{requested, observed (only when it differs), outcome, reason?}`. A top-level `reason` appears only when the outcome is not a success; `message` and `next` may accompany it. A top-level `verification` says how a result was confirmed; it is one of a closed set (the bundle's `verifications`):

| `verification` | Confirmed by |
|---|---|
| `native_readback` | Reading Bitwig's native document model back after the write (or, for a no-op, before it). |
| `api_readback` | Observing the public Controller API (bank counts, names, types, UUIDs, slot content, values) change as requested. |
| `file_readback` | Reading files on disk (written project or rendered audio headers, preset or device files). |
| `system_readback` | Read back from the operating system, e.g. PipeWire links. |

Every `applied` outcome carries a `verification`: on the entry or field that is `applied`, and repeated at the top level when all applied entries agree (always, for a single-effect call; client-composed methods such as `grid.apply` aggregate their steps the same way). `already_matched` may carry one. `sent`, `not_applied`, `unknown` and errors carry none. The one exception is the `applied` of `ack`, which observes nothing. Native results also carry `nativeVersion` and `nativeJarSha256`, the host binary that answered. Other result keys are data (values, counts, diffs, warnings).

**Errors.** `{code, reason, message, next?, alternatives?, current?, observed?, entries?}`. A preflight refusal makes no change. Inspect state after an internal failure during a write, even if an older client calls it an error. `current` is the ref now found where a stale ref pointed (`target_changed`), `observed` the current values an `expect` did not match, and `entries` the refused entries of a batch, each an error with its `index`. Each reason belongs to one code and also explains a result entry:

| Code | Do |
|---|---|
| `invalid_params` | Fix the arguments. |
| `stale` | Rediscover the target, then retry. |
| `conflict` | Re-read; change the request. |
| `pending` | `busy`: wait. `unresolved`: inspect, then `ack`. |
| `unsafe_state` | Fix the state first (turn recording or automation write off, stop transport, activate the engine, save, answer the open dialog: `dialog_open`). |
| `unavailable` | Wait or fix the environment. |
| `refused` | Bitwig or policy refused; do not repeat unchanged. |
| `incompatible` | Match client and extension builds. |
| `unknown_method` | Check `bitwig-agent --help`. |
| `internal` | Report the failure. If the call may have written, inspect the affected state and never replay it. |

The closed reason list, each reason with its code, is `REASONS` in [`src/bitwig_agent/protocol/base.py`](src/bitwig_agent/protocol/base.py) (with `Outcome` and `ErrorCode`); it is exported in the protocol bundle.

**Requirements.** A write method may declare the transport state it needs (`requires` in its spec; help and the CLI show `Requires: ...`): `notRecording` is Global Record and arranger automation write observed off, at enqueue and again at dispatch (playback may run); `stopped` is that plus the transport observed stopped; `projectReady` and `engine` are the project and audio-engine conditions. The host admits a request centrally before the module runs (`HostBridge.preflight`): a state that is observed and wrong is `unsafe_state`, one not observed is `not_ready`, and nothing is sent. Modules re-check the declared state while a write is queued or running (only for a method that declares one: a re-check without a declaration is an internal error, which keeps declarations and module guards in sync) and may add stricter per-request checks (for example the Next Action fields of `clips.set`, a display-text solve, or an arranger target of `clips.insert`). `transport.set`, `clips.record`, `clips.launch`, `scenes.launch` and `launcher.stop` are the methods that work while recording (see below and [recording a launcher performance](#recording-a-launcher-performance)).

**Alternatives.** An error, or a result whose `outcome` is `not_applied`, may carry `alternatives`: the other paths to the goal of the refused call that work today, each `{methods, steps, cost, verify}` (the methods it calls in order, how to take it, what it costs or loses against the refused call, and how its result is confirmed). The client adds them from one table (`RULES` in [`src/bitwig_agent/protocol/alternatives.py`](src/bitwig_agent/protocol/alternatives.py)), keyed by method, reason (and, where one reason covers other refusals too, text of the message) and the refused call's own arguments (a `{display}` value, an unknown `realtime` field, `start` on an arranger clip); a batch entry, or the entry of a call that refused a whole batch, carries its call's. Nothing is taken for you: choosing a path is a new call with its own outcome. An `unknown` result never carries alternatives (inspect it first). [Recipes](docs/recipes.md) maps the same paths by goal.

**Unknown.** Once a write is dispatched, anything not proven becomes a result, not an error: `{outcome:"unknown", reason, message, next?}` (`not_observed`, `readback_mismatch`, `target_changed`, `side_effect`, `deadline`, `job_failed`). When a result carries no `next` of its own, `next` names the read method of the method that was called (`transport.set` → `transport.get`; the spec's `inspect`, one table in the registry), so the caller knows what to inspect before another write. A lost response, timeout or unexpected toolkit failure during a write returns the same outcome with reason `transport`, `deadline` or `internal`. A failed read, a failed dry run or an explicit preflight refusal remains an error. Nothing is retried automatically, a request ID is not an idempotency key, and a later matching read does not acknowledge the original write.

**Batches.** Everything is validated first. A failure during execution leaves earlier effects in place. Never replay the whole batch. Entries then run in order, continue past `sent`, and stop at the first entry whose outcome is neither `applied`, `already_matched` nor `sent`; every later entry is `{outcome:"not_applied", reason:"not_reached"}`. `batch` bounds each dispatched call's `timeoutMs` by the remaining overall `timeoutMs` budget; when less than `MIN_TIMEOUT_MS` (100 ms) remains, that entry and the remaining entries are `{outcome:"not_applied", reason:"not_reached"}`. An entry that is a running job handle (see Long jobs) also stops the batch: the batch result is that handle, `{job, next, entries}` with no top-level `outcome`, and the later entries are `not_reached`.

**Rows of a composed method.** A client-composed method that handles several items in one call (`presets.audition` `items`) gives each row its own `outcome` (with `reason`, `message` and `verification` as above), and the top-level `outcome` is the worst row, with the first such row's `reason` and a `message` that counts them. Unlike a batch, a row that ends `not_applied` (Bitwig refused one of its writes, or its device is not an instrument) ends only that row and the others go on; a write whose outcome was not observed (`unknown`) stops the run, and the rows not yet rendered end `not_applied`. What the call did besides its rows (`cleanup`, `original`) is reported beside them: read it with the outcome.

**Insert and configure.** `devices.insert {params}` and `modulators.insert {params, map}` create an object and configure it in one call; the client runs them as the standalone calls (the insert, then `parameters.set` per `params` entry, then `modulators.map` per `map` entry; the extension never receives `params` or `map`). `params` is keyed by parameter name or by the `id` of the parameter's ref (`ATTACK` as well as `Attack`), the only place a name addresses a target: the object has no refs before the call. Keys resolve against the new object's rows (`parameters.list` on the new device; the `modulator` row the insert returned), exactly and among parameters that have a ref; a key that several rows answer to (by name or id) is `ambiguous_name`. Without `params`/`map` the result is the plain insert result. With them the result is `{outcome, verification?, created?, ref, parameters?, reason?, next?, entries}`: one entry per step (`step` is `insert`, `params.<name>` or `map[<i>]`, plus that call's own result), under the batch rule. A key that is missing (`unknown_name`, with the closest names as `candidates`) or shared (`ambiguous_name`, `candidates` are the matching refs) refuses its step and nothing after the insert is written; a step whose call errs is `not_applied` with the error's reason (and `error`). Once the insert applied, the top level has `created: true` and keeps the new object's `ref` whatever the later steps did, and `parameters` lists each `params` key `{name, outcome, requested, ref?, verification?, reason?, observed?, final?, restored?}` (`outcome` the step's own; `final` the value or `{value, display}` the parameter ended on, absent when that is not known; `ref` is the target a retry takes). The top-level `outcome` stays the worst entry, so a composed method's `not_applied` or `unknown` can follow an `applied` insert: `created` is what says the object exists. A display write that missed is put back to the value the parameter had before it, a new device's own default (`restored: true`, `final` that value, `observed` the rejected attempt); `restored: false` means the put-back was not confirmed and the step is `unknown`. A non-success carries `next` naming the steps not done and the calls (`parameters.set`, `modulators.map`) that finish only those steps on that ref: never repeat the insert, which would create a second object. An `unknown` step may have happened: `next` says to inspect it with its read and never names it among the calls that finish the job. Nothing is rolled back. An insert that is not `applied` runs nothing else (later steps `not_reached`) and keeps its own `next`; an insert error is the call's error. Values of `devices.insert` `params` are checked (normalized 0..1 or `{display}`) and `map` targets must be on the device `to`, both before anything is sent. Each step is its own Undo step, but configure steps that arrive together may merge into one (observed on 6.1.7: a device with several `params` undoes in two steps, all parameters then the insert; a modulator with two `params` and one `map` in three, the mapping, the parameters, then the insert). The first Undo reverts the last configure step, never the insert.

**Holds.** An unknown write may leave a hold that refuses further writes in its domain with `{code:"pending", reason:"unresolved", next:"Inspect X, then ack <id>."}`. `status` lists every hold as `holds:[{id, ackable, description}]`. After inspecting with a read method, `ack {id}` releases it (`{outcome:"applied", id, released}`); it records that you looked and undoes or repeats nothing. An unknown id is `stale` / `unknown_hold`. A hold with `ackable:false` is in flight (a pending request) and is released by its owner: `ack` refuses it as `busy`. A long job's hold becomes ackable once its request has returned: `ack` then gives up on the job, so the domain admits writes again while the native work may still finish (`jobs.get` keeps reporting it, with `acknowledged:true`). Holds live in the extension's memory; reloading the extension clears them without settling the pending native work.

**Long jobs.** `export.audio`, `tracks.bounce`, `project.saveAs` and `project.save` (on the native save pipeline; its public Save fallback returns `unknown` / `not_observed` instead of a running handle if completion is not observed) that outlive their wait return a running handle, `{job:{id:"<kind>:<session>:<n>", method, state:"running", progress:{phase, elapsedMs}}, next}`. Once `project.save` / `project.saveAs` verification succeeds, the verified result is latched so subsequent edits do not turn later `jobs.get` polls into `readback_mismatch` (an intervening edit before the first successful verification can still observe `projectModified:true`). It is a third kind of result beside a write result and an error: it has no `outcome`, it is not unknown (nothing is uncertain) and it is not an error (CLI exit code 4, MCP `isError:false`). `phase` is `dispatching`, `rendering`, `saving` or `verifying`. A batch stops at it. `presets.audition` returns its render's handle the same way, with its `runId` and a `next` naming the call that resumes it (`presets.audition run=<runId>`) in place of `jobs.get`. `jobs.get {id, timeoutMs}` is composed in the client: it polls the host (which answers at once) and waits up to `timeoutMs` (default 180000, ceiling 600000), returning as soon as the job leaves `running`. While it runs it returns the handle again. Once it ends it returns the original call's own result at the top level (`outcome`, `verification`, `files` or `tracks`, `reason`...), verified at that moment, with `job:{id, method, state:"completed"|"unknown", acknowledged?}` attached, so exit codes, `isError`, `offer_alternatives` and batch rules read it as they would the original call's. State `unknown` (dispatched but Bitwig showed no native job) is outcome `unknown`, reason `not_observed`. Unknown stays for genuine uncertainty: no native handle, a readback that does not match, a transport break after dispatch (that unknown result carries `job:{id, method, state:"unknown"}`). Ids carry a per-session nonce. Only the current job of its kind is known: a well-formed id this host session never issued, or a job replaced by a later one (the extension restarted, or an acknowledged job was superseded), is outcome `unknown`, reason `not_observed`, `job.state:"unknown"` (a dispatched write whose fate this host cannot tell): inspect the files or `arranger.list` and `status`, never resend. A malformed id or an unknown kind is `target_not_found`, an error. A bounce is not decided inside the apply grace after Bitwig finished it: `jobs.get` keeps answering running (`phase:"verifying"`) until the arranger readback shows the clip or the grace passes, as the original call does. The host's own `jobs.get` takes only `{id}` (`timeoutMs` up to 60000) and never waits. `audio.capture` and `grid.probe` refuse as `busy` while a render job runs, also after `ack` gave the job up while Bitwig still renders (`status.holds` `render.abandoned`, not ackable: `ack` answers `busy` and says it clears when Bitwig's render ends or the extension restarts). The check is not atomic: a render started after the check cannot be seen by a capture already recording, but a render is refused while the transport plays (`unsafe_state`), which a capture with `fromStart` does.

**Frontends.** MCP sets `isError` and the CLI exits 1 for an error and for a result whose `outcome` is present and outside {`applied`, `already_matched`, `sent`}.

**Result shaping: `format` and `fields`.** The client shapes the result; the extension never sees either. The CLI takes `--format` and `--fields=a,b.c`, MCP the arguments `format` and `fields` (an array of names) on every tool that declares them in its schema. `format` is `json` (default: the result object), and for a method that declares a record list (`tracks.list` → `tracks`, `notes.get` → `notes`, `arranger.list` → `clips`, `project.analyzeTree` → `tree.nodes`, `presets.audition` → `items`, …) `jsonl`, `csv` or `tsv`: only the records, as text. `fields` keeps only the named record fields (dotted paths reach nested ones; a key that itself holds dots, such as `values.loudness.integratedLufs`, is matched whole), in JSON too. A text format prints the records only: the exit code and `isError` still follow the result's `outcome`, and its other keys (`cleanup`, `summary`, `truncated`) are in the JSON form. A read may also declare a named **text view**: `notes.get` `grid` and `arranger.list` `timeline`. A text view is rendered from the same result by a pure function, is read-only and is never input: write with the JSON records and the write methods. Anything a view cannot place exactly (an onset off the shown step, a clip edge inside a cell) is listed under `off-grid` with its exact values. Over MCP a text format comes back as text content without structured content; warnings (`unknown_field`, `partial`) follow as extra text items (the CLI prints them on stderr). A format the method does not declare, or `fields` with a text view, is `invalid_params` before anything is sent. A result without its record list (a running handle, an error entry) is returned unchanged as JSON, and so is a text view of a result that carries an `outcome` (a failure after a read selected something).

## Core discovery and direct parameters

Parameter objects accept exactly the listed keys; extra keys and explicit nulls are rejected. Unless a narrower bound is documented, strings must be nonempty and at most4096 UTF-16 code units. `trackId` is a UUID reported by the current track bank, not a name. Root `deviceIndex` is an integer0–15; general paging is not implemented. The separate one-layer API below does not reinterpret flat device indices. MCP/CLI `timeoutMs` is removed from method params and sent in the transport envelope.

**Modal dialogs.** `status` also carries `dialogOpen` (true/false/null): true while Bitwig shows a modal dialog (the dialog that holds the main window's keyboard focus, read natively; verified on 6.1.4 and 6.1.7), then `dialog: {title, message, buttons}` (`message` null for a dialog without one; `buttons` among `yes`, `no`, `ok`, `cancel`) and `projectReady:false` with `projectReadyReason:"modal_dialog"`; null when the host cannot tell (no native binding), which refuses nothing. While a dialog is open, every method gated by `projectReady` above is refused `dialog_open` (an error, nothing sent): the message names the dialog and its buttons, `next` the `dialog.answer` call. A write whose result is `unknown` carries `dialog` when one is open at that moment (for example a save that a dialog blocks), so the cause is in the result; the hold and the never-retry rule are unchanged. `dialog.answer {button, expect?:{title}}` presses one of the dialog's buttons through Bitwig's own dialog actions (`Dialog: Yes`, `Dialog: No`, `Dialog: OK`, `Cancel Dialog`); `expect.title` refuses another dialog (`target_changed` with `observed`), a button the dialog does not show is `invalid_params`, no dialog is `target_not_found`. It is `applied` (`native_readback`) once that dialog is observed closed, with `answered` (the dialog) and `dialog` (one that opened next, if any); not observed closed by the deadline is `unknown`/`not_observed` with the `dialog` hold, released by `ack` after you inspect `status`. What a button does is the dialog's: ask the user unless the answer is part of their request.

`{display:"800 Hz"}` is solved by bisection against the display text the parameter shows, every probe a native write and read-back: the text must be a number followed by the unit the parameter shows (`Hz` and `kHz`, `s` and `ms`, `dB`, `%`, `oct`, ...; the unit must equal the one the parameter displays now), a plain number where the parameter shows one (Polymer's Pitch shows `0.00` semitones, so `"-4.00"` is a target and `"-4 st"` is not), or a ratio `a:b`, read as larger over smaller, so Bitwig's `1:8.00` and `8:1` both mean 8 and `4:1` equals `1:4`. A stepped parameter (an enum whose steps are numbered, such as Arpeggiator's Octave Range `1 oct`..`4 oct`) snaps each probe to its nearest step (observed on 6.1.4: 0.25 read back as 0.333), and the solve narrows on the step the host holds, so `{display:"2 oct"}` lands on that step. A plug-in's display is solved on its native value against the text the API reports when observed afresh after each probe. The call needs a stopped transport (`unsafe_state` otherwise). An option parameter of a built-in device written natively (EQ+ band Type, a filter mode) takes the label it shows instead: `{display:"Low-cut 4ᴾ"}` is the option the host lists with that label, else the one option it matches ignoring case, spacing and Unicode compatibility forms (NFKC, so `"low-cut 4P"` matches); it is written once and read back like a bare value, nothing probed, also while playing, and text no option matches is `unsupported_unit` listing the options. Other text ("Random" on a parameter without options), another unit, or a display write to a Remote Control is `invalid_params` with reason `unsupported_unit`, before anything is written, and the message carries the parameter's current value and display where observed; a display the parameter cannot show to that precision is `not_applied` with `displayWrite.failure:"display_not_reachable"`, `displayWrite.observedDisplay` and `normalized` set to the nearest confirmed probe, and the original value put back. `expect {value}` compares the current value first: another value is `stale` with reason `target_changed` and `observed:{value}`. The result is `{outcome, ref, fields:{value:{requested,observed?,outcome,reason?}}}` plus `displayWrite` for a display write (`probes`, `observedDisplay`, `normalized`: the value held, `restored`). A bare value written to a stepped built-in parameter that is not one of its steps reads back as the step and is `unknown` with `readback_mismatch` (its `observed` shows the step); write its display instead. A stepped plug-in parameter (an enum or mode switch) keeps the in-between normalized value written, and the plug-in shows the step it maps that value to (observed on 6.1.4 and 6.1.7 with LSP Compressor's Sidechain mode and Compression mode and Surge XT's Scene Mode: 0.3 read back as 0.3, while the display stayed or moved to the plug-in's step).

The outcome is `already_matched` when the value was already within one host step (nothing dispatched), `applied` when the native value read back in the same document-thread pass matches (a Remote Control, or a root device without native access: when a later callback from the same proxy matches), else `unknown` with reason `readback_mismatch` or `not_observed`; a stale pre-write cache or another device's callback is never evidence. A Remote Control whose cached value is not fresh (after a page switch or rebind; the host does not echo an unchanged value) is read from the native model first: when the mapped parameter already holds the value the result is `already_matched` with `verification:"native_readback"` and nothing is sent; when the model cannot say (no 6.1.4 binding, an unmatched page or an empty slot) the write is dispatched as before. A device, id set or Remote Controls state that changes under a request after dispatch makes the outcome `unknown` with reason `target_changed`. Observation is bounded to roughly 750 ms.

Argument names are strict: there are no aliases. An unknown field gets a hint (closest accepted name, plus a small guessed-name map such as `offset`/`limit` -> `moduleOffset`/`moduleLimit`, `tempo` -> `tempo`, `instanceId` -> `moduleId`/`targetModuleId`); fix the name and retry, nothing was dispatched.

`target_not_found` means nothing is at the addressed ref; `target_changed` means another object is there now (the error carries `current` when the host can name what is there now; a native identity mismatch carries none) or the target changed while a call was queued or running; `unsafe_state` covers a transport, recording or automation-write change during the call. `stale_context` and `stale_target` were removed in 0.5. Each of these is an error before dispatch: rediscover, then retry. A deadline or target change after dispatch is an unknown result. No automatic retry or GUI fallback is implemented.

### Chains and the devices inside them

A chain ref names one chain of a layer device (Instrument Layer, FX Layer, the Selectors, a Drum Machine pad that has a chain) by its layer UUID, so it survives reordering of the layers. The UUID names the host's chain object, not what is in it: loading another preset onto the layer device keeps the existing chains and their UUIDs, so a ref read before the load still resolves to the new content (a device ref inside it is still compared by index and name); the chain `name` is compared only when the chain itself is the target. A device inside a chain is addressed by `{kind:"device", chain, index, name}`; its `chain` may itself belong to a device inside a chain.

`chains.insert {insert}` is composed by the client like `devices.insert {params}`: the `chains.insert` the host knows (entry `chain`), then `devices.insert {to: the new chain ref, insert}` (entry `fill`), so a drum pad gets its sample in one call: `{to: Drum Machine, pad: 38, insert: {kind: file, path: "/samples/Snare.wav"}}`. That is two Undo steps; the outcome is the worse entry, the top-level `ref` is the chain's (once filled, as read with the device, since Bitwig renames the chain after the file; the `chain` entry's `ref` is replaced by it), the device is in the `fill` entry. A pad that already had a chain (`already_matched`) is not filled (the `fill` entry is `not_applied`/`target_exists`): add to it with `devices.insert {to: ref}`. A fill that does not apply leaves the chain in place, and `next` says to finish with `devices.insert` on that ref, never to repeat `chains.insert`; an `unknown` fill says to inspect with `devices.list` first, since a resend could add a second Sampler. An audio file inserted into a Drum Machine pad chain becomes a Sampler, as on a track (verified natively on 6.1.7).

Inside a chain, `parameters.list` reads every direct parameter with its host display text in one pass; `parameters.set` writes and reads the value back in the same pass (one Undo step per write), as for a root device. `devices.set` toggles the device's On/Off parameter; `devices.select` changes the track's device selection and reads it back. Remote Controls, modulators, Grid and sidechains of a device inside a chain are `unsupported_scope`.

Chain and parameter observations do not establish native write isolation, DSP, whole-hierarchy coverage or general persistence. See [coverage limits](VERIFICATION.md#coverage-limits-and-unresolved-results).

## Domain controls

Transport uses raw BPM and quarter-note beats. Tempo 20–666 is a toolkit-supported range evidenced by a shipped controller, not a claim about every native raw limit. Position/loop start are nonnegative; duration is positive; their sum must remain finite. Recording guard: the recording fields may be written while recording or automation write is on, so recording can always be turned off. Turning one off (`false`) or `playing:false` is always allowed; turning one on or an `automationWriteMode` change needs the record/automation-write state observed (`not_ready` otherwise). Every other field, `playing:true` included (as for `clips.launch` and `scenes.launch`), is refused (`unsafe_state`) while recording or automation write is on, and a mixed call (for example recording off plus `tempo`) is refused whole. Modes are never disabled silently. Recording starts only explicitly: `arrangerRecordEnabled:true` while playing, or `playing:true` and `arrangerRecordEnabled:true` in one call (`playing` is written first), or `clips.record`. Multi-field mutations are not transactions: each field is guarded and separately verified, and earlier changes can remain when a later field fails.

When an explicit `playing:false` accompanies other transport fields, the bridge waits for the stopped-state observation before dispatching those remaining fields, within the same bounded observation window. Sending stop and seek consecutively is not sufficient: an asynchronous stop can overwrite the requested position. Deferred writes still recheck cancellation, deadlines and recording/automation guards. A missing stop observation leaves the stop field `unknown` and the remaining fields `not_applied`/`not_reached`; the caller stops rather than retrying.

Both transport reads and write-result snapshots include `projectName` from the existing interested Application source. This lets callers check the expected project label and safety flags in one response instead of pairing `status` with `transport.get`. A null, missing or changed name is not permission to mutate. This is an observed name, not full-file-path identity, an atomic snapshot across fields or a project lock.

Track volume, pan and remote control values are normalized [0,1]; accompanying host display strings are not interchangeable numeric units. Track creation rejects an incomplete initial UUID/index/type window, or a full one (the track window is full, where the new track could not be observed), before invoking a factory. In a grouped project the factory index counts top-level tracks only; creation needs an observed complete track tree, else `unsupported_scope` before any factory (see [Track tree and grouping](#track-tree-and-grouping)). After one supported factory call, attribution requires a complete after-window, one new UUID, matching type, top-level ordinal and repeated observations before assigning a name. A group appearing after dispatch or concurrent unrelated creation can still leave an unnamed created track with an unknown result. An unresolved dispatched creation holds further factories, `clips.slice` included (refused `unresolved`); inspect the actual project rather than retrying, then `ack` the hold.

Mix observations belong to continuously interested bank proxies. An established UUID/existence change invalidates operation generations and masks reads/writes until an actual controller `flush` refreshes previously observed getters with matching identity/existence. This is not an atomic physical-track snapshot. Readable getter baselines do not make prior-generation equality a verified no-op: a post-rebind same-value write can remain `unknown` if the host emits no fresh callback. Agents should submit only fields that differ from a fresh readable `tracks.get` snapshot; inspect the top-level `outcome` and each field's, and never automatically retry an unknown composite result. Legacy selection can remain unreadable until a current-generation selection callback. Old operations never regain validity after same-UUID reappearance.

Explicit normalized volume, pan and Remote Control mutations use the native `setImmediately` API: absolute RPC values must not wait for physical-controller pickup. Global takeover preferences are untouched. Remote value writes additionally reject active or unobserved recording/automation-write modes immediately before dispatch.

Device insertion requires the expected count and complete top-level window. Confirmation observes a fresh appended device, a count delta and unchanged prefix; `requestedIdentifierVerified:false` explicitly distinguishes that observation from proof of the requested plug-in/preset identity. File insertion passes the path to the native host API, not a shell. `devices.catalog` checks local factory file presence and reads Bitwig's plug-in scan cache; insertion and rendered musical identity need separate native evidence. Community website UUIDs are not advertised as native device IDs.

### Remote Controls tokens

Remote tokens bind observed track/device/page/control metadata, not persistent physical devices or invisible same-name remappings. Observed lifecycle changes mask affected controls until actual host flush reconciles current previously observed getters; subscription history is retained because unchanged callbacks may not replay. Absent/remapping controls and never-observed/nonfinite getters remain unavailable. Flush refreshes page comparison baselines but never advances write acknowledgement sequences or freshness. Thus a recovered same-value request can dispatch and remain unacknowledged rather than claim a verified no-op. Old tokens and pending operations do not regain validity. Neither remote nor direct parameter controls expose Grid module creation/cables.

**Stop all and return to the Arranger.** `playbackState` per track is read from the public observers: `stopped` (`Track.isStopped`: stopped from the launcher, which renders silent), `queued` (`isQueuedForStop`), `launcher` (a slot of the observed scene window playing or queued), else `arranger`; `not_observed` before the track's observers have reported. `launcher.stop {target:"all"}` is `applied` when every track of the track window reads `stopped`, `sent` when the rest are `queued`; `launcher.returnToArrangement` is `applied` when every addressed track reads `arranger`. Anything else after the bounded observation window is `unknown`/`not_observed`; never repeat it. `complete` is false when the read could miss a track: for `"all"` the project has tracks outside the window (bank offset not 0 or more than the window), and for `launcher.returnToArrangement` a launcher clip could play in a scene outside the observed scene window (scene offset not 0 or more scenes than the window). An otherwise `applied` result with `complete:false` is `sent`: inspect `launcher.list` before relying on it. The window's tracks include effect tracks and Master (observed on 6.1.7).

<a id="midi-file-import"></a>**MIDI files.** `clips.import` of a `.mid`/`.midi` file never reaches Bitwig's own MIDI import, which adds an instrument track per MIDI track, asks "Import Tempo Automation" in a modal dialog and cleared the names of scenes 0 and 1 (native, 6.1.7); the host's `clips.import` refuses such a path (`unsupported_scope`). The client reads the file with [mido](https://mido.readthedocs.io/) and writes one track's notes: `track` is the index of a track of the file (required when more than one holds notes; the refusal lists `tracks: [{index, name, notes}]` in `details`). To a slot or `{track, start}`, `clips.insert` creates a clip named after the MIDI track (else the file name), in whole bars of the file's first time signature (4/4 without one); to a clip ref, `notes.set` with `range:"all"` replaces that clip's notes. A note runs from its note-on to the next note-off (or zero-velocity note-on) of its channel and pitch, else to its track's end; of notes starting together on one channel and pitch the longest stays, an earlier overlapping note ends where the next starts, and a note without length is left out (`file.track.dropped`, `shortened`). Only notes are written; controllers, pitch bend and program changes are not imported. `tempo:true` then sets the project tempo and time signature to the file's first ones (`transport.set`; 120 BPM per the SMF default without a tempo event); later tempo changes are listed in `file.tempos` and not written. Result: `outcome` (the worst entry), `ref`, `file {name, track {index, name, notes, dropped, shortened}, meter, tempos}`, `entries` (`clip` or `notes`, then `tempo`); a step that does not succeed stops the rest, and an unknown step keeps the hold its own call leaves.

Bitwig stretches a dropped or imported audio file as the Dashboard's Audio Import Stretch behavior says ([User Guide, The Dashboard](https://www.bitwig.com/userguide/latest/the_dashboard/)): Sync to Project (the default) stretches it to the project tempo from the tempo Bitwig detects in the file (6.1.10: a 13.3 s reverse crash came in as a warped 14-beat `stretch` event, as at about 63 BPM; with `raw` it read 26.61 beats at 120 BPM, its own 13.3 s, and its render matched the file; `neutral` read a linear `stretch` event of 26.61 beats), Original speed [neutral] inserts it with stretching on at its own speed, Original speed [Raw] never changes its speed; a drop with a modifier key picks another. `stretch` (`sync`, `neutral`, `raw`) is that modifier: the import goes through the slot's own document insertion point (the one `insertFile` makes) with the copy modifier and the clip insertion's audio import modifier for the mode, on the document thread, then the same content transition is awaited; a host without the binding is `native_unavailable` before anything is sent. Without `stretch` the public path above runs. Where the native readback binds, an applied import also has `audio {events:[{stretchMode, beats, seconds, tempo}]}`, read from the new clip on the document thread: each audio event's stretch mode (`raw`, `stretch`, `stretchSubbands`, `repitch`…, camel case as `clips.pitch` reports it), its length in beats, the seconds of audio between its sample start and end, and its tempo, 60 × beats / seconds, when its warp map is linear (two anchors), else null (a warped event has beat markers and no one tempo). A readback that fails after the slot filled leaves `audio` out and the import `applied`; with `stretch`, which only the readback confirms, it is `unknown` with the slot held, never retried.

`clips.import {to: {track, start}}` puts a file on a track's arranger timeline. The public API has no arranger insertion point, so the client composes it from three host calls, one entry each: `import` (`clips.import` into the track's first empty launcher slot, found with `launcher.list` across every scene window), `copy` (`clips.copy` of that clip to `{track, start}`, the native launcher-to-arranger copy; an overlap is refused) and `delete` (`clips.delete` of the slot clip). Three Undo steps. An arranger clip that already covers `start` on the track's main clip lane (read with `arranger.list`; an `arranger.list` error is the call's error, nothing written) is refused as `overlap` before anything is written. A copy refused for another reason (the clip's length is known only after the import, so the rest of the range can overlap) still runs `delete` of the slot clip: the result is `not_applied` with nothing left, `next` quoting the copy's refusal; if that delete is refused, `next` names the launcher clip (as JSON) to copy or delete, and if it is unknown, the clip to inspect with `launcher.list`. Otherwise the first entry that does not succeed stops the rest and nothing is rolled back: an import error is the call's error; an unknown import keeps its own `next`; an unknown copy may already have placed the clip, so `next` says to inspect `arranger.list` first and never to copy or import again; an unknown delete keeps the arranger `ref` and names the slot clip to inspect with `launcher.list`, never to delete again; a refused delete names it to delete. A track with no empty slot is `limit_reached` (add a scene) before anything is written. Besides `ref` and `clip` (start, length in beats, name) the result has `file {name, seconds}`: the stem a clip made from the file is named after, and the audio length that `soundfile` reads (null for MIDI, an unreadable file, or without the optional `audio` extra), so the clip can be compared with the file; it is evidence to read, not a check the call makes. Bitwig may rename an empty audio track after the file asynchronously, after the call has returned (observed on 6.1.4 and 6.1.7), so the track refs in the result can carry the pre-rename name. They still identify the track by id; a later write that sends the old name is `target_changed` with `current`, and `tracks.list` reads the new name. An audio clip copies to the arranger, and its length matches the file at the project tempo (a 1.0 s wav is 2.0 beats at 120 BPM); verified natively on 6.1.7.

An unresolved dispatched launcher creation/import leaves a hold (`launcher.mutation:<n>`, keyed by track and absolute scene) beyond the RPC future's lifetime. Conflicting creation, import and note writes are refused `unresolved`; inspection remains available. Positively observed completion releases the target, as does `ack` after you inspect the slot. Late callbacks, an empty observation or elapsed time do not clear an ambiguous result. Recreating the extension also clears this in-memory guard but does not cancel or establish completion of pending native work: inspect and settle host state first.

### Recording a launcher performance

With Global Record on (`transport.set arrangerRecordEnabled`), every clip `clips.launch` or `scenes.launch` starts plays into its track's arranger timeline from the beat it starts until it stops; no track needs to be armed and no audio input is involved (natively, 6.1.10, 6.1.7 and 6.1.4, on a silent test instance). Turning Global Record on also turns on arranger automation write (Bitwig's Write Automation on Record; `observedSideEffects`), so a launcher automation clip under a launched clip lands as an arranger automation clip and the parameter's lane gets points where its value changed. The whole pass, clips, automation clips and points, is one Undo step. Copying a scene onto the arranger (`clips.copy`) also brings its launcher automation clips, so recording is the path for a performance, not for keeping automation.

`at` (a beat, quarter notes) on `clips.launch`, `scenes.launch` and `launcher.stop` places the launch or stop on that beat. Agent calls are not timed precisely, so the extension times them: it waits until half a step of the project's default launch quantization before `at` (a step is `defaultLaunchQuantization` bars of the current time signature, counted from beat 0; time signature changes on the transport lane are not followed), sends the launch with that quantization (`launchWithOptions`, overriding the clip's own) or the stop (which uses the default quantization), and Bitwig starts or stops it exactly at `at`. Use a quantization of 1 or 1/2 bar: the play position is reported once per audio block, and a short step leaves little time before `at` (natively on 6.1.10 at 200 BPM, 1/2 bar landed exactly, while 1/16, sent 37 ms early, landed a step late and was reported `unknown`/`readback_mismatch`). The call returns once the result is confirmed: `applied` when the launch or stop was observed queued after the send and the clip is then observed playing (stopped), no longer queued, while the play position is less than half a step past `at`, which a launch that missed `at` (Bitwig would apply it a whole step later) cannot be; `sent` when it was never observed queued, so nothing tells it from the state before (a track already stopped); otherwise `unknown`/`readback_mismatch` (it may have landed a step late). The wait budgeted against `timeoutMs` runs to half a step past `at`. After the send, a transport that stops is `unknown`/`unsafe_state` and a play position that jumps back (a loop or a relocation) `unknown`/`out_of_bounds`; inspect `launcher.list`, never resend. Before anything is sent it needs the transport observed playing (`unsafe_state`), a default quantization other than `none` (`unsafe_state`), `at` on that grid (`invalid_params`), `at` inside the arranger loop when the loop is on (`out_of_bounds`), the play position at most a quarter step after the send point (`out_of_bounds`), and the wait plus one observation window inside `timeoutMs` (`deadline`; `timeoutMs` goes up to 60000 for these methods); a stop or a jump back during the wait refuses the send the same way. Each call holds the launcher until it returns, so several clips on one beat are launched with a scene. A plan is a `batch` in beat order:

```jsonl
{"method":"transport.set","params":{"position":16}}
{"method":"transport.set","params":{"playing":true,"arrangerRecordEnabled":true}}
{"method":"scenes.launch","params":{"target":{"kind":"scene","index":1,"name":"Verse"},"at":20,"timeoutMs":20000}}
{"method":"scenes.launch","params":{"target":{"kind":"scene","index":2,"name":"Drop"},"at":28,"timeoutMs":20000}}
{"method":"launcher.stop","params":{"target":"all","at":44,"timeoutMs":20000}}
{"method":"transport.set","params":{"playing":false,"arrangerRecordEnabled":false,"arrangerAutomationWriteEnabled":false}}
```

The batch stops at the first entry that is not `applied`, `already_matched` or `sent`, and the transport then keeps recording: end it with `transport.set playing=false arrangerRecordEnabled=false` (always allowed), inspect `arranger.list` and `automation.points.get`, and never resend the stopped entry. Read the result back with `arranger.list` (each recorded clip at its beat) and `automation.points.get` (`automationClips`).

### Mixer levels, sends, meters, markers

Guide references are to the Bitwig Studio user guide (5.3 text, the latest published): sends §7.1.6, faders and meters §7.1.8, time signature §2.3.3, cue markers §5.5.1.

**Display-addressed levels.** The controller API has no dB or percent setter and publishes no fader curve, so `{display}` on `tracks.set` `volume`/`pan` and on `tracks.sends.set` `value` bisects the normalized value against the host's own displayed text (`Parameter.displayedValue`): write, wait for the value callback, let the display callback settle two polls, read the text, narrow. The text is only parsed, never converted by a formula: dB needs a `dB` unit, `-inf`/`∞` means the bottom of the scale; pan needs `%`, a side letter or `C`/`Center` (Bitwig itself shows `0.00 %` for centre and `-25.0 %` for left; `25% L` and `C` also parse). A display that cannot be parsed is `invalid_params`/`unsupported_unit` before any write. Success needs the displayed number within half of the last displayed digit of the target; the result carries `displayWrite` keyed by field (`volume`, `pan`, `value`) with `{requested, target, observedDisplay, normalized, originalNormalized, probes, matched, method, failure?, restored?}`, at most 28 writes per field, so several fader moves are written while it searches. An unreachable or unreadable display restores the original value and applies no other field of the call: `not_applied` when the restore is observed (`displayWrite.<field>.failure`: `display_not_reachable` with `observedDisplay`/`normalized` reporting the nearest confirmed probe, `display_unparseable`, `probe_not_observed`, or reason `deadline`), else `unknown`. A bare value is the 0–1 number a read returned; pan 0 is hard left, 0.5 is centre.

**Cue markers.** `markers.list` reads `Arranger.createCueMarkerBank(1024)`: `{markers:[{ref,name,beat}],window,observationsComplete}` sorted by beat; a marker ref is `{kind:"marker",index,name,beat}`, its rank plus name and beat, not an id. Writes need the whole list inside the window and recording/automation off; `markers.insert` also needs an observed stopped transport and refuses a beat that already holds a marker (`target_exists`). The native call only adds at the playhead and adds nothing where a marker already sits, so insert moves the playhead to `beat` (free, checked above), waits until the playhead is observed there, calls `Transport.addCueMarkerAtPlaybackPosition()` once, identifies the one new marker as the single multiset difference of the list, then names it (and moves it to `beat`, should the host have placed it elsewhere) and puts the playhead back where it was in the same controller callback; `applied` also needs the playhead observed back there. A playhead never observed at `beat` adds nothing and is `unknown`/`not_observed` like an unobserved insert. `markers.set`/`markers.delete` take that ref and compare all of it: no marker at the rank is `stale`/`target_not_found`, another name or beat there is `stale`/`target_changed` with the ref now at that rank as `current`. Every write is verified by comparing the full observed list with the expected one (`applied`); an unobserved result is `unknown`/`not_observed`, leaves a hold (`status.holds`) and blocks further marker writes (`unresolved`) until `ack`. Time-signature change markers (guide §5.5.2) have no public API.

**Guide settings.** `metronomeVolume` is `Transport.metronomeVolume()` (normalized 0..1, not dB; read as `{value,display}` with the host's `displayedValue()`), `punchInEnabled`/`punchOutEnabled` are `isPunchInEnabled()`/`isPunchOutEnabled()`, `preRoll` is `Transport.preRoll()`, `defaultLaunchQuantization` is `Transport.defaultLaunchQuantization()` and `recordQuantizationGrid` is `Application.recordQuantizationGrid()`. The three enums accept only an id the host itself lists through `EnumValue.enumDefinition()` (returned inside each unit as `options`; nothing is hand-written here, so the lists follow the installed Bitwig); an unlisted value is `invalid_params` before any field is written, except the value the host currently reports. A stored project id the transport observer reports outside the list is read as the listed id `EnumValue.get()` gives for it (Bitwig 6.1.4 reports `bar` for `1`); a value with no listed id is flagged in `observedOutsideOptions` and writing it back is `already_matched`. The same holds for the track and clip enums. All use the same per-field observer readback and recording/automation guard as the other transport fields. The public API exposes no per-clip or per-scene quantization beyond what is documented under `clips.set`.

**Time signature.** `transport.set timeSignature:"7/8"` calls `TimeSignatureValue.set(String)` (numerator 1–32, denominator 1/2/4/8/16/32 as validated by the toolkit; the host decides what it accepts, readback is the proof) and is verified like the other transport fields; `transport.get` returns the string the host reports.

### Project Key Signature (version-gated)

Bitwig 6.0 added a project key signature, the transport's Root Key and Scale parameters; note FX such as Arpeggiator and Note Transpose follow it with Use Global Key ([What's New in 6.0](https://downloads.bitwig.com/6.0/Release-Notes-6.0.html)), as does Sampler's Spectral mode from 6.1 ([What's New in 6.1](https://downloads.bitwig.com/6.1/Release-Notes-6.1.pdf)). The public controller API has no key signature, so `project.key.get` and `project.key.set` use exact native bindings behind the version/JAR-hash gate (`native_unavailable` otherwise, also for a key the running version's name table lacks; there is no public fallback). On the native document thread the controller Project proxy's target is the project; its transport (`project.state.transport`) holds the tonal space and its key signature, whose Root Key and Scale are host enum parameters.

- **Values come from Bitwig.** Each parameter's options are its own enum definition, read on every call and returned as `options`; nothing is hand-written here. Root Key values are 0–11 (C … B); a Scale value is a 12-bit pitch-class mask (Bitwig 6.1.4 natively: Major 2741, Minor 1453), not an ordinal. A mask outside the list (a custom scale) reads with `label:null`; `scaleName` is Bitwig's own name of the current scale definition (`"minor"`, or `"custom [...]"`).
- **Write.** `root`/`scale` name an option by label (case-insensitive, including ASCII enharmonic root names such as `"F#"` or `"Gb"`) or value; anything else is `invalid_params` before anything is written. Recording or either automation-write mode blocks it (`unsafe_state`); playback may run. Fields that already match are not written. The changed fields are set with the controller setter (`parameter.controller.setRaw`, Root Key first) inside one `project.begin("Set Key Signature")`/`project.end` transaction, so they are one Undo step (`nativeUndo:true`, `undoLabel`), then the key signature is read again in the same document task.
- **Result.** The read's fields plus `fields:{root?,scale?}` with `requested`, `observed` (in the form requested: a label request reads back the label) when it differs, and `applied`/`already_matched` with `verification:"native_readback"`. A field that does not read back is `unknown`/`readback_mismatch`; the result is then `unknown`, leaves a hold and refuses further key writes (`unresolved`) until `ack project.key` after `project.key.get`. Native readback is the model value, not proof that a device follows the key, nor save/reopen.

### Notes: one record, one range rule

A note is one record, the same in `notes.get`, `notes.set` and `clips.insert`: `{beat, pitch, velocity, duration, channel?}`. `beat` is the onset in beats (quarter notes) from the clip start, `pitch` MIDI 0–127 (60 is the same pitch whether the UI calls it C3 or C4), `velocity` MIDI 1–127 (the host's 0–1 value, rounded), `duration` in beats, `channel` 0–15 and omitted when 0. Beats and durations are canonical: Bitwig stores them to 1/1048576 beat, so every value read is already on that step, a request is rounded to it before it is compared, and a note read back and written again compares equal. Range bounds are compared the same way, so `range.end` must lie at least 1/1048576 beat after `range.start`. The identity of a note is (channel, pitch, beat).

#### Operators and expressions

A note record also carries Bitwig's operators and note expressions. `notes.get` lists only those that are on or not at their default, so a plain note keeps its four fields; `notes.set` and `clips.insert` take the same fields. In `notes.set` a value sets a field (and turns an operator on) and `null` turns an operator off (an expression back to neutral). An omitted field depends on `range`: without `range` it keeps the note's value; with `range` it is the default (operator off, expression neutral, not muted), exactly as `notes.get` omits defaults. Floats are compared as float32 and listed as their shortest decimal, so a value read back and written again is `already_matched`.

| Field | Values | Off / default |
|---|---|---|
| `chance` | 0–1, the chance the note plays (rolled per loop pass) | absent: Chance off (or 1) |
| `velocitySpread` | 0–1, random velocity range around `velocity` | 0 |
| `releaseVelocity` | MIDI 0–127 | 100 (Bitwig's value for a new note) |
| `repeat` | `{count, curve, velocityEnd, velocityCurve}`: `count` −127–127 (positive adds that many repeats after the note, so Bitwig's Inspector shows `count + 1` and draws the note in `count + 1` parts; negative is Bitwig's rate-based repeat), the others −1–1 | absent: Repeats off (or `count` 0). Without `range`, omitted members keep an enabled repeat's values; with `range` they are 0. Turning repeats on needs `count` (the others then start at 0) |
| `recurrence` | `{length, mask}`: a cycle of `length` (1–8) loop passes, `mask` one boolean per pass (true: the note plays on that pass) | absent: Recurrence off (or `{length:1, mask:[true]}`) |
| `occurrence` | `always`, `first`, `not_first`, `prev`, `not_prev`, `prev_channel`, `not_prev_channel`, `prev_key`, `not_prev_key`, `fill`, `not_fill` (Bitwig's 11 conditions) | absent: Occurrence off (or `always`) |
| `muted` | `true` | false |
| `timbre`, `pan` | −1–1 | 0 |
| `pressure` | 0–1 | 0 |
| `gain` | 0–1 (0.5 is 0 dB, 1 is +18 dB) | 0.5 |
| `transpose` | semitones −96–96 | 0 |

An operator at its neutral value counts as off whatever its switch shows: Bitwig's new notes have Chance, Repeats, Recurrence and Occurrence switched on at chance 1, count 0, `{length:1, mask:[true]}` and `always`, which play like off, so `notes.get` omits them and they compare equal to an operator that is off; `null` writes that neutral value. Formant is not part of the record: Bitwig's own setter fails on it (6.1.7), so it is neither read nor written.

The randomness stays in Bitwig: the record holds the rule (`chance: 0.85`, `recurrence:{length:4, mask:[false,false,false,true]}`), Bitwig rolls it while playing, and what you read back is the rule, not a played result.

An expression is the value at the note's start. Bitwig stores each as a curve of points; a write sets the point at time 0 (Bitwig adds one when there is none) and leaves later points, and a read lists the first point. A note `notes.set` changes is written as a new note (native path), so a multi-point expression curve drawn in Bitwig on that note keeps only its start value; notes the call leaves unchanged keep their curves. Only the native path reads expressions back: without the native note binding `notes.get` omits them (the result says `unreadFields`), and `notes.set` or `clips.insert` with an expression field is `not_applied`/`native_unavailable` before anything is selected, because the public API's getters do not return what its setters take. When this Bitwig's native binding lacks the operator or expression symbols, those fields are listed in `unreadFields` and refused the same way, while plain notes stay native. A path that does not read a field cannot keep it either: a note whose velocity or duration such a write changes may lose that field's values in Bitwig (the public `setStep` and the native rewrite replace the note), so on a clip with drawn expressions change notes on the native path. Operators work on both paths. An arranger `clips.insert` writes operators and expressions with the note bindings, as an arranger `notes.set` does, and reads them back natively.

`target` is a launcher clip ref (a scene past the count or an empty slot is `stale`/`target_not_found`; another clip or scene name there is `target_changed` with `current`) or, on the native path, an arranger clip ref from `arranger.list`.

**`notes.get format=grid`** renders the result as a read-only pitch x step grid (client-side; the host call is the plain read):

```
"drums A"  beats 0-4  step 1/16
cells: X velocity >=110 · x 60-109 · o <60 · - held · . empty
pitch   1 . . . 2 . . . 3 . . . 4 . . .
42 F#1  x . o . x . o . x . o . x . o .
38 D1   . . . . x . . . . . . . x . o .
36 C1   X . . . . . . x . . X . . . . .
off-grid: none
read-only: each mark is one notes.get record {beat, pitch, velocity, duration, channel}; write with notes.set records (notes.get without format returns them), never with this text
```

The window is the echoed `range {start, end}`, else the loop; columns start at the whole beat at or before it and the header numbers beats from 1 (beat 0 is column `1`). The step is the coarsest of 1/16, 1/16T, 1/32, 1/32T, 1/64 (a quarter, sixth, eighth, twelfth or sixteenth of a beat) that every onset in the window lies on, to 1/1048576 beat; when none fits, 1/16, and every onset off it is listed under `off-grid` as `pitch@beat vVELOCITY dDURATION [chN]` instead of being drawn. A row is one pitch (Bitwig names, C3 = 60), highest first; when any note has a channel other than 0 every row also names its channel. A cell holds one character, space-separated: `X`/`x`/`o` an onset by velocity, `-` a cell the previous note still sounds in, `.` empty. Notes outside the window are listed under `outside`; fields beyond the note itself (expression or operators) under `operators`, grouped by pitch. More than 64 columns wrap into blocks of whole beats; a window over 1024 columns at 1/16 (256 beats) is refused: give `range`. `complete:false` and `exact:false` each add a line.

- **Without `range`** each listed note is written in place: inserted when no note has its (channel, pitch, beat), else the given fields updated. Nothing is removed. `velocity`, `duration` and any operator or expression may be omitted for an existing note (its value stays); a new note needs `velocity` and `duration`. "Give every hat a chance" needs no read first: list the hats with just `beat`, `pitch` and `chance`.
- **With `range`** the notes whose onset lies in it become exactly the listed ones: unlisted notes in it are removed, in the same Undo step. Every listed note must lie in the range. `range:"all"` with `notes:[]` clears the clip. The recipe for removing or moving notes is one call: `notes.get` the range, edit the list, `notes.set` the same range. A listed note is the whole note here: operators and expressions it does not name are turned off or set back to neutral (`velocity` and `duration` have no default and, when omitted, stay as on the existing note). So writing a `notes.get` result back with the same range restores that range whatever was changed since; a list read with a `--fields` projection restores only what it kept and resets the rest. On the public path expressions are not read and a ranged write leaves them as they are (`unreadFields`).
- **With `update`** (and `range`, no `notes`) the notes already inside the range are patched and nothing is inserted or removed except a note that changes pitch: `{velocity, velocityScale, velocityAdd, pitchShift, <operators and expressions of a note record>}`. `velocity` sets it first; `velocityScale` multiplies, then `velocityAdd` adds, the result rounded and kept within 1..127; `pitchShift` transposes by semitones (the `transpose` field stays the note-expression); operators follow the no-`range` patch rule (named ones change, `null` turns one off, the rest stay). The same guards and one Undo step apply (`undo:"one_step"`, native readback). `summary.matched` counts the notes the range matched (`updated`, `inserted` and `removed` count what changed; a transposed note is one removal and one insertion, or an update when it lands on a pitch the range also moves). A write changes the clip's stored notes, so every loop or alias clip sharing that content changes with it. A shift beyond 0..127, onto a note outside the range, or into overlap with a note that stays, or two notes of the range on one channel, pitch and beat, is refused whole with `invalid_params`. A range matching nothing, or an update that changes nothing, is `already_matched`. Native note binding only (`native_unavailable` without it). "Make the verse softer" is `{range:{start,end}, update:{velocityScale:0.8}}`; "transpose a section" is `update:{pitchShift:-12}`.
- A replay of the same request is `already_matched` (nothing written, `undo:"none"`), and so is writing back what `notes.get` read. After an `unknown` result, do not resend: `notes.get` first and decide from what is there.

The result is `{outcome, verification?, reason?, ref, range?, summary:{inserted, updated, removed, unchanged}, undo, exact, count?}`. `unchanged` counts listed notes that already matched; `count` is the number of notes in the clip after the write (native path). A native readback that differs from the planned content is `unknown`/`readback_mismatch` with `mismatch:{missing, unexpected}` (at most 16 notes each).

**Two paths, one request shape.** With the [native note binding](#one-undo-step) (on every mapped Bitwig version) a read lists the clip's note rows directly, so `exact:true`, nothing is selected and a read is never `unknown`; a write is one Undo step read back natively (`verification:"native_readback"`). Without it the public note grid of the launcher cursor clip is used, and every call selects the clip (that moves `cursorClip`); selection counts as dispatch, so a later failure (including a clip rule refused after the read) is `unknown`, never an error. The grid shows the loop only and one onset per cell, at the cell's start. Without the native binding notes are read and written on the 1/128-beat grid (`exact:false`, `onsetResolution: 0.0078125`), one onset per cell. Timing differences under 1/128 beat are not visible there.
- A read binds one window per beat (128 cells, about 0.2 s each); the default `timeoutMs` of `notes.get`, `notes.set` and a `clips.insert` with notes is 30 s. `"all"` reads the loop from beat 0 and a range past the loop end is read up to it; either way the result says `complete:false` with `incompleteReason`, because notes past the loop end are not visible. A read that runs out of time ends with `complete:false` and an `incompleteReason` naming the beat it reached and the range to continue with: read long clips by range.
- A write must put every onset and the range bounds on the 1/128-beat grid, and cannot take `range:"all"` (give `{start: 0, end: <loop end>}`): both are `not_applied`/`native_unavailable` before anything is selected. A range ending past the loop end is refused after selecting (`unknown`, nothing written: end it at the loop end or lengthen the loop with `clips.set`). The write reads the beats it touches (the range, and each listed note from its onset to its end), so an existing note between grid lines is seen at its cell start and not taken for a listed one. A note sustaining into a listed note from before those beats is found by its onset (the grid shows no sustain from an onset outside the window, and a coarser cell under an earlier note's sustain hides an onset): when nothing read on the listed note's channel and pitch lies between it and the start of the run of beats read, every beat from 0 up to that run is read on the write grid too, so the plan sees that note with its duration and refuses the overlap with the native path's message (after selecting, so `unknown` with `reason:"invalid_params"`, nothing written). Times of notes read from the grid are cell starts, so such a message says "about". Everything is read before anything is written: when the deadline cannot cover the read (about 0.25 s per beat, so a write near beat 100 needs about 25 s) the result is `unknown`/`deadline`, nothing written; raise `timeoutMs` (at most 60000). It then runs the same plan, writes cell by cell (a new note, or a changed velocity or duration, with `setStep`; then the note's operators through its note step once the step shows it) and reads back each written window whole, operators included: one Undo step per note (`undo:"per_note"`), or more when operators are set, each setter its own step (`undo:"per_step"`), `verification:"api_readback"`; a window whose content differs from the plan at the deadline (a written note missing, or a note nobody listed) is `unknown`/`readback_mismatch` with `mismatch:{missing, unexpected}`.

Grid data follows observed cursor identity plus a fixed settle delay covering the known Bitwig 6.1.3 refresh debounce; the public API has no grid acknowledgement, so this is not a host-data barrier.

For `.mid` / `.midi` imports, the extension validates Standard MIDI File parsing and requires a positive-velocity note-on or another channel event before dispatch. Controller/program/pitch-only MIDI remains eligible for host import. Malformed, metadata-only or note-off-only files return the error `invalid_file`, without placing a hold. Use `clips.insert` for intentional silence. This preflight does not verify decoded host notes, multitrack placement or tempo metadata behavior. Other file formats retain host-side interpretation. An import already dispatched without an observed content transition leaves a hold, released only by an observed completion or by `ack` after you inspect the slot; there is no automatic reset for possible late writes.

A launcher `clips.insert` (and, without the native note binding, `notes.get` and `notes.set`) explicitly selects the launcher clip in the UI. It binds the cursor using slot-proxy equality and track UUID, with a local cursor-operation lease; no name fallback. This can affect host auto-arm/editor selection according to existing preferences. These calls do not silently change preferences.

#### Note rules

Shared by `notes.set` and `clips.insert` (launcher and arranger). Any onset and duration are valid notes; both are judged as Bitwig stores them (1/1048576 beat; native readback of 0.225 is 0.22500038146972656 = round(0.225 x 2^20) / 2^20). The listed notes on their own: no two share a channel, pitch and beat; none starts before an earlier one on the same channel and pitch ends; with `range`, every one lies in it; for `clips.insert`, every one fits the clip length. Against the clip (`notes.set`): a new note has `velocity` and `duration`; a `repeat` on a note whose repeats are off has `count`; no written note overlaps a note left in place on its channel and pitch (a note sustaining into the range from before it is left in place, so it is judged too); every written note ends by the clip's loop end. Every broken rule is reported in one `invalid_params` error, in request order, each as `notes[i]` with a fix (`... shorten notes[4] to duration <= 0.5`, `... or include beat 2 in range`); nothing is written.

#### One Undo step

With the native note binding (every mapped Bitwig JAR) every note of a `notes.set` call (and of a launcher `clips.insert`) is written as one Undo step, `undo:"one_step"`. Bitwig's public setters post one document event per note, each its own outermost transaction and so its own Undo step; instead one native document task resolves the slot's clip (track UUID, clip name and slot identity checked natively), reads every note row of the clip, runs the range rule against them (the same pure planner the public path and the CI fakes use) and, when the change is not empty, deletes the removed and replaced notes and adds the written ones inside one transaction labelled "Edit Notes" (inner transactions merge into it), sets each written note's operators and expressions there too (the native setters the public note step calls end in), then reads every row back, operators and expressions included. The write passes no editor selection, so it neither clears nor selects notes, and nothing is selected afterwards. A refusal is an error and nothing is written; a failure after the transaction opened is `unknown`, because what ran before it stays committed as that one step, and so is a readback that differs from the plan (`readback_mismatch`): both hold the slot (`next`) until you `notes.get` it and `ack` the hold. When nothing differs no transaction opens (`undo:"none"`). Without the exact binding (another host version or JAR) the module falls back to the public note grid: `undo:"per_note"`, one Undo step per note.

### Track tree and grouping

The guide describes group tracks as uniting "several component tracks … into one higher-level track for streamlined mixing" and grouping as "select the tracks you wish to group and then press [CTRL]+[G]" ([intro to tracks §3.2.1–3.2.2](https://www.bitwig.com/userguide/latest/intro_to_tracks)).

**Tree in `tracks.list`.** The flat bank is configured with `TrackBankContentFilter.ALL_CHANNELS` and lists tracks in tree pre-order, including tracks inside folded groups. Each row adds `type`, `isGroup`, `groupExpanded` (groups only, else null; reports UI fold state), `parent` (the parent group's track ref; null at top level), `depth` (0 at top level) and `parentResolved`. The parent comes from one public `Track.createParentTrack(0, 0)` proxy per bank slot. The first non-master track is top-level, so its observed parent identifies the root group. A track is top-level when its parent is that root, and a child when its parent is a Group in the window. `tree:{complete, groupsPresent, collapsedGroups, reason?, scope}` is true only when the window is complete and every parent is the root or a Group earlier in the window that every track in between descends from. Otherwise `parent`/`depth` are null, never guessed. Reasons: `track_window_incomplete`, `parent_observation_missing`, `parent_not_a_group_in_window`, `group_parent_ambiguous`, `parent_order_inconsistent`, `parent_cycle`. A folded group (`groupExpanded:false`) keeps its children listed in the bank while `collapsedGroups` counts groups folded in the UI; deleting or ungrouping a collapsed group is still refused until it is expanded.

Observed on 6.1.4: right after `tracks.group`, the new group's own parent proxy reported neither the root nor a group in the window, while its children reported the group. A group whose parent proxy names itself or an id outside the window is therefore placed by pre-order alone, and only where that is unambiguous: it is first in the window, or it follows a top-level track that is not a group. Its row then has `parentSource:"preorder_inference"`. A group that pre-order cannot place (for example one directly after another group's child, which could be that child's sibling, the parent's sibling or top-level) is placed by the parent the native track model reports for it (`document.channel.parent` of the group the bank proxy points at, version-gated; the root or a group): requests that read the tree (`tracks.list`, `tracks.insert`, `tracks.group`, `tracks.delete`, `tracks.duplicate`, `tracks.ungroup`) first read it for every unplaced group, and `tracks.group` and `tracks.ungroup` read the native parent of every group in the window in the same native call as the edit (grouping or ungrouping moves other groups too, such as a wrapped group), so the cache is current before the edit is attributed. The reported parent is used only when pre-order allows it (the root, the previous track when it is a group, or one of the previous track's ancestors); the row then has `parentSource:"native_parent"`. A host without the binding, or a group the native model did not report, leaves the tree incomplete with `group_parent_ambiguous`, and `tracks.group` offers `alternatives` (route the layers to a bus with `tracks.routing.set`). When a parent proxy did not decide the row, the row also carries the raw value as `parentObserved`. When the first track is a group, the root is never taken from that group's own value: it comes from the first non-group track (effect tracks count) whose parent is outside the window; without one, groups are placed only by the pre-order rule above. A project without groups needs no parent observation: every track is top-level.

There is no `tracks.move`. Probed on 6.1.10 (API 25): `InsertionPoint.moveTracks` of a track's `before`/`afterTrackInsertionPoint`, given a bank track, dispatched and changed nothing, both for a top-level reorder and for a move into a group (the tree read back unchanged; `moveDevices` is the one that works). The public API has no other track move, and `Application.createAudioTrack` is the only track factory, so a track is placed in a group at creation (`tracks.insert` with an anchor inside the group) and an existing track cannot be moved in.

### Arranger clips (version-gated)

The guide places clips on the timeline by dragging from the Browser "to the desired timeline position" ([arranger clips §5.1.1](https://www.bitwig.com/userguide/latest/arranger_clips_and_the_browser_panel)). It copies launcher clips to the arranger by dragging them onto a track's timeline ([acquiring launcher clips §6.2.2](https://www.bitwig.com/userguide/latest/acquiring_and_working_with_launcher_clips)). It moves and resizes clips by dragging their body and edges (§5.1.2–5.1.4).

The public controller API has no arranger-clip enumeration or creation. `ControllerHost.createArrangerCursorClip` only follows the UI-selected clip (used by the selection edits below). These methods therefore use exact native bindings behind the same version/JAR-hash gate (`native_unavailable` otherwise). They reach the clips on one track's **main clip lane** without selecting anything:

**Arranger selection edits** (S2): the clip is located on its lane and checked (kind, value rules, `expect`) before anything changes; then the user's arranger clip selection and time selection are recorded (once per call; a batch's entries share it), the clip is selected alone in the arranger clip selection (`AJH.EV()` → `tWF.iAj()` → `wSr.dnz()`, set with `Bg1.cfM(Collection)`, read back with `zRo.FzB()` and the clip cursor `zRo.Bws()`). A cursor-clip edit first empties the clip selection and sets its clip cursor to none (`zRo.MRY(null)`), waits until the API arranger cursor clip is observed empty, then selects the clip and waits until the cursor clip shows its track, loop and play values (either wait timing out is `not_applied`/`not_ready`, nothing sent); the clip cursor is put back with the selection. Residual: the API's observed values arrive one host push behind the document, so a stale observation inside that one push could still let the write reach the previous cursor target; the native readback of the target then does not match and the result is `unknown` with arranger writes held, never a false `applied`. Afterwards both selections (and focus, for a command) are put back on their own short operation, which never changes the outcome: `selectionSideEffect` `restored` or `replaced`. Selecting the clip moves Bitwig's play position (to the clip start; a split, to the cut) on 6.1.4 and 6.1.7, so the position read before the call is then set back on its own short operation and read back: `positionSideEffect` `restored` or `moved`, never changing the outcome. Residual: the position readback can pass on an observation one host push stale; no extra wait is added, because some edits never move the position. Writes need what every arranger write needs and share its quarantine. Native X9a E2E (6.1.7, core on 6.1.4) proved notes, transpose, quantize, the loop fields, reverse, legato and quantizeToKey on the arranger selection, and split.

**`arranger.list format=timeline`** renders the rows as a read-only tracks x bars timeline (client-side):

```
tempo 128  4/4  cell = 1 bar (4 beats)
markers: 1 intro · 9 verse · 25 drop
bar    1       9       17      25
Drums  ........AAAAAAAAAAAAAAAABBBBBBBB
Bass   ........CCCCCCCC........DDDDDDDD
Pad    EEEEEEEE........EEEEEEEEEEEEEEEE
Drums: A "drums A" 32-96 · B "drums drop" 96-128
Bass: C "bass A" 32-64 · D "bass drop" 97-128
Pad: E "pad" 0-32, 64-128
off-grid: Bass D "bass drop" 97-128
read-only: exact beats are in the legend and the JSON rows; write with clips.insert, clips.copy, clips.move, clips.set and markers.insert/set, never with this text
```

One cell is one bar at the current time signature (4 beats, with a note, when it is not observed), doubled to 2, 4, 8 … bars when the arrangement would need more than 256 cells; more than 64 cells wrap into blocks. Each (track, clip name) gets a letter in order of appearance (A–Z, a–z, 0–9, then `*`); a cell shows the clip covering most of it. The legend gives every clip's beats `start-end`; a clip that starts or ends inside a cell is also listed under `off-grid`. Markers are given by bar (fractional off a bar line). Track names are aligned by display width (wcwidth) and cut at 24 columns in the grid, never in the legend. Only tracks with clips appear; a track window that is not complete adds a line.

**Safety and evidence:**

- **Writes:** need an observed stopped transport with recording and arranger automation write off. The bank target, track UUID, lane and timeline identity, owning project/context lifecycle and model thread are checked before and after the native call.
- **Overlaps:** a create, copy, move or resize whose range overlaps another clip on the lane is refused (`overlap`). Touching ends are allowed. Nothing is overwritten or trimmed.
- **Results:** `ref` (the clip after the write; none after a delete), `clip` (values, after), `previous` (edits), the whole lane `clips` (each row with its `ref`), `verification:"native_readback"`, `nativeUndo:true`, `undoGroupingVerified` (`true` for a create: the clip and its notes are one "Create Arranger Clip" transaction, one Undo step natively; `false` otherwise).
- **Unknown outcomes:** a readback mismatch after dispatch is `unknown` / `readback_mismatch`. It and any other post-dispatch failure return an unknown result and hold further arranger writes (`arranger.quarantine`, refused `unresolved`) until you inspect `arranger.list` and `ack` it. Reads stay available. Never retry.
- **Identity:** the ref is the clip's start and name, compared on every write; there is no persistent clip identity. Moving a clip makes its old ref `target_not_found`.
- **Aliases:** renaming an alias clip renames the shared content (the name lives on the clip content).

**Not covered:** take/comp lanes, other clip lanes, group-track (meta) clips and effect/master tracks. Which clip, fade and automation clip tasks are supported, and which are natively verified, is in the generated capability map: [arranger clips](docs/capabilities.md#arranger-clips), [audio events](docs/capabilities.md#audio-events) and [automation](docs/capabilities.md#automation). Offline, every binding resolved against the inspected 6.1.4 JAR. Native behavior is established only by the native tests listed in VERIFICATION.

### Grid concepts

Callers reach a Grid through `grid.describe`, `grid.export`, `grid.render`, `grid.apply` and `grid.probe`; the host methods they compose (`grid.get`, `grid.modules.*`, `grid.connections.set`, `grid.parameters.set`, `grid.voicing.*`, `grid.catalog`) are `expose: false` and cannot be called.

The native compatibility gate accepts only the Bitwig versions `src/bitwig_agent/shared/host.json` lists, each with its exact loaded host JAR SHA-256; `status` with `detail:"full"` reports the gate result in its `grid` section. Unsupported or unresolved bindings fail closed: no guessed reflection names, GUI selection or fallback.

**Strings.** A string panel's text is preserved exactly (empty, whitespace and Unicode, no trimming or coercion), bounded at 1024 UTF-16 units.

**Step tables.** Steps, Pitches, Gates, Probabilities and Accents read as `kind:"steps"`: the first `stepCount` entries of an `arrayLength` array (up to 256), each within -128..128 (a finite sanity bound; the shared native generators work in -1..1).

**Device voicing.** A Poly Grid has `voices` (1–64), `voiceStacking` (1–16), `monoMode`, `retriggerMode` and related fields, and only the fields that differ are written. A Note or FX Grid has no voicing model.

**Raw values.** A raw write takes the kind's own token: JSON `true`/`false` for a boolean, a signed 32-bit integer for an integer, the option's **value** (not its list position) for an enum, a finite number within the native range for a float. Nothing is coerced or clamped. For Hgx controls such as Attenuate VALUE, raw `0.5` is native `50%`; bipolar mode changes the raw minimum and is a separate operation.

**Connections.** Connections are stored native-model links, not a proven active signal graph: Note Grid with Enable All Expressions off shows fewer cables than the model holds. The reader does not infer activation from link existence.

**Names and files.** Native names are not always inspector wording (`Hold Time` versus `Timeout`, `Clip Mode` versus `Clipping`). A `.sfz` file's `sample=` paths resolve relative to the `.sfz` folder, and an absolute path is appended to that folder, so keep the samples next to it and name them relatively.

**Unknown topology writes.** A topology write that returns `unknown` / `deadline` places no hold: the native load can still land after the request returned. Read the device with `grid.export` before writing again; never retry blindly. A native failure or unknown outcome quarantines topology writes on that device only, released by inspecting with `grid.export` and `ack grid:<device>`.

**Pending lifetime and restart.** Topology writes share one process-wide marker. While a native topology lifetime is pending (timeout or disconnection is not cancellation), topology writes on every device are refused `busy`; on a held device they are refused `unresolved`. A late native callback settles a pending lifetime by itself. If the settlement never arrives, only a full Bitwig JVM restart clears it (restarting the extension alone does not; save the project first with `project.save`, and a restart does not prove rollback). A malformed or inaccessible marker blocks every device closed. Reads and scalar writes stay available.

See [coverage limits](VERIFICATION.md#coverage-limits-and-unresolved-results).

### Architecture and evidence boundary

`HostBridge` validates, routes and wires the small host services (`Scheduler`, `TrackWindow`, `ProjectState`, `TransportSafety`, `SelectionLease`, `NativePorts`, `Holds`) into each module. `DeviceSources` owns fixed root/layer/child addresses and continuity; one `ParameterModule` owns continuous source-specific parameter data and the shared binding/request. Other domain modules retain their own observations. Grid separates RPC/target guards, the exact-version reflective adapter, bounded model serialization, scalar/panel/topology writers and shared lifecycle admission. The boolean-panel writer reuses parameter context/serialization while retaining its distinct setter and coupled scalar checks. Insertion adds a narrow public boundary and lazy unnamed-package loader subclass, not another transport or transaction layer. Python separates strict schemas, one catalog, transport, CLI and MCP. No project mirror, planner, workflow DSL, automatic GUI fallback, implicit retry or generic transaction layer is introduced.

`ModulatorModule` separately owns root-device read RPCs and bounded serialization through `BoundedJson`; `ModulatorSnapshotReader` owns nonloading primary/direct inventory and exact-value guards. `DeviceSources` supplies the existing root authority and an invalidatable root-read ticket: controller capture/final delivery recheck public observations, while native callbacks use the published epoch/deadline without Controller API getters. Results cross queues as immutable bounded JSON, not native references. This does not change layer cold-index/discontinuity rules or public direct-parameter bindings.

`NativeHost` is lazy/shared through `NativePorts`, centralizing exact version, loaded CodeSource/hash/ClassLoader, descriptor checks and document dispatch while keeping domain errors and bindings independent. `DeviceSources.Native`/`NativeDeviceTargetAccess` share native target/track-alias/UUID corroboration; `NativeReadContext`/`NativeReadContextAccess` share lifecycle and owning-context checks. Initialization, root equality and default Dt remain observations rather than new read gates. `NativeStringPanelAccess` is the shared exact native string-panel reader; Grid additionally uses its separately bound string-panel write binding, which modulator reads do not. Grid retains its own edit-context, writers, quarantine and asynchronous cleanup; modulator reads do not couple to those write paths.

Offline client tests, simulated-host Java tests, transported MCP fixtures and independent musical/UI/persistence E2E are different evidence layers. Passing one does not promote another to passed. Project-name equality alone cannot establish which full project path is loaded.

### Launcher clips: timing, Next Action and the scene window

A launcher clip is addressed by a clip ref `{kind:"clip", track, slot:{scene}, name}` that `launcher.list`, `context.get` and every clip write return. The scene and the clip name are compared on every call: a scene renamed since the read, or another clip name in the slot, is `stale`/`target_changed` with `current` (the clip ref found there); an empty slot or a scene past the count is `stale`/`target_not_found`. An unnamed scene has `name:null` and so no rename protection: name the scenes you address repeatedly. Holds (`launcher.mutation`) are keyed by track and absolute scene.

**Scene window.** The launcher exposes 16 scenes at a time; there is no scene limit. Every operation that addresses a slot or scene holds the `SceneWindowLease` while it scrolls the window to its scene, settles, dispatches and verifies. Operations at the same window position share it; a write facing a window another operation holds is `pending`/`busy` (nothing changed), while `scenes.list`, `launcher.list` and `context.get` wait for the lease until their deadline. A copy within 16 scenes of its source holds the window that shows both.

### Clip tempo

- `clips.stretch {tempo:<BPM>}` is Bitwig's Set Event Tempo: every audio event of the clip plays at that fixed tempo. `keepEnd` true (Bitwig's default) keeps each event's audio end, so its length in beats changes (a 4 s event at project tempo 120 set to 140 grows from 8 to 9.33 beats); false keeps its length in beats as far as its audio reaches (an event never runs past the end of its audio: a 4 s event at 120 set to 90 still ends at 6 beats). Warped events are taken too (beat markers: a warp map with more than two anchors, as an imported or bounced clip has): the User Guide (Clip Menu Functions) says Set Event Tempo "sets a fixed tempo for the contained audio events", and natively every event plays through one linear segment afterwards. A clip with no audio events is `not_applied`/`unsupported_scope` before anything is sent. Once the project's tempo lane exists it keeps a base point even when cleared, so `setProjectTempo` then always writes and engages the automation override, also at an equal tempo. One Undo step. Verified natively: each event's tempo is read from its warp map (60 × its length in beats over the audio seconds it plays) before and after, `eventTempo:{before, after}` (null for a warped event, which has no one tempo), and every event must play linearly and read back within 0.01 BPM (the model is float: 140 reads back 139.999995); `eventLength:{before, after}` gives each event's length in beats, which shows `keepEnd`. A non-finite reading appears as `null` in its event's position. The clip's own BPM, which Set Project Tempo uses, does not change. A changed event count, missing length or unverified tempo after the write is `unknown`/`readback_mismatch` and holds the slot (launcher) or arranger writes; inspect and `ack`, never retry.
- `clips.transform {op:"setProjectTempo", targets:[<one audio clip>]}` is Bitwig's Set Project Tempo: the project tempo becomes the clip's tempo (its own BPM, which Bitwig sets on import; Set Event Tempo leaves it alone). A clip with no tempo of its own (a clip copied from an arranger range reads -1, and Bitwig then leaves the project tempo unchanged) is `not_applied`/`unsupported_scope`. One Undo step. Verified by the transport tempo reading back (`api_readback`, `tempo:{from, to}`); a project already at exactly that tempo, stopped and without tempo automation, is `already_matched` with nothing written (otherwise the tempo is written). Like Bitwig (User Guide, Clip Functions: Set Project Tempo), it overrides tempo automation where the project has some: Bitwig's model sets the tempo and switches the tempo automation's override on when the tempo has an automation lane; natively, with a tempo automation point at 100 BPM, the transport read the clip's 120 afterwards. Every result's `note` says so. Unobserved, it is `unknown`/`not_observed` with nothing held: read `transport.get`, never retry. The result is the `clips.transform` batch shape with one entry.

**Clip commands** (`clips.transform` ops other than `doubleContent`, `clips.duplicate`, `clips.stretch`, `clips.gain`; version-gated). Bitwig runs these commands on the selection of the panel that has keyboard focus, so per clip: the native model gives the clip's kind (note or audio; a kind the command does not take is `not_applied`/`unsupported_scope`, and in a `clips.transform` batch every target's kind is read before any is written, so one wrong kind refuses the batch with `entries[]`); keyboard focus is moved to the Clip Launcher natively, without showing or hiding a panel, and read back (the launcher's own focus state and the window's deepest focused widget) before anything is selected: focus that did not reach the launcher (no Arrange panel or Clip Launcher shown, or a dialog holding focus) is `not_applied`/`not_ready` with nothing selected or sent; then the clip is selected into the launcher cursor, focus is read back once more and the command's actions are invoked, each one Bitwig Undo step. Afterwards the keyboard focus from before the call and the launcher cursor clip from before the call are put back and read back: every result after the selection, failures included, has `focusSideEffect` (`restored`, or `launcher` when focus could not be confirmed back) and `selectionSideEffect` (`restored`, or `replaced`: no previous cursor clip, or it is not in the current track and scene windows, e.g. a batch's later entry moved the scene window away from it; the put-back never scrolls; `selectionSideEffect` is about the launcher cursor clip only: a previous multi-clip selection is replaced by the cursor clip alone (observed on 6.1.7) and is still reported `restored` when its cursor clip is selected again). Each result also has `op`, `ref` and `actions` (the Bitwig action ids invoked). Verification by command: the clip's notes read natively before and after (`reverse`, `reversePattern`, `legato`, `quantizeToKey` on note clips: applied with `native_readback` and `compared:{notesBefore, notesAfter}` once the notes differ); a new clip of the source's name in the empty slot below it (`clips.duplicate`: `created`), whose pattern (`clip.event.pattern`) is then read natively: an alias must use the source clip's pattern (`aliasOf` is the source's ref), a plain copy its own (`pattern:{clips}` counts the clips that use the copy's pattern; otherwise `unknown`/`readback_mismatch`); every audio event's sample start and end read swapped (`reverse` on audio clips: `compared:{events}`); every audio event's gain curve (`audio.event.expressions`, its gain curve's point values: the cube root of the linear amplitude) read before and after: `clips.gain` applied once each point moved by `deltaDb` (Bitwig gives an empty curve one point at 0 dB first and clamps at +18.06 dB; otherwise `unknown`/`readback_mismatch`; a gain the clamp or silence leaves unchanged is `already_matched` with nothing selected or sent; a clip without audio events is `not_applied`/`unsupported_scope` for `clips.gain`, audio `reverse` and `normalize`), `normalize` applied once the gain changed and `sent` when it reads back unchanged (an already normalized clip and an unrun command look the same), both with `gainDb:{before, after}` (each point of each event in dB, null for silence); the clip's pattern read as used by it alone (`makeUnique` on launcher clips: `pattern:{clips:1}`; a clip whose pattern is not shared is `already_matched` with nothing selected or sent); a source whose result would land outside the window it is read back in (a duplicate of a clip in the last row of its scene window) is refused `outside_window` with the kind check, before anything is selected or, in a batch, written; the rest is `sent`. Putting focus and the cursor clip back has its own short deadline and never changes the command's outcome (what it cannot confirm reads `launcher` / `replaced`; a cursor clip whose slot now holds another name reads `replaced`). An effect that is not observed by the request deadline is `unknown`/`not_observed` and holds the slot like the other clip edits (`ack` after inspecting).

Writes of Next Action fields require stopped transport with recording and arranger automation write disabled. Native slot/clip/owning-track identity, attached project/context, model thread and deadline are checked before and after access. Each supplied field reports exact native post-write readback, and omitted settings are checked for unexpected coupling. A write is not an atomic multi-property transaction; partial failure is `unknown`, with settings and editor writes blocked by the shared launcher admission guards. Read-only inspection remains available. Do not retry unknown writes or treat a reload as evidence of recovery.

Timing (`playStart`, `playStop`, `loop.start`) and `loopEnabled` are read-only. An attempted native play-stop write was not observed during E2E validation; timing writes are therefore rejected before dispatch.

The settings adapter uses pinned model methods for Next Action and the same native timing properties as Bitwig's public Clip proxy. Returned values do not establish playback, Undo grouping, persistence, source-audio tempo/stretch behavior, or aesthetic acceptance. Audio-event source tempo remains a separate interface.

Native validation on Bitwig 6.1.4 (before the ref reshaping): all 56 clips in a seven-scene project returned matching timing and Next Action settings. Reversible enabled false/true, action stop/play_next and loop-count 2/1 writes were independently read back. On 6.1.10 every one of the 21 actions and the link-to-loop and delay writes were read back with `clips.get`, and a clip with `play_previous` after one loop handed playback to the clip above it. Scrolling the scene window past scene 15 has only simulated-host evidence until the P2-L native checklist is run.

<!-- BEGIN METHOD REFERENCE (generated by `pixi run capabilities`; do not edit by hand) -->

## Method reference

Every method an agent can call, from the method table in `src/bitwig_agent/protocol/`: the description is what MCP and `<verb> --help` show, and the fields, types, defaults and limits come from the schema each request is validated against. A shared type such as a ref is defined once under [Shared types](#shared-types). Methods with `expose: false` are internal to the host and not listed.

- **status**: [`status`](#status)
- **context**: [`context.get`](#contextget)
- **project**: [`project.read`](#projectread), [`project.save`](#projectsave), [`project.saveAs`](#projectsaveas), [`project.open`](#projectopen), [`project.activateEngine`](#projectactivateengine), [`project.key.get`](#projectkeyget), [`project.key.set`](#projectkeyset), [`project.analyze`](#projectanalyze), [`project.analyzeTree`](#projectanalyzetree)
- **export**: [`export.midi`](#exportmidi), [`export.audio`](#exportaudio)
- **song**: [`song.view`](#songview), [`song.diff`](#songdiff), [`song.beatRelay`](#songbeatrelay)
- **diagnostics**: [`diagnostics.get`](#diagnosticsget)
- **playback**: [`playback.check`](#playbackcheck)
- **ack**: [`ack`](#ack)
- **jobs**: [`jobs.get`](#jobsget)
- **tracks**: [`tracks.list`](#trackslist), [`tracks.get`](#tracksget), [`tracks.set`](#tracksset), [`tracks.sends.set`](#trackssendsset), [`tracks.select`](#tracksselect), [`tracks.insert`](#tracksinsert), [`tracks.group`](#tracksgroup), [`tracks.delete`](#tracksdelete), [`tracks.duplicate`](#tracksduplicate), [`tracks.convert`](#tracksconvert), [`tracks.ungroup`](#tracksungroup), [`tracks.routing.get`](#tracksroutingget), [`tracks.routing.set`](#tracksroutingset), [`tracks.bounce`](#tracksbounce)
- **meters**: [`meters.get`](#metersget)
- **markers**: [`markers.list`](#markerslist), [`markers.insert`](#markersinsert), [`markers.set`](#markersset), [`markers.delete`](#markersdelete)
- **devices**: [`devices.sidechain.get`](#devicessidechainget), [`devices.sidechain.set`](#devicessidechainset), [`devices.list`](#deviceslist), [`devices.get`](#devicesget), [`devices.set`](#devicesset), [`devices.select`](#devicesselect), [`devices.catalog`](#devicescatalog), [`devices.insert`](#devicesinsert), [`devices.delete`](#devicesdelete), [`devices.move`](#devicesmove), [`devices.duplicate`](#devicesduplicate), [`devices.replace`](#devicesreplace), [`devices.remote.get`](#devicesremoteget), [`devices.sampler.get`](#devicessamplerget), [`devices.sampler.slices.insert`](#devicessamplerslicesinsert), [`devices.sampler.slices.move`](#devicessamplerslicesmove), [`devices.sampler.slices.delete`](#devicessamplerslicesdelete), [`devices.sampler.slicing.set`](#devicessamplerslicingset), [`devices.sampler.load`](#devicessamplerload), [`devices.sampler.set`](#devicessamplerset), [`devices.sampler.zones.set`](#devicessamplerzonesset), [`devices.remote.define`](#devicesremotedefine), [`devices.remote.delete`](#devicesremotedelete)
- **transport**: [`transport.get`](#transportget), [`transport.set`](#transportset)
- **chains**: [`chains.list`](#chainslist), [`chains.set`](#chainsset), [`chains.insert`](#chainsinsert)
- **parameters**: [`parameters.list`](#parameterslist), [`parameters.set`](#parametersset)
- **presets**: [`presets.search`](#presetssearch), [`presets.audition`](#presetsaudition), [`presets.save`](#presetssave)
- **grid**: [`grid.describe`](#griddescribe), [`grid.apply`](#gridapply), [`grid.probe`](#gridprobe), [`grid.export`](#gridexport), [`grid.render`](#gridrender)
- **modulators**: [`modulators.list`](#modulatorslist), [`modulators.describe`](#modulatorsdescribe), [`modulators.get`](#modulatorsget), [`modulators.insert`](#modulatorsinsert), [`modulators.delete`](#modulatorsdelete), [`modulators.steps.set`](#modulatorsstepsset), [`modulators.map`](#modulatorsmap), [`modulators.unmap`](#modulatorsunmap)
- **launcher**: [`launcher.list`](#launcherlist), [`launcher.stop`](#launcherstop), [`launcher.returnToArrangement`](#launcherreturntoarrangement)
- **clips**: [`clips.get`](#clipsget), [`clips.insert`](#clipsinsert), [`clips.import`](#clipsimport), [`clips.set`](#clipsset), [`clips.delete`](#clipsdelete), [`clips.copy`](#clipscopy), [`clips.move`](#clipsmove), [`clips.launch`](#clipslaunch), [`clips.record`](#clipsrecord), [`clips.transpose`](#clipstranspose), [`clips.quantize`](#clipsquantize), [`clips.transform`](#clipstransform), [`clips.duplicate`](#clipsduplicate), [`clips.slice`](#clipsslice), [`clips.stretch`](#clipsstretch), [`clips.fades.set`](#clipsfadesset), [`clips.consolidate`](#clipsconsolidate), [`clips.pitch`](#clipspitch), [`clips.gain`](#clipsgain), [`clips.split`](#clipssplit)
- **notes**: [`notes.get`](#notesget), [`notes.set`](#notesset)
- **scenes**: [`scenes.list`](#sceneslist), [`scenes.insert`](#scenesinsert), [`scenes.set`](#scenesset), [`scenes.launch`](#sceneslaunch), [`scenes.duplicate`](#scenesduplicate), [`scenes.delete`](#scenesdelete)
- **arranger**: [`arranger.selection.get`](#arrangerselectionget), [`arranger.selection.set`](#arrangerselectionset), [`arranger.list`](#arrangerlist), [`arranger.time`](#arrangertime)
- **automation**: [`automation.lanes.list`](#automationlaneslist), [`automation.points.get`](#automationpointsget), [`automation.points.set`](#automationpointsset), [`automation.clips.insert`](#automationclipsinsert)
- **audio**: [`audio.route`](#audioroute), [`audio.capture`](#audiocapture), [`audio.analyze`](#audioanalyze), [`audio.compare`](#audiocompare), [`audio.exportReference`](#audioexportreference), [`audio.excerpt`](#audioexcerpt), [`audio.ab`](#audioab)
- **actions**: [`actions.list`](#actionslist), [`actions.invoke`](#actionsinvoke)
- **dialog**: [`dialog.answer`](#dialoganswer)
- **batch**: [`batch`](#batch)

### `status`

*read-only · host call*

Observe project/transport state, not proof of audio or persistence. projectModified: true = unsaved changes, null = unobserved (treat as unsaved). dialogOpen: true when Bitwig shows a modal dialog, then dialog {title, message, buttons} and projectReady=false (projectReadyReason modal_dialog): project writes are refused dialog_open until it is answered (dialog.answer, or the user); null = this host cannot tell (no native binding). The Dashboard can be open when dialogOpen is false. detail=full adds the implemented methods by domain, windows, units and binding availability. Also returns hostVersion, apiVersion, projectName, projectFile (absolute .bwproject path or null), projectBinding (file, untitled, or unknown when native access is unavailable or the project is not yet bound), engineActive, playing, the two window capacities, instance {pid, parentPid, display, waylandDisplay} (which Bitwig process answered), extension {version, build}, holds [{id, ackable, description}]; a gate-open host adds nativeVersion and nativeJarSha256. The client adds extensionMismatch when extension and client versions differ (the call still succeeds), supportedBitwig and bitwigSupport {version, tier: maintained|best-effort|untested|none, note, next?}. projectReady (true/false/null) with projectReadyReason and projectChangedMsAgo is a heuristic, there is no project-loaded event: null = project name not yet observed (blocks nothing); false = project changed within the last 3 s (project_changed_settling: extension start, project switch/recovery, Save As), track bank unsized (track_bank_unobserved) or modal_dialog; true = settled. While false, the writes that require projectReady (tracks.insert/group/delete/duplicate/convert/ungroup, tracks.routing.set, devices.insert/delete/move/duplicate/replace, devices.sidechain.set, chains.insert, clips.insert/import/slice, scenes.insert/duplicate/delete, Grid writes) fail not_ready, and also fail dialog_open while a dialog is open; clips.move, clips.set, clips.delete and clips.copy do not require projectReady; project.saveAs and project.activateEngine are never gated. Dialog message is null for a dialog without one; buttons are among yes, no, ok, cancel. A write whose result is unknown carries dialog when one is open then (for example a save a dialog blocks). detail=full also lists parameterIdentityScope, writeSemantics, projectSaveAs {method, available, reason?, binding, verification} and render {methods, available, reason?, binding} (bindings bind on first query, never dispatch). A snapshot, not a project identity or host-test certificate.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `detail` | string |  |  | = "full" | full adds each domain's binding and coverage section; omitted, status is the brief project state. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

```json
{"detail": "full"}
```

### `context.get`

*read-only · host call*

One read-only orientation call (does not select or move the cursor): projectName, playing, tempo, automationOverrideActive, the two recording/automation safety flags, sceneCount, tracks [{ref (a track ref), index, name, type, selected, launcherSlots [{ref (clip), playing}] occupied slots of scenes 0-15 only}], launcherSlotsComplete (false when more scenes exist: read them with launcher.list), selectedTrack (track ref) and cursorClip (clip ref): the clip the user has selected in the launcher/editor, at any scene. Unobserved values are null, never guessed; cursorClip is null when no clip is selected or it lies outside the observed 1024 tracks. Your own notes.get/notes.set/clips.insert calls move cursorClip. Also projectModified (observed Project.isModified()), instance, projectReady/projectReadyReason (as in status, but an open dialog does not turn it false) and engineActive. It enters scene window 0 itself and waits for an operation holding another window; pending/busy only when the deadline passes first, and a cursor clip it cannot reach by then reads null. launcherSlots is null for a track when any of its slots is unobserved. notes.* without the native note binding also move cursorClip.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `project.read`

*read-only · host call · rows under `reads`*

The reads a project acquisition makes, in one host job: tracks.list, arranger.list, notes.get of each arranger instrument clip (one native job), devices.list of each track with notes, and the transport tempo and timeSignature lanes (automation.points.get); with include also tracks.get, tracks.routing.get, devices.list, modulators.list, devices.sidechain.get, parameters.list, automation.lanes.list and automation.points.get. Returns reads [{method, target?, result | error}] where result is what that method returns for target and error is the error it would answer ({code, reason, message, next?}), a read not started before the deadline an error with reason deadline; a failing tracks.list or arranger.list ends the job with that entry; an unreadable element is an error entry, never omitted or empty. The per-track reads cover the page of limit track rows from offset; truncated {shown, total, nextOffset} is present when more rows follow (call again with offset = nextOffset); tracks.list and arranger.list repeat on every page, the transport tempo/timeSignature lanes are read on the first page, muted tracks' notes only with includeMuted. Reads of one native domain (arranger, routing, automation) run one after another, the others side by side, results in the order issued. coverage {complete, next?, domains} says whether the read is whole: complete is true only when nothing was skipped or failed and no page follows; domains has, for tracks, clips, notes, mixer, routing, devices, parameters and automation as far as read, {total, read, skipped?, failed?} with skipped by reason (muted: notes and devices of muted tracks, paged_out: only what lies after this page, reachable through next; earlier pages are the caller's, so the last page is complete when nothing else was skipped or failed) and failed by error code; totals count tracks as track rows, clips as arranger clips, notes as instrument clips, devices as tracks whose devices.list was or would have been read, mixer as tracks.get reads, routing as tracks.routing.get plus devices.sidechain.get reads, parameters as devices, automation as lane lists plus lane point reads; next {offset} is the next call's offset when paged. Up to 60 s; the acquisition behind project.analyze, song.view and project.analyzeTree. Read-only; no selection.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `include` | mixer\|devices\|parameters\|automation[] |  |  |  | Reads beyond the arrangement: mixer (tracks.get), devices (tracks.routing.get, devices.list, modulators.list, devices.sidechain.get), parameters (devices.list and parameters.list of every device, so one page holds every device's parameters; with automation each row also carries automated, true when its track's lane list names the parameter, false when its track's lanes are all mapped and none names it, absent when that is not known: the track's lanes could not be read, or one of them has no target the read can map), automation (automation.lanes.list, automation.points.get). |
| `includeMuted` | boolean |  |  |  | Also read the notes of muted tracks (they are left out by default). |
| `offset` | integer |  | `0` | ≥ 0, ≤ 1023 | First track row of this page. |
| `limit` | integer |  | `50` | ≥ 1, ≤ 1024 | Track rows one page covers (the paging unit). |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"include": ["mixer", "devices", "parameters", "automation"], "offset": 50}
```

### `project.save`

*writes · host call · inspect with `status`*

Save the open project in place through Bitwig's Save Project pipeline without a dialog whenever the native pipeline is available (whether Project.isModified is true, null, or false, since Bitwig leaves isModified false after some edits such as a track's arm): outcome applied {file, projectFolder, createdProjectFolder, overwrote, fileWritten, fileBytes, expectedProjectName, projectName, projectModified:false, nativeVersion, nativeJarSha256, verificationScope} with verification file_readback once Bitwig's completion callback fires, the file is rewritten, projectModified is false, and projectName matches (no collect or copied fields without collect). With projectModified true or null, an untitled project, an auto-backups copy, or a file outside a project folder is refused before dispatch (invalid_target, next: project.saveAs). With projectModified already false, an untitled project stays already_matched with nothing written, and an unavailable pipeline or a file that cannot be saved in place (auto-backups copy, file outside a project folder) stays already_matched with a warning. Where the Save Project pipeline is unavailable (ungated host), projectModified true or null falls back to the public Save action (applied with api_readback when Project.isModified is observed false afterwards; otherwise outcome unknown, reason not_observed, never re-invoked: inspect dialogOpen, projectModified, the Dashboard, and the intended .bwproject file's modification time). Completed results carry projectModified; a long save that outlived its wait returns {job, next} instead. With collect (Collect and Save, version-gated): Bitwig's own Save Project pipeline saves the project's file in place without a dialog and copies the chosen samples into the project's samples folder; Bitwig's Collect and Save points the project at the copies (not read back; verificationScope not_reopen). The original files stay where they are, and no setting changes. Bitwig copies into the folder's samples/ (a name already taken gets a number). Copies are full duplicates and packaged can pull in whole sound libraries (gigabytes): ask the user before collecting, packaged especially. external = samples outside any project folder or package, packaged = samples from installed packages. Refused before dispatch (invalid_target, nothing changed): an untitled project or one opened from auto-backups (also under versions/; Bitwig would open its Save dialog; next: project.saveAs), a file outside a project folder (the save job would move it into a new folder). outcome applied {file, projectFolder, fileWritten, projectName, projectModified:false, collect, copied} with Bitwig's completion callback and the file rewritten (a save without collect has no collect or copied); copied (relative paths, auto-backups left out; only once the save completed without failure) lists the files new in the project folder since dispatch; anything else written there during the save is included, and null means the folder could not be listed. timeoutMs defaults to 30000. Results, busy, ack and jobs.get as for project.saveAs (a long save returns job saveAs:<session>:<n> with method project.save).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `collect` | [CollectArgs](#collectargs) |  |  |  | Collect and Save: copy these samples into the project folder while saving in place; Bitwig points the project at the copies. The project must have a file. |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"collect": {"external": true}}
```

### `project.saveAs`

*writes · host call · inspect with `status`*

Save the current project to an explicit path without a dialog (also an untitled one), through Bitwig's own Save Project pipeline; the open project then lives there (name = file name). path is the final file: <projects>/<Name>/<Name>.bwproject creates the project folder <Name>, or name a .bwproject inside an existing project folder. Bitwig creates <Name>/ with its .bitwig-project marker (dispatched as <dir>/<Name>.bwproject); the refusal names the path that works. Refused before dispatch (an error, nothing changed): a path outside Bitwig's projects folder unless allowAnyPath (path_not_allowed), an existing file unless overwrite (target_exists; Bitwig moves the old file into the project's auto-backups), an existing non-empty folder without the marker (target_exists), other layouts (invalid_target), auto-backups paths or the name template (invalid_params), a save already running (busy). outcome applied {file, projectFolder, createdProjectFolder, overwrote, fileWritten, fileBytes, expectedProjectName, projectName, projectModified:false, nativeVersion, nativeJarSha256, verificationScope} only with Bitwig's completion callback, the file written (nonempty, new or changed), projectModified=false and projectName = Name. host_refused (an error, nothing written) when Bitwig refused (recording, already saving); job_failed (a failed write; Bitwig restores the previous file but the open project may already carry the new name/path, or a native call throwing after dispatch) is outcome unknown; no confirmation before the wait ends is still running, not unknown: {job:{id, method, state:running, progress}, next}; follow it with jobs.get, which returns this call's own result (project saves are busy until Bitwig's callback, or until you ack the job hold after inspecting). Until the callback arrives project.save and project.saveAs return busy and status.holds lists the job; once the request has returned, ack on it gives the save up (for example when a modal dialog blocks the callback). Never resend it; inspect the file and status when a result is unknown. Files in the old or another project folder are copied in (the dialog default); other external samples stay referenced. status detail=full projectSaveAs says whether the binding is available. The call waits up to 30000 ms.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `path` | string | yes |  | length ≤ 4096 | Final project file: <dir>/<Name>/<Name>.bwproject for a new project folder (Bitwig names a new project's folder after it, so a plain folder of another name cannot hold it), or any .bwproject inside an existing project folder (one holding .bitwig-project). Absolute; no ~ expansion. |
| `overwrite` | boolean |  |  |  | Allow replacing an existing file at path (Bitwig keeps the old one in the project's auto-backups folder). |
| `allowAnyPath` | boolean |  |  |  | Allow a path outside Bitwig's configured projects folder. |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{"path": "/home/me/Bitwig Studio/Projects/Agent Sketch/Agent Sketch.bwproject"}
```

### `export.midi`

*writes · host call · inspect with `status`*

Write the notes of the Arranger timeline to a standard MIDI file through Bitwig's own Export MIDI job (the call its dialog makes; version-gated), changing no setting: type 1, 960 ticks per beat, one MIDI track per track that has content (arranger clips, launcher clips or automation), named after it, notes from arranger clips only, the project tempo and time signature in the first. Launcher clips are not exported (Bitwig's rule): put them on the arranger with clips.copy first. Refused right before the job starts (an error, nothing written): an existing path (target_exists), a missing or read-only folder (invalid_target); Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. outcome applied when Bitwig reported completion and the file reads back as MIDI (the JDK parser): {file, bytes, midiType, ticksPerBeat, tempo, notes, tracks [{name, notes}], nativeVersion, nativeJarSha256}, verification file_readback; an arranger without notes still writes a file and adds a warning. Completed without a file: outcome unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not completed in time (deadline), or a file that does not read as MIDI (readback_mismatch): outcome unknown; inspect the file, never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `path` | string | yes |  | length ≤ 4096 | The new .mid or .midi file, in an existing folder. Absolute; no ~ expansion; refused if it exists. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"path": "/home/me/Music/Exports/Agent Sketch.mid"}
```

### `project.open`

*changes state, not content · host call · requires `stopped` · inspect with `status`*

Open a project file without a dialog, through Bitwig's own open of a document by path: Bitwig opens it in a new project tab and selects it, and the controller follows the selected project; the project open before stays open in its tab, unsaved edits kept. A file already open in another tab selects that tab. The selected project's own file is already_matched, nothing sent. Refused before dispatch: a path that is not an existing .bwproject file (invalid_target), a path that is not a .bwproject (invalid_params), a playing transport or recording (unsafe_state). outcome applied only with Bitwig's completion callback, the controller's projectName equal to the file name and the selected project's file equal to path (the result has file, expectedProjectName, projectName, selectedFile, nativeVersion, nativeJarSha256; verification native_readback); a same-name project still selected is unknown, reason readback_mismatch; host_refused (an error) when Bitwig refused (for example while quitting); a failed open is outcome unknown, reason job_failed; no confirmation before the deadline is outcome unknown, reason not_observed (a dialog, for missing files or a newer version, may be waiting). Inspect status, never retry. A newly opened project's audio engine may be inactive: check status.engineActive and use project.activateEngine. The call waits up to 30000 ms.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `path` | string | yes |  | length ≤ 4096 | An existing .bwproject file. Absolute; no ~ expansion. |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{"path": "/home/me/Bitwig Studio/Projects/Agent Sketch/Agent Sketch.bwproject"}
```

### `project.activateEngine`

*changes state, not content · host call · inspect with `status`*

Activate the audio engine for the current project (native "Activate Engine For Project" action, dispatched once, never retried). After a Bitwig restart the recovered project can have engineActive=false: clip launches then return not_observed and captures are silent. outcome applied only when hasActiveEngine is observed true within the request deadline (already_matched if it already was); otherwise outcome unknown, reason not_observed. clips.launch, audio.capture and grid.probe refuse with engine_inactive until this succeeds. Dispatched only when hasActiveEngine is false; every result carries engineActive.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `project.key.get`

*read-only · host call*

Read the project Key Signature (the transport bar's Root Key and Scale) from Bitwig's native model: root and scale are {value, label, options:[{value, label}]} with Bitwig's own option lists (root 0..11; scale value is a pitch-class bit mask, e.g. Major 2741, Minor 1453; label null for a mask outside the list), scaleName is Bitwig's own name of the current scale ('minor', or 'custom [...]'). verification native_readback. Result also carries nativeVersion and nativeJarSha256. Needs the native gate (exact supported Bitwig and JAR hash): native_unavailable otherwise (also for a key the running version's name table lacks), the public API has no key signature.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `project.key.set`

*writes · host call · requires `notRecording` · inspect with `project.key.get`*

Set the project Key Signature: root and/or scale, each an option label from project.key.get (case-insensitive, e.g. root 'D', scale 'Minor') or its integer value. A choice outside Bitwig's own list is invalid_params before anything is written. Changed fields are written in one native transaction, one Undo step ('Set Key Signature'), then read back from the model: per-field outcome applied/already_matched with verification native_readback, or unknown with readback_mismatch (inspect project.key.get, never retry; further key writes are refused as unresolved until ack project.key after project.key.get). Fields that already match are not written; the result is the read's fields plus fields {root?, scale?} with requested, observed (in the form requested) when it differs, nativeUndo (true when a field was written) and, only after a write, undoLabel. Native readback is the model value, not proof that a device follows the key, nor save/reopen. Recording or automation write blocks it (unsafe_state); playback may run. native_unavailable without the native gate.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `root` | integer \| string |  |  | string: length ≥ 1, length ≤ 4096 | Root Key: an option label of project.key.get (case-insensitive) or its integer value; Bitwig's own list (e.g. 'D' or 2). |
| `scale` | integer \| string |  |  | string: length ≥ 1, length ≤ 4096 | Scale: an option label of project.key.get (case-insensitive) or its integer value; Bitwig's own list (e.g. 'Minor' or its pitch-class mask 1453). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"root": "D", "scale": "Minor"}
```

```json
{"scale": 2741}
```

### `project.analyze`

*read-only · client-side, may call the host*

Objective metrics from project data, not audio: the arrangement's notes and clips (tracks.list, arranger.list, notes.get of each arranger instrument clip, devices.list, tracks.get for mixer, tracks.routing.get, modulators.list and devices.sidechain.get for devices, automation.lanes.list and automation.points.get for automation, the transport tempo and time-signature lanes; nothing is written or selected), a saved project.read JSON snapshot with file (offline, mutually exclusive with midiPath), or an absolute MIDI file with midiPath (offline). Launcher clips and muted tracks are left out. The transport's tempo lane gives the tempo and its first time signature the one meter; tempo ramps (held at their start), meter changes and unreadable lanes are listed under song.source.unknown. Sections are the cue markers (material before the first is '(start)'; none: one '(song)' section), or sections=[{name, startBeat, endBeat}]; startBeat/endBeat crop the song; originBeat is where song bar 1 starts; offsetBeats is the beat at second 0 for every seconds value. metrics (default all): density (active tracks and onsets per beat per bar and section, layers added/removed at each section boundary), phrases (section length in bars, largest power-of-two multiple), peak (first bar/section of maximum density: a time-to-peak proxy), harmony (music21 key per song and section, chord, Roman numeral and bass degree per bar; drum tracks left out; needs the optional analysis extra), melody (range, step/leap, contour, climax of each pitched track's top line; melodyTracks narrows), velocity (mean, stdev, extremes, randomized share per track and section), mixer (every track's fader, pan, mute, solo and sends with refs from tracks.get, dB as displayed, pathDb through enclosing groups, enabled sends per effect track, pan placement of the tracks sounding in each section; project only; one tracks.get per track), devices (per track its output, root devices, modulator mappings and sidechain sources with refs, group children, tracks per output; project only; per track tracks.routing.get and devices.list, per root device modulators.list and devices.sidechain.get), roles (register and polyphony per track and section; no labels), automation (every arranger lane with its parameter ref from automation.lanes.list; per section and lane its range, travel, direction and ramp into the section's end; project only; one automation.lanes.list per track and one automation.points.get per mapped lane). Each metric names its method under provenance. Values are measurements without targets or genre defaults; compare them against a reference or your intent. Details. Tempo: lane points hold to the next, a step is two points at one beat, a lane starting after beat 0 holds the current tempo before it (bpm is then null and song.tempoChanges lists [beat, bpm]); with no lane points the current tempo; a lane that cannot be read, is cut, has a bpm its display does not confirm or an interpolation other than linear or hold keeps the current tempo and is listed under song.source.unknown with complete false; later time-signature changes are listed as meter_changes_not_followed (meterChangesIgnored for a MIDI file, whose tempo changes are listed in tempoChanges, consecutive events with the same tempo merged; a constant tempo is reported as bpm). A bound in seconds without a project tempo is invalid_params, as is an unknown metric name. Sections and spans: a top-level span crops the song first and the cue markers inside it are the sections; a span or section that resolves to no beats or lies outside the song is invalid_params, one past either end is clamped (startClamped/endClamped on song.span, the section and every metric's sections[]); tracks keeps only the named tracks of the song metrics (mixer, devices and automation still list every track). Reads: a clip's content is placed from its play start and wraps at its loop end, a note is cut where its pass ends (a cut list makes song.source.complete false, partialClips), muted notes are left out, a Drum Machine marks the track's notes as drum hits; launcher clips are not on the timeline. Muted tracks are left out of the song metrics (song.source.excluded); mixer, devices and automation still list them. midiPath: one track per file track with notes, marker meta events as cue markers, a track as drums when all its notes are on channel 10, the tempo events; mixer, devices and automation return null with a reason. Bars follow one time signature from bar 1 at originBeat (4 for a one-bar 4/4 lead-in, which is then bar 0). Results carry song {source, bpm, beatsPerBar, span, sections, tracks with kind, note and clip counts, drums} and metrics by name; a named metric that needs a missing extra is unsupported_platform, an unnamed one is listed under skipped. density: active tracks (a note of an instrument track, or a clip of an audio track, overlaps the span) and onsets per beat per bar; per section layers and the ones added/removed against the previous section; a section or span with no bar starting in it has null activeTracksMean and activeTracksMax and a reason (onsetsPerBeat is still measured). phrases: start bar, length in bars, startsOnBarLine and multipleOf (largest power of two up to 32 dividing a whole number of bars, null when fractional). peak: first whole bar of maximum active tracks, first bar of maximum onsets per beat, first section of highest mean active tracks, firstSoundBeat (earliest note or clip start). harmony: Krumhansl-Schmuckler key with the next two candidates (name such as Eb major, spec such as Eb:ionian, which audio.analyze key takes; flat spellings) per span and section; per bar chord tones (at most five, sounding at least half as long as the top one), bass (lowest pitch sounding at least a quarter of the bar; the lowest pitch of the bar when none does), chord name, roman and degree, and bassDegree; per section the degree progression and bassProgression with equal neighbours merged. melody: the skyline (highest pitch per onset) per pitched track: range, steps (1-2 semitones), leaps, repeats, stepShare, contour counts, climax (position 0 first onset to 1 last note end); per section range and mean pitch. velocity: mean, population stdev, extremes and distinct values of the written velocities; spreadShare and chanceShare are the shares of notes with velocitySpread or chance < 1, which Bitwig re-rolls at playback. mixer: channels[] rows with track, type, parent, volume {ref, value, display, db}, pathDb (null when a group is silent), pan {ref, value, display, position} (position = (value - 0.5) * 2), mute, solo, sends[{ref, value, display, db, name, enabled, preFader, effectTrack}]; dB is parsed from the host display text and null for -inf; summary faderDb {min, max, spread}, atUnity, silentFaders, muted, soloed, sends per effect track; per section pan[{track, position}] with left/centre/right counts and meanAbsPan. devices: tracks[] rows with track, type, parent, output and devices[{device, name, type, modulators, sidechains}]; summary groups, feeds, deviceNames, sidechainSources, modulation; a failed read makes that element null and counts under unread; chains inside devices and preset names are not read. roles: lowest, median and highest written pitch and polyphony (mean count of its notes sounding at each of its onsets). automation: lanes[] with track, target (parameter ref or null), name, count, pointsHash, automationClips and a reason when unmeasured; a lane whose points.get pointsHash differs from the listed one changed between reads and is unmeasured; per section and lane start, end, min, max (normalized 0..1), travel, direction (up, down, flat), travelPerBar and rampIntoEnd (change over the last bar); values are held or linear between points, segment curves are not applied, and arranger automation clips' own points are not read.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sections` | [AnalysisSection](#analysissection)[] |  |  | items ≥ 1, items ≤ 128 | Sections [{name, startBeat\|startSeconds, endBeat\|endSeconds}] in place of the cue markers; every metric reports each in its sections[] (name, startBeat, endBeat, startClamped/endClamped where the song clamped it). |
| `startBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze from this beat (see offsetBeats). |
| `endBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze up to this beat. |
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze from this time (seconds from the start). |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze up to this time; an end past the input is clamped to it (endClamped). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in before beat 0). Shifts every beat given or reported. |
| `midiPath` | string |  |  | length ≥ 1, length ≤ 4096 | Analyze this absolute .mid/.midi file offline instead of the open project (no Bitwig needed); its marker events are the cue markers. Mutually exclusive with file. |
| `file` | string |  |  |  | A saved project.read result (one page or a list of pages, JSON) to read instead of the open project: no host is needed. Mutually exclusive with midiPath. |
| `metrics` | density\|phrases\|peak\|harmony\|melody\|velocity\|mixer\|devices\|roles\|automation[] |  |  | items ≥ 1 | Metrics to run; default all (harmony is skipped without the analysis extra). |
| `tracks` | string[] |  |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 256 | Only these tracks, by exact name; default every track with notes or clips. |
| `originBeat` | number |  |  | ≥ -65536, ≤ 65536 | The project beat where song bar 1 starts (default 0; 4 for a one-bar 4/4 lead-in, which is then bar 0). Every bar number follows it; beats and offsetBeats do not move. |
| `melodyTracks` | string[] |  |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 256 | melody: only these tracks; default every pitched track. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"metrics": ["density", "harmony"], "offsetBeats": 4}
```

```json
{"midiPath": "/tmp/song.mid"}
```

```json
{"file": "/home/me/project-read.json"}
```

### `project.analyzeTree`

*changes state, not content · client-side, may call the host · rows under `tree.nodes`*

Hierarchical audio analysis of the open project in one pass (client-side; needs the optional audio extra and the transport stopped): reads the tracks, clips, notes and devices (nothing in the project is written or selected; the only files it writes are the renders and the run folder under cacheDir), classifies each track and group, then renders the mix, every group and every track that plays in the span in ONE export.audio job (FLAC 24-bit, post_fader; tailBeats extra render after end, analysed only up to end), measures each stem with audio.analyze (modes) and compares it with the range of its reference level: mix, group:<role>, cat:<category> (a drum track named kick, snare, clap, hat, cymbal, tom, perc...) or track:<role>. Roles come from groups first (a group named Drums, Bass, Harmony/Keys, Lead, Vocals or FX, or overrides, gives its tracks that role at high confidence); a track outside a role group uses routing into one, a Drum Machine, a name token, then its register and polyphony, at most medium confidence. Result: runId, fingerprint, viewHash (song.view's, of the project as read), span, summary, cost {jobs, renderedSeconds, renderWallSeconds, wallSeconds, reads, cacheHits, writes}, findings ranked by range widths outside (limit/offset; truncated {shown,total,nextOffset?} when cut) in song.diff's shape with method stem, confidence and attribution {parent}, unknown (unreadable reads), skipped (muted tracks, tracks playing nothing in the span) and tree {path, total, nodes (paged by nodeLimit/nodeOffset)}: each node carries its values ({mode.field: number}, per-band and per-frequency entries included), so tracks and groups compare from this one call without audio.analyze per stem; tree.json in the run folder holds every node with its refs, role, level, file, the values and the unchanged audio.analyze envelopes (metrics). --format=jsonl|csv|tsv [--fields=label,role.role,values.loudness.integratedLufs] prints one row per tree node. Pass run=<runId> to page the stored findings and nodes without rendering again. calibrate renders a discarded warm-up and the stems three times and adds noise per node. timeoutMs (default and ceiling 600000) is the wall budget of the whole call, renders included: a render that outlives its wait is followed with jobs.get inside that budget. A render still running when the budget is spent, or acknowledged, ends the call as a running handle {job, runId, next} (no outcome, CLI exit code 4), nothing measured yet; the run is kept in its folder and its next is project.analyzeTree run=<runId> [cacheDir=...], which follows that job (never rendering it again), measures its stems and returns the result, or the handle again while the job still runs; the project must be unchanged since the render was dispatched (else target_changed, nothing measured). With calibrate each of its renders is followed the same way and run= goes on with the ones left. A render that ends unknown is an unknown result: follow its job with jobs.get; it is never retried, and run= on a render dispatched without its job seen is unknown too. Measurements of a file already measured come from the cache (cost.cacheHits); renders are not reused (the fingerprint cannot see device parameters). since=<runId> adds compare {since, viewHash {before, after, equal}, noise (calibrate|since|none), nodes {compared, onlyBefore, onlyAfter}, summary (fields per verdict), changes (fields past their noise, ranked by how many times over it; limit/offset; truncated), and when noise is none, noiseModel null with rawChanges (measured non-zero before->after deltas sorted by magnitude, omitting 1/3-octave series bins, paged by limit/offset with rawChangesTruncated)}; call calibrate on the first run (or on both) so the changes have a noise, and render once after project.open before the first run. To compare two runs call again with since=<runId> and read compare.changes; do not diff nodes by hand. Details. Writes render files (and tree.json) under cacheDir, default $XDG_CACHE_HOME/bitwig-agent/analyze-tree/<project>/<runId>/; the oldest runs are removed past 4 GiB; metrics/ keeps the envelopes by file sha256, modes, analysis arguments and an analyzer digest, so a changed metric is never served stale. Roles: a group's role is its override, else a role token in its name; a track's own override wins, else a track inside such a group takes the group's role at high confidence (nearest classified group wins); other tracks, at medium confidence at most: routed into a role group's input (the track is then a child of that group, and the group plays when it does), a Drum Machine, a name token, then register and polyphony (bass: median pitch below 48 and monophonic; harmony: polyphony from 2.5; lead: monophonic from pitch 60; else low). A drum track's category (kick, snare_clap, hats, cymbals, toms, perc, or unclassified when nothing matches) comes from the override, then its track and device names; effect tracks are excluded by default and included with role fx and kind return when includeReturns is true; the master has no role. Sections: when sections is 'markers' (cue markers inside start..end) or [{name, start, end}] within start..end, the stems render only once over renderStart..end+tailBeats and each requested section is sliced and measured in memory from those stems, adding per-node sections and top-level sections and sectionContrast (adjacent section-vs-section deltas over core mix/perceptual metrics, omitting raw 1/3-octave series bins). Render: master first, then every playing group and track in track order, FLAC 24-bit over max(0, start - prerollBeats)..end+tailBeats (defaults: the song's start and end, prerollBeats 0, tailBeats one bar), tap pre_fader|post_fader; muted tracks and tracks playing nothing in the span are listed under skipped; tracks limits the track stems (the mix and groups always render); only start..end is measured; when prerollBeats is 0 and a planned track has a note or clip starting strictly before start and overlapping start..end, warnings names those tracks and suggests prerollBeats; an unknown export result is returned whole with its job and never retried. Measure: each file through audio.analyze (modes, default loudness and spectrum; project tempo, offsetBeats = renderStart, startBeat = start when prerolled, endBeat = end); a node whose level the reference lacks is measured only. Result: outcome applied with verification file_readback; fingerprint is the SHA-256 of the project reads and settings; summary {nodes, compared, fields {in, low, high, unknown} (range verdicts only), skipped}; tree.json node: id (mix, group:<name>, track:<name>; a repeated name gets #2), kind, label, refs, parent, children, role {role, confidence, source, group}, category, level, file, findings, metrics, values. run=<runId> returns the stored findings (result.json in its folder holds the full ranking) and nodes with stored:true without reading Bitwig, rendering or re-ranking, so pages never overlap (a run whose render was still running is followed instead, as above); any other argument except limit/offset/nodeLimit/nodeOffset/cacheDir/timeoutMs is refused, a pruned run is invalid_params, and truncated.nextOffset is the offset to pass. calibrate: four jobs instead of one (a warm-up render, then the stems three times: A1, A2, A3); each node's noise {exact, nullDb, residualDb} is its worst pair (exact: all three identical; about +3 dB: uncorrelated); each measured field gets a threshold max(2 * max|Ai - Aj|, resolution) over the pairs, kept in tree.json; a change just past it is weaker evidence than one many times over (overNoise); a calibrate run may need the whole timeoutMs budget, and an MCP client's own request timeout may be shorter. since: start, end, tailBeats, prerollBeats, modes and tap default to that run's (another value is invalid_params); targets are checked against the inherited modes; nodes are matched by track identity (the stored track id), never by display id, and unmatched ones are listed in onlyBefore/onlyAfter; the earlier side is not rendered again (its stored envelopes are the baseline), so a comparison costs one job (four with calibrate); verdicts per field are unchanged, within_noise, unknown_noise, then closed, improved, worsened or moved; the noise is this call's calibrate, else the earlier run's, else none; changes[{id, node, field, units, before, after, change, noise, overNoise, noiseExact, verdict}] rank a zero-noise change first when the node's renders were identical, each matched node's tree row gets compare {quiet, changed, rawChanges?}, and findings outside their range carry delta; viewHash equal means the default-level song.view (no exact notes, no mix details) is unchanged; a move can then still come from edited notes, mix settings, device parameters, sound content or noise.audio.compare fits files outside a run, or reference ranges, when there is no earlier run to compare with.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number |  |  | ≥ -65536, ≤ 65536 | Span start in beats (default: the start of the song). |
| `end` | number |  |  | ≥ -65536, ≤ 65536 | Span end in beats (default: the end of the last clip, rounded up to a bar). |
| `tailBeats` | number |  |  | ≥ 0, ≤ 256 | Beats rendered after end so effect tails are in the file; only start..end is analysed (default one bar). |
| `prerollBeats` | number |  |  | ≥ 0, ≤ 256 | Beats rendered before start (clamped to beat 0) so notes, envelopes and effects ring into the span; only start..end is analysed (default 0). |
| `modes` | loudness\|stereo\|pump\|dynamics\|level\|spectrum[] |  |  | items ≥ 1, items ≤ 6 | audio.analyze modes measured per stem (default loudness and spectrum); fields are named mode.field. |
| `reference` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute .json reference (audio.exportReference): each node is compared with the ranges of its level. |
| `targets` | object |  |  | entries ≥ 1, entries ≤ 256 | Inline {mode.field: {min, max}} ranges for the mix level; they replace the reference's ranges of those fields. |
| `tracks` | [TrackRef](#trackref)[] |  |  | items ≥ 1, items ≤ 64 | Only these tracks get a stem of their own (default every track that plays in the span); the mix and the groups always do. |
| `overrides` | [TreeOverride](#treeoverride)[] |  |  | items ≥ 1, items ≤ 256 | Roles and drum categories you know, in place of the group, name and note evidence. |
| `includeReturns` | boolean |  |  |  | Include Effect/Return tracks in the planned tree (role fx, default false). |
| `sections` | string \| [TreeSection](#treesection)[] |  |  | string: = "markers", array<TreeSection>: items ≥ 1, items ≤ 128 | Measure multiple sections from the single render pass: "markers" uses project cue markers inside start..end, or pass [{name, start, end}] beat spans within start..end. |
| `tap` | post_fader\|pre_fader |  |  |  | Export tap (default post_fader). |
| `calibrate` | boolean |  |  |  | Render a warm-up (the first render after project.open differs from every later one; discarded), the stems three times: each node reports noise {exact, nullDb, residualDb}, how far its worst pair of renders differs, and every measured field gets a noise threshold, max(2 * max\|Ai-Aj\|, resolution) over the pairs, that a later call's since judges its changes by. Four jobs instead of one. |
| `since` | string |  |  | pattern `^\d{8}T\d{12}Z-[0-9a-f]{8}$` | A runId of an earlier run to compare with: start, end, modes and tap default to that run's (another value is refused), and each node's fields are judged against its envelopes: unchanged, within_noise, improved, worsened, moved or closed. The noise is this call's own calibrate, else that run's, else unknown_noise. |
| `limit` | integer |  |  | ≥ 1, ≤ 200 | Findings (and changes) returned, ranked (default 10). |
| `offset` | integer |  |  | ≥ 0, ≤ 100000 | Findings to skip (paging; default 0). |
| `nodeLimit` | integer |  |  | ≥ 1, ≤ 500 | Tree nodes returned (default 20). |
| `nodeOffset` | integer |  |  | ≥ 0, ≤ 100000 | Tree nodes to skip (default 0). |
| `cacheDir` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute folder for renders and measurements (default $XDG_CACHE_HOME/bitwig-agent/analyze-tree). |
| `run` | string |  |  | pattern `^\d{8}T\d{12}Z-[0-9a-f]{8}$` | A runId from an earlier call: return its stored findings and tree nodes at limit/offset and nodeLimit/nodeOffset, without rendering again (a finished run is not read from Bitwig; one whose render was running is followed, and a second call on it meanwhile is busy; only those, cacheDir and timeoutMs may accompany it). |
| `timeoutMs` | integer |  | `600000` | ≥ 100, ≤ 600000 |  |

```json
{}
```

```json
{"reference": "/tmp/ref.json", "modes": ["loudness", "spectrum", "dynamics"], "calibrate": true}
```

```json
{"start": 32, "end": 64, "targets": {"loudness.integratedLufs": {"min": -12, "max": -8}}}
```

### `song.view`

*read-only · client-side, may call the host · views `format=text`, `format=intent`*

The open project (or a saved project.read JSON file with file, offline with no host) as one bar-anchored, deterministic view, read only (tracks.list, arranger.list, notes.get of each arranger instrument clip, devices.list, the transport tempo and time-signature lanes, project.key.get; nothing is written or selected). Level 0 is the song map: tempo (and tempo changes), time signature, originBeat, the declared key (project.key.get) and the estimated key (project.harmony), sections (cue markers as bars, length and power-of-two multiple from project.phrases), markers (every cue marker with its beat and ref, also one that is no section such as an End marker at or after the song end) and every track (type, group parent, mute, drums). Level 1 adds the bar grid: equal neighbouring bars merged into ranges with the section, the layers that sound (each with its track ref and the clip refs that sound in the range) and per bar the chord (name, Roman numeral, bass degree from project.harmony) and onsets per beat (project.density). Level 2 adds each track's notes bar by bar (beat from the bar start, pitch, duration, velocity, chance and velocitySpread when set) with the clip ref, content beat and loop pass each note comes from (alias is unknown: Bitwig lists no pattern identity) and the notes off the 1/64 grid under offGrid; maxNotes cuts at a bar line (truncated.nextBars). Level 3 adds mix, per track: volume, pan and sends (tracks.get), the root devices with bypass (devices.list enabled, falling back to devices.get when omitted) and sidechain components with their source (devices.sidechain.get), and each automation lane's shape per section (direction rise, fall or flat, start, end, min, max, ramp into the section's end, from automation.lanes.list and automation.points.get; a lane cut at the read's cap or without a parameter ref is {unknown}). Muted tracks are shown and flagged (mute), while the chords and onsets leave them out. Bars come from originBeat and the song's one time signature. Nothing unreadable is shown as empty: an element that could not be read is {unknown: reason} and listed in source.unknown with the read, reason and next; source.complete says whether every read was whole. A failing tracks.list or arranger.list is an error carrying that read's next. source.viewHash is the SHA-256 of the canonical JSON of the view: the same project state gives the same hash. The reads are not atomic: a project edited meanwhile can tear the view, so compare viewHash before and after when it matters. format=text is the read-only text view; it is never input, write with the refs in the JSON. format=intent is the view as an intent document (help song.intent), for what the level shows: the song map, at level 1 the layers and chords, at level 2 the exact notes, at level 3 the mixer volume, pan and sends, device names, sidechain sources and automation shapes (device, track and send parameters). Details. Bar 1 starts at originBeat with one meter (the first time signature of the transport lane; changes are listed under source.unknown). Layers: a track sounds by its notes (instrument track) or its clips; silent bars before bar 1 (a lead-in) are left out; bars past the song are clamped (barRange {from, to, songBars [first, last bar of the song], clamped}) and tracks narrows only the layers, not chords and onsets. Notes: a note belongs to the bar it starts in, beat 0-based from that bar's start, pitch MIDI with 60 = C4 in text (Bitwig's UI shows C3), contentBeat is the beat inside the clip content that notes.set addresses; a fix in looped content changes every pass and a fix in an aliased clip other clips too; a clip whose notes.get failed is listed in its track's unknown, never as no notes; text view lines are |bar| pitch@beat:duration with !velocity unless 100, ?chance, ~spread, beats counted from 1. Mix: devices is the root chain [{name, ref, type, index, bypass, sidechains}] (bypass is devices.list's enabled inverted, falling back to devices.get only when a row omits enabled; sidechains carry ref, label, kind, kinds, writable, source, sourceName); a lane's unknown is the failed read's message, truncated (automation.points.get returned fewer points than the lane counts) or no_parameter_ref; a chain, bypass, sidechain or lane list that could not be read is {unknown: reason} and listed in source.unknown; a failing tracks.get is the error it answered. Fail closed: a chord is {unknown: unsupported_platform} when the analysis extra is missing, and a layer whose clip notes could not be read, with nothing else of the track sounding, is {unknown: 'notes'}; a clip read only in part still contributes its notes and chords and sets source.complete false with partialClips; source.unknown [{element, method, reason, next?}]; source.complete is false when any read was cut or unknown (partialClips, an unobserved lane, ramps or meter changes the model does not follow). Determinism: tracks in tracks.list order, clips by start, notes by (start, channel, pitch); no randomness or clock; viewHash hashes sorted-key canonical JSON with floats at nine decimals; source.reads {total, byMethod} counts the acquisition's reads. format=intent locks only what the level shows and what is readable (an unknown layer, a track whose notes are unknown, an unknown chord or a chord symbol that does not read back to the same tones is left out), carries no tolerances, and a windowed view gives a windowed skeleton; when cut at maxNotes it carries truncated {shown, total, nextBars} and those bars carry no expectation; chords are symbols such as Dm, Bb, Dm/F; it is a starting point to edit, not a write. Offline: with file, reads are replayed from the saved project.read JSON (one page or a list of pages) with no host; reads absent from the file (such as project.key.get, or devices.get at level 3) appear as {unknown: 'not_in_file'} unless present in the file, and a missing or unusable backbone or mixer read is invalid_file.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `level` | 0\|1\|2\|3 |  |  |  | 0: the song map (tempo, meter, key, sections, tracks); 1 (default): plus the bar grid; 2: plus each track's notes bar by bar; 3: plus the mix (fader, pan, sends, devices with bypass and sidechain source, automation shape per section). Levels are cumulative. |
| `bars` | string \| [BarSpan](#barspan) |  |  |  | Song bars to show in the bar grid: "33-48", "7" or {from, to} (bar 1 starts at originBeat). A range past the song is clamped (barsClamped); one outside it is invalid_params. |
| `tracks` | string[] |  |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 256 | Only these tracks (exact names) in the bar grid's layers and the mix; the song map and the chords stay whole. |
| `maxNotes` | integer |  |  | ≥ 1, ≤ 100000 | Level 2: the most notes shown (default 2000). Past it the result is cut at a bar line and truncated {shown, total, nextBars} names the bars left out; narrow with bars and tracks. |
| `originBeat` | number |  |  | ≥ -65536, ≤ 65536 | The project beat where song bar 1 starts (default 0; 4 for a one-bar 4/4 lead-in, which is then bar 0). |
| `file` | string |  |  |  | A saved project.read result (one page or a list of pages, JSON) to read instead of the open project: no host is needed. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"level": 0}
```

```json
{"level": 2, "bars": "5-8", "tracks": ["Lead"], "originBeat": 4}
```

```json
{"file": "/home/me/project-read.json"}
```

### `song.diff`

*read-only · client-side, may call the host*

Compare an intent document (help song.intent) with the open project as song.view reads it (or offline from a saved project.read JSON snapshot with file, or a saved song.view JSON result with viewFile, mutually exclusive, with no host), for levels 0-3, and return typed findings; read only, nothing is written, and a suggestion is never sent. One acquisition feeds the comparison (the same reads as song.view, each once). Every comparator is one row of a table: song.bpm (within 0.01), timeSignature and bars (exact), song.key against the declared key (project.key.get; the estimated key is shown alongside, never a finding), sections (a cue marker with that name at the start bar), tracks (kind, drums), bars.layers (the complete set of sounding tracks per bar), bars.chord (the symbol's tones contained in the bar's chord tones and the same bass, from project.harmony), notes.exact (the track's complete note list in a bar: a note matches on channel, pitch and an onset within tolerance.onsetBeats, then duration and, when given, velocity within their tolerances; the rest is missing or extra) and notes.rules (scale, range, onsetsPerBar, grid, operators), mix.volume (dB or normalized float, within tolerance.levelDb or tolerance.parameter), mix.pan (-1..1, within tolerance.pan), mix.sends (level, enabled, preFader), mix.devices (an ordered subsequence of the root chain by name), mix.sidechain / mix.sidechains (the named device has a sidechain fed by the track), mix.automation (a device, track or send parameter's lane over the bars: direction by its first and last value, range by its lowest and highest, within tolerance.parameter; no lane or no points is missing) and energy (relative integrated LUFS between sections when audioPath or analyzeTreeRun is given). A document with no tolerance compares exactly: the code holds no defaults. Findings: {id, level, kind, path, bar, expected, actual, tolerance, source, refs, suggestion}, kind one of missing, extra, different, unknown (the actual could not be read: never a pass, never a failure, never a suggestion, never retried) or ambiguous (two tracks share a name: refs of both, never a guess). A rule finding names the rule and the offending notes. suggestion is {calls: [{method, params}], verify, affects, cost} built only from refs read in this call and validated against the protocol model of each call (pass calls to batch as written, or null where no single call fixes it: a missing track, a chord, a scale); affects lists the bars a looped or aliased edit changes. A suggestion that cannot be made well-formed, or might change data it does not name or cannot take effect, is null with suggestionNote. Suggestions for a missing device or lane read devices.catalog by name or parameters.list of the device (listed under lookups). The result: summary {total, byLevel, differences, unknown, viewHash, complete, notCompared?}, findings (ordered by level, bar, id; paged by limit and offset with truncated {shown, total, nextOffset}) and the view's source. After applying suggestions, run song.diff again: the loop is closed when it has no findings left or the rest are intent questions. Details. bars and tracks only narrow which findings are reported; energy is compared when audioPath or analyzeTreeRun is supplied without a tracks filter (else listed under summary.notCompared) and a mix left out of levels is listed under summary.notCompared; a mix raises the view to level 3; originBeat defaults to the intent's timeline.originBeat, else 0. Comparators: a section after the song's end is unknown (the view lists only sections inside the song); tracks match by name (a name no track has is one missing finding L0.track.<name>, a name two tracks share one ambiguous finding with candidates; neither is compared further); mix.devices: a missing name is missing, one not after the device matched before it is different, extra devices are allowed; mix.sidechain: no device of that name is missing, a source set to another track is different; mix.automation compares the lane's value at the start and end of the bars (rise/fall beyond tolerance.parameter, else flat) and its lowest and highest, at the metric's four decimals; no lane or a lane without points is missing, a lane the view could not shape is unknown; flats are written Bb, Dm/F; note onsets are paired by an optimal assignment per pitch and channel. Where intent entries overlap (exact notes and rules alike) a named track beats "*", then the narrower bar key wins. Without a tolerance the comparison is exact to float noise; bpm is the one fixed rule (0.01). Findings also carry the comparator's fields (missing/extra names for layers, rule for rules, reason for unknown, provenance, suggestionNote, suggestedBy); source echoes the intent target's. A clip that could not be read whole (notes.get incomplete, partialClips, or failed) makes the notes, layers and chords of the bars it overlaps unknown. Suggestions are built only from refs and values read in this call and nothing is sent: the calls are project.key.set, markers.insert (markers.delete first for a marker at the wrong bar; not at a beat where another section already starts), notes.set (addressed by clip ref and content beat; a range with pitches and no notes deletes an extra note; chance/velocitySpread null clears an operator), clips.insert (one clip for a bar no clip lies under, carried by the first missing note of the bar; the others say suggestedBy) and, at level 3, devices.insert (after the device matched before it or at start, with the one devices.catalog row named exactly so), devices.sidechain.set (the one writable sidechain component, expect the current source, source kind kept when the component accepts it, else the first of post_fader, pre_fader, track_notes it accepts) and automation.points.set (a linear point at the first bar and a hold point a tick before the next bar line, replacing the points in range, expect.pointsHash of the lane; a missing lane is addressed by its parameters.list ref). There is none for a missing track, layer, chord or a rule other than operators, nor for a note whose clip holds no note in that bar. A suggestion is withheld, with suggestionNote, when it cannot be made well-formed, when the edited clip's content equals another clip's (aliasCandidates; fix by clips.transform makeUnique and diff again), when a delete would take another note (another channel, or muted) at the same beat and pitch, when a note or longer duration would cross the end of a loop pass, and at level 3 for a device inserted after one that is missing too or into a full 16-device window, a catalog or parameter list that does not name exactly one row, a lane with automation clips, a missing range, a flat direction over a range spanning values, a sidechain component not writable or ambiguous, and a track that would feed itself. A note is placed through the clip's play start and loop passes, and affects lists every bar that content sounds in. Offline: with file, reads and lookups replay from the saved project.read JSON with no host; with viewFile, the saved song.view JSON is compared directly (its level must cover the intent, an explicit originBeat must match, and for level 1+ a windowed barRange fails closed with invalid_file unless bars stays within the covered range or extends only past an already-covered song edge), clip-placement edit suggestions are withheld and level 3 automation comparisons on present lanes report unknown with reason not_in_file.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `intent` | [Intent](#intent) | yes |  |  | The intent document (help song.intent); the CLI takes --intent @intent.json. |
| `levels` | 0\|1\|2\|3[] |  |  | items ≥ 1, items ≤ 4 | Which levels to compare (default [0, 1, 2, 3]): 0 the song map, 1 the bar grid (layers, chords), 2 the notes, 3 the mix (volume, pan, sends, devices, sidechains, automation). energy is compared when audioPath or analyzeTreeRun is passed and tracks is not set, else listed under summary.notCompared. |
| `bars` | string \| [BarSpan](#barspan) |  |  |  | Only findings in these song bars: "33-48", "7" or {from, to} (bar 1 starts at originBeat). |
| `tracks` | string[] |  |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 256 | Only findings about these tracks (exact names). |
| `originBeat` | number |  |  | ≥ -65536, ≤ 65536 | The project beat where song bar 1 starts; default the intent's timeline.originBeat, else 0. |
| `limit` | integer |  |  | ≥ 1, ≤ 1000 | Findings per page (default 100). |
| `offset` | integer |  |  | ≥ 0, ≤ 1000000 | Findings to skip; the result's truncated.nextOffset. |
| `file` | string |  |  |  | A saved project.read result (one page or a list of pages, JSON) to read instead of the open project: no host is needed. Mutually exclusive with viewFile. |
| `viewFile` | string |  |  |  | A saved song.view JSON result to compare against instead of the open project: no host is needed. Mutually exclusive with file. |
| `audioPath` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac master render for intent.energy section loudness comparisons. Mutually exclusive with analyzeTreeRun. |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | Project beat at second 0 of audioPath (default 0). Applies only with audioPath. |
| `analyzeTreeRun` | string |  |  | pattern `^\d{8}T\d{12}Z-[0-9a-f]{8}$` | A finished project.analyzeTree runId whose rendered master stem supplies intent.energy section loudness measurements. Mutually exclusive with audioPath. |
| `cacheDir` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute analyze-tree cache directory for analyzeTreeRun (default $XDG_CACHE_HOME/bitwig-agent/analyze-tree). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"intent": {"intent": 1, "song": {"bpm": 150}}}
```

```json
{"intent": {"intent": 1, "timeline": {"originBeat": 4}, "song": {"bpm": 150, "timeSignature": "4/4", "key": "F:ionian", "bars": 8}, "sections": [{"name": "verse", "bars": "1-4"}, {"name": "pre", "bars": "5-8"}], "tracks": {"Lead": {"kind": "instrument"}, "Drums": {"kind": "instrument", "drums": true}}, "bars": {"5-8": {"layers": ["Drums", "Lead"]}, "1": {"chord": "F"}}, "notes": {"Lead": {"exact": {"5": [{"beat": 0, "pitch": 69, "duration": 1}]}, "rules": {"7-8": {"scale": "F:ionian", "range": [65, 84], "onsetsPerBar": [4, 8], "grid": "1/16"}}}}}, "levels": [0, 1, 2], "bars": "5-8", "tracks": ["Lead"]}
```

```json
{"intent": {"intent": 1, "song": {"bpm": 150}}, "file": "/home/me/project-read.json"}
```

```json
{"intent": {"intent": 1, "song": {"bpm": 150}}, "viewFile": "/home/me/song-view.json"}
```

### `song.beatRelay`

*read-only · client-side, may call the host*

Who sounds on each beat, and where a steadily covered beat goes uncovered: the beat relay of the named beat tracks. Read only, over the notes song.view reads (or a saved project.read file); nothing is written or rendered. The relay is found over the whole song, from the bar of the first onset to the song end (analyzed); bars only chooses which findings are listed, so the same finding has the same id, window and counts in any bars. Every onset of a named track (a note start, softer than minVelocity left out) is snapped to the nearest grid position, half a position to the later one; one farther than toleranceBeats is off the grid and not counted. Per track, tracks[] gives onsets, offGrid, merged (onsets that share a position with another) and maxSnapErrorBeats (offGrid 0 alone does not prove the notes sit on the grid). Each position in the bar learns its usual coverage from the same position in the previous lookbackBars bars: it is expected when at least steadyShare of them had an onset. A run is minRun or more expected positions in a row without an onset; while it is open the expectation comes from the bars before it, so a long stop is one run, and afterwards from the real history again, short misses included. This runs for the union of the tracks (none of them sounds where together they usually do) and for each track alone. A clip whose notes were read only in part (source.partialClips) is unknown: never a miss, and it ends a run (endedBy unknown). Runs whose windows overlap are one finding: {id, rank, from, to (bar:beat of the first and last missed position, beats counted from 1), startBeat, endBeat (the window, half open, holding every missed position), stopped [{track, ref, missed, steadiness, onsets (note starts in its window), priorOnsetsPerBar (in the lookbackBars bars before), runs}] (tracks that broke their own pattern), union [run] (positions no track covered), continued [{track, onsets}], sounding {before (tracks with an onset from beforeFromBeat, lookbackBars bars before the window, to its start), beforeFromBeat, during (tracks with an onset in the window)}, steadiness, score, context {everythingStopped (no named track has an onset in the window), resumesAt (null unless every run resumed), markers [{name, beat, relation: starts at | ends at | inside}], otherTracksSounding}}. A run is {from, to, startBeat, endBeat (until the next covered expected position, an unknown stretch or the song end: endedBy resume | unknown | end), missed, steadiness, resumesAt, clips [{ref, startBeat, endBeat, contentBeat, loopPass}] (what notes.get target=ref reads) or emptyStretch {clipBefore, clipAfter} (no clip under the run: no notes to look for; union runs have neither), missedAt and soundingAt (paged with positionLimit and positionOffset; soundingAt: positions with an onset in the window where none was expected, which tells a shift or a thinner pattern from a stop), audio {startSeconds, endSeconds, onsets, audioEndsAt when the stem ends inside the window, mappingCaveats (tempo ramps or meter changes the beat-to-seconds map does not follow)} or {skipped} when stems are given (no_tempo without a project tempo)}. score = steadiness x share of named tracks that stopped (one when only the union stopped) x the most missed positions, highest first; the call does not decide whether a finding is a broken fill or a deliberate rest. A track without any onset is listed under silentTracks unless its notes were not all read. Muted tracks are not read (a named muted track is invalid_params). A file that lacks a notes, tracks or arranger read, or holds one as an error, is invalid_file with details.missing.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `tracks` | string[] | yes |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 256 | The tracks that carry the beat (hats, kick, snare, perc, ...): exact names, or a track id where two tracks share a name. A name or track given twice is refused. |
| `bars` | string \| [BarSpan](#barspan) |  |  |  | Song bars to report findings in: "33-48", "7" or {from, to}; bars past the song are cut to it. Default: the whole song. The relay is found over the whole song either way; a finding is listed when its window meets these bars. |
| `grid` | 1/4\|1/8\|1/12\|1/16\|1/24 |  |  |  | The grid an onset is placed on (default 1/16; 1/12 and 1/24 are triplet eighths and sixteenths). A grid that does not divide the bar evenly is refused with the grids that do. |
| `originBeat` | number |  |  | ≥ -65536, ≤ 65536 | The project beat where song bar 1 starts (default 0, as song.view). |
| `file` | string |  |  |  | A saved project.read result (one page or a list of pages, JSON) to read instead of the open project: no host is needed. |
| `stems` | object |  |  |  | Per track (a name only one track has, or a track id), a stem WAV rendered from project beat 0: every run of that track counts the onsets audio.analyze finds in the run's window, each onset moved to its first sample (hits mode) and counted when that frame lies in the window's frames, start included, end not. |
| `event` | string |  |  |  | Only the finding with this id (ids stay the same across bars, paging and rank). |
| `toleranceBeats` | number |  |  | ≥ 0, ≤ 1 | An onset farther than this from the nearest grid position is off the grid and not counted (default 0.125: swung sixteenths stay on the grid). |
| `minVelocity` | integer |  |  | ≥ 1, ≤ 127 | Notes softer than this (ghost notes) do not count as sounding (default 1). |
| `lookbackBars` | integer |  |  | ≥ 2, ≤ 64 | A position's usual coverage is its coverage in this many previous bars (default 4). |
| `steadyShare` | number |  |  | > 0, ≤ 1 | A position is expected when at least this share of the previous bars covered it (default 0.75). |
| `minRun` | integer |  |  | ≥ 1, ≤ 1024 | Consecutive expected positions without an onset that make a finding (default 2). |
| `limit` | integer |  |  | ≥ 1, ≤ 1000 | Findings per page (default 20). |
| `offset` | integer |  |  | ≥ 0, ≤ 1000000 | Findings to skip; the result's truncated.nextOffset. |
| `positionLimit` | integer |  |  | ≥ 1, ≤ 1000 | Positions per run in missedAt and soundingAt (default 16). |
| `positionOffset` | integer |  |  | ≥ 0, ≤ 1000000 | Positions to skip in missedAt and soundingAt; their truncated.nextOffset. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"tracks": ["Hats", "Kick", "Snare"]}
```

```json
{"tracks": ["Hats", "Kick", "Snare"], "bars": "9-16", "grid": "1/8", "minRun": 3}
```

```json
{"tracks": ["Hats", "Kick"], "file": "/home/me/project-read.json"}
```

### `diagnostics.get`

*read-only · client-side, may call the host · rows under `events`*

Client-side: host problems invisible through the API, read from Bitwig's shared log (Linux ~/.BitwigStudio/log, macOS ~/Library/Logs/Bitwig, Windows %LOCALAPPDATA%/Bitwig Studio or its log subdirectory). One status call picks this instance's log section by process start time; attribution.certain=false says when other instances may be mixed in. Events {time, level, category: grid_rejected|engine|extension|exception|dialog|other, message, count}; grid_rejected = a Grid device silently dropped from the audio network (check after Grid topology writes), engine = the audio engine becoming ready or not. Modal dialogs (Dashboard, Save?, Recover) are NOT in the log. Returns marker: pass it as sinceMarker next time to see only what happened since. grid_rejected bursts WHILE a build is in progress are expected (the graph is incomplete between inserts and cables): only events after the build count, so use the diagnosticsMarker that grid.apply returns as sinceMarker. Default last 300 s, maxEvents 50 (droppedOlderEvents counts the events cut). The log (BITWIG_LOG_PATH overrides) is read from the end in 1 MiB chunks, capped at 64 MiB; not found returns {supported: false, platform, searched, note, dialogs}. The log is shared by all instances and each start writes a 'Starting application version' header: the section is chosen by the process start time of status.instance.pid (Linux /proc, macOS ps after matching the Bitwig launcher and child) within 120 s of a header (attribution.method pid_start_time, else latest_section); attribution.certain is false, with uncertainty[], when status or the start time is unavailable, a later start exists in the log, several instances run, multiple macOS starts match, or the read cap was hit. sinceMarker is valid only for the same section and an unchanged log, otherwise it is ignored with a warnings entry and sinceSeconds applies. Log times are local time. Result: {platform, logPath, window, events[{time, lastTime?, level, component, category, message (at most 300 chars), count, detailLines?, gridComponent?, engineReady?}], summary{counts, totalEvents, engineReady?, gridRejectedComponents?}, marker, attribution, dialogs}; identical consecutive events merge into count, stack-trace lines are only counted in detailLines, known benign noise (realtime priority, Analyzing audio...) is dropped, and so are info lines other than grid rejections, engine lines and notifications (those are kept at any level). Categories: grid_rejected ('component X should be rejected from the network because ...': dropped from the audio network, silent), engine (the audio engine becoming ready or not), extension (warn/error from extension, controller or script components), exception (Java Exception/Error, Caused by), dialog, other (other warn/error). Categories are assigned by log-line patterns, so extension and exception are heuristic. dialog is only the notifications logger (e.g. an update toast), not proof of a blocking modal: the log cannot establish modal state; read dialogOpen and dialog from status.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sinceSeconds` | integer |  |  | ≥ 1, ≤ 86400 | Look back this many seconds (default 300); exclusive with sinceMarker. |
| `sinceMarker` | string |  |  | length ≥ 1, length ≤ 512 | Opaque marker from a previous diagnostics.get call: only events written after it. |
| `maxEvents` | integer |  |  | ≥ 1, ≤ 500 | Keep the newest N deduplicated events (default 50). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"sinceSeconds": 300}
```

### `playback.check`

*read-only · client-side, may call the host*

Client-side read-only live playback and silence diagnosis: reads status, context.get, transport.get, tracks.list, meters.get (over windowMs, default 500), diagnostics.get (sinceSeconds, default 300), optional system audio route status (audio.route mode=status where supported, else null), and an optional offline render via compareTo without mutating Bitwig or audio routing. Returns engineActive, playing, automationOverrideActive, dialogOpen, holds, master {ref, peakMax, rmsMax, silent}, activeTracks, silentTracks, mutedTracks, soloedTracks, armedTracks, launcherOverriddenTracks, audioRoute, recentDiagnostics, optional offlineComparison, metersError, readErrors, and diagnosis: an ordered list of {cause, severity, message, next} findings pinpointing the first blocking layer (engine_inactive, modal_dialog, not_playing, automation_override_active, muted_or_solo_isolation, master_silent_while_tracks_active, launcher_overrides_arranger, all_tracks_silent, audio_route_silent, host_diagnostics_errors, offline_live_mismatch, meters_unavailable, tracks_unavailable, or healthy).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `windowMs` | integer |  | `500` | ≥ 50, ≤ 59700 | VU meter sampling window in milliseconds (default 500, 50..59700). |
| `sinceSeconds` | integer |  |  | ≥ 1, ≤ 86400 | Look back this many seconds in Bitwig's log via diagnostics.get (default 300). |
| `compareTo` | string |  |  | length ≥ 1, length ≤ 4096 | Optional absolute offline audio file path (.wav, .flac, .ogg, .opus, .aiff, .aif, .mp3) to compare against live master metering. |
| `timeoutMs` | integer |  | `60000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"windowMs": 1000}
```

### `ack`

*changes state, not content · host call · inspect with `status`*

Release one unresolved hold after you have inspected the state it covers. A write whose outcome is unknown leaves a hold that refuses further writes in its domain (the refusal's next names the id; status lists every hold). ack does not undo or repeat anything; it records that you looked. A Grid device hold (id grid:...) first re-reads the device graph and stays if it is inconsistent. In-flight holds (ackable=false) are refused as busy. A long job's hold becomes ackable once its request returned: ack then gives the job up so the domain admits writes again while the native work may still finish (jobs.get keeps reporting it, acknowledged:true). Result {outcome:"applied", id, released}; a Grid device hold returns {outcome:"applied", recorded?, found {moduleCount, modulesBefore?, connectionCount, module?}, next, target} instead, and an inconsistent graph is readback_mismatch with the hold kept; an unknown id is stale/unknown_hold. Holds live in the extension's memory: reloading it clears them without settling the pending native work, except Grid device holds, which survive a reload until acked.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"id": "routing.quarantine"}
```

### `jobs.get`

*read-only · host call*

Follow a long job (export.audio, tracks.bounce, project.save, project.saveAs) that outlived its wait: that call returned {job:{id, method, state:"running", progress}, next}, which is not an error and not unknown. jobs.get waits up to timeoutMs (default 180000, up to 600000; one read already in flight may finish after that) and returns as soon as the job ends. Still running: the same handle again, job.progress {phase, elapsedMs}; call jobs.get again. Ended: the original call's own result at the top level (outcome, verification, files or tracks, reason, message, next, elapsedMs...), verified now, with job {id, method, state, acknowledged?} attached, so its outcome and exit code mean what the original call's would have. state unknown (dispatched, but Bitwig showed no job) is outcome unknown: inspect the real state, never retry. Only the current job of its kind is known: an id this host session never issued or a replaced job (the extension restarted, or a later job took over) is also outcome unknown, reason not_observed, state unknown: inspect the files or arranger.list and status, never resend; a malformed id is target_not_found. A bounce whose first verification is unknown refuses further bounces until you inspect arranger.list and ack the hold. A bounce not yet decided after Bitwig finished it keeps answering running (phase verifying) until the arranger readback shows the clip or the apply grace passes. phase is dispatching, rendering, saving or verifying. A batch stops at a running handle. Read-only.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `timeoutMs` | integer |  | `180000` | ≥ 100, ≤ 600000 |  |

```json
{"id": "render:a1b2c3:1"}
```

### `tracks.list`

*read-only · host call · rows under `tracks`*

Discover tracks in the flat bounded track window (ALL_CHANNELS, tree pre-order, including tracks inside folded groups). Each row has ref (a track ref to pass back), index, name, type, isGroup, groupExpanded (UI fold state on groups), parent (the group's track ref, null at top level), depth and parentResolved, plus the mix columns volume and pan {value 0..1, display}, mute, solo, arm and sends [{ref?, name, display, enabled}] (null while unobserved; tracks.get adds value, mode, effectTrack and completeness); tree.complete says every parent was observed and tree.collapsedGroups counts groups folded in the UI. A mix table is --format=tsv --fields=name,volume.display,pan.display,mute,solo. All indices are zero-based. Also returns scope flat_track_bank and window {offset, capacity, total, complete}; a track outside the current window is rejected rather than silently selecting another target. Inspect window completeness before choosing targets.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `tracks.get`

*read-only · host call*

Read one track's mix state and bounded sends. ref is the track ref; controls is the ref of its Track Controls (the owner of its track modulators and Remote Controls pages; the master track's are the project's); volume and pan are {value 0..1, display, ref} (ref is a parameter ref for automation.points.*), pan 0.5 is centre; monitorMode and crossFadeMode are {value, options} with the host's own options; groupExpanded is the UI fold state on group tracks (null on other tracks); midiLanes lists the parameter refs of the track's existing MIDI automation lanes (CC, pitch bend, channel pressure; a group's are on its own channel; NRPN lanes are not listed), null with midiLanesUnavailable when the host cannot read them; send rows carry their send ref, name, value {value, display}, enabled, mode {value, options} (pre/post-fader tap), preFader (the effective tap) and effectTrack (a track ref). Fields may be null after target changes; inspect observationsComplete and sendObservationsComplete rather than treating partial observations as current. A send whose display reads -Inf dB reports value 0.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `tracks.set`

*writes · host call · inspect with `tracks.get`*

Set only the given fields of one track by its ref; omitted fields stay unchanged. Returns ref (the track after the write), outcome (the worst field's) and a per-field outcome with reason; a field already at the value is already_matched. volume and pan take the value tracks.get returned or {display}: the API has no dB setter, so the extension bisects the normalized value against the host's own displayed text and verifies the final display (displayWrite carries the probe count and the final observed display); several fader moves are written while it searches. An unreadable display restores the original value and reports not_applied (unknown when the restore is not confirmed). arm true on an audio, instrument or hybrid track whose input is none is refused no_input with nothing written (Bitwig will not arm it). groupExpanded expands or collapses a group track in the UI (refused unsupported_scope on non-group tracks). expect compares bare current values first. Never retry unknown. Display text is only parsed: dB needs a dB unit and -inf means the bottom of the scale; pan needs %, a side letter or C/Center; an unparseable display is invalid_params (unsupported_unit) before any write, and an unreachable one (displayWrite failure display_not_reachable, display_unparseable, probe_not_observed or reason deadline) applies no other field of the call, at most 28 writes per field. A color reads back within one 8-bit step per channel, which still matches (the observed hex is returned). arm true is not_ready while the track input is not yet observed.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `name` | string |  |  | length ≥ 1, length ≤ 4096 |  |
| `volume` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Fader level: the normalized 0..1 value tracks.get returns, or {display: "-6 dB"} / {display: "-inf dB"}. |
| `pan` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Pan: normalized 0..1 where 0.5 is centre (the host shows "0.00 %") and 0 is hard left ("-100 %"); or {display: "-25 %"}. |
| `mute` | boolean |  |  |  |  |
| `solo` | boolean |  |  |  |  |
| `arm` | boolean |  |  |  | Record arm. Bitwig will not arm an audio or instrument track whose input is none (observed natively; hybrid tracks take the same check): arm true is then refused no_input before anything is written (set an input with tracks.routing.set). |
| `color` | string |  |  | pattern `^#[0-9a-fA-F]{6}$` | Track color as #RRGGBB. |
| `activated` | boolean |  |  |  | Track activated (false = deactivated, no processing). |
| `monitorMode` | string |  |  | length ≥ 1, length ≤ 4096 | Input monitoring: one of the options tracks.get returns. |
| `crossFadeMode` | string |  |  | length ≥ 1, length ≤ 4096 | Crossfader assignment: one of the options tracks.get returns. |
| `groupExpanded` | boolean |  |  |  | Expand or collapse a group track in the UI (group tracks only; refused unsupported_scope on other tracks). |
| `expect` | [TrackExpect](#trackexpect) |  |  |  | Current bare values a write requires; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "mute": true}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "color": "#ff8800", "monitorMode": "ON"}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "volume": {"display": "-6 dB"}, "pan": 0.5}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "pan": {"display": "-25 %"}, "expect": {"pan": 0.5}}
```

### `tracks.sends.set`

*writes · host call · inspect with `tracks.get`*

Set one send, addressed by the send ref tracks.get returned (a send's name is compared, so a reordered send is stale). value is normalized 0..1 or {display: "-12 dB"}, verified by display readback; enabled switches the send; mode sets the pre/post-fader tap (one of the mode options tracks.get lists); a level write already turns a disabled send on (autoEnabled in the result). Written in order, each read back: level, then enabled, mode last. expect compares bare current values first. Inspect outcome and fields[].outcome/reason; never retry unknown. enabled true on a send that already shows on is already_matched, enabled false is dispatched even when the send appears off if a level is written in the same call; mode is matched ignoring case and reported as the listed id, and an unlisted mode is invalid_params before any write (the current mode is always accepted; not_ready when the mode options are unreadable); a renamed track does not invalidate the send ref, a reordered send is stale/target_changed with current.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SendRef](#sendref) | yes |  |  |  |
| `value` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Send level, normalized 0..1 or {display: "-12 dB"}. |
| `enabled` | boolean |  |  |  | Turn the send on or off. A level write already turns it on (autoEnabled in the result). |
| `mode` | string |  |  | length ≥ 1, length ≤ 4096 | Pre/post-fader tap: one of the mode options tracks.get returns for the send. |
| `expect` | [SendExpect](#sendexpect) |  |  |  | Current bare values a write requires; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "send", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "A-Reverb"}, "value": 0.5}
```

```json
{"target": {"kind": "send", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "A-Reverb"}, "value": {"display": "-12 dB"}, "enabled": true, "expect": {"value": 0.25}}
```

```json
{"target": {"kind": "send", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "A-Reverb"}, "mode": "PRE"}
```

### `meters.get`

*read-only · host call · rows under `tracks`*

Read VU meter peak and RMS (left/right, steps 0..127; the public API publishes no dB mapping) over windowMs (default 500) for "all" tracks in the track window (default) or 1..1024 distinct track refs. Meters only move while audio renders, so start playback first (transport.set playing=true; consider audio.route silent). Returns per track ref, peakMax, rmsMax, rmsMean (20 ms polls), callbacks, silent, targetUnchanged (false when the track at that ref changed: the measurements, callbacks and silent are then absent), plus playingAtStart/playingAtEnd. A meter table is --format=tsv --fields=ref.name,peakMax.left,peakMax.right,silent. The level a meter already holds at window start counts toward the window. unsupported_scope when the host cannot provide metering. The default timeoutMs covers the longest window; a timeoutMs that leaves less than about 50 ms beyond windowMs is invalid_params, and windowMs itself is capped 300 ms below the longest timeout. Not LUFS: use audio.capture + audio.analyze mode=loudness for that.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `targets` | string \| [TrackRef](#trackref)[] |  | `"all"` | string: = "all", array<TrackRef>: items ≥ 1, items ≤ 1024 | Track refs to meter (1..1024, distinct), or "all" (default) for every track currently in the track window. |
| `windowMs` | integer |  | `500` | ≥ 50, ≤ 59700 | Sampling window in milliseconds (default 500, 50..59700). |
| `timeoutMs` | integer |  | `60000` | ≥ 100, ≤ 60000 |  |

```json
{}
```

```json
{"targets": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "windowMs": 1000}
```

### `tracks.select`

*changes state, not content · host call · inspect with `tracks.get`*

Select a track in the host UI by its ref. Where the host has a name table the project's native track selection is read after the command: applied (native_readback) once it holds only this track, already_matched with nothing sent when it already did, unknown/not_observed otherwise (inspect, never blindly retry); elsewhere outcome sent, not read back. Inspect possible automatic arming before dependent edits. Reads do not require selection. The selection is read from the native model, never from the cached selected of tracks.get (null after a project rebind); a failure after dispatch is unknown, never repeat blindly. While a launcher cursor operation (clips.insert/import, notes.* without the native note binding) runs it fails fast with busy.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `tracks.insert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.list`*

Insert a top-level track: type and name, or file alone. file is an audio file dropped between the tracks as in Bitwig: an instrument track named after the file (its name without extension) with a Sampler holding it, verified by the new track's type, position and that name; it needs a main track to land next to. position is "start", "end" (default) or {before|after: trackRef} of a top-level track of the same list (main tracks for audio/instrument/file, effect tracks for effect; groups count, their children do not), or of a track inside a group, which inserts the audio/instrument/file track into that group beside the anchor (its result adds insertion.parent). In a project with groups, tracks.list tree.complete must be true. Returns ref of the new track. An unresolved insertion holds further inserts (reason unresolved); inspect actual state, never blindly retry or reset to bypass ambiguity. An anchor from the wrong list (for example an effect track for an audio insert) is kind_mismatch; an effect track in a group is unsupported_scope; refused unsupported_scope while tree.complete is false. insertion.parentScope is top_level_of_grouped_project, flat_project or inside_group (with parent). A track observed in another place than expected is never named and stays unknown. A group insert assumes the arranger starts at the root: a user who started inside a group ends at the root. A hold needs ack after inspecting tracks.list.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `type` | audio\|instrument\|effect |  |  |  | Required unless file is given. |
| `name` | string |  |  | length ≥ 1, length ≤ 4096 | Required unless file is given. |
| `file` | string |  |  | length ≥ 1, length ≤ 4096 | An absolute normalized path of an audio file, instead of type and name: Bitwig makes an instrument track named after the file with a Sampler holding it. |
| `position` | start\|end \| [BeforeTrack](#beforetrack) \| [AfterTrack](#aftertrack) |  |  |  | "start", "end" (default) or {before: trackRef} / {after: trackRef}. A top-level anchor puts the track at top level, in the same list: a main track for audio, instrument and file, an effect track for effect. An anchor inside a group puts an audio, instrument or file track into that group, next to the anchor. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"type": "instrument", "name": "Agent Sketch"}
```

```json
{"type": "audio", "name": "Bass", "position": {"after": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}}
```

```json
{"type": "effect", "name": "Verb", "position": {"before": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}}
```

```json
{"file": "/samples/Kick.wav", "position": {"after": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}}
```

### `tracks.group`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.list`*

Put existing tracks into one new group track (the guide's select + Ctrl+G), without using the UI selection. targets must be adjacent tracks of one parent, in order (top level or the same group); effect and master tracks are refused. The new group is inserted where the first of them was, their order is kept, and the native operation selects the group. The targets must be adjacent siblings of one parent (moving tracks comes later). A named group is created and named inside one native transaction, so a single Undo (Group Tracks) restores the tree; after Redo the group comes back collapsed (its children stay listed in the bank, while tracks.delete and tracks.ungroup still require expanding the group). Verified by one new group whose children are exactly targets, every other parent unchanged; returns ref of the group. Version-gated; needs recording/automation-write off, at most 1023 tracks in the window and every parent observed. targets must be distinct (invalid_params). Unknown outcomes hold tracks.insert/tracks.group until you inspect tracks.list and ack the hold id; never retry. Targets not adjacent siblings are invalid_params/unsupported_scope before dispatch; a second insertion or grouping in flight, or a running launcher cursor operation, is busy. The group is placed where the first target was; with named, fields.name reads the name back. A group the tree cannot place leaves tree.complete false with group_parent_ambiguous, and tracks.group then offers alternatives (route the layers to a bus with tracks.routing.set). Not covered: moving tracks into an existing group, effect tracks as targets. Unknown reasons: not_observed, target_changed or side_effect; the hold is acked with ack.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `targets` | [TrackRef](#trackref)[] | yes |  | items ≥ 1, items ≤ 1024 | Tracks to put into one new group, all with the same parent (top level or one group); not effect or master tracks. |
| `name` | string |  |  | length ≥ 1, length ≤ 4096 | Name of the new group; naming it is part of the same single Undo step. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"targets": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}], "name": "Drums"}
```

### `tracks.delete`

*writes · host call · requires `projectReady`, `stopped` · inspect with `tracks.list`*

Delete one audio/instrument/hybrid/effect or group track by its ref (Track.deleteObject; never master); the ref's name must still match. A group is deleted with every track inside it (tracks.list tree.complete must be true and the group and any group inside it expanded; a collapsed one is not_ready: expand it in Bitwig first): the result lists them in deletedChildren. Needs observed stopped transport with recording/automation write off. Applied only if exactly those tracks leave the bank and the count drops by their number. A large project can drop them late, so this waits up to timeoutMs for it. Both applied and unknown (not_observed) return the original target UUID in deleted.id. On unknown, inspect tracks.list in the same project by ref.id and never retry. Only while the whole project fits the 1024-track bank window (offset 0, at most 1024 tracks incl. group children and effect tracks), else not_ready/not_applied. Destructive: removes the tracks' clips and devices; Bitwig's own Undo is the only recovery (one Undo restores them with the same UUIDs).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `tracks.duplicate`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.list`*

Duplicate one audio/instrument/hybrid/effect track by its ref (Channel.duplicate: clips, devices and settings; never group or master). The copy lands right after the source in the same parent. Verified by exactly one new track of the same type directly after the source with the same parent and the same device count (deviceCount); returns ref of the copy (its name is Bitwig's). Needs recording/automation write off, at most 1023 tracks in the whole-project window and, in a grouped project, every parent observed. An unattributed copy holds tracks.insert/tracks.group/tracks.duplicate until you inspect tracks.list and ack the hold id; never retry. A group or master target is unsupported_scope. The result carries source and deviceCount (root devices, same as the source).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `tracks.convert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.get`*

Convert one audio/instrument/hybrid track to another type (Bitwig's Convert to Hybrid/Audio/Instrument Track): to is hybrid, audio or instrument. The track keeps its UUID, so its ref stays valid (Bitwig may rename it, e.g. Inst 5 -> Hybrid 5). Hybrid keeps audio and note content. Bitwig refuses a conversion that would drop content: to audio needs no note clips, to instrument no audio clips (a hybrid track with both converts only to hybrid). The extension checks the track's clips first and returns not_applied (host_refused) with hasAudioClips, hasNoteClips and next, sending nothing. Bitwig's command acts on the selected track, so the extension selects the target natively, converts inside one transaction (one Undo step) and puts the user's track selection back; selectionRestored says whether that worked. Verified by the observed track type; a track already of that type is already_matched and nothing is sent. Version-gated native operation; needs recording/automation write off. No hold is placed (the type is read back directly): never retry unknown, read tracks.get. A group or master target is unsupported_scope. When selectionRestored is false the result adds selectionNote (the command selection remains; tell the user). A converted track's result carries type {before, after} (after null if the track changed); already_matched carries type as the current type string. Converting to hybrid is never refused for its clips.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `to` | hybrid\|audio\|instrument | yes |  |  | The track type to convert to; a track that already has it is already_matched. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "to": "hybrid"}
```

### `tracks.ungroup`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.list`*

Dissolve one group track by its ref (Bitwig's Ungroup): its direct children move up into the group's parent at the group's place, in order, and the group track itself (with its devices) is removed. Nested groups stay groups. One Undo step (an outer native transaction) restores the group. Bitwig's operation selects the last moved child, so the extension puts the user's track selection back; selectionRestored says whether that worked. Verified by the group leaving the bank and every former child now having the group's parent, every other parent unchanged; waits up to timeoutMs for it; returns children (their refs) and parent. Needs recording/automation write off, the whole project in the track window, every parent observed (tracks.list tree.complete) and the group expanded (a collapsed group is not_ready: expand it in Bitwig first). Version-gated native operation. No hold is placed: never retry unknown, read tracks.list. parent is null for a group at top level. When selectionRestored is false the result adds selectionNote..

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Drums"}}
```

### `markers.list`

*read-only · host call · rows under `markers`*

List arranger cue markers sorted by beat: ref (kind marker: index, name, beat), name, beat in quarter-note beats; window of 1024 markers, observationsComplete says whether the list is whole. A marker has no stable id: its ref is its rank in the beat-sorted list plus its name and beat, so a marker that was moved, renamed or reordered makes the old ref stale. Read-only (guide 5.5.1 Cue Markers; time-signature change markers, 5.5.2, have no public API).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `markers.insert`

*writes · host call · requires `stopped` · inspect with `markers.list`*

Insert a cue marker at a beat. Needs a stopped transport and recording/automation off. Moves the playhead to beat, adds a marker there via the native add-at-playhead call (which adds nothing where a marker already sits), names it and puts the playhead back where it was. Refused if a marker already sits at that beat (target_exists). Writes need the whole marker list inside the window. A playhead never observed at beat adds nothing (unknown/not_observed); applied also needs the playhead observed back where it was. Verified by comparing the whole observed marker list with the expected one; the result carries the new marker's ref. An unobserved result is outcome unknown (reason not_observed) and blocks further marker writes (unresolved, status.holds) until you inspect markers.list and ack the hold.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number | yes |  | ≥ 0, ≤ 4194304 | Quarter-note beats from the project start. |
| `name` | string |  |  | length ≥ 1, length ≤ 4096 | Marker name; omitted keeps the name the host assigns. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"beat": 16, "name": "Verse"}
```

### `markers.set`

*writes · host call · requires `notRecording` · inspect with `markers.list`*

Rename one cue marker: target is its ref from markers.list. A marker at that rank with another name or beat is stale/target_changed with the ref now there as current; no marker at that rank is stale/target_not_found. Writes need the whole marker list inside the window and recording/automation off. Verified by whole-list readback: outcome applied, already_matched when the name is unchanged, unknown (reason not_observed) otherwise; the result carries the marker's new ref.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [MarkerRef](#markerref) | yes |  |  | A ref from markers.list. |
| `name` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "marker", "index": 1, "name": "Verse", "beat": 16}, "name": "Verse 1"}
```

### `markers.delete`

*writes · host call · requires `notRecording` · inspect with `markers.list`*

Delete one cue marker: target is its ref from markers.list, checked as for markers.set. Verified by whole-list readback: outcome applied, unknown (reason not_observed) otherwise; a lost marker cannot be undone through this API.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [MarkerRef](#markerref) | yes |  |  | A ref from markers.list. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "marker", "index": 1, "name": "Verse", "beat": 16}}
```

### `tracks.routing.get`

*read-only · host call*

Read one track's output chooser and, for audio/instrument/hybrid tracks, its input chooser (the guide's Track I/O Settings), by track ref. output.entry / input.entry are {kind, track?} with track a track ref, or {kind, id, name} for hardware (copy an entry verbatim into the write or into expect.output / expect.input; the display name is beside them): output none | track_audio_input | track_note_input (another track, group, effect track or master); input none | pre_fader | post_fader | track_notes (another track) | all_ins | computer_keyboard | onscreen_keyboard | hardware_audio_input (an audio input bus of the audio settings, id = its UUID) | hardware_note_input (a controller's note input, id = controllerUUID/instance/noteInputIndex); anything else (device outputs, master's own hardware output, a hardware input this version cannot name) reads as {kind other, name, nativeType} and cannot be set. input is null with inputUnavailableReason where the track type has no input chooser (group, effect, master). kinds lists what that chooser accepts; writable says whether this version can set it. includeChoices adds choices [{entry, name, accepted}] for every bank track and every hardware input (hardware rows are not cycle-checked: accepted true), unresolvedTracks, and hardwareInputs {audio, notes}: null when listed, else why not (only the named input busses of Settings > Audio are listed, a PipeWire or JACK feature, so device channel groups never are: audio_backend_has_no_named_busses on ALSA, no_named_input_busses_add_one_in_settings_audio when none is set up). nativeTrackKind/nativeRole are diagnostics. Master's output is read only (hardware); an input chooser exists only on audio/instrument/hybrid tracks, whose kinds follow the track kind (audio pre/post-fader, instrument note sources, hybrid both); input also carries nativeSourceGroups. choices lists none plus the entries that exist for the tracks in the track window (a track is not offered as its own output; tracks that do not resolve and buses a track lacks are left out), rejected ones included with accepted false; hardwareInputs reasons also include this_input_takes_no_hardware_notes and native_unavailable: ...; tracks that do not resolve natively are listed in unresolvedTracks [{ref, type, reason, message}]; nativeRole is track, group or root_group. name is display only: entries match by kind and id (case-insensitive). Requestable output kinds: none, track_audio_input, track_note_input; input kinds: none, pre_fader, post_fader, track_notes, all_ins, computer_keyboard, onscreen_keyboard, plus the hardware ones; an entry of kind other (device outputs, host-application buses, master's hardware output) can only appear in expect, matched on its exact name and, when given, nativeType. Native read (version-gated; native_unavailable otherwise); no selection, no stopped transport needed. A track in an entry is a track ref with its public name, since native bus names are blank or generic ("Pre-Fader").

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `includeChoices` | boolean |  |  |  | Also list every settable entry with accepted (Bitwig's own cycle check), including the hardware audio input buses and controller note inputs. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "includeChoices": true}
```

### `tracks.routing.set`

*writes · host call · requires `projectReady`, `stopped` · inspect with `tracks.routing.get`*

Set a track's output and/or input chooser entry, optionally with expect (expect.output / expect.input: the entry object of output / input from a fresh tracks.routing.get, copied verbatim; mismatch: stale/target_changed with observed, nothing changed). Entries name tracks of the current window by track ref (entry.track), hardware inputs by the id from includeChoices (a hardware_audio_input on an audio or hybrid track, a hardware_note_input on an instrument or hybrid track; an id no longer listed is target_not_found). Refused before any write (not_applied): kind_mismatch (an audio track's input takes only pre_fader/post_fader and audio inputs, an instrument track's only note sources; Bitwig's setter does not check this itself), routing_cycle (Bitwig's own cycle check, a track routed to itself, or output and input naming the same track in one call), unsupported_scope (no input chooser, master output, no listable hardware input), outside_window (an entry's track is not in the track window). Every field is checked before the first write; an already-equal field is not rewritten. expect compares kind, the track id, or for kind other the exact name. Both fields change inside one project undo transaction; each is read back by native identity (a hardware input by its bus or controller identity): applied, already_matched, or unknown. Returns ref. Needs stopped transport with recording/automation-write off. Result per field fields.<field> {outcome, requested, previous, readback}, verification native_readback, nativeUndo, undoGroupingVerified, nativeVersion, nativeJarSha256; the setters silently ignore a cyclic or unchanged value, so a mismatch is unknown, never not_applied, with reason readback_mismatch. An unknown field or any post-dispatch failure holds routing and sidechain writes (routing.quarantine, refused unresolved) until you inspect with tracks.routing.get / devices.sidechain.get and ack routing.quarantine; reads stay available; never retry. Selecting an input does not arm the track or record.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `output` | [OutputEntry](#outputentry) |  |  |  |  |
| `input` | [InputEntry](#inputentry) |  |  |  |  |
| `expect` | [RoutingExpect](#routingexpect) |  |  |  | Keyed like the write: expect.output / expect.input is the entry object of output / input from a fresh tracks.routing.get, copied verbatim; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "output": {"kind": "track_audio_input", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}, "expect": {"output": {"kind": "none"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "input": {"kind": "post_fader", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}, "expect": {"input": {"kind": "none"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "output": {"kind": "none"}, "input": {"kind": "none"}, "expect": {"output": {"kind": "track_audio_input", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}, "input": {"kind": "post_fader", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "input": {"kind": "hardware_audio_input", "id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "name": "Stereo 1"}, "expect": {"input": {"kind": "none"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "input": {"kind": "hardware_note_input", "id": "a1b2c3d4-e5f6-4789-abcd-ef0123456789/0/0"}, "expect": {"input": {"kind": "all_ins"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "input": {"kind": "none"}, "expect": {"input": {"kind": "hardware_audio_input", "id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "name": "Stereo 1"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "input": {"kind": "all_ins"}, "expect": {"input": {"kind": "other", "name": "exact name from tracks.routing.get", "nativeType": "from-tracks.routing.get"}}}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "output": {"kind": "none"}, "expect": {"output": {"kind": "other", "name": "exact name from tracks.routing.get", "nativeType": "from-tracks.routing.get"}}}
```

### `devices.sidechain.get`

*read-only · host call*

Read the sidechain source choosers of one top-level device (a device ref from devices.list): the native device's own audio/note sidechain (Compressor+, Dynamics, Gate, Transient Control, ...; the plain Compressor has none, and an empty components list says so), its modulators' (Audio Sidechain, Note Sidechain, Audio Rate), its Grid Audio Sidechain modules and a plug-in's audio sidechain. components [{ref (the sidechain ref devices.sidechain.set takes), label, kind audio|note|plugin_audio|audio_in|other, host device|modulator|grid_module, kinds, writable, reason?, source (an entry), sourceName, choices?}]; source kinds as tracks.routing.get input, without the hardware kinds (a hardware source reads as an entry but cannot be set here). Nested devices inside chains/layers are not included. includeChoices adds choices [{entry, name, accepted}] for every bank track, accepted. At most 256 components. The sidechain ref is {kind:sidechain, device, index (a position in this read), id (componentId), modulatorId?, moduleId?}; components also carry nativeSourceGroups. Native read (version-gated); no selection.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) | yes |  |  |  |
| `includeChoices` | boolean |  |  |  | Also list every v1 source with accepted (Bitwig's own cycle check) per writable component. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Compressor+"}}
```

### `devices.sidechain.set`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.sidechain.get`*

Set one sidechain component's source, addressed by the sidechain ref devices.sidechain.get returned (its index, componentId and owning modulator or Grid module are compared, so a different component at the index is stale), optionally with expect.source (its source entry from a fresh get). The component's kinds are what it accepts, e.g. an audio sidechain pre_fader/post_fader of a track, a note sidechain track_notes; anything else is kind_mismatch (Bitwig's setter does not check it); audio-in and unknown components are unsupported_scope. A different component at the index is stale/target_changed with current; no component at the index is target_not_found. One undo transaction 'Change Sidechain Source'. Returns ref, and echoes top-level source (matching devices.sidechain.get) on applied or already_matched. Same refusals, undo transaction, identity readback and unknown hold as tracks.routing.set; recording and automation write must be off, the transport may play (pending native verification).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SidechainRef](#sidechainref) | yes |  |  |  |
| `source` | [SourceEntry](#sourceentry) | yes |  |  |  |
| `expect` | [SidechainExpect](#sidechainexpect) |  |  |  | The component's source from a fresh devices.sidechain.get; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "sidechain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Compressor+"}, "index": 0, "id": "from-devices.sidechain.get"}, "source": {"kind": "none"}, "expect": {"source": {"kind": "pre_fader", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}}}
```

```json
{"target": {"kind": "sidechain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Compressor+"}, "index": 0, "id": "from-devices.sidechain.get"}, "source": {"kind": "pre_fader", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}, "expect": {"source": {"kind": "none"}}}
```

```json
{"target": {"kind": "sidechain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Compressor+"}, "index": 0, "id": "from-devices.sidechain.get"}, "source": {"kind": "none"}, "expect": {"source": {"kind": "hardware_audio_input", "id": "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", "name": "Stereo 1"}}}
```

```json
{"target": {"kind": "sidechain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Compressor+"}, "index": 1, "id": "from-devices.sidechain.get", "modulatorId": "abcdef01-2345-6789-abcd-0123456789ab"}, "source": {"kind": "track_notes", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abd", "name": "Bass"}}, "expect": {"source": {"kind": "other", "name": "exact name from devices.sidechain.get", "nativeType": "from-devices.sidechain.get"}}}
```

### `transport.get`

*read-only · host call*

Read observed projectName, playing, tempo, position, metronome and loop settings. Recording/automation fields are arrangerRecordEnabled (Global Record), arrangerOverdubEnabled, clipLauncherOverdubEnabled, arrangerAutomationWriteEnabled, clipLauncherAutomationWriteEnabled, automationOverrideActive (true when any parameter has an active automation override) and automationWriteMode {value, options: latch, touch, write}; clipLauncherAutomationWriteEnabled is read only and has no effect in Bitwig 6 (one automation write button; transport.set takes arrangerAutomationWriteEnabled); a write that needs recording off (help shows Requires: notRecording or stopped) needs the two record/automation-write booleans explicitly false, not missing/null. armedTracks lists the armed tracks of the track window (track refs, read only; Global Record records into each of them, and tracks.set arm=false disarms one). One response covers project-label and playback-safety preflight; the name is not full-path identity or an atomic lock. metronomeVolume is {value 0..1, display}; preRoll, defaultLaunchQuantization and recordQuantizationGrid are {value, options} with the host's own option list (value null until observed; a stored value outside the host's option list is read as the listed id, and one with no listed id is flagged in observedOutsideOptions). punchInEnabled and punchOutEnabled are booleans. groove is the project's global groove (Play menu): enabled (boolean) and shuffleAmount, shuffleRate, accentAmount, accentRate, accentPhase, each {value 0..1, display}; the rates are discrete (shuffleRate 0 = 1/8, 1 = 1/16; accentRate 0 = 1/4, 0.5 = 1/8, 1 = 1/16) and accentPhase 0..1 shows -50 %..+50 %. A field the host has not reported reads null.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `transport.set`

*writes · host call · inspect with `transport.get`*

Change only supplied transport fields; e.g. tempo=120 playing=false. Supported tempo range 20..666 BPM is a toolkit bound. Beat positions are nonnegative; loop.length is positive and the loop end finite. An explicit playing=false is observed before other supplied fields are dispatched; this is not an atomic transaction. Inspect the outcome and per-field outcome/reason; stop on unknown. Playback can produce audio. The recording fields (arrangerRecordEnabled, the two overdubs, arrangerAutomationWriteEnabled, automationWriteMode) can be changed while recording or automation write is on, so recording can always be turned off, and playing=false always stops; every other field, playing=true included, is refused (unsafe_state) while recording or automation write is on, and modes are never silently disabled. playing is written before the recording fields, so playing=true with arrangerRecordEnabled=true in one call explicitly starts recording into armed tracks, as does arrangerRecordEnabled=true while playing. An armed track records what it plays and an empty clip wherever it plays nothing (also during a launcher performance), so a call that leaves the transport playing with Global Record on lists the armed tracks in armedTracks with a warning; playing=true while the audio engine is inactive succeeds with a warning that nothing will sound and captures will be silent (project.activateEngine fixes it); nothing is disarmed (tracks.set arm=false does that). Recording state Bitwig changes along with a requested field (Global Record also switches arrangerAutomationWriteEnabled) is reported in observedSideEffects {field: {before, after}}. resetAutomationOverrides=true clears active automation overrides (already_matched when automationOverrideActive is already false, otherwise applied once automationOverrideActive reads back false via api_readback, else unknown/not_observed; false is invalid_params; blocked while recording or automation write is on). timeSignature (e.g. '7/8', numerator 1..32, denominator 1/2/4/8/16/32) is read back like the other fields; time-signature change markers are not in the public API. metronomeVolume takes the value transport.get returned (0..1, not dB); {display} is refused as invalid_params/unsupported_unit until the host's metronome display is measured. punchInEnabled, punchOutEnabled, preRoll, defaultLaunchQuantization (project default clip launch quantization) and recordQuantizationGrid take the same per-field readback; the three enums take the bare option value from transport.get (the host's own list, refused as invalid_params/not_applied otherwise, before anything is written, except the value the host currently reports; writing back a value flagged in observedOutsideOptions is already_matched) and punch/pre-roll/quantization edits are blocked while recording or automation write is on, like the other settings. automationWriteMode takes an option of transport.get automationWriteMode the same way. groove takes enabled and the normalized values transport.get groove returned (shuffleRate 0 or 1, accentRate 0, 0.5 or 1: the host's only steps; other values are refused before anything is written); each field is read back like the others (api_readback) and reported under fields.groove. clipLauncherAutomationWriteEnabled is not accepted (invalid_params).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `playing` | boolean |  |  |  |  |
| `tempo` | number |  |  | ≥ 20, ≤ 666 |  |
| `position` | number |  |  | ≥ 0 |  |
| `metronome` | boolean |  |  |  |  |
| `loopEnabled` | boolean |  |  |  |  |
| `loop` | [TransportLoop](#transportloop) |  |  |  | Arranger loop in beats; supply only the fields that change. |
| `timeSignature` | string |  |  |  | numerator/denominator, e.g. 7/8: numerator 1..32, denominator 1, 2, 4, 8, 16 or 32. |
| `metronomeVolume` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Metronome volume: the normalized value 0..1 that transport.get returned, or {display}. |
| `punchInEnabled` | boolean |  |  |  | Arranger punch-in on/off. |
| `punchOutEnabled` | boolean |  |  |  | Arranger punch-out on/off. |
| `preRoll` | string |  |  | length ≥ 1, length ≤ 4096 | Pre-roll length: the value or an option of transport.get preRoll (the host's own list). |
| `defaultLaunchQuantization` | string |  |  | length ≥ 1, length ≤ 4096 | Project default clip launch quantization: an option of transport.get defaultLaunchQuantization. |
| `recordQuantizationGrid` | string |  |  | length ≥ 1, length ≤ 4096 | Grid for quantizing recorded notes: an option of transport.get recordQuantizationGrid. |
| `arrangerRecordEnabled` | boolean |  |  |  | Global Record (the arranger record button). Turned on while playing (or with playing=true in the same call) it records into armed tracks. |
| `arrangerOverdubEnabled` | boolean |  |  |  | Arranger overdub on/off. |
| `clipLauncherOverdubEnabled` | boolean |  |  |  | Clip launcher overdub on/off. |
| `arrangerAutomationWriteEnabled` | boolean |  |  |  | Automation write (the arranger write button) on/off. |
| `automationWriteMode` | string |  |  | length ≥ 1, length ≤ 4096 | Automation write mode: an option of transport.get automationWriteMode (latch, touch, write). |
| `groove` | [TransportGroove](#transportgroove) |  |  |  | The project's global groove (Play menu); supply only the fields that change. |
| `resetAutomationOverrides` | boolean |  |  | = true | Reset all automation overrides (returns automated parameters to their automation curves) and verify automationOverrideActive reads back false. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"tempo": 120.0, "playing": false}
```

```json
{"preRoll": "one_bar", "punchInEnabled": true, "metronomeVolume": 0.5}
```

```json
{"loopEnabled": true, "loop": {"start": 0, "length": 16}}
```

```json
{"arrangerRecordEnabled": false, "arrangerAutomationWriteEnabled": false}
```

```json
{"automationWriteMode": "latch", "clipLauncherOverdubEnabled": true}
```

```json
{"groove": {"enabled": true, "shuffleAmount": 0.6, "accentRate": 0.5}}
```

```json
{"resetAutomationOverrides": true}
```

### `devices.list`

*read-only · host call · rows under `devices`*

List the devices of a track (root chain, up to 16 observed) or of one chain (all of its devices, read natively), without changing selection. Each row has the device ref that every device method takes back, plus name, type and enabled (bypass state); window says how many there are. Also returns target and scope (top_level for a track, chain for a chain); a chain lists all its devices (up to 256 rows), but a device ref carries index 0..15, so no ref for a chain device past the 16th passes validation. presetNames needs the native binding (native_unavailable without it). For the first 16 devices of a chain (index 0..15), a device ref inside a chain works like a root device ref in every device method (parameters.list/set, devices.get/set/select/insert/delete/move). A track outside the window is rejected.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) \| [ChainRef](#chainref) | yes |  |  | The track whose root devices, or the chain whose devices, to list. |
| `presetNames` | boolean |  |  |  | Add presetName to each row: the preset the device was loaded from, null when none. Read natively (Bitwig versions in status supportedBitwig), one read per device in one pass on the document thread; the root rows then wait for that pass. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `devices.get`

*read-only · host call*

Read one device without selecting it: ref, name, type, enabled and whether it has Remote Controls. target is a device ref from devices.list (a root device or a device inside a chain).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}}
```

### `chains.list`

*read-only · host call · rows under `chains`*

List every chain of a device that has them (Instrument Layer, FX Layer, the Selectors, Drum Machine pads that have a chain, even an empty one, and named slot chains such as Multiband FX-2/FX-3 bands, Mid-Side/Stereo Split, Chain, and device FX slots; also a chain-bearing device inside a chain): each row has the chain ref, its name, its device count and its mixer strip: volume and pan {value 0..1, display}, mute, solo and, on a Selector's chains, active. A Drum Machine pad's chain also has pad, the pad's MIDI pitch (36 is C1). Chains are read natively on each request, so a device inside a chain stays addressable after inserts, deletes and moves. A chain ref follows its chain's UUID, so it survives reordering and renaming but not a Bitwig restart: Bitwig assigns new chain UUIDs then (an old ref is target_not_found), so re-read chains.list. Loading a preset onto the device keeps the UUIDs, so an older ref then names the new content. List a chain's devices with devices.list {target: chain}. Returns target, scope one_chain_hop, a window and rows {ref, name, channelIndex, pad?, readiness, deviceCount, window, volume, pan, mute, solo, active?} (up to 256 chains); volume, pan, mute and solo are null when the chain has no mixer (slot chains have no mixer, so chains.set and chains.insert return unsupported_scope); active is present only on a Selector's chains and is true on the one it plays; pad is found natively by pad pitch, the lookup chains.insert uses. A pad without a chain is not listed; an empty pad chain made by chains.insert is, with deviceCount 0. The strip fields use newer bindings: a host without them still lists chains, without strip fields and with stripsUnavailable saying why. Each request walks the native document (host_mismatch or native_unavailable otherwise) from the verified root device; the chain name is compared only when the chain itself is the target; a device without layers, slot chains or drum pads is unsupported_scope. A chain ref from another session is stale/target_not_found (next chains.list).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A device that has chains (Instrument Layer, FX Layer, Selectors, Drum Machine, Multiband FX-2/FX-3, Mid-Side/Stereo Split, Chain, or devices with FX slots). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}}
```

### `chains.set`

*writes · host call · inspect with `chains.list`*

Set only the given fields of one chain by its chains.list ref: volume and pan (the 0..1 value chains.list returned, or {display}: found by bisection on the host's own text while the transport is stopped, several fader moves), mute, solo (this chain only), active true (make it its Selector's active chain). Solo is not an Undo step in Bitwig: reverse it with solo false. All fields are read, compared, written and read back in one native pass. Returns ref, the worst field outcome and a per-field outcome. expect compares bare current values first. A chain without a mixer, or active on a chain whose device is not a Selector, is unsupported_scope, and a parameter Bitwig will not let be written now is invalid_target, both before anything is written. Every given field is checked for presence and every {display} fader for writability before the first probe; a bare fader that differs is checked for writability before the first write. Per-field result {requested, observed?, outcome, reason?, verification? native_readback}; a field already at its value is already_matched and not written; a field that reads back differently is unknown/readback_mismatch, and a solo write that changes another chain's solo too reads back as unknown. expect mismatch is target_changed with the differing values, nothing written. A display bisection is reported in displayWrite; an unreachable display puts the fields solved before it back and reports not_applied (unknown when the restore is not confirmed). Undo: volume, pan and mute written together are one step, active is one step. Never retry unknown.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ChainRef](#chainref) | yes |  |  | The chain ref chains.list returned. |
| `volume` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Chain fader: the normalized 0..1 value chains.list returned, or {display: "-6 dB"}. |
| `pan` | number \| [Display](#display) |  |  | number: ≥ 0, ≤ 1 | Chain pan: normalized 0..1 where 0.5 is centre, or {display: "-25 %"}. |
| `mute` | boolean |  |  |  |  |
| `solo` | boolean |  |  |  | Solo this chain alone; the other chains keep their solo state. |
| `active` | boolean |  |  | = true | Make this the active chain of its Selector. |
| `expect` | [ChainExpect](#chainexpect) |  |  |  | Current bare values a write requires; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "chain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Pad"}, "volume": {"display": "-6 dB"}, "pan": 0.4}
```

```json
{"target": {"kind": "chain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Pad"}, "mute": true, "expect": {"mute": false}}
```

```json
{"target": {"kind": "chain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Pad"}, "active": true}
```

### `chains.insert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `chains.list`*

Add one empty chain (any other device is unsupported_scope; pad is refused on anything but a Drum Machine): to is an Instrument Layer, FX Layer or Selector (the chain is appended, named by Bitwig) or a Drum Machine with pad, the MIDI pitch of the pad to give a chain (a pad that has one is already_matched with its ref). Bitwig's own Add Nested Device Chain or Create empty chain operation, one Undo step; verified by the device's chains before and after. Returns the new chain's ref (put devices in it with devices.insert {to: ref}, chains.set), parent, pad (Drum Machine), beforeCount and afterCount, verification native_readback (exactly one new chain, the others unchanged and in order); otherwise unknown with not_observed (no change in time) or readback_mismatch (the chains changed another way) and ref null: read chains.list before another edit. An already_matched pad takes no Undo step. Never retry unknown: read chains.list. insert {kind, id|path} fills the new chain in the same call: devices.insert {to: the new chain, insert} runs right after it (an audio file gives the pad a Sampler holding it), a second Undo step; entries has one step each (chain, fill); the outcome is the worse entry and the top-level ref is the chain's (once filled, as read with the device, since Bitwig renames the chain after the file); the new device is in the fill entry. For an already_matched pad the fill entry is not_applied/target_exists. A chain that already existed (already_matched) is not filled: put devices into it with devices.insert {to: ref}. Once the chain applied the result keeps its ref and, if the fill did not apply, next: finish with devices.insert on that ref, never repeat chains.insert (an unknown fill: inspect with devices.list first).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `to` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | Instrument Layer, FX Layer, an Instrument or FX Selector, or a Drum Machine. |
| `pad` | integer |  |  | ≥ 0, ≤ 127 | Drum Machine only (required there): the MIDI pitch of the pad, 36 is C1. |
| `insert` | [Insert](#insert) |  |  |  | Fills the new chain: the insert object of a presets.search or devices.catalog row, or {kind: file, path} of an audio file (a drum pad's sample). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}}
```

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Drum Machine"}, "pad": 36}
```

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Drum Machine"}, "pad": 38, "insert": {"kind": "file", "path": "/samples/Snare.wav"}}
```

### `devices.set`

*writes · host call · inspect with `devices.get`*

Enable or bypass one device: target is a device ref, enabled true or false. Result outcome applied or already_matched with the device ref. The device name is read-only in the public API.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `enabled` | boolean | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "enabled": false}
```

### `devices.select`

*changes state, not content · host call · inspect with `devices.get`*

Select this device (a root device or one inside a chain) in the host UI; unlike reads, this intentionally changes selection. Where the host has a name table it is selected natively on its track's device selection, as Bitwig's own selectInEditor does, and read back: applied (native_readback) once the selection holds the device, already_matched with nothing sent when it already did, unknown/not_observed otherwise (inspect, never retry blindly). Without one, a root device is selected through the API: outcome sent, not read back. The selection is read from the native model, never from the cached selected flag; a failure after dispatch is unknown. While a launcher cursor operation (clips.insert/import, notes.* without the native note binding) runs it fails fast with busy.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}}
```

### `devices.catalog`

*read-only · host call · rows under `devices`*

List installed Bitwig factory device files (about 150: name, category, description; insert {kind: file, path} from the host's installationRoot, texts from Bitwig's own resources) and the VST2, VST3 and CLAP plug-ins of Bitwig's last scan (name, vendor, category, format; insert {kind: vst2|vst3|clap, id}), read from Bitwig's plug-in caches on every call. query (substring of name, vendor or category) and category (exact) narrow the list. Pass a row's insert to devices.insert unchanged. A plug-in file whose scan failed is listed with scanError and path and has no insert. This does not start a rescan. kind=bitwig UUIDs are not discoverable here (bitwigIdAvailable=false). On macOS the cache directory is ~/Library/Caches/Bitwig. VST files match the host JVM architecture and CLAP uses a shared filename. VST3 and CLAP cache reads were checked on Apple Silicon with Bitwig 6.1.10. VST2 and plug-in insertion on macOS remain unverified. Windows DPI-aware caches are skipped. A header version mismatch or incomplete read adds no rows from that file and names it in pluginCacheUnreadable. A listing alone cannot confirm that a plug-in loads or produces sound. When the connected version has no measured table, parameters is absent and parametersUnavailable says so. parameters true adds parameters, the names parameters.list gives the device once inserted (the names devices.insert {params} takes), to each factory row whose names were measured on the connected Bitwig version (measured with the toolkit's own insert and parameters.list on that version; a row without parameters has no measured names, and plug-in rows never have them).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `query` | string |  |  | length ≥ 1, length ≤ 4096 | Case-insensitive substring of a device's or plug-in's name, vendor or category. |
| `category` | string |  |  | length ≥ 1, length ≤ 4096 | Only rows of this category (case-insensitive, exact), e.g. Drum or Synth. |
| `parameters` | boolean |  |  |  | Add parameters, the parameter names of each factory device whose names were measured on the connected Bitwig version, so devices.insert {params} and parameters.set can use them before anything is inserted. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"query": "delay"}
```

```json
{"category": "Drum"}
```

```json
{"query": "tool", "parameters": true}
```

### `devices.insert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.list`*

Insert a native device, plug-in or preset into a track's device chain or into a device's chain (a layer, selector, drum pad or slot chain). to is the track ref or chain ref; position is start, end (default), {before: deviceRef} or {after: deviceRef} of a device in it (indexes are not accepted). insert is {kind, id|path}, the insert object of a presets.search or devices.catalog row passed unchanged: kind=bitwig requires a canonical UUID id; vst2 a signed int32 decimal id; vst3 32 hex digits; clap printable ASCII; kind=file an absolute normalized path instead of id (a .bwdevice, a .bwpreset, or an audio file: Bitwig loads it into a new Sampler, as when a sample is dropped on the chain, and may rename an empty or auto-named track or chain after the file). The result has the new device's ref (inserted) and verification api_readback (the count grew by one, the devices before the point are unchanged and those after it shifted) or, in a chain inside a device, native_readback (the new device object is at the point and everything else kept its order). It does not prove the requested native UUID: inspect requestedIdentifierVerified. A position anchor in another parent is refused as an invalid request. In a chain inside a device an id or path the host does not know is invalid_target before anything is sent. The result adds parent and inserted (that slot name and type, null if not identified; ref absent then). A root chain longer than 16 devices is outside_window. params {name: value} sets initial values on the new device in the same call (parameters.list names, parameters.set values); entries has one step each; once the insert applied the result has created:true and its ref, and parameters lists each key's {name, outcome, requested, ref, observed, final, restored, reason}; a failed step makes the top-level outcome not_applied or unknown (the worst entry) while created stays true, and next retries only those keys with parameters.set, never the insert. A display write that missed is put back to the value the parameter had before it (the new device's own default): restored:true, final that value. With params, a name that a measured factory .bwdevice (devices.catalog parameters) does not have is refused before the insert: invalid_params/unknown_name with the names it has; for any other device the names resolve after the insert, and one no parameter answers to leaves the device inserted with its ref and a next (the top-level outcome is then the worst entry, not_applied, with created:true). Insertion can load plug-ins or produce audio; observe before retrying.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `to` | [TrackRef](#trackref) \| [ChainRef](#chainref) | yes |  |  | The track or chain to insert into. |
| `position` | start\|end \| [BeforeDevice](#beforedevice) \| [AfterDevice](#afterdevice) |  |  |  | "start", "end" (default) or {before: deviceRef} / {after: deviceRef} of a device in the destination. |
| `insert` | [Insert](#insert) | yes |  |  | The insert object of a presets.search or devices.catalog row, unchanged. |
| `params` | object |  |  | entries ≥ 1, entries ≤ 128 | Initial values by parameter name or ref id (as parameters.list names them, or the id of its ref; devices.catalog {parameters: true} lists a factory device's names before inserting): the bare normalized 0..1 value or {display: "800 Hz"}, set with parameters.set right after the insert. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"to": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "insert": {"kind": "clap", "id": "org.example.synth"}}
```

```json
{"to": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "position": {"after": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "EQ-5"}}, "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"}}
```

```json
{"to": {"kind": "chain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Pad"}, "position": "start", "insert": {"kind": "clap", "id": "org.example.effect"}}
```

```json
{"to": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "insert": {"kind": "file", "path": "/devices/Filter.bwdevice"}, "params": {"Frequency": {"display": "800 Hz"}, "Resonance": 0.3}}
```

### `devices.delete`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.list`*

Delete one device (Device.deleteObject): target is a device ref from devices.list. Needs no recording or automation write. Returns the deleted device, the chain before and after, and verification api_readback (the count dropped by one and the devices after it shifted) or native_readback inside a device; an unknown outcome (not_observed, readback_mismatch) means read devices.list before another edit. One Undo step; never retry. In a track chain the complete 16-device window is needed (a longer chain is outside_window); a chain inside a device has no window limit. The result reports deleted, beforeCount, afterCount, before and after.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}}
```

### `devices.move`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.list`*

Move one device within its chain: target is a device ref, position start|end|{before: deviceRef}|{after: deviceRef} (required); to, when given, is the device's own track or chain ref (moving to another parent is not supported yet). A device already at that position is already_matched (the result is ref only). Verified by the arrangement of the whole chain: observed names/types in a track's chain, where devices with identical name and type cannot prove a move (outcome unknown, readback_mismatch); device objects in a chain inside a device. Same safety and no-retry rules as devices.delete. Another to is unsupported_scope. The result reports moved {deviceIndex, name, type, toIndex} and the moved device new ref, with verification api_readback or native_readback; in a track's chain a move among identical devices dispatches once and stays unknown. Inspect devices.list for new refs and use parameters.list to compare any settings recorded before the move. Identical settings cannot prove order. A longer root chain than 16 devices is outside_window.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `to` | [TrackRef](#trackref) \| [ChainRef](#chainref) |  |  |  | The device's own track or chain; omitted keeps it there. |
| `position` | start\|end \| [BeforeDevice](#beforedevice) \| [AfterDevice](#afterdevice) | yes |  |  | "start", "end" or {before: deviceRef} / {after: deviceRef} of a device in the destination. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 3, "name": "Comp"}, "position": "start"}
```

### `devices.duplicate`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.list`*

Copy one device (its settings, preset and inner chains) right after itself, or with to and position into another track or chain, Bitwig's own copy (Copy and Paste of the device, one Undo step): target is a device ref from devices.list, a root device or a device inside a chain. to is a track ref or a chain ref (chains.list); position is start, end, {before: deviceRef} or {after: deviceRef} of a device there (omitted: right after the source in its own chain, else the end). A root device copied onto a track's chain is verified by the observed chain (api_readback): the count grew by one, the devices before the point are unchanged, a device with the source's name and type is at the point and the rest shifted; it needs the destination's whole chain inside the 16-device window. A copy into a chain, or of a device inside a chain, is done and verified natively (native_readback): one new device object at the point and every other device of that chain in its order. A device inside a chain cannot yet be copied onto a track's own chain (unsupported_scope). Returns ref of the copy, source, inserted, before and after. Needs recording/automation write off. Never retry unknown: read devices.list. On a track's chain the copy needs a free slot, and a device of another name and type at the point is not taken for the copy (unknown/not_observed). Inside a chain the result also has parent; requestedIdentifierVerified is not reported.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `to` | [TrackRef](#trackref) \| [ChainRef](#chainref) |  |  |  | Where the copy goes: a track or a chain ref; omitted keeps it in the device's own track or chain. |
| `position` | start\|end \| [BeforeDevice](#beforedevice) \| [AfterDevice](#afterdevice) |  |  |  | "start", "end" or {before: deviceRef} / {after: deviceRef} of a device in the destination; omitted is right after the device in its own chain, else the end. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}}
```

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "to": {"kind": "chain", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Instrument Layer"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "Pad"}, "position": "start"}
```

### `devices.replace`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `devices.list`*

Replace one device in place with a preset, device or plug-in (Bitwig's own replace, Device.replaceDeviceInsertionPoint). The target is a device ref from devices.list, a root device or a device inside a chain; insert {kind, id|path} is the insert object of a presets.search or devices.catalog row (a .bwpreset loads that preset in the device's place; an audio file loads a fresh Sampler holding it, which is how a Sampler gets another sample: its settings are reset). On a track's chain it is verified by the observed chain (api_readback): the count is unchanged, every other device is unchanged and the device at the target's index shows the request: another type, other Remote Controls page names, or another name (for a .bwpreset or .bwdevice, the file's name without extension, which Bitwig shows for a loaded preset); a replacement that changes none of these is not observable (outcome unknown, not_observed: check the sound or devices.list, never retry). There a Sampler replaced by an audio file stays a Sampler with the same pages, and the API does not expose the loaded sample, so that case is always unknown (not_observed): confirm by ear or audio.capture. Inside a chain the replacement is done and verified natively (native_readback): a new device object stands at the target's index and every other device of the chain is unchanged (which also covers a Sampler replaced by an audio file), or, for a preset of the device itself, which Bitwig loads into the same device, the device's preset name becomes the file's name. Returns ref of the new device, replaced (what was there) and requestedIdentifierVerified false. Needs recording/automation write off and, on a track's chain, the whole chain inside the 16-device window. One Undo step. Loading can start plug-ins or change the sound. A preset of the device itself loads into the same device object, proven by the device preset name changing to the file name without extension, so loading the preset the device already shows is unknown/not_observed. Inside a chain the result also has parent; on a track's chain it has none.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `insert` | [Insert](#insert) | yes |  |  | What to load in the device's place: the insert object of a presets.search or devices.catalog row, unchanged. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"}}
```

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "EQ-5"}, "insert": {"kind": "clap", "id": "org.example.eq"}}
```

### `devices.remote.get`

*read-only · host call*

Read one device's Remote Controls: the page list (remotePage refs) and the controls of one page, each with the parameter ref, name and bare value. page is the page index; omitted reads the extension's own current page, not the GUI's; a page past the page count is target_not_found. Pass a control's ref to parameters.set; a control remapped to another name is stale. target may be a track's Track Controls ({kind device, track, role controls}; master: project): its own pages only (not its modulators' pages), or a device inside a chain: read natively, page default 0, each control with the parameter it maps (a ref when it is the device's own or a window root device's parameter); their controls cannot be written by ref (write the parameter one maps). A control whose parameter is the device's own, a window track's volume or pan, or a window root device's parameter maps to that parameter's ref; any other (a device inside a chain, a track or device outside the window) maps to {location: external}.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  |  |
| `page` | integer |  |  | ≥ 0, ≤ 4095 | Remote Controls page index; default the extension's current page. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "page": 0}
```

### `parameters.list`

*read-only · host call · rows under `parameters`*

List the direct parameters of one device (a root device or a device inside a chain) without changing selection: each row has the parameter ref, its name and value {value, display?} (value is normalized 0..1, display is the host's own text when it is observed) and, for an option parameter, options: its labels in the host's order, the texts {display} takes (read natively: without native access a built-in device's rows have none and optionsNote says so; a plug-in's parameter has them only where the host lists them). target is a device ref from devices.list. Returns target and scope host_exposed_direct_parameters; value.value is null when unobserved and value.display is present only when the host reported one while the list was built. No list is needed before a write: a parameter ref is located by its id in the observed id set and its owning device compared by position and name. Reading plug-in values needs a name table for the exact Bitwig build and platform. Without it the result is native_unavailable.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "EQ+"}}
```

### `parameters.set`

*writes · host call · inspect with `parameters.list`*

Set one parameter: target is a parameter ref from parameters.list, devices.remote.get or modulators.list/get; value is the bare value the read returned (an on/off parameter reads 0 or 1 and takes 0, 1, true or false: true/false is written natively only, and any other parameter refuses it), or for a device parameter {display: "800 Hz"} (a number in the unit the parameter shows, a plain number where it shows one such as "-4.00", a numbered step such as "2 oct", or a ratio "1:6"/"6:1", both meaning 6; found by bisection on its own text and only while the transport is stopped; an option parameter of a built-in device takes the label it shows, such as "Low-cut 4ᴾ" (also ignoring case, spacing and compatibility forms: "low-cut 4P"), written once, also while playing; other text is unsupported_unit, write its value), or for a modulator control {display} (float: a unit in the host's display table such as hertz/percent/decibel, or a unitless `none` control as the bare number shown such as "2.00" on LFO Rate, or `seconds` with `s`/`ms`, converted by its native numericDomain LINEAR, LOG, LOG10, RECIPROCAL or CUBE_ROOT after confirming the current raw/display pair; unsupported_unit otherwise) or {label} (enum). expect {value} compares the current value first (stale if it differs). Device and plug-in parameters are written and read back natively when a name table matches the exact Bitwig build and platform. Otherwise a root built-in device's parameter is written through the API (api_readback) and a plug-in's or chain device's is native_unavailable; the result's observed {value, display} is what the parameter holds and shows after the write. A Remote Control is written on its own page without touching the GUI page. Grid parameters take grid.apply and track volume/pan tracks.set. Normalized values use resolution 16384 (rounded to 16383 intervals). Outcome already_matched when the value was already within one host step (nothing dispatched); applied when the native value read back in the same pass matches (a Remote Control or a root device without native access: when a later value from the same proxy matches); else unknown with readback_mismatch or not_observed; a stale cache or another device's callback is never evidence. A device, id set or Remote Controls state that changes after dispatch is unknown/target_changed. Observation is bounded to about 750 ms. Result {outcome, ref, fields.value {requested, observed?, outcome, reason?}} plus displayWrite for a numeric display write (probes, observedDisplay, normalized, and restored when a restore was attempted); an option label is written once and carries no displayWrite. A display that only an end of the scale shows (Stereo Width '0 %', which bisection only approaches) is written at that end: after bisection converges without the target, 0 and 1 are tried. A display is matched to the precision the parameter shows it in: when the matched display shows another number than the one asked for ('100.45 %' matched by '100 %'), the result is still applied or already_matched but carries approximate true and displayPrecision (the display's own step in the unit asked for, 1 for '100 %'), also in displayWrite; an exact match carries neither. When the asked display is also what an end of the scale shows ('200 %' from 0.998 to 1), that end is written exactly. A display the parameter cannot show at all is not_applied with the top-level failure display_not_reachable (also displayWrite.failure) and the original value put back (unknown instead when the put-back is not confirmed: read the parameter before writing again); unsupported_unit is invalid_params before anything is written: for a number it cannot read, the message carries the current value and display, for an option label that matches no option or several, it lists the options; a display write to a Remote Control is invalid_params. A bare value written to a stepped built-in parameter (an option or integer parameter, where the host lists its steps) is moved to the nearest step first and that is written: applied, with fields.value {requested, snapped, observed} (snapped only when it differs from requested), so 0.27 on Unison is written as 0.2667. Where the host does not list the steps the value is written as given and a step that differs from it by more than one host step is unknown/readback_mismatch (observed shows the step). A stepped plug-in parameter keeps the in-between value written while the plug-in shows the step it maps to. A plug-in's display text follows a write only later (the API pushes no new text for a native write): display is the text reported when the parameter is observed afresh after the write (bounded to about 300 ms), absent when none came, and observed.displayStale true means it may still be the text before the write; in a display solve such a probe narrows the search but is never the match. A Remote Control whose cached value is not fresh is read from the native model first: when the mapped parameter already holds the value the result is already_matched/native_readback and nothing is sent. Through the API path (api_readback) a stepped parameter's step is not followed, so its display write may end not_applied with probe_not_observed. Never retry an unknown outcome.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [DeviceParameterRef](#deviceparameterref) \| [RemoteParameterRef](#remoteparameterref) \| [ModulatorParameterRef](#modulatorparameterref) | yes |  |  |  |
| `value` | boolean \| integer \| number \| [Display](#display) \| [Label](#label) | yes |  |  |  |
| `expect` | [ParameterExpect](#parameterexpect) |  |  |  | Compares the current value first; a different one writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "EQ+"}, "id": "CONTENTS/GAIN", "name": "Gain"}, "value": 0.5}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "EQ+"}, "id": "CONTENTS/GAIN", "name": "Gain"}, "value": {"display": "800 Hz"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "EQ+"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}, "id": "POLARITY"}, "value": {"label": "Bipolar"}, "expect": {"value": 0}}
```

### `presets.search`

*read-only · client-side, may call the host · rows under `presets`*

Search the user's preset library and installed packages offline by file name and folders (no host call): query words, deviceName (name or folder, e.g. Polymer, Convolution), deviceType, category, limit/offset. window {offset, limit, total, complete, nextOffset?} reports pagination; when complete is false, pass window.nextOffset as offset to fetch the next page. User-library presets expose device, deviceType, category, creator, comment and tags from their plain header; package presets are encrypted, so they carry only path, creator, package and folders. Each hit has insert {kind: file, path}: pass it to devices.insert. Insertion and the resulting sound are verified separately: a hit is a file, not proof it loads. It walks the user library (~/Bitwig Studio/Library) and installed packages (~/.BitwigStudio/installed-packages plus the macOS and Windows locations; BITWIG_PRESET_ROOTS replaces the roots) for .bwpreset files. Readable headers also give deviceCategory, and tags (a word list also matched by query words); encrypted package presets carry metadataReadable false, and deviceName then matches their folder names and category their folder and package names. Query words found in the name or folders rank above words found only in other fields, and an exact name match ranks first.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `query` | string |  |  | length ≥ 1, length ≤ 4096 | Words that must all occur in the preset name, folders, package, creator or readable metadata; case, spaces and punctuation ignored. |
| `deviceName` | string |  |  | length ≥ 1, length ≤ 4096 | Device name (readable metadata) or a folder named for it, e.g. Polymer, Poly Grid, Convolution. |
| `deviceType` | instrument\|audio-effect\|note-effect |  |  |  | Only presets whose readable metadata gives this type; encrypted package presets have none. |
| `category` | string |  |  | length ≥ 1, length ≤ 4096 | Preset/device category from readable metadata, or a folder name (e.g. Synth Bass, Drums). |
| `limit` | integer |  | `25` | ≥ 1, ≤ 1000 | Maximum matching presets returned per page (default 25, max 1000). |
| `offset` | integer |  | `0` | ≥ 0, ≤ 1000000 | Matching presets to skip (default 0); pass a previous window.nextOffset to read the next page. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"query": "warm pad", "deviceName": "Polymer", "limit": 10}
```

### `presets.audition`

*writes · client-side, may call the host · rows under `items`*

Audition instrument presets and your own tracks in one call (client-side; needs the optional audio extra and the transport stopped): puts each preset row of items on its own temporary instrument track at the end of the OPEN project, and each {track: ref} item on a copy of that track (tracks.duplicate right after the original: its devices and modulation are kept, its arranger clips are deleted, its arranger automation lanes are cleared unless automation=keep, so it plays at the original's current static values; the original is never written; a group, effect, hybrid or audio track, a track without an instrument, one whose launcher clips play or are queued and one with an active or unobserved send are refused before anything is written), plays the same phrase (notes, or a note clip whose notes, expressions and operators are read with notes.get; an operator that rolls per play, such as chance, is re-rolled per track and warned) and a key sweep (scan) on every track, renders all stems in ONE export.audio job (FLAC 24-bit) with a tail of up to tailBeats (default 32 beats), deletes exactly the tracks it inserted or copied, trims each stem where its release falls to the noise floor (releaseSeconds; tailCut only when a release outlasts the tail, the warning names the beats to raise tailBeats above), and measures each stem with audio.analyze: loudness over the phrase (over the sweep when the phrase is silent, loudnessSource says which, with a warning), which keys sound (a key sounds when the level of its note window, the note plus its release up to the next note, rises 6.0 dB above the noise floor, the pre-roll's level but never below -90 dBFS, so a digitally silent pre-roll does not hide a quiet note; keyLevelsDb gives every scanned key's window level in dB, null when silent; a Drum Machine is scanned on its own pads), attack (time to within 3.0 dB of the window's loudest 10 ms; bounded by the scan note's duration, so a swell longer than scan.duration reads short) and whether the tail was cut. Each row of items in the result: requested, track, device, presetName and identity (confirmed when the preset the device reports equals the file name, mismatch when not, unknown when it could not be told; the device name is never evidence), file, silent, loudness, soundingKeys, keyLevelsDb, noiseFloorDb, range, scanSource (pads|range), scanVelocity, scanDuration, attackMs, tailCut, warnings, and with match the equal-loudness copy (matchedFile, gainDb: only lowered, to the quietest sounding stem). A track row has the same shape with requested.track and no identity; its stem is the copy's own output with its test notes, played at the original's current static values (automation lanes cleared, row automation says which could not be) through its whole device chain, without master or group bus processing. A track with an active send (or sends that could not be fully observed) is refused (not_applied, sends_not_supported, nothing written) because the audio its returns add is not auditioned yet. A lane that still holds automation clips after the clips are deleted refuses the row (unsupported_scope; automation=keep plays them). Export warnings (a launcher clip overriding the arranger) come through in warnings. The row warns about automation lanes that could not be cleared, input or sidechain taken from another track (which plays in the render), a muted or soloed track and note effects before the instrument. A row whose device is not an instrument ends not_applied (not_instrument) and is not rendered; a write Bitwig refuses ends only its row, one whose outcome was not observed stops the run. Nothing is scored or ranked: listen and choose. original {viewHashBefore, viewHashAfter, equal, trackIdsEqual} compares song.view's hash and the track ids before and after (the method writes only the refs it inserted and never saves; the project is marked modified and Undo keeps the steps). cleanup {deleted, unknown, refused, leftovers}: a delete that ended unknown (unknown) or came back not_applied (refused, with its reason) is never retried and its track stays; a track still in the project, or that may be, makes the call's outcome unknown (never applied) whatever its items ended, with next naming the tracks to look for in tracks.list (by item in a blind run). Files and manifest.json live in the run folder. A render that outlives timeoutMs returns {job, runId, next} (a running job, exit code 4): call presets.audition run=<runId> to follow it (a second call on the same run meanwhile is busy), finish the cleanup and measure; a run interrupted before the render only cleans its tracks (reason interrupted) and never re-inserts or renders again. blind=true numbers the stems anonymously (files and rows carry label, no name, preset or track; key.json beside manifest.json holds the mapping, and run=<runId> reveal=true shows it): it is a presentation discipline, manifest.json still names everything. --format=jsonl|csv|tsv [--fields=...] prints one row per item.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `items` | [AuditionItem](#auditionitem) \| [AuditionTrackItem](#auditiontrackitem)[] |  |  | items ≥ 1, items ≤ 1024 | Rows of presets.search or devices.catalog, unchanged (only insert is required; the row is echoed back in requested), or {track: trackRef}. A preset gets its own temporary instrument track; an audio-effect or note-effect device is refused. A track is auditioned as its copy (tracks.duplicate: devices and modulation kept), whose clips are deleted and, by default, whose automation is cleared so it plays at the original's current static values; a track with an active send is refused; the original is never written. |
| `phrase` | [ClipNote](#clipnote)[] \| [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) |  |  | array<ClipNote>: items ≥ 1 | Notes (as clips.insert takes them, beats from the phrase start) played on every track after the pre-roll, or a note clip (launcher or arranger ref) whose notes, loop length, expressions and operators are played (read with notes.get); loudness is measured over them. |
| `scan` | [AuditionScan](#auditionscan) \| boolean |  |  | boolean: = false | Key sweep that finds which keys sound, one note per key after the phrase; a Drum Machine scans its own pads instead. false: no sweep. Default: every key 0..127. |
| `preRollBeats` | number |  |  | ≥ 0, ≤ 256 | Silent beats before the first note (default one bar). |
| `tailBeats` | number |  |  | ≥ 0, ≤ 256 | Longest tail rendered after the last note (default 32 beats); each stem is trimmed where its release falls to the noise floor, tailCut tells when a release outlasted this. |
| `automation` | static\|keep |  |  |  | Track items: static (default) clears the copy's arranger automation lanes so it plays at its current values; keep leaves them. |
| `blind` | boolean |  |  |  | Number the stems anonymously: files and rows carry a label and no name, preset or track until presets.audition run=<runId> reveal=true; key.json holds the mapping. |
| `reveal` | boolean |  |  |  | With run of a blind audition: show which label is which item. |
| `keep` | boolean |  |  |  | Keep the temporary tracks (default false: delete them after the render). |
| `position` | start\|end \| [BeforeTrack](#beforetrack) \| [AfterTrack](#aftertrack) |  |  |  | Where the tracks go: "end" (default), "start" or an anchor. |
| `match` | boolean |  |  |  | Write an equal-loudness copy of every sounding stem, lowered to the quietest one (default true). |
| `directory` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute folder for runs (default $XDG_CACHE_HOME/bitwig-agent/audition). |
| `limit` | integer |  |  | ≥ 1, ≤ 1000 | Rows returned (default 25). |
| `offset` | integer |  |  | ≥ 0, ≤ 100000 | Rows to skip (default 0). |
| `run` | string |  |  | pattern `^\d{8}T\d{12}Z-[0-9a-f]{8}$` | A runId from an earlier call: follow its render if it is still running, finish the cleanup and the measurements, or page a finished run, without inserting or rendering again. |
| `timeoutMs` | integer |  | `600000` | ≥ 100, ≤ 600000 |  |

```json
{"items": [{"name": "Warm Pad", "insert": {"kind": "file", "path": "/presets/Warm Pad.bwpreset"}}]}
```

```json
{"items": [{"insert": {"kind": "file", "path": "/presets/Bass.bwpreset"}}], "phrase": [{"beat": 0, "pitch": 48, "velocity": 100, "duration": 2}], "scan": {"low": 36, "high": 72, "step": 2}}
```

```json
{"run": "20261211T120000000000Z-0123abcd"}
```

### `presets.save`

*writes · host call · requires `notRecording` · inspect with `status`*

Save a device's current state as a new .bwpreset file through the calls Bitwig's own Save Preset dialog makes (version-gated), changing no setting and not the project: Grid, built-in and plug-in devices, at the root or inside a chain. The preset's name is the file's name; creator, category, tags and description are written into its plain header, which presets.search reads. External samples are embedded, as the dialog does by default: the referenced samples are copied into the preset, so it can be as large as they are, and a large save may still be running at the deadline (an unknown result: inspect the file, never retry). Refused right before the job starts (an error, nothing written): an existing path (target_exists), a nearest existing folder that is not writable (invalid_target); missing folders are created. Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. applied {file, bytes, name, ref, verification file_readback} once Bitwig's save job ended and the file's header parses to its end and holds the metadata written; load it with devices.insert {kind: file, path}. Ended without a file: unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not ended in time (deadline), or a header that does not read back (readback_mismatch): unknown; inspect the file, never retry. tags without a word are invalid; an empty creator is invalid (omit it to keep the creator the device's preset names, else Bitwig's own user name). Packaged samples are not embedded. A preset saved outside the user library (<user library>/Presets/<device name>/) is found by presets.search only with BITWIG_PRESET_ROOTS.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `path` | string | yes |  | length ≤ 4096 | The new .bwpreset file; its name is the preset's name. Absolute; no ~ expansion; refused if it exists; missing folders are created. To make it a library preset, put it in <a presets.search user root>/Presets/<device name>/, where Bitwig's own Save Preset puts it. |
| `creator` | string |  |  | length ≥ 1, length ≤ 4096 | Creator; by default the one the device's preset already names, else Bitwig's own user name, as the Save Preset dialog fills in. |
| `category` | string |  |  | length ≥ 1, length ≤ 4096 | Preset category, e.g. Pad or Bass; by default the one the device's preset already names. |
| `tags` | string |  |  | length ≥ 1, length ≤ 4096 | Tags as words separated by spaces, e.g. 'dark warm'; saved as the dialog saves them: lower case, sorted, each once. By default the device's preset's tags. |
| `description` | string |  |  | length ≥ 1, length ≤ 4096 | Free text; by default the device's preset's description. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "path": "/home/me/Bitwig Studio/Library/Presets/Polymer/Night Pad.bwpreset", "category": "Pad", "tags": "dark warm"}
```

### `devices.sampler.get`

*read-only · host call · rows under `slices`*

Read what a Sampler plays, natively and without selecting anything (Bitwig 6.1.4/6.1.7/6.1.10). kind is sliced, multisample, sample or empty. sliced: slicing {mode (divisions, beats, onsets, pitch or manual), divisions, beat (the Beats length: 1/1 .. 1/32T), onsetSensitivity, pitchSensitivity, start, end (the sliced range of the sample)}, rootKey, keyTracking, sliceTrigger (key_chromatic, key_white, key_black, select or velocity: what picks the slice), firstSliceKey (the MIDI note 0..127 of the first key-mapped slice, or null when sliceTrigger is select/velocity or no slice has a key) and slices [{index, start, end, manual, key}], all times in seconds from the start of the sample; manual is a slice made or moved by hand, and key is the MIDI note 0..127 that triggers the slice for key_chromatic, key_white or key_black (null for select, velocity or slices past MIDI 127). multisample: zones [{index, lowKey, highKey, lowVelocity, highVelocity, sample}]. sample: sample. A sample is {name, rootKey, keyTracking, start, end} (the played region, seconds). keyTracking is Bitwig's Keytrack toggle: true, the key and a note's transpose expression pitch the sample from its root key; false, every note plays it at its own pitch. A slice picked by key always plays at its own pitch. A device that is not a Sampler is invalid_target. Pass the slices' starts as expect to the slice edits.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler: a device ref from devices.list, at the root or inside a chain. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}}
```

### `devices.sampler.slices.insert`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Insert a manual slice into a sliced Sampler at start (seconds). Bitwig starts the new slice 0.00005 s before start; the slice before it now ends there. It must start inside the slicing range where no slice starts (else invalid_params); a slice that already starts at start is already_matched. Bitwig's own slice operation, in any slicing mode, one Undo step; the slicing mode does not change. expect.starts must equal the slices' starts as devices.sampler.get returns them (else error stale/target_changed with observed.starts, nothing written). Verified by the slices read back natively (native_readback); the result has ref and slices. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry. Per-slice settings cannot be written.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a sliced sample. |
| `expect` | [SlicesExpect](#slicesexpect) | yes |  |  | The slices this edit applies to; a mismatch writes nothing. |
| `start` | number | yes |  | ≥ 0 | Seconds from the start of the sample, inside the slicing range. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "start": 0.25, "expect": {"starts": [0.0, 0.5, 1.0]}}
```

### `devices.sampler.slices.move`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Move the start of slice index of a sliced Sampler to start (seconds), past its neighbours too: the slice becomes manual, the slice before it now ends there, and the slices are renumbered in start order. Inside the slicing range where no other slice starts (else invalid_params); a slice already there is already_matched. index must name one of the slices. Bitwig's own slice operation, in any slicing mode, one Undo step; the slicing mode does not change. expect.starts must equal the slices' starts as devices.sampler.get returns them (else error stale/target_changed with observed.starts, nothing written). Verified by the slices read back natively (native_readback); the result has ref and slices. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry. Per-slice settings cannot be written.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a sliced sample. |
| `expect` | [SlicesExpect](#slicesexpect) | yes |  |  | The slices this edit applies to; a mismatch writes nothing. |
| `index` | integer | yes |  | ≥ 0, < 4096 | The slice's index in devices.sampler.get's slices. |
| `start` | number | yes |  | ≥ 0 | Seconds from the start of the sample, inside the slicing range. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "index": 1, "start": 0.75, "expect": {"starts": [0.0, 0.5, 1.0]}}
```

### `devices.sampler.slices.delete`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Delete slice index of a sliced Sampler, manual or computed: the slice before it now ends where it ended. index must name one of the slices. Bitwig's own slice operation, in any slicing mode, one Undo step; the slicing mode does not change. expect.starts must equal the slices' starts as devices.sampler.get returns them (else error stale/target_changed with observed.starts, nothing written). Verified by the slices read back natively (native_readback); the result has ref and slices. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry. Per-slice settings cannot be written.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a sliced sample. |
| `expect` | [SlicesExpect](#slicesexpect) | yes |  |  | The slices this edit applies to; a mismatch writes nothing. |
| `index` | integer | yes |  | ≥ 0, < 4096 | The slice's index in devices.sampler.get's slices. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "index": 1, "expect": {"starts": [0.0, 0.5, 1.0]}}
```

### `devices.sampler.slicing.set`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Set a sliced Sampler's slicing mode and that mode's setting, as its Slicing panel does. A Sampler playing a single sample (a dropped or loaded file) first becomes a sliced Sampler, as Bitwig's Insert sliced Sampler (a Ctrl-drop of the sample) makes it, played one-shot, in the same Undo step. Modes: divisions cuts the sliced range into divisions equal slices (1..64), beats at every beat (1/1 .. 1/32, T for triplets) on the sample's own detected tempo, onsets at transients (sensitivity 0..1: lower drops weaker onsets, 1 uses all), pitch at pitch changes (sensitivity 0..1: lower makes fewer slices), manual keeps only the slices made by hand. A setting left out keeps the mode's current one. Changing the mode or its setting recomputes the computed slices (deleted ones come back); manual slices stay. Settings already as asked are already_matched. One Undo step; verified by the slicing settings read back natively (native_readback); the result has ref, slicing, slices as read right after and settled: false while an onsets, beats or pitch slicing reads no computed slice, as when Bitwig is still analysing a newly loaded file (its slices appear seconds later: read devices.sampler.get again) or the setting finds none. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry. A setting of another mode is invalid_params; a Sampler playing a multisample or nothing is invalid_target.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a sliced sample or a single sample. |
| `mode` | divisions\|beats\|onsets\|pitch\|manual | yes |  |  | The slicing mode, as the Sampler's Slicing menu names it. |
| `divisions` | integer |  |  | ≥ 1, ≤ 64 | With mode divisions: the number of equal slices. |
| `beat` | 1/1\|1/2\|1/4\|1/4T\|1/8\|1/8T\|1/16\|1/16T\|1/32\|1/32T |  |  |  | With mode beats: the length of each slice (T: triplet). |
| `sensitivity` | number |  |  | ≥ 0, ≤ 1 | With mode onsets or pitch: 0..1, higher keeps more slices (onsets: 1 uses every onset). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "mode": "onsets", "sensitivity": 0.6}
```

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "mode": "beats", "beat": "1/8"}
```

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "mode": "divisions", "divisions": 16}
```

### `devices.sampler.load`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Load an audio file into an existing Sampler in place of what it plays (a sample, slices or a multisample), as Bitwig's Load Sample does: the Sampler then plays the whole file as one sample (named as the file, with its extension); its other settings stay. keyTracking (default true) is the new sample's key tracking. With key tracking the root key is the note the file name ends in, in Bitwig's names (C3 = 60: chop_Bb4.wav gets 82, tone_C5.wav 84), else C3 (60); Bitwig does not detect the pitch. Without key tracking it is C3 (60). Read resource.sample.rootKey, and change it with devices.sampler.set. A missing file is invalid_target, nothing written. One Undo step; verified by the Sampler read back natively playing a single sample (native_readback); the result has ref and resource (devices.sampler.get's reading). Otherwise unknown/readback_mismatch: inspect with devices.sampler.get, never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler: a device ref from devices.list, at the root or inside a chain. |
| `file` | string | yes |  | length ≥ 6, length ≤ 4096 | Absolute path of an audio file (.wav, .aif, .aiff, .flac, .mp3, .ogg). |
| `keyTracking` | boolean |  |  |  | true (default): the sample follows the keys from its root key, the note a file name ends in (chop_Bb4.wav: 82, C3 = 60) or else C3 (60); false: every key plays it at its own pitch, root key C3 (60). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "file": "/home/user/Samples/vocal.wav"}
```

### `devices.sampler.set`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Set the root key and key tracking (Bitwig's Keytrack toggle) of the single or sliced sample a Sampler plays, and a sliced sample's sliceTrigger, as its inspector does. Key tracking on: the key, from rootKey, and a note's transpose expression pitch the sample; off: every note plays it at its own pitch. A slice picked by key (sliceTrigger key_chromatic, Bitwig's default, key_white or key_black) always plays at its own pitch: Bitwig ignores its key and transpose for pitch. With sliceTrigger velocity (the velocity picks the slice) or select (the Select parameter does) and keyTracking true, the key and transpose pitch the slice (6.1.10 render: +12 transpose an octave up). A multisample's root keys and key tracking are its zones' (devices.sampler.zones.set): invalid_target, as is a Sampler that plays nothing, or sliceTrigger on a single sample. Fields left out stay; already as asked is already_matched. One Undo step; verified by native readback (native_readback); the result has ref and resource (devices.sampler.get's reading). A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a single sample or a sliced sample. |
| `keyTracking` | boolean |  |  |  | Bitwig's Keytrack toggle. true: the key (from rootKey) and a note's transpose expression pitch the sample; false: every note plays it at its own pitch. A slice picked by key never follows its key or transpose. |
| `rootKey` | integer |  |  | ≥ 0, ≤ 127 | The key that plays the sample at its own pitch when it key-tracks. |
| `sliceTrigger` | key_chromatic\|key_white\|key_black\|select\|velocity |  |  |  | Sliced sample only: what picks the slice. key_chromatic (default), key_white, key_black: the key, from the First Slice Note up; select: the Select parameter at note-on; velocity: the note's velocity. With select or velocity the key and transpose then pitch the slice when keyTracking is true. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "sliceTrigger": "velocity", "keyTracking": true}
```

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "rootKey": 82}
```

### `devices.sampler.zones.set`

*writes · host call · requires `notRecording` · inspect with `devices.sampler.get`*

Edit one zone of a multisample Sampler: its key range (lowKey..highKey), velocity range (lowVelocity..highVelocity), its sample's root key, key tracking and played region (start..end, seconds of the file). Zones made by clips.slice to:multisample do not key-track: the zone plays at its own pitch, ignoring the note's transpose expression, until keyTracking is true (then from rootKey). Fields left out stay. expect is the zone as devices.sampler.get returned it (lowKey, highKey, lowVelocity, highVelocity and sample rootKey, start, end; keyTracking is compared when given) and the zone count; a mismatch is error stale/target_changed with observed {count, zone}, nothing written. A range that would end before it starts is invalid_params. A zone already as asked is already_matched. One Undo step; verified by the zone read back natively (native_readback); the result has ref and zone. A read back that differs is unknown/readback_mismatch: inspect with devices.sampler.get, never retry. A range is widened before it is narrowed, so it never passes through a low end above its high end. Zones cannot be added or removed, and their gain, loop, crossfade, group and select-range settings are not written.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | A Sampler playing a multisample. |
| `index` | integer | yes |  | ≥ 0 | The zone's index in devices.sampler.get's zones. |
| `expect` | [ZoneExpect](#zoneexpect) | yes |  |  | The zone as devices.sampler.get returned it, and the zone count; a mismatch writes nothing. |
| `lowKey` | integer |  |  | ≥ 0, ≤ 127 | Lowest key the zone plays. |
| `highKey` | integer |  |  | ≥ 0, ≤ 127 | Highest key the zone plays. |
| `lowVelocity` | integer |  |  | ≥ 0, ≤ 127 | Lowest velocity the zone plays. |
| `highVelocity` | integer |  |  | ≥ 0, ≤ 127 | Highest velocity the zone plays. |
| `rootKey` | integer |  |  | ≥ 0, ≤ 127 | The key that plays the sample at its own pitch. |
| `keyTracking` | boolean |  |  |  | true: the zone's sample follows the keys from its root key; false: every key plays it at its own pitch. |
| `start` | number |  |  | ≥ 0 | Where the zone's sample starts playing, seconds from the file's start. |
| `end` | number |  |  | ≥ 0 | Where the zone's sample stops playing, seconds from the file's start. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Sampler"}, "index": 0, "lowKey": 48, "highKey": 59, "rootKey": 53, "expect": {"count": 2, "lowKey": 0, "highKey": 59, "lowVelocity": 0, "highVelocity": 127, "rootKey": 60, "start": 0.0, "end": 1.5}}
```

### `devices.remote.define`

*writes · host call · requires `notRecording` · inspect with `devices.remote.get`*

Set one named user Remote Controls page on a device, a root device or one inside a chain (e.g. a Macros page of a synth's own parameters, or of Value modules on a Grid device): the page of that name is changed to these slots, or created when there is none. slots: up to 8 entries, slot k = entry k, each {parameter: a parameter ref of the target device (parameters.list) or, on a root Grid device, of one of its Grid modules (grid.export refs, scalar parameters only), label?: knob label} or null for an empty slot. A label left out is Bitwig's default for a new mapping and keeps an existing label. Slots left out are cleared. Defining a page that already holds exactly these slots is already_matched; changing a slot is applied. Pages go in the device's preset-page list, the one the UI's Add New Page uses (stored with the device and its preset; device pages cannot hold Grid module parameters); a same-named device, module or plugin page is target_exists. target may be a track's Track Controls ({kind device, track, role controls}; on the master track a project page): its slots take any parameter Bitwig's own page accepts there (a device parameter on the track or a track's volume/pan; one it refuses on a new page leaves the page created empty: unknown, with the page's ref), and the ref's index counts the Track Controls' own pages only. Each native step (create page, name, map/clear slot) is its own undo step, ungrouped; the result carries the page's ref and reads back every slot. Needs recording and automation write off (a playing transport is fine) and a licensed device. Inspect an unknown outcome with devices.remote.get; never retry it. Version-gated (status detail full, grid.remotePages). Only scalar parameters (float, integer, enum, boolean) map, others are unsupported_scope; a ref of another device or owner kind is unsupported_scope, a direct device parameter ref whose name differs is target_changed before any write (a Grid module parameter is located by its module and parameter ids, its name is not compared), a missing parameter target_not_found, a Grid module ref on a device without a Grid kind_mismatch (inside a chain only the device own parameters work), the same parameter in two slots invalid_params, several same-named preset pages ambiguous_name, an unlicensed device unsafe_state. A changed label alone remaps the slot. The result carries ref, page {name, kind, visible, pageIndex}, created, slots and operations; pages may lag the write (read devices.remote.get). After the first dispatch any failure is unknown; devices.remote.delete removes a page left empty.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  | The device (a device ref from devices.list: a root device or a device inside a chain), or a track's Track Controls for a track (master: project) Remote Controls page. |
| `name` | string | yes |  | length ≥ 1, length ≤ 256 | Page name shown in the device's Remote Controls page list; kept verbatim. The page of that name is changed, or created when there is none. |
| `slots` | [RemoteSlot](#remoteslot) \| null[] | yes |  | items ≥ 1, items ≤ 8 | Slot k is entry k (0..7): {parameter, label?} or null for an empty slot; later slots are left empty. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "name": "Macros", "slots": [{"parameter": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "M"}, "id": "VALUE"}}, null]}
```

### `devices.remote.delete`

*writes · host call · requires `notRecording` · inspect with `devices.remote.get`*

Delete one preset Remote Controls page by its ref (one devices.remote.define made, or one added by hand with Add New Page). Device, module and plugin pages are refused (unsupported_scope); a page that is gone is target_not_found, another page at that index target_changed. One native undo step; the result verifies the page is gone and lists the remaining page names. Same safety and version gate as devices.remote.define. The result verifies the page is no longer listed (outcome applied).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [RemotePageRef](#remotepageref) | yes |  |  | The preset Remote Controls page to delete: its ref from devices.remote.define or devices.remote.get. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "remotePage", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "index": 1, "name": "Macros"}}
```

### `grid.describe`

*read-only · client-side, may call the host*

Bitwig's own built-in documentation for Grid modules, read offline from the local Bitwig install (client-side; no host call, nothing bundled). Read it before using an unfamiliar module: description, keywords, category, per-port and per-parameter notes (best-effort match to the module catalog ports/parameters) and rawEntries (every resource entry for the module id). type=<display name or typeId> returns one module; query=<keywords> returns ranked matches (limit 1..50, default 10). lang en|de|es|fr|ja|ko|zh. installationRoot overrides $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio. Also merges the bundled schema: footprint {width,height}, per-parameter kind/unit/minimum/maximum/default/options and rawScale (how raw maps to the display; status verified|measured). Query matches carry category and match category names (query=filter lists the Filter modules). Covers the module set of the bundled schema for the connected host (offline: the newest supported); unmapped modules say so. type returns {name, typeId, resourceId, description?, keywords?, category?, categoryDescription?, ports[{key, name, direction, description?}], parameters[{id, name, description?}], rawEntries, revisions?}. Module names map to resource ids by normalized name; port and parameter notes are matched best-effort by key or name, so a missing description does not mean the item is undocumented: check rawEntries. A module with no resource entry has resourceId null; a missing resources folder fails invalid_params naming installationRoot. Keys missing in lang fall back to English.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `type` | string |  |  | length ≥ 1, length ≤ 128 | Module display name (e.g. 'Select In') or typeId; exactly one of type or query. |
| `query` | string |  |  | length ≥ 1, length ≤ 256 | Keywords ranked against module names, descriptions and keywords. |
| `lang` | en\|de\|es\|fr\|ja\|ko\|zh |  |  |  | Documentation language (default en). |
| `limit` | integer |  |  | ≥ 1, ≤ 50 | Maximum query matches (default 10). |
| `installationRoot` | string |  |  | length ≥ 1, length ≤ 4096 | Bitwig install directory containing resources/localization; default $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"type": "Select In"}
```

```json
{"query": "random trigger", "lang": "en"}
```

### `grid.apply`

*writes · client-side, may call the host*

Declarative, re-appliable patch for ONE Grid device, composed client-side from the grid.* methods (not a host method). Spec: target (a device ref from devices.list), modules=[{name, type|typeId, x, y, params?}], connections=[{from:'module name.OUT', to:'module name.IN'}] (split on the last '.'), optional namespace, prune, dryRun. Identity is the unique non-empty customName: existing modules are reused (type must match), missing ones inserted by typeId (batches of 16), renamed, then moved to x/y after all inserts. params: raw value, {display:'1.2 kHz'} or {label:'16th'} (enum); equal values are skipped. Wrong cables are set (one source per input); unlisted inputs are left alone. prune=true disconnects them and deletes modules whose customName starts with namespace but are absent from the spec; unnamed and out-of-namespace modules are never deleted. Prune never cuts inputs of declared modules outside the namespace unless allowOutsideDisconnect=true (warnings name both ends). external=['X: sum',...] lists live modules the cables may reference without declaring them (must exist; never moved, retyped or pruned); grid.export produces a spec of an existing patch (the same refs replay after an extension restart), unnamed modules match by their generated name '_<type>_<x>_<y>'. modules:[] is accepted with prune+namespace (empties the namespace), with pruneAll (deletes every module not in external, unnamed ones included) or with instances. pruneAll=true (no namespace) manages the whole device instead: deletes every undeclared module (unnamed too; external excepted), replaces retyped names and disconnects undeclared inputs, deletes first, all listed in the dryRun plan and warnings; use dryRun first (mutually exclusive with namespace and allowOutsideDisconnect; implies prune and replace). Use ONE spec per Grid device, sections as namespaces inside it: two specs sharing a namespace with prune delete each other's modules. String params (Comment TEXT) are written too. replace=true (spec or per module) swaps an existing same-name module of another type in place (Bitwig's Replace Module: cords on port keys both types have stay; others are dryRun plan.droppedConnections). A Sampler entry may carry sample:{file} (.multisample/.sfz; plain audio is refused), a Wavetable wavetable:{file} (.wt): loaded on insert, or reloaded with replace:true (the same module, parameters back to the loaded defaults, then the spec's params and cords written again); the file is not read back, so grid.export does not show it and a re-apply leaves existing content alone (a warning says so) unless replace:true. Replace steps report connectionsKept, connectionsDropped and sameModule, a file with fileContentReadBack:false; a replace and the rename after it are two Undo steps; dropped cords on ports the new type lacks are also a warning. Use a delimited namespace like 'H: ' (prefix match). Reusable blocks: blocks={name:{params?:{p:default}, modules, connections?}} + instances=[{block, prefix?, dx?, dy?, args?}] expand before validation (names prefix+local, positions +dx/dy, whole-value '${p}' in params filled from args/defaults, numbers stay numbers; no nesting; cables to/from instances use expanded names; result maps instances to module names). {display:'3 ms'}/'0.5 s' also works for the listed time parameters (AD/ADSR/AR/Pluck envelopes, Logic Delay, Gate Length, Lag, ...; converted to raw client-side), others need raw. Also converted client-side per grid.describe parameters[].rawScale: '-12 st' (Transpose, oscillator PITCH/PITCH_MOD), '-6 dB'/'50 %' (Amplify, Mixer LEVEL), Hz/kHz (filter CUTOFF; Clock; LFO/S&H LFO RATE with TIMEBASE Hertz/Kilohertz set in the same module), % (Chance, SVF RESONANCE, Mod Delay FEEDBACK), ms (All-pass Delay); works for zero defaults and range-checks. Result notes carry measured behaviour for the types used, and warnings also flag a raw oscillator DETUNE write below 0.5 in magnitude (raw = cbrt(Hz), so raw 0.25 is about 0.02 Hz; {display:'1.5 Hz'} converts and does not warn). Order: validate, voicing, prune deletes, names of existing modules, moves (collision-free), replacements, inserts by typeId (each batch renamed immediately; after an unknown insert outcome the inserted modules are not renamed and are listed in unnamedModules), re-read and move what reflow displaced, parameters (batches of 64, compare-and-set from a fresh read), connections (batches of 32). The whole spec is validated first (types, ports, parameter ids, did-you-mean) and a failure writes nothing; offline against the bundled schema of the connected host, else against the live module catalog. Stops at the first error or non-success outcome, never retries; returns outcome (worst of what it did; already_matched when nothing needed writing), applied {inserted, replaced, renamed, moved, paramsWritten, connections, disconnected, deleted}, alreadyMatched, steps, moduleIds, params ({'module name.PARAMETER': the display the host read back after the write}, so a display write such as '800 Hz' is checked in the same call), plus reason, failure {phase, method, response} (method is an agent-callable method, or the step name when an internal building block failed) and notReached when stopped (an unknown outcome is inspected with grid.export, a held topology change released with ack <id>). dryRun carries no outcome: dryRun:true, planned counts and plan (moves of inserted modules are decided after insertion); it also reads the target and fails closed on a null customName. Partial mode: a module entry without type or typeId is {name, params} only and sets those params on the live module of that name (the same value forms; x, y and replace are refused, and so are prune, pruneAll and replace anywhere in the spec); it never inserts, moves or retypes: use it for one change such as {name:'F: lp', params:{CUTOFF:{display:'800 Hz'}}}. Params may be step arrays {steps:[...]} (Steps/Pitches/Gates/Probabilities/Accents; Pitches in Grid pitch units: 0 = MIDI 60, 1 semitone = 1/120, 1 octave = 0.1) and top-level voicing:{voices,voiceStacking,monoMode,...} converges a Poly Grid's voicing (only differing fields written; a Note/FX Grid is invalid_params before any write). Step arrays hold 1..256 entries within -128..128 (checked offline); arrayLength is checked against the live row, equal prefixes are skipped and entries beyond the list stay unchanged. String params hold at most 1024 UTF-16 units. Warnings flag known traps (ignored phase cable with DEVICE_PHASE on, filter KEYTRACK on a voiced Grid, unconnected or dead-end modules, PITCH_MOD 0); a real build returns diagnosticsMarker: pass it as diagnostics.get sinceMarker to see rejections after the build (grid_rejected bursts DURING the build are expected). dryRun returns the plan only (read-only, dryRun:true) plus wouldFail: what a real apply would certainly be refused for ({reason, message}: transport state (unsafe_state: recording, automation write, or playing when the spec inserts, deletes, renames, moves or rewires), unreachable target (then plan is empty)); display writes the host converts itself are warnings. A dry run is optional for an ordinary apply (a bad spec writes nothing) and worth it before prune, pruneAll or replace. Correct a validation refusal. On unknown stop and inspect with grid.export. Never repeat an unknown write. Transport: recording and automation write must be off for every apply. A spec that inserts, deletes, renames, moves or rewires needs a stopped transport; one that only changes parameter values, step arrays, voicing or partial entries runs while playing. Needs a complete bounded graph of at most 4096 modules to read, a final device within the host's module limit (at most 1024), and a device ref target from devices.list. Never retry an unknown outcome: inspect with grid.export. A native failure, or an insertion whose later graph check disagreed, holds topology edits on that one device only (other devices and project.save keep working): its writes are refused unresolved until you inspect with grid.export and ack its id grid:<device> (status holds list it; ack re-checks the graph first); no Bitwig restart.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | The Grid device: a device ref from devices.list. |
| `modules` | [GridApplyModule](#gridapplymodule)[] |  |  | items ≤ 1024 | Declared modules; [] only with prune=true and a namespace (empties the namespace), with pruneAll=true (deletes every module not in external) or with instances. |
| `blocks` | object |  |  |  | Reusable sub-patches: {name: {params?, modules, connections?}}; expanded by instances before validation. |
| `instances` | [GridApplyInstance](#gridapplyinstance)[] |  |  | items ≤ 1024 | Copies of blocks: {block, prefix?, dx?, dy?, args?}. Module names become prefix+local name, positions shift by dx/dy; cables from/to an instance use the expanded names. |
| `connections` | [GridApplyConnection](#gridapplyconnection)[] |  |  | items ≤ 4096 | Cables between declared modules; one source per target input. |
| `namespace` | string |  |  | length ≥ 1, length ≤ 1024 | customName prefix (e.g. 'H: ') that prune may delete from. |
| `prune` | boolean |  |  |  | Also disconnect unlisted inputs of declared modules inside the namespace and delete namespace modules absent from the spec. Inputs of declared modules outside the namespace are kept (warning names both ends) unless allowOutsideDisconnect. |
| `pruneAll` | boolean |  |  |  | Opt in to managing the WHOLE device (mutually exclusive with namespace): delete every module the spec does not declare (unnamed ones too; `external` excepted), replace same-named modules of another type (as replace:true), and disconnect every undeclared input. Deletes run first; all of it is listed in the dryRun plan and warnings. Use dryRun first. |
| `allowOutsideDisconnect` | boolean |  |  |  | With prune and a namespace: also disconnect unlisted inputs of declared modules outside the namespace (listed by name in warnings and the dryRun plan). |
| `external` | string[] |  |  | items ≤ 1024, each length ≥ 1, each length ≤ 1024 | Names of live modules this spec only wires to or from (e.g. 'X: sum'); they must exist, are used in connections like declared modules, and their type, position and params are never touched; never pruned. |
| `dryRun` | boolean |  |  |  | Return the plan without writing anything. |
| `replace` | boolean |  |  |  | Default for every module: replace an existing same-named module of another type instead of refusing. |
| `voicing` | [GridVoicingFields](#gridvoicingfields) |  |  |  | Poly Grid device voicing to converge to (voices, voiceStacking, monoMode, ...); only differing fields are written; refused before any write on Note/FX Grid. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "modules": [{"name": "B: osc", "type": "Union", "x": 0, "y": 0}, {"name": "B: lp", "type": "SVF", "x": 4, "y": 0, "params": {"TYPE": {"label": "Low-pass"}, "KEYTRACK": 0, "CUTOFF": {"display": "800 Hz"}, "RESONANCE": {"display": "20 %"}}}, {"name": "B: env", "type": "ADSR", "x": 8, "y": 0, "params": {"RELEASE": {"display": "150 ms"}}}, {"name": "B: out", "type": "Audio Out", "x": 12, "y": 0}], "connections": [{"from": "B: osc.OUT", "to": "B: lp.IN"}, {"from": "B: lp.OUT", "to": "B: env.IN"}, {"from": "B: env.OUT", "to": "B: out.IN"}], "pruneAll": true}
```

### `grid.probe`

*writes · client-side, may call the host*

Listen to one Grid output port (client-side, Linux/PipeWire or macOS 14.2+ with Core Audio, composed from the Grid reads, audio.capture and audio.analyze, with temporary cable edits). Snapshots the cables into every Audio Out of the device, rewires the probe port '<module name>.<OUT port>' to one existing Audio Out (the one already wired, else the first; the others are disconnected; no module is created), records seconds (0.2..1800) from the start of the arrangement, restores every cable by compare-and-set (an input someone else changed meanwhile is left alone) and returns audio.analyze of mode probe|mono_pitch|onsets|level|bands (bands = band balance + spectral peaks with note names: use it for steady/noisy sources mono_pitch cannot pitch). outPath (+overwrite) keeps the recorded WAV, otherwise it is deleted. Needs audio.route silent unless allowAudible, recording and automation write off (a playing transport is stopped; it stays stopped). A restore that cannot finish returns outcome unknown (reason job_failed) with left (inputs still changed, with their original source) or, when the graph could not be read, originally plus restoreError: reconnect them first (grid.apply). On macOS the recorder checks the process tap before the first cable edit and capture.allZero reports whether both recorded channels contain only zeros. A capture or analysis error is returned after the restore. Never retried. Returns outcome applied with port, audioOut, cablesChanged, restored:true, capture, analysis and transportStopped. Read the Grid first (grid.export) for names.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | The Grid device: a device ref from devices.list. |
| `port` | string | yes |  | length ≥ 3, length ≤ 1024 | '<module name>.<OUT port key>' of a module in this device, e.g. 'H: lead.OUT'; the name is the customName (or generated name) from grid.export. |
| `seconds` | number | yes |  | ≥ 0.2, ≤ 1800 | Recording length. |
| `mode` | probe\|mono_pitch\|onsets\|level\|bands | yes |  |  | audio.analyze mode run on the recording. bands = band balance plus spectral peaks (Hz, note name, cents) for steady or noisy sources that mono_pitch cannot pitch. |
| `allowAudible` | boolean |  |  |  | Allow recording without a silent route. An existing silent route stays in effect. |
| `outPath` | string |  |  | length ≥ 1, length ≤ 4096 | Keep the recorded WAV here (absolute .wav path); otherwise it is deleted after analysis. |
| `overwrite` | boolean |  |  |  | With outPath: replace an existing file; refused by default. |
| `key` | string |  |  |  | bands: e.g. 'F:aeolian', adds in-key chroma share. |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | mono_pitch: adds 16th-grid positions. |
| `skipSeconds` | number |  |  | ≥ 0, ≤ 3600 | Ignore audio before this time. |
| `method` | flux\|envelope |  |  |  | onsets/mono_pitch onset detector (default flux). |
| `threshold` | number |  |  | ≥ 0.01, ≤ 0.9 | onsets/mono_pitch sensitivity. |
| `windowSeconds` | number |  |  | ≥ 0.01, ≤ 60 | level: window length; bands: window length (default 8). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "port": "H: osc.OUT", "seconds": 4, "mode": "mono_pitch"}
```

### `grid.export`

*read-only · client-side, may call the host*

Read ONE Grid device (all pages) as a grid.apply spec plus what a spec cannot carry (client-side, read-only; it writes no file: pipe the result or keep structuredContent). Use it to work on an existing patch: edit the spec, apply it back; the spec holds only names, so a saved export replays after an extension restart. Result: spec (modules by customName, type, x, y, params with raw values, enum as {label}, string and step arrays included; cables as 'name.PORT' pairs; voicing on Poly Grid), refs ({module name: gridModule ref}, for parameter refs in automation, modulation and devices.remote.define), sizes ({module name: [width, height]}, measured by the host in Grid cells), unnamed (modules without a unique customName carry the generated name '_<type>_<x>_<y>', which grid.apply matches) and warnings. includeParams: changed (default; differs from the bundled schema's defaults) | all | none. namespace exports only that prefix; cables to/from other modules turn into `external` names. Applying the export to the same device is already_matched. Pages internally (params in pages of 64); fails with not_ready rather than return part of a device. Also returns moduleCount, connectionCount and includeParams; no outcome (nothing is written). Unnamed modules carry their generated name; modules sharing a customName also get generated names, so rename them before applying. With namespace the spec carries only that prefix, namespace, and external (the outside modules the kept cables reference).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | The Grid device: a device ref from devices.list. |
| `namespace` | string |  |  | length ≥ 1, length ≤ 1024 | Export only modules whose customName starts with this; cables to/from other modules become `external` names. |
| `includeParams` | changed\|all\|none |  |  |  | changed (default): params differing from the bundled schema's defaults; all; none. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "includeParams": "changed"}
```

### `grid.render`

*writes · client-side, may call the host*

Draw ONE Grid device's layout to an image file, composed client-side from the Grid reads (not a host method; read-only toward Bitwig, writes only outPath). Use it to see what you built when the Grid editor is not visible. target (device ref) plus outPath (absolute; refused if it exists unless overwrite=true), fileType svg (default) or png (rsvg-convert, else magick, else error), optional namespace (customName prefix to highlight, others dimmed), showConnections (default true), scale 0.25..4. Modules are coloured by category, Label modules are section headers, Comment modules show their text, cables run from output to input side. Returns outcome applied with verification file_readback (the file read back; unknown/readback_mismatch otherwise), outPath, bytes, imageSize and a layout summary: moduleCount, connectionCount, boundingBox (cells), categories, overlaps (pairs of modules sharing cells, capped at 50, with overlapCount), unconnected modules (capped; Label and Comment excluded), sections inferred from 'P: ' name prefixes with bounding boxes, density (occupied cells / bbox cells). Reads all pages (structure only; parameters only for Comment TEXT); fails with not_ready rather than draw part of a device.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  | The Grid device: a device ref from devices.list. |
| `outPath` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute normalized path of the image to write; refused if it exists unless overwrite=true. |
| `fileType` | svg\|png |  |  |  | svg (default) or png (needs rsvg-convert or magick on PATH). |
| `overwrite` | boolean |  |  |  | Replace an existing file at outPath. |
| `namespace` | string |  |  | length ≥ 1, length ≤ 1024 | customName prefix to highlight; other modules are dimmed. |
| `showConnections` | boolean |  |  |  | Draw cables (default true). |
| `scale` | number |  |  | ≥ 0.25, ≤ 4 | Image scale factor (default 1). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "G"}, "index": 0, "name": "Grid"}, "outPath": "/tmp/grid.svg"}
```

### `modulators.list`

*read-only · host call · rows under `modulators`*

Read the modulators of one root device (the Modulators section of a device) in a single call, without selection: per modulator its ref, typeId, name, x/y, parameters (parameter ref and value {value, display, kind, minimum, maximum, numericUnit?, numericDomain?, options?}; a Steps modulator's step array is one parameter, ref id such as DATA, with value {kind: steps, values: every step, arrayLength, minimum, maximum}, written with modulators.steps.set), read-only string-panel rows, and outputs with their mappings (target parameter ref, amount in the target's own value units, modulationRange: the target's whole span in those units, depth: amount / modulationRange, transfer, enabled, polyphonic, scaledByAnotherSource). offset 0..100000 and limit 1..128 (default 64) page the modulators. complete=false lists unsupported controls; sidechains lists the ids of a modulator's sidechain source choosers (Note Sidechain's SOURCE, Audio Sidechain's SIDECHAIN): devices.sidechain.get lists each with the sidechain ref (modulatorId) devices.sidechain.set takes, track_notes for a Note Sidechain; contentsAvailable=false means the modulator was never opened; a mapping target without a parameter ref is {location, path, parameterId} (see below). Discover target with devices.list, or pass a track's Track Controls for the modulators of its track header (the master track's are the project's).  Also returns target, count, window {offset, limit, total, returned} and nativeMutation false; complete is false for a partial page, unmaterialized contents or unsupported controls (listed in unsupported). A Steps modulator Step Count control (STEPS) is a separate integer parameter and does not cut values; its trigger controls (CLEAR_TRIGGER, RANDOM_TRIGGER, NUDGE_LEFT, NUDGE_RIGHT) stay in unsupported. A mapping target is a parameter ref when it resolves (a Grid module or modulator control of this device, a direct parameter of the device, or a parameter reachable from it); otherwise it is {location: device or external, path, parameterId}. Controls are written with parameters.set (owner kind modulator). Work limits: 4096 primary members, 256 direct children per modulator, 256 mappings per output, 1024 UTF-16 units per native text; overflow is out_of_bounds, never clipped. Secondary and nested modulators are not covered. A track's Track Controls ref is the controls of tracks.get; the master track's are the project's.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  | The root device whose modulators to read, or a track's Track Controls. |
| `offset` | integer |  | `0` | ≥ 0, ≤ 100000 |  |
| `limit` | integer |  | `64` | ≥ 1, ≤ 128 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "offset": 0, "limit": 64}
```

### `modulators.describe`

*read-only · client-side, may call the host*

Bitwig's own in-app help for device modulators, read offline from the local install (client-side; no host call). With type, one modulator: description, category, keywords, per-control help (docKey, title, description) and the shared help; without it, every type with name, category and one-line description (query ranks them by name, category, keywords and description, e.g. 'random', 'envelope'). Live kinds, ranges and values are not in these files: read them with modulators.list after inserting. Per-control documentedValues are marked unverified.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `type` | string |  |  | length ≥ 1, length ≤ 128 | Modulator type name, e.g. 'Beat LFO': its help with per-control texts. Omitted lists every type. |
| `query` | string |  |  | length ≥ 1, length ≤ 256 | Keywords ranked against names, categories, descriptions and keywords, instead of type. |
| `lang` | en\|de\|es\|fr\|ja\|ko\|zh |  |  |  | Documentation language (default en). |
| `installationRoot` | string |  |  | length ≥ 1, length ≤ 4096 | Bitwig install directory; default $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"type": "Beat LFO"}
```

```json
{"query": "envelope follower"}
```

```json
{}
```

### `modulators.get`

*read-only · host call*

Read one modulator, in the same row shape as modulators.list: target is a modulator ref from modulators.list or modulators.insert. Also returns parent (the modulator's device), complete, unsupported and nativeMutation.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ModulatorRef](#modulatorref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}}
```

### `modulators.insert`

*writes · host call · requires `stopped` · inspect with `modulators.list`*

Add one device modulator to the root device `to`, or to a track's Track Controls (a track modulator; on the master track a project modulator; devices inside chains are not supported, so attach the modulator to the parent root device and map it to the chain device's parameter) (typeName from modulators.describe, e.g. Random, Steps, Beat LFO, ADSR) after the existing ones, via Bitwig's own modulator-browser insertion. Returns the new row with its ref after verifying membership and type. A write through a ref read before the insert is target_changed when that modulator's name has changed since; modulators.get reports the current ref. Verified by membership equal to the previous list plus exactly one modulator of the type. params {name or id: value} sets its controls and map [{target, amount or depth, ...}] maps it in the same call (modulators.get names, parameters.set values, modulators.map fields); entries has one step each; once the insert applied the result has created:true and its ref, parameters lists each params key's outcome, and if a later step failed (the top-level outcome is the worst entry) next finishes with parameters.set / modulators.map on that ref, never repeat the insert. Needs a stopped, nonrecording, nonautomation transport. Never retry an unknown outcome: read modulators.list.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `to` | [TrackDeviceRef](#trackdeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  | The root device, or a track's Track Controls, to add a modulator to (devices inside chains are not supported; add the modulator to the parent root device and map it to the chain device's parameter); it is appended after the others. |
| `typeName` | string |  |  | length ≥ 1, length ≤ 128 | Modulator type name from modulators.describe, e.g. 'Random' or 'Beat LFO'; exactly one of typeName or typeId. |
| `typeId` | string |  |  |  | Native modulator type UUID (the typeId of a modulators.list row); exactly one of typeName or typeId. |
| `params` | object |  |  | entries ≥ 1, entries ≤ 128 | Initial control values by name or id (as modulators.get names them, or its ref id such as ATTACK): the raw value, {display} or {label}, set with parameters.set right after the insert. |
| `map` | [InitialMapping](#initialmapping)[] |  |  | items ≥ 1, items ≤ 64 | Mappings from the new modulator, made after params. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "typeName": "Random"}
```

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "typeId": "bf29a7b0-91dc-4851-8a94-c63f358f3cda"}
```

```json
{"to": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "typeName": "LFO", "params": {"Rate": -0.60206}, "map": [{"target": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef02-2345-6789-abcd-0123456789ab", "name": "AD"}, "id": "DECAY"}, "depth": 0.3}]}
```

### `modulators.delete`

*writes · host call · requires `stopped` · inspect with `modulators.list`*

Delete one device modulator (and its mappings) with Bitwig's native undoable delete: target is a modulator ref. Membership is verified afterwards. Stopped transport required; never retry an unknown outcome. Verified by membership equal to the previous list minus the deleted one.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ModulatorRef](#modulatorref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}}
```

### `modulators.steps.set`

*writes · host call · inspect with `modulators.get`*

Write a Steps modulator's step values: target is the parameter ref of the step array from modulators.list/get (the parameters entry whose value.kind is steps, id such as DATA), values the steps from step 0 (1..256 numbers within -1..1, the Steps sliders' range, as value.minimum/maximum report; outside it nothing is written; 32-bit floats, nothing clamped; steps beyond the list stay; longer than value.arrayLength is out_of_bounds). expect {values} compares the live steps over its own length first (stale: target_changed, observed {value} the whole array). The whole array is replaced in one native operation and read back exactly: applied (previousValues), already_matched, or unknown when it does not read back; never retry an unknown outcome. Needs recording and automation write off (a playing transport is fine).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ModulatorParameterRef](#modulatorparameterref) | yes |  |  | The step array's parameter ref: the ref of a modulators.list parameters entry whose value.kind is steps. |
| `values` | number[] | yes |  | items ≥ 1, items ≤ 256, each ≥ -1.0, each ≤ 1.0 | The steps to write from step 0, 1..256 numbers within -1..1, the Steps sliders' range (outside it is out_of_bounds, nothing written); steps beyond the list stay, a list longer than arrayLength is out_of_bounds. |
| `expect` | [StepsExpect](#stepsexpect) |  |  |  | The live steps from step 0 over its own length, as modulators.list reads them; a different one writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "parameter", "owner": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef03-2345-6789-abcd-0123456789ab", "name": "Random"}, "id": "DATA"}, "values": [0.5, -0.5, 0.25, 0], "expect": {"values": [0, 0, 0, 0]}}
```

### `modulators.map`

*writes · host call · requires `stopped` · inspect with `modulators.get`*

Set a modulation mapping from a modulator output to a control, whether or not one exists: source is a modulator ref, target a parameter ref of the device itself, a Grid module or another modulator of it (from parameters.list, grid.export refs or modulators.list), one of its Remote Controls (devices.remote.get; the parameter the control drives is mapped, which may belong to a device inside it, such as Polymer's filter), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach (else unsupported_scope), amount in the target's own value units (not normalized: measured on Polysynth Pitch on 6.1.4 and 6.1.7, 0.5 is half a semitone), at most the target's modulationRange (not clamped), or instead depth -1..1, a fraction of the target's whole span (0.25 is a quarter of the control's range in any units; written as depth x modulationRange). An omitted transfer or enabled keeps an existing mapping's value (a new mapping gets linear, enabled). outputId may be omitted for single-output modulators. expect {amount} compares the current mapping first. From a Track Controls modulator target may be any device parameter, a track's volume or pan, or a control of another of its modulators, as far as Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project; else unsupported_scope); Grid module controls and other devices' modulators are not such targets yet. Uses Bitwig's undoable modulation add; verified by mapping readback (the amount read back must equal the one asked within 1e-6 of max(1, |amount|), since a depth product may be stored rounded). Stopped transport required; never retry an unknown outcome. Exactly one of amount or depth (else invalid_params); an amount beyond modulationRange is invalid_params, and a target whose range is not a positive finite span refuses depth. Polarity is not a mapping property but a modulator parameter (an LFO bipolar switch). A pair Bitwig refuses (a modulator modulating itself) is unsupported_scope. For a Remote Controls target the page shown name is compared (another name is target_changed, an empty slot target_not_found). A missing modulator, output or control is stale/target_not_found; a renamed modulator is target_changed with current, and an amount that differs from expect is target_changed with observed {amount}. Results carry ref (the target), previousMapping and mapping. Unmaterialized contents are native_unavailable.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `amount` | number |  |  |  | Modulation depth in the target's own value units, not normalized (measured audibly on Polysynth Pitch on Bitwig 6.1.4 and 6.1.7: semitones, so 12 is an octave); negative inverts. Up to the target's modulationRange (its whole span in those units, read back on each mapping); beyond it rejects, nothing is clamped. Exactly one of amount or depth. |
| `depth` | number |  |  | ≥ -1, ≤ 1 | Modulation depth as a fraction of the target's whole span (its modulationRange), -1..1: 0.5 sweeps half of the control's range whatever its units, so 0.25 on a filter cutoff is a quarter of its range; negative inverts. The extension writes depth x modulationRange as the amount; the mapping reads back both. Exactly one of amount or depth. |
| `source` | [ModulatorRef](#modulatorref) | yes |  |  | The modulator whose output is mapped. |
| `outputId` | string |  |  | length ≤ 1024 | Source output id from modulators.list; may be omitted when the modulator has exactly one output. |
| `target` | [GridParameterRef](#gridparameterref) \| [ModulatorParameterRef](#modulatorparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [RemoteParameterRef](#remoteparameterref) \| [MixerParameterRef](#mixerparameterref) | yes |  |  | A parameter ref: of the device itself (parameters.list), of its Grid modules (grid.export) or modulators (modulators.list), one of its Remote Controls (devices.remote.get: the parameter the control drives, also one of a device inside it, such as Polymer's filter cutoff), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach. From a Track Controls modulator: a device parameter, a track's volume or pan (tracks.get) or another of its modulators' controls, anywhere Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project). |
| `expect` | [MappingExpect](#mappingexpect) |  |  |  | Compares the current mapping amount first; a different one writes nothing. |
| `transfer` | linear\|rectify_pos\|rectify_neg\|abs_linear\|inv_abs_linear\|cubic\|inv_cubic |  |  |  | linear, rectify_pos/rectify_neg (keep one half), abs_linear, inv_abs_linear, cubic, inv_cubic. Omitted keeps an existing mapping's transfer; a new mapping gets linear. |
| `enabled` | boolean |  |  |  | Omitted keeps an existing mapping's state; a new mapping is enabled. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"source": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}, "target": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef02-2345-6789-abcd-0123456789ab", "name": "AD"}, "id": "DECAY"}, "amount": 0.5}
```

```json
{"source": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}, "target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "CONTENTS/PID1a", "name": "Cutoff"}, "depth": 0.25}
```

```json
{"source": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}, "outputId": "from-modulators.list", "target": {"kind": "parameter", "owner": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef03-2345-6789-abcd-0123456789ab", "name": "Random"}, "id": "from-modulators.list"}, "amount": -0.25, "transfer": "cubic", "expect": {"amount": 0.5}}
```

### `modulators.unmap`

*writes · host call · requires `stopped` · inspect with `modulators.get`*

Remove one modulation mapping (Bitwig's undoable Clear modulation): source is a modulator ref, target the mapped parameter ref. expect {amount} compares the current mapping first. Verified by readback. Stopped transport required. A mapping that is not there is already_matched. A stale or changed source or amount is reported as for modulators.map.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | [ModulatorRef](#modulatorref) | yes |  |  | The modulator whose output is mapped. |
| `outputId` | string |  |  | length ≤ 1024 | Source output id from modulators.list; may be omitted when the modulator has exactly one output. |
| `target` | [GridParameterRef](#gridparameterref) \| [ModulatorParameterRef](#modulatorparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [RemoteParameterRef](#remoteparameterref) \| [MixerParameterRef](#mixerparameterref) | yes |  |  | A parameter ref: of the device itself (parameters.list), of its Grid modules (grid.export) or modulators (modulators.list), one of its Remote Controls (devices.remote.get: the parameter the control drives, also one of a device inside it, such as Polymer's filter cutoff), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach. From a Track Controls modulator: a device parameter, a track's volume or pan (tracks.get) or another of its modulators' controls, anywhere Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project). |
| `expect` | [MappingExpect](#mappingexpect) |  |  |  | Compares the current mapping amount first; a different one writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"source": {"kind": "modulator", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "LFO"}, "target": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef02-2345-6789-abcd-0123456789ab", "name": "AD"}, "id": "DECAY"}, "expect": {"amount": 0.5}}
```

### `launcher.list`

*read-only · host call · rows under `slots`*

List the launcher slots of one track across every scene: rows {ref (slot), clip (clip ref, only when occupied), hasContent, playing, queued, recording, recordingQueued, selected}. selected marks the slot of the UI cursor clip (null if not yet observed); notes.* calls move that selection. Scenes are read in windows of 16; if the deadline passes first the result has complete=false and next={sceneOffset}: call again with it. Does not select or move the cursor.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `sceneOffset` | integer |  |  | ≥ 0, ≤ 2147483647 | First scene to read, from a previous result's next; scenes are read 16 at a time. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `launcher.stop`

*changes state, not content · host call · inspect with `launcher.list`*

Stop launcher playback on one track, or with target "all" on every track (Bitwig's Stop Playback of All Tracks); does not delete clips or stop the transport. A stopped track renders silent until launcher.returnToArrangement. Bitwig queues a stop first; the call waits for it. Every track observed stopped: outcome applied; still queued when the observation window ends: outcome sent, observe again before dependent edits. "all" reads back the tracks of the track window (tracks[], complete=false when the project has more, then at most sent). No stop or queue observed: outcome unknown (reason not_observed); never blindly retry. With at it stops exactly on that beat (see at). Each track result carries ref and playbackState: stopped (stopped from the launcher, renders silent), queued (queued for stop), launcher (a slot of the observed scene window plays or is queued), arranger, or not_observed before the track's observers reported. The track window includes effect tracks and Master.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) \| string | yes |  | string: = "all" | A track ref from tracks.list, or "all" for every track of the project. |
| `at` | number |  |  | ≥ 0 | Beat (quarter notes) at which it takes effect. The call sends it half a step of the project's default launch quantization (transport.get defaultLaunchQuantization; use 1 or 1/2 bar) before at, launching with that quantization, so Bitwig starts or stops it exactly at at. applied only when it is seen queued, then in effect within half a step after at; sent when never seen queued; else unknown (readback_mismatch: it may have landed a step late), as when the transport stops (unsafe_state) or the position jumps back (out_of_bounds) after the send. Needs the transport playing, a quantization other than none, at on its grid (steps of bars of the current time signature from beat 0), inside the arranger loop when it is on, at least a quarter step ahead, and the wait inside timeoutMs; else nothing is sent. Calls with at in a batch are a performance plan; launch several clips on one beat with a scene. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

```json
{"target": "all"}
```

```json
{"target": "all", "at": 128}
```

### `launcher.returnToArrangement`

*changes state, not content · host call · inspect with `launcher.list`*

Return one track, or with target "all" every track, from the launcher to Arranger playback (Bitwig's Switch Playback to Arranger; immediate, no launch quantization): playing launcher clips stop and a track stopped from the launcher follows the arranger again, so export.audio renders the arranger. outcome applied when every track reads back playbackState arranger (not stopped, no launcher clip playing or queued); complete=false (launcher clips beyond the observed scene or track window) gives at most sent. Not observed: unknown (not_observed); never retry. complete=false also when a launcher clip could play in a scene outside the observed scene window. The result is as launcher.stop; complete is reported for a single track too, and here it also needs every scene observed.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) \| string | yes |  | string: = "all" | A track ref from tracks.list, or "all" for every track of the project. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": "all"}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `clips.get`

*read-only · host call*

Read exact launcher clip timing, Next Action and seed settings of one clip: loop {length}, play and loop starts, nextAction fields and seed (nonzero 32-bit int, or null for Random; omitted where the host lacks the seed binding), in the shape clips.set writes. Source-bound native model access; no cursor selection. launchQuantization, launchMode and useLoopStartAsQuantizationReference are not read back here (they need the clip selected): the per-field outcomes of clips.set are their evidence. Launcher timing (playStart, playStop, loop start) and loopEnabled are read-only; clips.set writes the loop length, and playback stop then follows it (loop start plus length). Arranger clips are read with arranger.list. Requires a supported native binding (see status). Readback is not playback or persistence proof.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}}
```

### `clips.insert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `launcher.list`*

Create a named MIDI clip in an EMPTY launcher slot (to: a slot ref from launcher.list, scene included; loop {length} sets loop length and playback stop) or on an instrument track's arranger timeline (to {track, start}, length; refused on overlap, never overwrites). Optional notes are written in the same call and must fit the length. A note is {beat, pitch, velocity 1..127, duration, channel (omitted = 0)}, the record notes.get reads, plus operators (chance, velocitySpread, releaseVelocity, repeat, recurrence, occurrence, muted) and note expressions (timbre, pressure, pan, gain, transpose; native path only), listed only when on or not default. Beats and durations are compared as Bitwig stores them (1/1048576 beat). No two notes on one channel, pitch and beat; no overlap on one channel and pitch. Every broken rule is refused at once, each with its index and a fix, and nothing is written. An expression is the value at the note's start: a write sets the point at time 0 and leaves later points, and a note that notes.set changes is written as a new note, so a multi-point expression curve drawn on it keeps only its start value (unchanged notes keep theirs). Without the native note binding an expression field is not_applied/native_unavailable before anything is selected. Launcher: the note result is noteWrite, in notes.set's shape. With the native note binding (a host status lists in supportedBitwig) the write is one Undo step (undo=one_step) and is read back natively without selecting anything (exact=true, verification=native_readback). Without it the public API writes note by note: onsets and range bounds on the 1/128-beat grid, a range inside the loop (not "all"), one onset per cell, one Undo step each (undo=per_note; per_step when a written note carries operators; none when no note is written), a write whose read the deadline cannot cover (about 0.25 s per beat) is unknown/deadline with nothing written (raise timeoutMs, up to 60000), the clip selected and read back through its note grid (exact=false, verification=api_readback). Returns the new clip's ref. A launcher create without the native binding reports undo=per_step (create, length, name, stop, then one step per note). A launcher create is applied only when the requested name, loop length and playback stop (set to loop.length) read back; it configures no Next Action. Without the native binding a create that is not observed, or does not read back as asked, writes no notes (noteWrite not_attempted); with it, one not observed or not read back reports noteWrite not_read_back. An arranger create needs a stopped transport and a settled project and is one Undo step with its notes, read back natively (one new clip at the start, length and name; every note with its operators and expressions); an unknown one refuses further arranger writes until you inspect arranger.list and ack. An unobserved create is outcome unknown (reason not_observed): inspect, then ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `to` | [SlotRef](#slotref) \| [ArrangerDestination](#arrangerdestination) | yes |  |  |  |
| `name` | string | yes |  | length ≥ 1, length ≤ 128 |  |
| `loop` | [InsertLoop](#insertloop) |  |  |  | Launcher slot only: the loop length. |
| `length` | number |  |  | ≥ 0.0078125, ≤ 65536 | Arranger position only: the clip length. |
| `notes` | [ClipNote](#clipnote)[] |  |  | items ≥ 1 | The new clip's notes, in the record notes.get reads; they must fit the length. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "loop": {"length": 4}, "name": "Sketch"}
```

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "loop": {"length": 4}, "name": "Sketch", "notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]}
```

```json
{"to": {"track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "start": 16}, "length": 16, "name": "Verse"}
```

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "loop": {"length": 1}, "name": "Hats", "notes": [{"beat": 0.5, "pitch": 42, "velocity": 80, "duration": 0.25, "chance": 0.7, "repeat": {"count": 2, "curve": 0, "velocityEnd": -0.3, "velocityCurve": 0}, "recurrence": {"length": 4, "mask": [false, false, false, true]}}]}
```

### `clips.import`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `launcher.list`*

Import a local audio or clip file into an EMPTY launcher slot (to: a slot ref). Occupied slots reject; no overwrite option. path must be absolute and normalized, without URI, shell/path expansion or control characters. The host checks file existence/readability and refuses a .mid/.midi file (unsupported_scope): Bitwig's own MIDI import adds a track per MIDI track and asks about tempo in a modal dialog. Outcome applied reports only an observed slot content transition (verification api_readback, requestedFileVerified:false), not file identity or decoded audio verification; the slot is checked empty immediately before the insertion, but the API has no atomic conditional insertion, so an external edit after that check remains a race; Bitwig reads the whole file first, so a long file needs a longer timeoutMs (the transition is awaited until the deadline). An unobserved insertion is outcome unknown and holds the slot until you inspect it and ack the hold; never retry it. Bitwig stretches an audio file as its Dashboard Stretch behavior says (Sync to Project by default: a 13.3 s crash came in as 14 beats, stretched from the tempo Bitwig detected) unless stretch picks sync, neutral or raw, as a drop with a modifier does. Where the native readback binds, the result's audio {events: [{stretchMode, beats, seconds, tempo}]} reads what the new clip's audio events became: tempo is the event's own tempo (null for a warped event, which has beat markers); beats over seconds shows the stretch. A stretch the host cannot drop natively is native_unavailable, nothing sent. to {track, start} puts the file on that track's arranger timeline at start (beats): the API has no arranger insertion point, so it is imported into the track's first empty launcher slot, copied to the timeline with clips.copy (any overlap is refused) and deleted from the slot with clips.delete; entries has one step each (three Undo steps). An arranger clip covering start on the track's main lane (arranger.list; an error there fails the call, nothing written) is refused (overlap) before anything is written; a copy refused otherwise still deletes the slot clip, so nothing is left. Otherwise the first step that does not succeed stops the rest and next names a launcher clip left behind. Needs an empty slot on the track (else limit_reached: add a scene) and what clips.copy needs: a stopped transport, recording/automation-write off and a settled project. Returns ref and clip of the arranger clip and file {name, seconds}: the name a clip made from the file gets and the audio's length (null for MIDI, or without the optional audio extra), to compare with the clip. Bitwig may rename the track after the file once the call returns, so track refs in the result can carry the old name: a later write with it is target_changed with current; re-read with tracks.list. stretch goes to the slot import, and audio is that import's readback. A .mid/.midi file is read client-side (Standard MIDI File, any type) and one of its tracks is written as notes: track names the file's track by index (needed when several hold notes; the refusal lists tracks {index, name, notes}). to a slot or {track, start}: clips.insert makes a new clip named after the MIDI track (else the file), in whole bars of the file's first time signature; to a clip ref (launcher or arranger): notes.set replaces that clip's notes (range all). Note rules: a note runs to its note-off; of notes starting together on one channel and pitch the longest stays (dropped counts the rest and zero-length notes), an earlier overlapping note ends where the next starts (shortened). Only notes are imported: controllers, pitch bend and program changes are not. tempo=true then sets the project tempo and time signature to the file's first (transport.set; later tempo changes are listed in file.tempos, not written). No other track, scene or setting changes and no dialog opens. Result: ref, file {name, track {index, name, notes, dropped, shortened}, meter, tempos} and entries (clip or notes, then tempo); an unknown step is held as its own call holds it, never retried.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `to` | [SlotRef](#slotref) \| [ArrangerDestination](#arrangerdestination) \| [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | An empty launcher slot (slot ref), {track, start}: the arranger timeline of that track at start (beats), or (MIDI file only) a clip ref: that clip's notes become the file's. |
| `path` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `stretch` | sync\|neutral\|raw |  |  |  | Audio only: how Bitwig stretches the file, as a drop with a modifier picks it. sync: Sync to Project, stretched to the project tempo from the tempo Bitwig detects in the file; neutral: Original speed [neutral], stretching on at the file's own speed; raw: Original speed [Raw], never changes speed. Omitted: the Dashboard's Audio Import Stretch behavior (Sync to Project unless changed). |
| `track` | integer |  |  | ≥ 0 | MIDI file only: the index of the file's track to import (required when several have notes). |
| `tempo` | boolean |  |  |  | MIDI file only: true also sets the project tempo and time signature to the file's first ones. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "path": "/absolute/path/audio.wav"}
```

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "path": "/absolute/path/crash.wav", "stretch": "raw"}
```

```json
{"to": {"track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "start": 8}, "path": "/absolute/path/audio.wav"}
```

```json
{"to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "path": "/absolute/path/song.mid", "track": 1, "tempo": true}
```

### `clips.set`

*writes · host call · inspect with `clips.get`*

Set the supplied fields of ONE existing clip; each fields entry has its own outcome and expect compares bare current values first (stale/target_changed with observed). Launcher clip: name, color (#rrggbb; Bitwig may store it one 8-bit step off per channel, which is applied and reports the stored color; a larger snap is unknown/readback_mismatch), loop {length} (also moves the play stop), Next Action fields (nextAction: any of Bitwig's 21 Next Action functions, e.g. play_next, play_random, return_to_arrangement, round_robin_in_block; nextActionEnabled, nextActionLinkToLoop, nextActionLoopCount, nextActionDelay (the Next Action Time when not linked to the loop); native, no selection), seed (nonzero 32-bit signed integer for a deterministic note-operator PRNG seed, or null for Random; 0 is refused; native, no selection; clips.get reads it), launchQuantization, launchMode, useLoopStartAsQuantizationReference (select the clip; options lists the host's own values) and shuffle, accent (the clip's groove: select the clip); clips.get does not report the launch and groove fields, the per-field outcomes are the evidence. Release actions and the ALT launch settings are not available. nextActionLoopCount counts loop passes while linked to the loop; Next Action times are beats. Only fields that differ from the readback are written (else already_matched); a launch field is applied only when its new value was reported and read back, else unknown (not_observed/readback_mismatch). A field the clip kind does not take is invalid_params/unsupported_scope. Arranger clip: name, length (the start stays; overlap is refused), muted (the whole clip is silent while true, notes untouched; one native Undo step, read back from the clip), seed (nonzero 32-bit signed integer for a fixed note-operator PRNG seed, or null for Random; 0 is refused; one native Undo step, read back from the clip; arranger.list reads it), and loop {start, length}, loopEnabled (arranger.list reads them), shuffle and accent (read back from the cursor clip) through the arranger cursor clip (play start and stop are not written: Bitwig's cursor-clip setters do not set them in clip time): the clip is selected alone in the arranger (read back natively) and Bitwig's arranger cursor clip must be observed on it before anything is sent (else not_applied/not_ready); afterwards the previous arranger clip selection is set back: selectionSideEffect restored or replaced, then the play position the selection moves: positionSideEffect restored or moved. Arranger writes need a stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack. Next Action, seed and launch fields need a stopped, non-recording transport. Paths run in the order next action and seed, launch, clip; the first that does not succeed stops the rest (not_applied, not_reached). An arranger set needs a settled project and a stopped transport. Result: outcome (the worst of the fields), fields {requested, observed?, outcome, reason?} per field, options (when launch fields ran) and the clip's new ref; an arranger clip is located on its lane by start and name (no clip starting there: stale/target_not_found; another name: target_changed with current). Never retry unknown.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  |  |
| `name` | string |  |  | length ≥ 1, length ≤ 128 |  |
| `color` | string |  |  | pattern `^#[0-9a-fA-F]{6}$` | "#rrggbb"; Bitwig may store it one step off per channel (applied, the stored color is reported) or snap it further (unknown/readback_mismatch). |
| `length` | number |  |  | ≥ 0.0078125, ≤ 65536 | Arranger clip only: the timeline length; the start stays. |
| `loop` | [SetLoop](#setloop) |  |  |  | Launcher clip: {length}. Arranger clip: {start?, length?}. |
| `loopEnabled` | boolean |  |  |  | Arranger clip only: loop on or off. |
| `muted` | boolean |  |  |  | Arranger clip only: mute or unmute the whole clip, as Bitwig's Mute does; arranger.list reads it. |
| `seed` | integer \| null |  |  | ≥ -2147483648, ≤ 2147483647 | Deterministic PRNG seed for note operators (Chance, Spread, Repeats): nonzero 32-bit signed integer, or null for Random (Bitwig's default; 0 is refused). Native, no selection; needs a stopped transport. |
| `shuffle` | boolean |  |  |  | The clip follows the project groove's shuffle. Selects the clip. |
| `accent` | number |  |  | ≥ 0, ≤ 1 | The clip's accent amount, normalized 0..1 as the API reports it (a new clip reads 0.5). Selects the clip. |
| `nextAction` | stop\|return_to_arrangement\|return_to_previous_clip\|play_next\|play_previous\|play_first\|play_last\|play_random\|play_other\|round_robin\|play_first_in_block\|play_last_in_block\|play_random_in_block\|play_other_in_block\|round_robin_in_block\|play_first_in_previous_block\|play_random_in_previous_block\|play_first_in_next_block\|play_random_in_next_block\|play_first_in_other_block\|play_random_in_other_block |  |  |  | Bitwig's Next Action function: stop, return_to_arrangement, return_to_previous_clip (Return to Last Clip), play_next/previous/first/last/random/other, round_robin, and the clip block ones (play_first/last/random/other_in_block, round_robin_in_block, play_first/random_in_previous/next/other_block). |
| `nextActionEnabled` | boolean |  |  |  |  |
| `nextActionLinkToLoop` | boolean |  |  |  |  |
| `nextActionLoopCount` | integer |  |  | ≥ 1, ≤ 64 |  |
| `nextActionDelay` | number |  |  | ≥ 0, ≤ 4194304 |  |
| `launchQuantization` | string |  |  | length ≥ 1, length ≤ 4096 | One of the host's own options, listed in the result's options.launchQuantization. Selects the clip. |
| `launchMode` | string |  |  | length ≥ 1, length ≤ 4096 | One of the host's own options, listed in the result's options.launchMode. Selects the clip. |
| `useLoopStartAsQuantizationReference` | boolean |  |  |  | Quantize the launch to the clip's loop start. Selects the clip. |
| `expect` | [ClipExpect](#clipexpect) |  |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "name": "Verse", "loop": {"length": 8}, "color": "#ff8800"}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "nextAction": "play_next", "nextActionEnabled": true, "nextActionLinkToLoop": true, "nextActionLoopCount": 1, "nextActionDelay": 0}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "launchQuantization": "1/4", "useLoopStartAsQuantizationReference": true}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "length": 8}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "muted": true}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "seed": 42}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "seed": null}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "shuffle": true, "accent": 0.7}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "loopEnabled": true, "loop": {"start": 0, "length": 4}}
```

### `clips.delete`

*writes · host call · requires `stopped` · inspect with `launcher.list`*

Delete one clip (launcher or arranger). Needs a stopped transport, recording/automation-write off and the clip idle (else unsafe_state); an arranger delete also needs a settled project; the result has no ref. Verified by the slot being empty (launcher) or the clip absent from the lane (arranger). An arranger delete also deletes the clip's automation clips, in the same Undo step. A clip's automation clips (the arranger automation clips inside its span on every automation lane that follows on the arranger: Global Automation Behavior Follow and the lane's When parent is edited, as Bitwig's own editing decides) go along: the result's automationClips lists each one read back (place and points), {from, to} where it landed or {from, deleted: true}, and those crossing the clip's edges, which stay, as {from, crossing: true}; [] when none follow. An unobserved delete is outcome unknown and holds that slot until you inspect it and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}}
```

### `clips.copy`

*writes · host call · requires `notRecording` · inspect with `launcher.list`*

Copy an occupied launcher clip (from) to another empty slot of the same track (to: a slot ref) or onto the same track's arranger timeline (to {track, start}; Bitwig's copy of launcher clips, any overlap is refused). Slot to slot works only within 16 scenes of the source (else unsupported_scope: copy via an empty slot within 16 scenes, or notes.get + clips.insert {notes} for MIDI clips); a taken target slot is target_exists. A copy onto the arranger is a unique copy, not an alias, as long as the clip's arrangement length. Returns the new clip's ref; nameChanged {from, to} is reported if the host renames a slot copy. Needs a stopped transport, recording/automation-write off; arranger writes also need a settled project. An unobserved copy is outcome unknown and holds that slot; never retry. An arranger clip (from: lane ref) copies onto any audio/instrument/hybrid track's timeline at to.start (a note clip needs an instrument or hybrid track, an audio clip an audio or hybrid track; any overlap is `overlap`, a wrong track kind unsupported_scope, both before anything changes), in one Undo step. Verified by native readback: one new clip at to.start with the source's length and name, and pattern identity: a copy gets its own pattern (editing it leaves the source alone); alias:true shares the source's pattern (aliasOf in the result; pattern {clips} counts the clips using the copy's pattern) and works on the source clip's own track only (another to.track is unsupported_scope before anything changes: Bitwig does not share a pattern across tracks). On its own track the copy takes the clip's automation clips along in the same Undo step (a copy of each, its own pattern, or an alias with alias:true; one that would land on another automation clip is refused as overlap before anything changes); a copy onto another track gets none and the source keeps them ({from, copied: false}). A clip's automation clips (the arranger automation clips inside its span on every automation lane that follows on the arranger: Global Automation Behavior Follow and the lane's When parent is edited, as Bitwig's own editing decides) go along: the result's automationClips lists each one read back (place and points), {from, to} where it landed or {from, deleted: true}, and those crossing the clip's edges, which stay, as {from, crossing: true}; [] when none follow. An arranger clip copies into an empty slot of its own track (to: a slot ref; another track is unsupported_scope, a taken slot target_exists, a scene the project does not have target_not_found, all before anything changes), in one Undo step, without the clipboard and selecting nothing: Bitwig's copy of arranger clips into the launcher, read back natively (the slot holds a clip of the source's name, kind and length; the copy's loop is on). An unknown copy into a slot holds that slot until you inspect launcher.list and ack the hold. A scene (from: scene ref) copies onto the arranger (to {start}): each of its clips on an audio/instrument/hybrid track lands at start on its own track's timeline, each as long as the scene's longest clip (Bitwig's rule; any overlap over that length on any track is `overlap`; an empty scene is target_not_found), one Undo step, read back natively per track (clips[] per track {ref, clip}); a held slot is unresolved; launcher automation clips under them come along as arranger automation clips on their lanes (automation.points.get lists them). A part of the arranger (from {range: {tracks, start, end}}) copies into one scene (to: scene ref): each listed track's clips in the range become one launcher clip as long as the range (several clips make one, named ""), a track with nothing in range gets none (clips[] per track {track, ref, clip}, ref/clip null for it) ; a clip crossing start or end is invalid_params (clips.split it first); every listed track's slot in that scene must be empty (target_exists), at least one track must have a clip in range and the scene must exist (else target_not_found), or nothing is written; one Undo step, read back natively; an unknown outcome holds those slots. No scene is ever added. Arranger writes select nothing (selectionSideEffect none), need a stopped transport and a settled project, and an unknown outcome refuses further arranger writes until you inspect arranger.list and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `from` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) \| [SceneRef](#sceneref) \| [ArrangerRange](#arrangerrange) | yes |  |  | A launcher clip (slot ref), an arranger clip (lane ref), a scene (scene ref: its clips onto the arranger) or {range: {tracks, start, end}} (that part of the arranger into one scene). |
| `to` | [SlotRef](#slotref) \| [ArrangerDestination](#arrangerdestination) \| [SceneRef](#sceneref) \| [TimelineStart](#timelinestart) | yes |  |  | A slot ref or {track, start} for a clip; {start} for a scene; a scene ref for a range. |
| `alias` | boolean |  |  |  | Arranger clip onto its own track's timeline only: true makes the copy an alias (same pattern; editing one edits both). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"from": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}}
```

```json
{"from": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "to": {"track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "start": 0}}
```

```json
{"from": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": {"track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "start": 80}, "alias": true}
```

```json
{"from": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}}
```

```json
{"from": {"kind": "scene", "index": 33, "name": "Drop"}, "to": {"start": 64}}
```

```json
{"from": {"range": {"tracks": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 64, "end": 72}}, "to": {"kind": "scene", "index": 33, "name": "Drop"}}
```

### `clips.move`

*writes · host call · requires `stopped` · inspect with `arranger.list`*

Move one arranger clip to to.start, on its own track or on to.track; the length is kept and an overlap with another clip is `overlap`; touching ends are allowed. Same track: one native undoable edit verified by native readback; already_matched when it is already there. Another track (a note clip needs an instrument or hybrid track, an audio clip an audio or hybrid track): in one Undo step the clip appears on to.track at to.start with its content (not the source's pattern, so an alias is not known to stay an alias) and leaves its own track, read back natively; the result's ref is the new one and previous the clip's record before the move ({ref, start, length, end, name, kind, ...}, as for a same-track move); the old ref is then target_not_found. On its own track the move takes the clip's automation clips along in the same Undo step (one that would land on another automation clip is refused as overlap before anything changes); a clip that has automation clips is not moved onto another track (unsupported_scope, nothing changes). A clip's automation clips (the arranger automation clips inside its span on every automation lane that follows on the arranger: Global Automation Behavior Follow and the lane's When parent is edited, as Bitwig's own editing decides) go along: the result's automationClips lists each one read back (place and points), {from, to} where it landed or {from, deleted: true}, and those crossing the clip's edges, which stay, as {from, crossing: true}; [] when none follow. Arranger writes select nothing (selectionSideEffect none), need a stopped transport and a settled project, and an unknown outcome refuses further arranger writes until you inspect arranger.list and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  |  |
| `to` | [ArrangerMove](#arrangermove) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": {"start": 32}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": {"track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "start": 64}}
```

### `clips.launch`

*writes · host call · requires `engine` · inspect with `clips.get`*

Launch an existing launcher clip. Can start playback and produce audio. With Global Record on (transport.set arrangerRecordEnabled) the launch is recorded into the arranger. Outcome applied means the clip was observed playing, not that audio is heard. Queued playback returns outcome sent; observe launcher.list before dependent edits. Needs an active engine; allowed while recording. With at it starts exactly on that beat (see at), read back there. Missing queue/playback observation returns outcome unknown (reason not_observed): stop the writer, never blindly retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `at` | number |  |  | ≥ 0 | Beat (quarter notes) at which it takes effect. The call sends it half a step of the project's default launch quantization (transport.get defaultLaunchQuantization; use 1 or 1/2 bar) before at, launching with that quantization, so Bitwig starts or stops it exactly at at. applied only when it is seen queued, then in effect within half a step after at; sent when never seen queued; else unknown (readback_mismatch: it may have landed a step late), as when the transport stops (unsafe_state) or the position jumps back (out_of_bounds) after the send. Needs the transport playing, a quantization other than none, at on its grid (steps of bars of the current time signature from beat 0), inside the arranger loop when it is on, at least a quarter step ahead, and the wait inside timeoutMs; else nothing is sent. Calls with at in a batch are a performance plan; launch several clips on one beat with a scene. |
| `target` | [LauncherClipRef](#launcherclipref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "at": 32}
```

### `clips.record`

*writes · host call · requires `engine` · inspect with `launcher.list`*

Start recording into one launcher slot (Bitwig's slot record button), by slot ref from launcher.list. The track must be observed armed (tracks.set arm=true), else unsafe_state with nothing sent; the slot may be empty or hold a clip (Bitwig records over it or overdubs as its own settings say). It never starts the transport: with the transport stopped the recording stays queued (sent) until transport.set playing=true starts it; launcher.stop {target: the track} cancels a queued recording. What arrives is whatever the track's input (tracks.routing.get) carries; nothing checks that sound or notes arrive. End it with launcher.stop {target: the track} or transport.set playing=false. Needs an active engine. Result: ref (the slot ref), recordingState and slot; a queued recording shows recordingQueued:true in launcher.list. Outcome applied: the slot was observed recording; sent: recording is queued (launch quantization, or a stopped transport); unknown: neither was observed, never retry blindly. Allowed while recording or automation write is on.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SlotRef](#slotref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "slot", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "scene": {"kind": "scene", "index": 33, "name": "Drop"}}}
```

### `clips.transpose`

*writes · host call · inspect with `clips.get`*

Transpose every note of every channel of one launcher clip by semitones (-48..48, nonzero; no observed loop note may leave MIDI 0..127). Selects the clip in the host UI. Reads the whole loop in one 1/32-1/16 window, so needs a loop <=32 beats with notes (else unverifiable_clip/no_notes, nothing changed). Verified by every onset cell of every channel having moved with velocity and duration kept. Never retried: an unobserved outcome is unknown and holds that slot until you inspect it and ack the hold. Arranger clip: every note of every channel moves, verified by native readback (each note moved by semitones, nothing else changed; compared {notesBefore, notesAfter}); needs notes in the clip; the clip is selected alone in the arranger (read back natively) and Bitwig's arranger cursor clip must be observed on it before anything is sent (else not_applied/not_ready); afterwards the previous arranger clip selection is set back: selectionSideEffect restored or replaced, then the play position the selection moves: positionSideEffect restored or moved. Arranger writes need a stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | A launcher clip (slot ref) or an arranger clip (lane ref). |
| `semitones` | integer | yes |  | ≥ -48, ≤ 48 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "semitones": -2}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "semitones": 12}
```

### `clips.quantize`

*writes · host call · inspect with `clips.get`*

Quantize the notes of every channel of one launcher clip: amount >0..1 morphs note starts between original (0) and the host's own quantize grid (1), a Bitwig setting not settable here. Selects the clip. Same loop limits as clips.transpose. Verified by unchanged onset count, pitches and loop length with at least one cell moved (this comparison cannot see moves within a cell). At amount 1, no visible movement is unknown/not_observed without a hold. Compare notes.get beats before and after a single edit when both reads have exact=true. A single read cannot prove movement. Below amount 1 an unobserved outcome holds the slot. Never retry an unknown edit. Arranger clip: verified by native readback (same notes by channel, pitch, velocity and duration, at least one start moved); amount 1 with nothing moved is unknown/not_observed without a hold (compared {notesBefore, notesAfter}); the clip is selected alone in the arranger (read back natively) and Bitwig's arranger cursor clip must be observed on it before anything is sent (else not_applied/not_ready); afterwards the previous arranger clip selection is set back: selectionSideEffect restored or replaced, then the play position the selection moves: positionSideEffect restored or moved. Arranger writes need a stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack. Arranger audio clip: Bitwig's Quantize Audio without its dialog, in one Undo step: beat markers on the clip's transients move toward grid (default 1/16) by amount, detected with sensitivity (default 1); the other Quantize Audio settings are Bitwig's defaults. The project's Quantize Audio settings are used for the call and put back right after it, also when the call fails (settingsSideEffect restored, changed with settingsChanged naming the properties, or unknown). Selects nothing and leaves the arranger selection as it is. Verified by the clip's beat markers read back natively once Bitwig has computed them (compared: markersBefore, markersAfter); nothing changed is unknown/not_observed without a hold at any amount (probably already quantized to this grid); markers Bitwig has not finished by the deadline hold arranger writes. grid and sensitivity take an audio clip (a note clip is unsupported_scope); launcher audio clips are not supported.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | A launcher clip (slot ref) or an arranger clip (lane ref). |
| `amount` | number | yes |  | > 0, ≤ 1 |  |
| `grid` | 1/2\|1/4\|1/8\|1/16\|1/32 |  |  |  | Arranger audio clips: the grid transients move toward; default Bitwig's own (1/16). |
| `sensitivity` | number |  |  | ≥ 0, ≤ 1 | Arranger audio clips: 0..1, higher finds more transients; default Bitwig's own (1). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "amount": 0.5}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "amount": 1}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "amount": 1, "grid": "1/8", "sensitivity": 0.5}
```

### `clips.transform`

*writes · host call · inspect with `clips.get`*

Apply op to each clip of targets in order (1..1024 clips, all launcher or all arranger). doubleContent doubles the loop and repeats the content (launcher clips; selects the clip; verified by the loop length doubled and the first half unchanged). The other ops are Bitwig commands: note clips take reverse, reversePattern, legato, quantizeToKey, makeUnique, mergeDuplicatePatterns; audio clips take reverse, makeUnique, mergeDuplicatePatterns, normalize, autoFade, resetFades. Verified by the clip's notes changed (native readback, compared counts) for note-clip reverse, reversePattern, legato and quantizeToKey; audio-clip reverse by every audio event's sample start and end read back swapped (compared {events}); normalize by the audio events' gain read back changed (gainDb {before, after}: every gain point of every event; 0 dB is unity), and when it reads back unchanged (already normalized, or Bitwig did not run it: nothing else tells them apart) the entry is sent; launcher makeUnique by the clip's pattern read back as its own (pattern {clips: 1}), already_matched with nothing selected or sent when it is not shared. autoFade, resetFades and mergeDuplicatePatterns are sent (not read back). reverse and normalize on an audio clip without audio events are not_applied/unsupported_scope with nothing sent; reverse on an arranger note clip without notes is not_applied/no_notes. A clip of a kind the op does not take is not_applied/unsupported_scope. Arranger clips take legato, quantizeToKey (as Bitwig commands), and makeUnique and reverse as native calls on the clip, nothing selected or focused, one Undo step each: makeUnique is verified by the clip's pattern changing and no longer being shared (pattern {clips} in the result; a clip whose pattern is not shared is already_matched); reverse takes note and audio clips, mirrors only the clip's content (not automation over it) and is verified by the notes reading back mirrored in the clip's loop or play range, or every audio event's sample range swapped. Bitwig's own command runs on the clip it selects. Keyboard focus is moved to the Clip Launcher and read back before anything is selected: a launcher that is not shown (or a dialog holding focus) is not_applied/not_ready with nothing selected or sent; show the Clip Launcher in the Arrange view. Then the clip is selected and the command sent; afterwards the previous focus and launcher cursor clip are put back: focusSideEffect restored or launcher, selectionSideEffect restored or replaced, about the launcher cursor clip only: a previous multi-clip selection is replaced by the cursor clip alone. Bitwig versions status lists in supportedBitwig only. Each command is one Bitwig Undo step. An arranger note clip target runs the same way under arranger focus (arranger audio clips are refused: Bitwig ran the command on the previously selected clip): focus moves to the arranger timeline (focusSideEffect restored or arranger), the clip is selected alone in the arranger's clip selection and read back, and the previous arranger clip selection is set back afterwards (selectionSideEffect restored or replaced), then the play position the selection moves (positionSideEffect restored or moved). While the arranger holds a time selection, only the first arranger command is taken; the next is not_applied/not_ready until a clip click clears it. Arranger writes need a stopped transport and a settled project. setProjectTempo takes one audio clip, launcher or arranger, and sets the project tempo to the clip's tempo (Bitwig's Set Project Tempo, the clip's own BPM, which Set Event Tempo does not change), without a selection or focus; one Undo step, verified by the transport tempo reading back (api_readback, tempo {from, to}); a clip without a tempo of its own (copied from an arranger range) is not_applied/unsupported_scope; already_matched only when the project already has exactly that tempo, stopped and without tempo automation; unobserved, it is unknown with nothing held: inspect transport.get, never retry. Set Project Tempo temporarily overrides tempo automation, as in Bitwig (the result's note says so). Every target is checked before any is written; one stale target refuses the whole batch (entries). Then it writes in order and stops at the first entry that is not applied, already_matched or sent (later entries not_applied, not_reached); a batch whose deadline passes between entries returns the entries done so far and the rest not_reached. Result {outcome, entries:[...]}, one entry per target; an entry that ran carries op, ref and, for Bitwig commands, actions (the action ids invoked); an entry not reached holds only outcome not_applied and reason not_reached. An unobserved verified op is unknown and holds the slot; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `targets` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref)[] | yes |  | items ≥ 1, items ≤ 1024 |  |
| `op` | doubleContent\|setProjectTempo\|reverse\|reversePattern\|legato\|quantizeToKey\|makeUnique\|mergeDuplicatePatterns\|normalize\|autoFade\|resetFades | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}], "op": "doubleContent"}
```

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}], "op": "reverse"}
```

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}], "op": "legato"}
```

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}], "op": "makeUnique"}
```

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}], "op": "setProjectTempo"}
```

### `clips.duplicate`

*writes · host call · inspect with `launcher.list`*

Duplicate one launcher clip in place with Bitwig's Duplicate (alias:true: Duplicate as Alias); Bitwig puts the copy in a slot below. Verified by a clip of the same name appearing in an empty slot of the track's 16-scene window (created lists the new refs) and by its pattern, read back natively: an alias uses the source clip's pattern (aliasOf names the source), a plain copy a pattern of its own; pattern {clips} counts the clips that use the copy's pattern. A copy whose pattern is not as asked is unknown/readback_mismatch. Bitwig does nothing when the slot below is occupied, so that is refused (target_exists), as is a clip in the window's last row (outside_window). Bitwig's own command runs on the clip it selects. Keyboard focus is moved to the Clip Launcher and read back before anything is selected: a launcher that is not shown (or a dialog holding focus) is not_applied/not_ready with nothing selected or sent; show the Clip Launcher in the Arrange view. Then the clip is selected and the command sent; afterwards the previous focus and launcher cursor clip are put back: focusSideEffect restored or launcher, selectionSideEffect restored or replaced, about the launcher cursor clip only: a previous multi-clip selection is replaced by the cursor clip alone. Bitwig versions status lists in supportedBitwig only. Each command is one Bitwig Undo step. An unobserved duplicate is unknown and holds the slot; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) | yes |  |  |  |
| `alias` | boolean |  |  |  | true: the copy is an alias of the clip (Bitwig's Duplicate as Alias). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "alias": true}
```

### `clips.slice`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `tracks.list`*

Slice one audio clip into a new instrument track, as Bitwig's Slice to Drum Machine / Slice to Multisample do without their dialog. to:drumMachine makes a Drum Machine with a pad (Slice N, holding a Sampler) per slice; to:multisample a Sampler holding the slices; both add a note clip, one note per slice from C1 (36) in slice order, that replays the clip: in the clip's scene for a launcher clip, at the clip's start for an arranger clip. The track is added after the last main track. No selection, focus or dialog settings are used; the slices cut the clip's audio as recorded (Bitwig's slice-unwarped mode) on its beats. Verified by the new track, named by its id, and its note clip read back natively: track and clip are their refs (the note clip has an empty name), slices the note clip's note count. One Bitwig Undo step. Arranger clips need a stopped transport. Refused before anything is sent: the project not ready, recording or automation write on, a full track window (outside_window). Bitwig versions in status supportedBitwig only. to:slicedSampler makes the track with a Sampler holding the clip's audio, sliced as Bitwig's Slice to sliced Sampler slices it (Divisions 8, keys from C1) or in the Sampler slicing mode asked for: by onset is its Onsets mode (sensitivity), by bar or 1/2 .. 1/32 its Beats mode at that length (bar: a whole note) on the sample's own detected tempo, divisions its Divisions mode (1..64 equal slices); no maxSlices. With it comes the note clip, one note per slice on its key at the slice's start, at velocity 127, without Bitwig's bounce; device is the Sampler's ref, slicing its slicing settings (as devices.sampler.get reads them) and slices its slice count, read back with the note clip's notes; applied only when the note clip holds that many notes and, if slicing settings were asked for, they read back as asked (default slicing is not read back and the result has no slicing), else unknown/readback_mismatch with the slot (launcher) or arranger writes (arranger) held (inspect devices.sampler.get and notes.get). It makes two Undo steps: the track with its sliced Sampler, then the note clip, planned once the slice count stands still (Bitwig analyses a fresh file for a few seconds); slices that do not settle by the deadline leave the track without a note clip, unknown/not_observed. Slices on keys above 127 (from the 93rd) get no note; slices counts the notes. Change the slicing later with devices.sampler.slicing.set. It takes a clip with one audio event (several are refused, unsupported_scope); in a warped event each slice's note starts where its beat markers put that second of the audio, and the Sampler plays the slice at the sample's own speed. drumMachine, multisample and slicedSampler are track factories: while one or another track creation runs, tracks.insert, tracks.group, tracks.duplicate and these slices are refused (busy); while one is unattributed, refused (unresolved). An unobserved one is unknown and holds the slot (arranger: arranger writes) and the track factories: inspect tracks.list; never retry. to:inPlace (arranger clips only) is Bitwig's Slice in Place without its dialog, an arranger write and not a track factory: the clip is cut into clips on its own lane, by onset or on the arranger's grid lines (a cut falls on the line, not a step from the clip's start), with no slice limit; no new track and no dialog settings. A note grid with no line strictly inside the clip is refused (invalid_params) before anything is sent. Verified by reading the lane back: the clips that now cover the clip's span end to end, as clips ({ref, start, length} in time order) and slices (their count). Onset slices can be very short, such as a sliver of a few thousandths of a beat when the first transient lies just after the clip's start: check each length. One Bitwig Undo step. Nothing cut (no onset found, or no bar line inside) is unknown/not_observed without a hold and adds no Undo step. Bitwig empties the arranger clip selection as it slices; the user's selection and play position are put back afterwards (selectionSideEffect, positionSideEffect). An unread slice in place is unknown and holds arranger writes: inspect arranger.list (the method's inspect field names tracks.list, which cannot vary by to).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | An audio clip: launcher (slot ref) or arranger (lane ref); inPlace: arranger. |
| `to` | drumMachine\|multisample\|slicedSampler\|inPlace | yes |  |  |  |
| `by` | onset\|bar\|1/2\|1/4\|1/8\|1/16\|1/32 |  |  |  | Cut at transients (onset) or on a grid (bar, 1/2 .. 1/32); drumMachine/multisample/inPlace default 1/8. slicedSampler: the Sampler's Onsets mode, or Beats of that length (bar: a whole note) on the sample's own detected tempo; default Divisions 8. |
| `sensitivity` | number |  |  | ≥ 0, ≤ 1 | With by onset: 0..1, higher finds more transients; default 1. |
| `maxSlices` | integer |  |  | ≥ 1, ≤ 128 | drumMachine/multisample: keep the first slices only; default 128. |
| `divisions` | integer |  |  | ≥ 1, ≤ 64 | slicedSampler only: the Sampler's Divisions mode, this many equal slices. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "to": "drumMachine"}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": "drumMachine", "by": "onset", "sensitivity": 0.5}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "to": "multisample", "by": "1/4", "maxSlices": 4}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "to": "slicedSampler"}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "to": "inPlace", "by": "1/4"}
```

### `clips.stretch`

*writes · host call · inspect with `clips.get`*

Set one audio clip's tempo. A tempo in BPM is Bitwig's Set Event Tempo on a launcher or arranger clip, without the dialog, a selection or focus: every audio event of the clip plays at that fixed tempo; keepEnd true (the default, as in Bitwig) keeps each event's audio end, so its length in beats changes, false keeps its length as far as its audio reaches. One Undo step; verified by native readback of each event's tempo (eventTempo before and after; float, within 0.01): a warped event (beat markers, as an imported or bounced clip has) has no one tempo before (null) and must play at the fixed tempo after. eventLength gives each event's length in beats before and after. Non-finite readings appear as null. A changed event count or any missing tempo or length after the write leaves the outcome unknown (readback_mismatch). A clip that is not audio or has no audio events is not_applied/unsupported_scope; a launcher clip is held and arranger writes are refused while an unobserved result is unknown; never retry. On arranger clips it needs a stopped transport. detected (Bitwig's Detect Event Tempo) and project (Set Event to current Project Tempo) are launcher clip commands with outcome sent: nothing to read back; listen or capture to check. Bitwig's own command runs on the clip it selects. Keyboard focus is moved to the Clip Launcher and read back before anything is selected: a launcher that is not shown (or a dialog holding focus) is not_applied/not_ready with nothing selected or sent; show the Clip Launcher in the Arrange view. Then the clip is selected and the command sent; afterwards the previous focus and launcher cursor clip are put back: focusSideEffect restored or launcher, selectionSideEffect restored or replaced, about the launcher cursor clip only: a previous multi-clip selection is replaced by the cursor clip alone. Bitwig versions status lists in supportedBitwig only. Each command is one Bitwig Undo step.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | An audio clip; tempo detected or project: launcher (slot ref), a BPM: launcher or arranger. |
| `tempo` | detected\|project \| number | yes |  | number: ≥ 20, ≤ 9999 | detected, project, or a fixed tempo in BPM (20..9999). |
| `keepEnd` | boolean |  |  |  | With a BPM: true (Bitwig's default) keeps each event's audio end, so its length in beats changes; false keeps its length in beats as far as its audio reaches. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "tempo": 140}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "tempo": 90, "keepEnd": false}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "tempo": "detected"}
```

### `clips.fades.set`

*writes · host call · requires `stopped` · inspect with `arranger.list`*

Set one arranger audio clip's clip-level fade in and fade out, as the arranger clip Inspector's Fade section does (https://www.bitwig.com/userguide/latest/the_inspector_panel_on_arranger_clips#fade_section), without a selection or focus: length in beats (0: no fade), shape (slope or sCurve) and level (the linear gain at the fade's midpoint; the Inspector shows it in dB). Omitted fields are kept. Fade in plus fade out may not exceed the clip's length, kept fades included (Bitwig would shorten them): out_of_bounds, nothing sent. Level defaults to 1; lengths are compared on Bitwig's 1/1048576-beat grid. One Undo step; verified by native readback of both fades, fades:{before, after}, and clipLength; fades already as requested are already_matched with nothing written. A clip that is not audio is not_applied/unsupported_scope. Launcher clips are not taken: Bitwig does not play clip fades on them. Fades that do not read back are unknown and hold arranger writes; inspect arranger.list and ack, never retry. Needs a stopped transport.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ArrangerClipRef](#arrangerclipref) | yes |  |  | An arranger audio clip (lane ref). |
| `in` | [Fade](#fade) |  |  |  | The fade in; omitted fields are kept. |
| `out` | [Fade](#fade) |  |  |  | The fade out; omitted fields are kept. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "in": {"length": 0.25}, "out": {"length": 1, "shape": "sCurve"}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "out": {"length": 0}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "in": {"level": 0.5}}
```

### `clips.consolidate`

*writes · host call · requires `stopped` · inspect with `arranger.list`*

Consolidate arranger clips of one track into one clip, Bitwig's Consolidate (User Guide, Clip Functions: 'merges all selected clips (on a track by track basis) into single, contiguous clips'; Ctrl+J), without a selection or focus: the new clip spans the first target's start to the last target's end and holds their notes or audio as they play; gaps stay silent, and any other clip inside that span is consolidated into it too (listed in replaced). One Undo step. Verified by reading the lane back: exactly one new clip over that span and every target gone; clip (and ref) is the new clip {ref, start, length}, replaced the clips it took the place of. Bitwig selects the new clip; the user's arranger clip selection and the play position are put back afterwards (selectionSideEffect, positionSideEffect). Note and audio clips. Like Bitwig's own Consolidate (User Guide, Operator Functions) it prints note operators into fixed notes: a clip with a fixed Seed (a recorded one) has its Chance and Spread printed, Recurrence and Occurrence results are flattened, Repeats are kept; for note clips baked lists the operator keys (chance, velocitySpread, recurrence, occurrence, ...) the replaced notes carried and no note of the new clip does, with a warning when it is not empty (notes.set the source notes back to keep them). baked is a lower bound: an operator some notes of the new clip keep is not listed even when other notes lost it; compare notes.get of the new clip with the source notes to see each note. A result that does not read back is unknown and holds arranger writes: inspect arranger.list and ack, never retry. Needs a stopped transport.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `targets` | [ArrangerClipRef](#arrangerclipref)[] | yes |  | items ≥ 2, items ≤ 1024 | Distinct arranger clips (lane refs) of one track. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"targets": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 72, "name": "Hook"}]}
```

### `clips.pitch`

*writes · host call · inspect with `clips.get`*

Shift the pitch of one audio clip, launcher or arranger, by semitones plus cents (relative, not idempotent): every point of every audio event's Pitch expression moves by the shift, as Bitwig's Transpose functions move it (User Guide, Audio Event Functions), here also by cents; an event without a Pitch point gets one at 0 first. No selection or focus; one Undo step. Verified by native readback of every point (events: per event its stretchMode, audible and pitch {before, after} in semitones). Bitwig keeps pitch within -96..96 semitones: a shift that would take a point outside is out_of_bounds, nothing sent. Pitch is heard only in stretch modes that play it: raw and repitch store it but do not play it (User Guide, Inspecting Audio Clips): such an event has audible false and the result's note says so; the result's shift is the applied shift. A clip that is not audio or has no audio events is not_applied/unsupported_scope. A shift that does not read back, or a failure after some events were shifted (they stay shifted until Undo), is unknown and holds the launcher slot or arranger writes; inspect and ack, never retry. Note clips: clips.transpose.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | An audio clip: launcher (slot ref) or arranger (lane ref). |
| `semitones` | integer |  |  | ≥ -48, ≤ 48 | Whole semitones to add. |
| `cents` | integer |  |  | ≥ -99, ≤ 99 | Cents to add, with semitones or alone. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "semitones": -12}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "semitones": 3, "cents": -20}
```

### `clips.gain`

*writes · host call · inspect with `clips.get`*

Change one audio clip's gain by deltaDb (whole dB, nonzero, relative, not idempotent), launcher or arranger. Verified by native readback of every audio event's gain curve: each point moved by deltaDb, Bitwig's clip gain clamped at +18.06 dB (gainDb {before, after}: every point of every event, 0 dB is unity). A gain that reads back otherwise is unknown/readback_mismatch, one that does not change unknown/not_observed; both hold the slot (arranger: arranger writes). A gain the clamp or silence leaves as it is is already_matched with nothing selected or sent; a clip without audio events is not_applied/unsupported_scope. An arranger clip gets the gain change Bitwig's Gain commands make on each event, by the whole deltaDb in one Undo step, with no selection or focus. A launcher clip is composed of Bitwig's Gain +6dB/+1dB (or -6dB/-1dB) commands, listed in actions. Bitwig's own command runs on the clip it selects. Keyboard focus is moved to the Clip Launcher and read back before anything is selected: a launcher that is not shown (or a dialog holding focus) is not_applied/not_ready with nothing selected or sent; show the Clip Launcher in the Arrange view. Then the clip is selected and the command sent; afterwards the previous focus and launcher cursor clip are put back: focusSideEffect restored or launcher, selectionSideEffect restored or replaced, about the launcher cursor clip only: a previous multi-clip selection is replaced by the cursor clip alone. Bitwig versions status lists in supportedBitwig only. Each command is one Bitwig Undo step.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | A launcher clip (slot ref) or an arranger clip (lane ref). |
| `deltaDb` | integer | yes |  | ≥ -24, ≤ 24 | Whole dB, nonzero; relative to the current gain. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "deltaDb": 6}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "deltaDb": 12}
```

### `clips.split`

*writes · host call · requires `stopped` · inspect with `arranger.list`*

Split one arranger clip at each beat of at (arranger time, increasing, each strictly inside the clip): Bitwig's Split on the arranger time selection, set to each point on the clip's lane in turn; no focus moves. All cuts are one Undo step (not verified as one: undoGroupingVerified false). A point outside the clip or not increasing is invalid_params with nothing sent. Verified by native readback: the lane holds one more clip per point, starting at each point, and created lists the refs of the clips from the first point on (the clip keeps its ref). The arranger time selection and clip selection are set back afterwards (selectionSideEffect restored or replaced), then the play position the split moves (positionSideEffect restored or moved). Needs a stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [ArrangerClipRef](#arrangerclipref) | yes |  |  |  |
| `at` | number[] | yes |  | items ≥ 1, items ≤ 1024, each ≥ 0, each ≤ 4194304 | Arranger beats, increasing, each strictly inside the clip. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "at": [68]}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "at": [72, 80]}
```

### `notes.get`

*changes state, not content · host call · rows under `notes` · views `format=grid` · inspect with `clips.get`*

Read the notes of one clip: every note of every channel, in the record notes.set and clips.insert take, sorted by beat then pitch; channel is omitted when 0. range ({start, end, pitches?}) only limits the output. Operators and expressions appear only when on or not default. Result: ref, loop, count (notes in the range), complete (false when the response cap cut the list: at most 131072 notes, and note JSON of at most 16 MiB less 64 KiB, which notes with many operators reach first; read the rest by range; on the public path also past the loop end or out of time, with incompleteReason), exact and notes. exact=true: read natively (Bitwig versions in status supportedBitwig), no selection, onsets exact. exact=false: the public note grid, read on the 1/128-beat write grid (onsetResolution 0.0078125), one onset per cell, the clip selected (a failure after that is unknown); expressions are not read (unreadFields). format=grid returns the same notes as a read-only pitch x step text view with off-grid onsets listed exactly; it is never input: write with notes.set. Arranger clip (lane ref): read and written natively in the same record and range rule, nothing selected; Bitwig versions in status supportedBitwig only (else not_applied/native_unavailable).  voice (top|bottom) keeps only that note of each chord (onsets within chordTolerance beats, default 0.125), still in the record notes.set takes: read, change a field, write back, and only those notes change. A pitch tie keeps every tied note; the result adds voice {voice, chordTolerance, chords, ties [{pitch, beats}]}, and count is the notes kept.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | A launcher clip (slot ref) or an arranger clip (lane ref). |
| `range` | [NoteRange](#noterange) \| string |  |  |  | Limits the notes returned; default the whole clip. "all" (the whole clip, outside the loop too) or {start, end, pitches?}: notes whose onset lies in [start, end) and whose pitch lies in pitches [low, high] (default all). |
| `voice` | top\|bottom |  |  |  | Only the highest or lowest note of each chord (a chord: onsets within chordTolerance), in the record notes.set takes. A single note is its own top and bottom. Pitch ties are all kept and listed in voice.ties. |
| `chordTolerance` | number |  |  | > 0, ≤ 4194304 | Needs voice. Beats within which onsets form one chord; default 0.125 (a 32nd). |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "range": {"start": 0, "end": 4, "pitches": [36, 42]}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "voice": "top"}
```

### `notes.set`

*writes · host call · inspect with `clips.get`*

Write the notes of one clip. Without range: each listed note is written in place (identity: channel, pitch, beat; inserted when absent, given fields updated when present) and nothing is removed. With range ("all" or {start, end, pitches?}): the notes whose onset lies in it become exactly the listed ones (notes:[] clears it); every listed note must lie in it. The recipe for removing or moving notes: notes.get the range, edit the list, notes.set the same range. null turns an operator off (an expression back to neutral). An omitted operator or expression keeps the note's value without range; with range a listed note is the whole note (unnamed operators off, expressions neutral; omitted velocity and duration still kept; so writing back what notes.get read restores the range, but a list read with a field projection resets what it dropped). A new note needs velocity and duration; a listed note may not overlap a note left in place, and every written note must end within the clip loop. update (with range, no notes) instead patches the notes already in the range: {velocity, velocityScale, velocityAdd, pitchShift, operators and expressions as a note record}; summary.matched counts them. Native path only (else native_unavailable); a pitchShift beyond 0..127, onto a note outside the range or into overlap with a note that stays, or two range notes landing on one channel, pitch and beat, is invalid_params and refuses the whole update; a range matching nothing, or an update that changes nothing, is already_matched. A write changes the clip's stored notes, so every loop or alias clip sharing that content changes with it. A note is {beat, pitch, velocity 1..127, duration, channel (omitted = 0)}, the record notes.get reads, plus operators (chance, velocitySpread, releaseVelocity, repeat, recurrence, occurrence, muted) and note expressions (timbre, pressure, pan, gain, transpose; native path only), listed only when on or not default. Beats and durations are compared as Bitwig stores them (1/1048576 beat). No two notes on one channel, pitch and beat; no overlap on one channel and pitch. Every broken rule is refused at once, each with its index and a fix, and nothing is written. An expression is the value at the note's start: a write sets the point at time 0 and leaves later points, and a note that notes.set changes is written as a new note, so a multi-point expression curve drawn on it keeps only its start value (unchanged notes keep theirs). Without the native note binding an expression field is not_applied/native_unavailable before anything is selected. With the native note binding (a host status lists in supportedBitwig) the write is one Undo step (undo=one_step) and is read back natively without selecting anything (exact=true, verification=native_readback). Without it the public API writes note by note: onsets and range bounds on the 1/128-beat grid, a range inside the loop (not "all"), one onset per cell, one Undo step each (undo=per_note; per_step when a written note carries operators; none when no note is written), a write whose read the deadline cannot cover (about 0.25 s per beat) is unknown/deadline with nothing written (raise timeoutMs, up to 60000), the clip selected and read back through its note grid (exact=false, verification=api_readback). Result: outcome (already_matched when nothing differs, so a replay converges), summary {inserted, updated, removed, unchanged; unchanged counts listed notes that already matched}, undo (none when nothing differs), exact, count (notes in the clip after the write, native). A native readback that differs from the plan is unknown/readback_mismatch with mismatch {missing, unexpected} (at most 16 notes each). Never retry unknown: notes.get first. Arranger clip (lane ref): read and written natively in the same record and range rule, nothing selected; Bitwig versions in status supportedBitwig only (else not_applied/native_unavailable). An arranger write needs a stopped transport and a settled project; an unknown one refuses further arranger writes until you inspect arranger.list and ack.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) | yes |  |  | A launcher clip (slot ref) or an arranger clip (lane ref). |
| `notes` | [NotePatch](#notepatch)[] |  |  |  | Without range: written in place (inserted or updated), nothing removed. With range: the notes of the range become exactly these. |
| `range` | [NoteRange](#noterange) \| string |  |  |  | "all" (the whole clip, outside the loop too) or {start, end, pitches?}: notes whose onset lies in [start, end) and whose pitch lies in pitches [low, high] (default all). |
| `update` | [NoteUpdate](#noteupdate) |  |  |  | Needs range, no notes. Applies these fields to every existing note of the range in one write; the range's other notes and the matched notes' other fields stay. Result summary.matched counts them. |
| `timeoutMs` | integer |  | `30000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "range": {"start": 0, "end": 4, "pitches": [42, 42]}, "notes": [{"beat": 0, "pitch": 42, "velocity": 90, "duration": 1}]}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "range": "all", "notes": []}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "range": "all", "notes": [{"beat": 0, "pitch": 60, "velocity": 90, "duration": 1}]}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}, "range": {"start": 8, "end": 16}, "update": {"velocityScale": 0.7, "pitchShift": -12}}
```

```json
{"target": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 33, "name": "Drop"}}, "name": "Hook"}, "notes": [{"beat": 0.5, "pitch": 42, "chance": 0.7, "velocitySpread": 0.2}, {"beat": 3.5, "pitch": 38, "repeat": {"count": 3}, "recurrence": {"length": 4, "mask": [false, false, false, true]}}]}
```

### `scenes.list`

*read-only · host call · rows under `scenes`*

List every scene of the launcher: rows {ref, clipCount (occupied slots on the observed tracks)}. An unnamed scene has name null in its ref, so it has no rename protection: name scenes you address repeatedly. Scenes are read in windows; if the deadline passes first the result has complete=false and next={sceneOffset}: call again with it. Does not select or move the cursor. Every tool that acts on an existing scene addresses it by its ref {kind scene, index, name}; scenes.list and scenes.insert take none. The name is compared on every call, so a rename since the read is stale/target_changed with current. Bitwig labels an unnamed scene by position, which shifts on insert or delete, so verification then relies on the count and on named neighbours. A write to an existing scene while another operation holds the scene window at a different position, or exclusively, is busy with nothing changed; operations at the same position can share the window, and scenes.insert does not need it.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sceneOffset` | integer |  |  | ≥ 0, ≤ 2147483647 | First scene to read, from a previous result's next; scenes are read 16 at a time. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `scenes.insert`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `scenes.list`*

Append empty scene(s) at the END of the scene list (count 1..128, default 1), so existing clip slots never move (unlike actions.invoke "Create Scene", which inserts after the selection). Returns ref of the first new scene and refs of all of them; placement is per API documentation, only the count is read back. Unobserved count is outcome unknown: inspect scenes.list, never blindly repeat. Appending can move the UI clip/scene selection: re-read context.get afterwards.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `count` | integer |  |  | ≥ 1, ≤ 128 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

```json
{"count": 40}
```

### `scenes.set`

*writes · host call · inspect with `scenes.list`*

Rename one scene. Verified by the name observer after the write: outcome applied, already_matched when unchanged; the result's ref carries the new name. An unobserved write is outcome unknown (reason not_observed): re-read scenes.list, never blindly repeat.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SceneRef](#sceneref) | yes |  |  |  |
| `name` | string | yes |  | length ≥ 1, length ≤ 128 |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "scene", "index": 33, "name": "Drop"}, "name": "Intro"}
```

### `scenes.launch`

*writes · host call · requires `engine` · inspect with `scenes.list`*

Launch one scene (every clip in its row). Playback can produce audio: needs the audio engine active. With Global Record on (transport.set arrangerRecordEnabled) the launch is recorded into the arranger. Outcome applied when every occupied slot of the scene is observed playing; sent when the clips are only queued or the scene has no clips (nothing to observe); unknown (reason not_observed) when neither playing nor queued was observed. Quantization applies as in the GUI; with at it starts exactly on that beat (see at), read back there.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `at` | number |  |  | ≥ 0 | Beat (quarter notes) at which it takes effect. The call sends it half a step of the project's default launch quantization (transport.get defaultLaunchQuantization; use 1 or 1/2 bar) before at, launching with that quantization, so Bitwig starts or stops it exactly at at. applied only when it is seen queued, then in effect within half a step after at; sent when never seen queued; else unknown (readback_mismatch: it may have landed a step late), as when the transport stops (unsafe_state) or the position jumps back (out_of_bounds) after the send. Needs the transport playing, a quantization other than none, at on its grid (steps of bars of the current time signature from beat 0), inside the arranger loop when it is on, at least a quarter step ahead, and the wait inside timeoutMs; else nothing is sent. Calls with at in a batch are a performance plan; launch several clips on one beat with a scene. |
| `target` | [SceneRef](#sceneref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 60000 |  |

```json
{"target": {"kind": "scene", "index": 33, "name": "Drop"}}
```

```json
{"target": {"kind": "scene", "index": 33, "name": "Drop"}, "at": 64}
```

### `scenes.duplicate`

*writes · host call · requires `projectReady`, `notRecording` · inspect with `scenes.list`*

Duplicate one scene with its clips; the copy goes directly after the source (Bitwig's Duplicate) and its ref is returned. Verified by the scene count and the neighbouring names inside the scene window: outcome applied; otherwise unknown (reason not_observed): inspect scenes.list, never blindly repeat. Needs a settled project and no pending launcher operation (busy/unresolved while a launcher cursor operation is pending or a launcher mutation is unresolved, because it shifts the slot rows holds are keyed on: inspect and ack the hold). The result carries sceneCountBefore.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SceneRef](#sceneref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "scene", "index": 33, "name": "Drop"}}
```

### `scenes.delete`

*writes · host call · requires `projectReady`, `stopped` · inspect with `scenes.list`*

Delete one scene AND the clips in its row (Bitwig's Delete; clipsDeleted in the result says how many). Needs a stopped transport, recording/automation off, none of the scene's clips playing, queued or recording (else unsafe_state), and at least two scenes (else limit_reached); busy/unresolved while a launcher cursor operation is pending or a launcher mutation is unresolved. Later scenes shift up, so refs of them change. Verified by the count and the remaining names inside the scene window: outcome applied; otherwise unknown (reason not_observed): inspect scenes.list, never blindly repeat.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [SceneRef](#sceneref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "scene", "index": 33, "name": "Drop"}}
```

### `arranger.selection.get`

*read-only · host call*

Read the arranger clip selection and time selection, including what the user selected with the mouse: clips (each as arranger.list reads it, with its ref) and time ({tracks, start, end}, or null when no lane has one; lanesElsewhere counts time-selected lanes that are not main clip lanes, such as automation or take lanes); selectedElsewhere counts selected clips outside the main lanes. Read natively. This is the arranger editor's model selection over the main clip lanes of the window's audio/instrument/hybrid tracks. Bitwig's selection-based commands (menu functions, shortcuts, actions.invoke) run on the selection of the panel that has keyboard focus and do not use it, and the Inspector need not show it (6.1.10 native probe). Selection is not part of the project or its Undo history. The launcher is not covered: its public API selects one slot at a time and its selection is not read.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

### `arranger.selection.set`

*changes state, not content · host call · inspect with `arranger.selection.get`*

Set the arranger clip selection (clips, replacing it; the time selection is emptied first, because Bitwig does not take a clip selection under a time selection) or the time selection (time {tracks, start, end}; Bitwig then empties the clip selection), then read both back as arranger.selection.get does: applied when the set selection reads back, else unknown/readback_mismatch with nothing held; inspect with arranger.selection.get. Do not combine it with a selection-based Bitwig command or actions.invoke: they act on the focused panel's selection, not this one. To edit clips use the selection-free methods (clips.transform, clips.pitch, clips.consolidate, clips.split, ...), which take refs. This is the arranger editor's model selection over the main clip lanes of the window's audio/instrument/hybrid tracks. Bitwig's selection-based commands (menu functions, shortcuts, actions.invoke) run on the selection of the panel that has keyboard focus and do not use it, and the Inspector need not show it (6.1.10 native probe). Selection is not part of the project or its Undo history. The launcher is not covered: its public API selects one slot at a time and its selection is not read.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `clips` | [ArrangerClipRef](#arrangerclipref)[] |  |  | items ≤ 1024 | Arranger clips (lane refs) to select, replacing the clip selection; [] clears it. The time selection is emptied first. |
| `time` | [SelectionRange](#selectionrange) |  |  |  | A time selection over these tracks' lanes, [start, end). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"clips": [{"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 64, "name": "Hook"}]}
```

```json
{"time": {"tracks": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 16, "end": 32}}
```

### `arranger.list`

*read-only · host call · rows under `clips` · views `format=timeline`*

Read the arranger clips on the main clip lane of one track (target) or, without target, of every audio/instrument/hybrid track in the track window, in track order and by start within a track: rows {ref, start, length, end, bar, name, kind (instrument|audio|other), muted, seed (nonzero 32-bit int, or null for Random; omitted where the host lacks the seed binding), loopEnabled, loop {start, length}, playStart, playStop}; the track is ref.track and ref is {kind: clip, track, lane: main, start, name}. The result also has count, markers [{ref, name, beat}] and markersComplete (the markers.list rows and its observationsComplete), tempo (bpm), timeSignature and window (the track window). Beats are quarter notes from the arrangement start; bar is 1 + start / bar length (fractional off the bar line; a bar is numerator * 4 / denominator beats), following the time signature changes on the transport's time signature lane (automation.points.get, owner {kind: transport}, id timeSignature) and else the current time signature (barSource says which: timeSignatureLane, currentTimeSignature, or currentTimeSignatureLaneUnread when the lane could not be read; a change off a bar line counts the bar before it fractionally); bar, tempo and timeSignature are null until observed. Automation clips and take/comp lanes are not listed. Native read, which needs a supported native binding (see status); no selection, no stopped transport needed. format=timeline returns a read-only tracks x bars text view with a clip legend in beats; it is never input.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) |  |  |  | One track; omitted reads every audio/instrument/hybrid track in the window. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{}
```

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `arranger.time`

*writes · host call · requires `stopped` · inspect with `arranger.list`*

Bitwig's arranger Time menu on a beat range of some tracks' main clip lanes: insertSilence (Insert Silence), remove (Remove Time) or duplicate (Duplicate Time). range.tracks lists each track once and range.end is after range.start. A clip that crosses range.start (or range.end, for remove and duplicate) is refused before anything changes (clips.split it first) as invalid_params; a track that is not audio, instrument or hybrid is unsupported_scope. insertSilence moves clips from start on later by end - start; remove deletes the clips inside [start, end) and moves later ones earlier; duplicate copies them to end and moves later ones later. The arranger time selection is set to the range and tracks, the command runs as Bitwig's own model call (no focus, one Undo step; a time selection that does not read back is not_applied/not_ready), then the previous time selection and clip selection are set back (selectionSideEffect restored or replaced; a selected clip the command deleted is left out), then the play position (positionSideEffect restored or moved). Verified by native readback of every listed track's clips against the expected starts, lengths and names, else unknown/readback_mismatch with arranger writes held; the result lists tracks [{track, clips}] with refs after the command. Cut and paste time use the clipboard and are not offered. Needs a stopped transport and a settled project; an unknown outcome refuses further arranger writes until you inspect arranger.list and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `range` | [TimeRange](#timerange) | yes |  |  |  |
| `op` | insertSilence\|remove\|duplicate | yes |  |  | insertSilence: clips from start on move later by the range length; remove: clips inside the range are deleted and later ones move earlier; duplicate: clips inside the range are copied to end and later ones move later. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"range": {"tracks": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 16, "end": 32}, "op": "insertSilence"}
```

```json
{"range": {"tracks": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 16, "end": 32}, "op": "duplicate"}
```

### `automation.lanes.list`

*read-only · host call · rows under `lanes`*

List the arranger automation lanes of one track (target a track ref; a group track's lanes live on its own channel), in Bitwig's order, so you find which parameters carry automation without reading every parameter. Returns ref and lanes [{target (the parameter ref automation.points.get takes unchanged: the track's volume or pan, a send's level, a MIDI lane, or a direct parameter of a root device or a device inside a chain (indices 0..15) on the track, or null), name (Bitwig's parameter name when readable, else null), count (points on the lane's arranger timeline), pointsHash (as automation.points.get returns it; null with pointsHashReason for a boolean lane or one over the read bound), automationClips (the number of arranger automation clips on the lane), reason (only when target is null)}] and verification native_readback. A lane whose pointsHash is null has a boolean parameter or more points than automation.points.get reads (65536); it is still listed; whether its target maps does not depend on the hash. Also unmapped (target null with a reason): a track control other than volume, pan, a send level or a MIDI lane. Without the native binding the call fails native_unavailable, never an empty list. A lane whose parameter this version does not map (a device inside a chain past index 15, a Remote Controls page, a modulator or a Grid module) is listed with target null and a reason, never dropped; sends outside the observed send window and devices outside the observed device window are not mapped either. Native read (version-gated); no selection.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackRef](#trackref) | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}}
```

### `automation.points.get`

*read-only · host call*

Read the automation points of one parameter. target is a parameter ref as read: a track's volume or pan (tracks.get; any track, a group track's too, whose lanes live on its own channel), a send's level ({kind: parameter, owner: a send ref from tracks.get, id: level}), a MIDI lane of a track (tracks.get midiLanes, or written as id midi/<channel 1-16>/cc/<0-119>, midi/<channel>/pitchBend or midi/<channel>/pressure), a direct parameter of a device on the track or inside one of its chains (parameters.list), a float Grid module parameter (an owner gridModule ref as grid.export read it, id the parameter key), or a transport lane: owner {kind: transport}, id tempo, timeSignature, rootKey or scale (the project's own lanes); Remote Control and modulator refs are unsupported_scope. Without scope the arranger lane is read, with automationClips [{start, length, playStart, loopEnabled, loop {start, length}}] listing the arranger automation clips on it (Bitwig plays a clip instead of the lane over its range); scope {clip} reads a note or audio clip's own automation (clip automation, which moves with the clip and is copied with it between launcher and arranger): with a launcher clip ref from launcher.list the launcher automation clip under it (beats from the clip start), with an arranger clip ref from arranger.list the arranger automation clip at exactly its place (content beats, as for automationClip; a shorter automation clip inside it is reached with automationClip); the clip's track must be the parameter's; scope {automationClip: {start, length}} reads that arranger automation clip (beats are its content beats: a point at beat b plays at start + b - playStart while its loop is off; points outside its played content never play); transport lanes take no scope. Returns ref, lane {exists (the lane, or with scope the automation clip), count, pointsHash} for the whole lane (pass pointsHash as expect to automation.points.set) and points [{beat, value (normalized 0..1), display (the parameter's own text for value, e.g. "128 bpm", "7/8", "D", "Minor"), interpolation linear|hold, curve -1..1, spread 0..1 (normalized like value: the range in which Bitwig lets the point land anew on each pass, the Inspector's Spread; 0 none)}] in lane order (a step is several points at one beat) inside the optional range, as many as the message allows (pointsInRange counts them; truncated says more exist); lane.pointsHash is a SHA-256 over every point's beat, value, interpolation, curve and, only when not 0, spread (an empty or missing lane hashes to e3b0c442…b855); a step is several points at one beat, the last carrying the shape of the segment that follows; curve is the bend of the segment to the next point. A lane holds at most 65536 readable points. Beats are quarter notes. Time signature and option lanes (rootKey, scale, device list parameters) are stepped: their points always hold with curve 0. Boolean parameters are unsupported_scope. A MIDI lane's value is the message value: CC n/127 (display 0.0..127.0), pitch bend 0.5 centre (display -100 %..100 %); reading a missing MIDI lane never creates it (lane.exists false). Native read (version-gated); no selection.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackParameterRef](#trackparameterref) \| [GridParameterRef](#gridparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [TransportParameterRef](#transportparameterref) \| [SendParameterRef](#sendparameterref) | yes |  |  |  |
| `scope` | [AutomationScope](#automationscope) |  |  |  | Omitted: the arranger lane. {clip}: that note or audio clip's own automation clip (launcher: under it; arranger: at its place). {automationClip: {start, length}}: that arranger automation clip on the lane. |
| `range` | [AutomationRange](#automationrange) |  |  |  | Only list points with start <= beat <= end; lane.count and lane.pointsHash still cover the whole lane. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "F: lp"}, "id": "CUTOFF"}, "range": {"start": 0, "end": 16}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "midi/1/cc/74"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "transport"}, "id": "timeSignature"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 0, "name": null}}, "name": "Bass"}}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "scope": {"automationClip": {"start": 32, "length": 16}}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "midi/1/cc/74"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 16, "name": "Bass"}}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "send", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "FX 1"}, "id": "level"}}
```

### `automation.points.set`

*writes · host call · requires `stopped` · inspect with `automation.points.get`*

Write the automation points of one parameter (target and scope as automation.points.get). points [{beat, value, interpolation linear|hold, curve -1..1, spread 0..1}] have non-decreasing beats (a step is points at one beat in order, the last carrying the outgoing segment shape). Bitwig keeps only one point at beat 0. Writing multiple points there after beat snapping is unsupported_scope. The value is the normalized 0..1 value a read returned or {display: "800 Hz"}, which Bitwig's own text parser reads on that parameter, a bare number in the unit it shows (text it cannot read, or a number in another unit than the parameter shows, is unsupported_unit; past either end of its range is out_of_bounds; nothing is written). Points are identified by beat and order at that beat: omitted interpolation/curve/spread: without range a listed point keeps the value of the point in the same place (a new point: linear, 0, 0); with range they are linear, 0 and 0. Without range only the listed points are written and nothing is removed (at a beat holding several points list all of them, else an invalid_target error); range {start, end} makes the points with start <= beat <= end exactly the listed ones (they must lie inside it); range "all" does that for the whole lane; of two adjacent range writes the later owns the boundary beat. Points read by automation.points.get can be written back as {beat, value, interpolation, curve, spread}: the same request again is already_matched. expect.pointsHash, when given, must equal a fresh automation.points.get (else stale/target_changed with observed, nothing changed). Creates the lane when missing, a MIDI lane together with its MIDI parameter in the same Undo step ({display} values need the lane to exist: create it with normalized values first); with scope the automation clip must already exist (else target_not_found with next automation.clips.insert; a point write never creates it). Without scope a write never reaches behind an arranger automation clip, where Bitwig plays the clip instead of the lane: a range reaching into one, or a listed point strictly inside one, is refused as overlap (nothing written); write into the clip with scope automationClip. MIDI lanes send their messages into the track's device chain: plug-ins and MIDI-reading modulators follow them, Bitwig's own instruments ignore pitch bend from a lane. On a stepped lane (timeSignature, option lanes) points hold with curve 0 and no spread (linear, a curve or a spread is invalid_params), timeSignature takes {display: "7/8"} (also "3+3+2/8") or the value a read returned (any other normalized value is invalid_params), and an option lane takes the option label as {display: "D"} or {display: "Minor"} (a bare string is invalid_params) or a normalized value, which snaps to the nearest option; tempo takes {display: "128 bpm"} and stores only linear points with curve 0 and no spread (Bitwig turns hold, a curve or a spread into them there, so they are unsupported_scope; write a step as two points at one beat). An empty points list with a range clears it, leaving only Bitwig's own base point at beat 0, which counts as cleared. shift {range {start, end}, offset, scale} replaces points and range: the existing points with start <= beat <= end move to displayed number * scale + offset, the number the parameter displays in its base unit (dB, Hz, s, %), rounded to the display's digits first, written as text and read by Bitwig's own parser, so each moved point lands at the display's resolution (0.1 dB, 1 Hz) and offset 0 with scale 1 re-quantizes rather than doing nothing; values are clamped to the parameter's range (summary.clamped counts the clamped values written, edge points included; a point at -inf stays); only plain numbers in dB, %, Hz, s, st, ct, oct, bpm or degrees shift, any other display (a side such as 40 L, a name, a ratio) or text the parser does not read back is unsupported_scope; the lane outside the range is unchanged. At the start a step keeps the incoming value unless the range starts at beat 0, which has no incoming segment. At the end a step restores the outgoing value after the shifted point (an edge inside a hold or straight segment is split exactly, one inside a curved segment is invalid_params: move it onto a point), so the range starts and ends with a step. A range with no points inside is target_not_found (shift moves points, it does not draw) and a stepped lane unsupported_scope; shift obeys expect and the arranger-clip overlap rule like a range write. Returns summary {inserted, updated, removed, unchanged}. Written beats and range bounds snap to a 2^-20 beat grid and values to a 1e-9 grid, except coded values of a stepped lane, which are kept exactly (two beats that snap together form a step); points are compared on these grids, so a read written back with range "all", or an absolute write sent twice, is already_matched (a stale expect fails instead). A point updated by value alone keeps a spread set in Bitwig. A shift is relative: sending it twice moves twice, so guard it with expect. Boolean parameters are unsupported_scope. On a group track scope {clip} fails closed before anything is written: a clip ref on the group track is unsupported_scope, a clip on another track invalid_target, an empty group slot target_not_found; a launcher clip on another track than the parameter's is invalid_target. Result also carries previous {count, pointsHash}, laneCreated, verification native_readback, nativeUndo (true when something was written, false for already_matched), undoGroupingVerified:false. One native undoable edit, verified by reading the whole lane back (a mismatch is unknown, readback_mismatch); untouched points stay the same native objects. Needs stopped transport with recording/automation-write off. An unknown outcome refuses further automation writes (hold automation.quarantine, refused unresolved) until you inspect automation.points.get and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackParameterRef](#trackparameterref) \| [GridParameterRef](#gridparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [TransportParameterRef](#transportparameterref) \| [SendParameterRef](#sendparameterref) | yes |  |  |  |
| `scope` | [AutomationScope](#automationscope) |  |  |  | Omitted: the arranger lane. {clip}: that note or audio clip's own automation clip (launcher: under it; arranger: at its place). {automationClip: {start, length}}: that arranger automation clip on the lane. |
| `points` | [AutomationPoint](#automationpoint)[] |  |  | items ≤ 65536 | Points to write, beats non-decreasing (points at one beat, such as a step, in order), inside range if given. Points are identified by beat and order at that beat; a listed point updates the one in the same place. Required unless shift is given. |
| `shift` | [AutomationShift](#automationshift) |  |  |  | Instead of points and range: offset and/or scale the existing points of one beat range in the parameter's display unit, e.g. {range: {start: 32, end: 48}, offset: -3} lowers a volume lane by 3 dB there. |
| `range` | [AutomationRange](#automationrange) \| string |  |  | string: = "all" | Without range only the listed points are written and nothing is removed. {start, end}: the points with start <= beat <= end become exactly the listed ones. "all": the whole lane does. |
| `expect` | [PointsExpect](#pointsexpect) |  |  |  | The lane's current pointsHash; a mismatch writes nothing. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "pan"}, "points": [{"beat": 0, "value": 0.5, "interpolation": "hold"}], "range": "all"}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "points": [{"beat": 8, "value": 0.7}, {"beat": 12, "value": 0.4}]}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "shift": {"range": {"start": 32, "end": 48}, "offset": -3}, "expect": {"pointsHash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}, "shift": {"range": {"start": 0, "end": 16}, "scale": 0.5}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "points": [{"beat": 0, "value": 0.2, "interpolation": "linear"}, {"beat": 16, "value": 0.8, "interpolation": "linear"}], "range": {"start": 0, "end": 16}, "expect": {"pointsHash": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "gridModule", "device": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "Poly Grid"}, "id": "abcdef01-2345-6789-abcd-0123456789ab", "name": "F: lp"}, "id": "CUTOFF"}, "points": [{"beat": 32, "value": 0.1, "interpolation": "linear"}, {"beat": 48, "value": 0.9, "interpolation": "hold"}], "range": {"start": 32, "end": 64}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "midi/1/pitchBend"}, "points": [{"beat": 0, "value": 0.5, "interpolation": "hold"}, {"beat": 4, "value": 0.75}], "range": "all"}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}, "points": [{"beat": 32, "value": {"display": "420 Hz"}}, {"beat": 60, "value": {"display": "420 Hz"}, "curve": 0.6}, {"beat": 64, "value": {"display": "6.80 kHz"}, "interpolation": "hold"}], "range": {"start": 32, "end": 64}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "transport"}, "id": "tempo"}, "points": [{"beat": 0, "value": {"display": "120 bpm"}}, {"beat": 64, "value": {"display": "128 bpm"}}]}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "transport"}, "id": "timeSignature"}, "points": [{"beat": 32, "value": {"display": "7/8"}}]}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 0, "name": null}}, "name": "Bass"}}, "points": [{"beat": 0, "value": 0.2}, {"beat": 4, "value": 0.8}], "range": "all"}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "scope": {"automationClip": {"start": 32, "length": 16}}, "points": [{"beat": 0, "value": 0.3}, {"beat": 16, "value": 0.9}], "range": "all"}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "send", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 0, "name": "FX 1"}, "id": "level"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 16, "name": "Bass"}}, "points": [{"beat": 0, "value": 0.0}, {"beat": 4, "value": {"display": "-6.0 dB"}}], "range": "all"}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "midi/1/pitchBend"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 16, "name": "Bass"}}, "points": [{"beat": 0, "value": 0.5}, {"beat": 2, "value": 1}], "range": "all"}
```

### `automation.clips.insert`

*writes · host call · requires `stopped` · inspect with `automation.points.get`*

Create an automation clip of one parameter, so automation.points.set with that scope can write into it (target as automation.points.get; transport lanes have none). scope {clip} with a launcher clip: the launcher automation clip under it (the clip's track must be the parameter's), Bitwig's own Create Automation Clip: it follows its parent clip, taking its loop and play range, and starts with one linear point at beat 0 holding the parameter's current value (write range "all" to replace it); when the slot already holds one nothing is written (already_matched). scope {automationClip: {start, length}}: an arranger automation clip there, Bitwig's own Insert Clip on the lane: the lane's automation over that range is copied into the clip (the lane points inside it and the values at its edges; a flat or empty lane gives one hold point with the value there), and Bitwig removes the lane points inside it and adds lane points at its edges, so the lane outside plays as before; the clip's content starts at the bar line at or before start (playStart is the rest, loop off); a clip already at exactly that place is already_matched, one overlapping another automation clip is refused as overlap (nothing written). scope {clip} with an arranger clip ref: the same at exactly that clip's place, the automation clip that follows the clip (the clip's track must be the parameter's). The parameter's arranger lane is created first when missing (a MIDI lane together with its parameter), in the same Undo step. Changes no selection (selectionSideEffect none). One Undo removes the clip together with a lane it created. A clip ref on a group track is unsupported_scope. applied once the automation clip reads back, else unknown/readback_mismatch. Returns ref, scope, lane {exists, count, pointsHash} and points of the automation clip, automationClips (on the arranger), laneCreated, nativeUndo, undoGroupingVerified:false. Needs stopped transport with recording/automation-write off. An unknown outcome refuses further automation writes (hold automation.quarantine, refused unresolved) until you inspect automation.points.get and ack the hold; never retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `target` | [TrackParameterRef](#trackparameterref) \| [GridParameterRef](#gridparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [TransportParameterRef](#transportparameterref) \| [SendParameterRef](#sendparameterref) | yes |  |  |  |
| `scope` | [AutomationScope](#automationscope) | yes |  |  | {clip}: create that note or audio clip's own automation clip (launcher: under it; arranger: at its place). {automationClip: {start, length}}: create an arranger automation clip there. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"target": {"kind": "parameter", "owner": {"kind": "device", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "index": 1, "name": "Filter"}, "id": "CONTENTS/PID1a", "name": "Frequency"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "slot": {"scene": {"kind": "scene", "index": 0, "name": null}}, "name": "Bass"}}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "midi/1/cc/74"}, "scope": {"clip": {"kind": "clip", "track": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "lane": "main", "start": 16, "name": "Bass"}}}
```

```json
{"target": {"kind": "parameter", "owner": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "id": "volume"}, "scope": {"automationClip": {"start": 32, "length": 16}}}
```

### `export.audio`

*writes · host call · requires `stopped` · inspect with `jobs.get`*

Renders each track as it is set to play over a beat range (sources, and a fileType list, must be distinct; baseName has no / or \, control characters, leading dot or surrounding whitespace; fileType flac refuses bitDepth 32): the Arranger timeline only while the track follows the arranger. A track playing a launcher clip overrides the arranger and renders that clip instead; a track stopped from the launcher renders silent whatever the arranger holds; a launcher clip not playing is never in the file unless clips.copy put it on the arranger (to {track, start}). Per requested track whose render would differ from the arranger in range or be silent the result carries a warning naming the state and the fix, and next: launcher.returnToArrangement target=all (playback state is never changed for you), plus clips.copy where the arranger is empty in range; the files are still written. Writes the master and/or tracks to audio files without the Export Audio dialog, through the job the dialog starts (version-gated). One file per source and file type in directory: <baseName>.<fileType>, or <baseName>-01, -02, ... in sources order for several; a fileType list renders every type in one pass. Refused before dispatch (an error, nothing changed): an existing file unless overwrite (target_exists), a missing directory (invalid_target), a remote-session project (unsupported_scope), playing transport/recording/automation write, a render already running (busy), Bitwig's own refusals (host_refused: engine not connected, no project directory, recording), missing files/plugins (needs_confirmation: Bitwig would ask in a dialog). outcome applied only after the job's completion latch and every file read back: new or changed, nonempty, and for wav/flac a valid header with the requested bit depth and sample rate and at least one frame; for mp3/ogg/opus the container and codec signature (an MPEG frame header, after any ID3 tag; Ogg with a Vorbis or Opus header), not decoded. On success the result is {outcome applied, fileType (echoed as sent: a string for one type, an array for a list), files [{source ("master" or the track ref), file, bytes, written, fileType, encoding?, channels?, sampleRate?, bitDepth?, frames?, durationSeconds?, codec? (mp3/vorbis/opus), valid}], mayOpenFileManager, positionRestored, positionReason?, warnings?, next?}; files are source-major; groups render their own master channel. Compressed files are identified (not_mp3, not_ogg, codec_mismatch on a bad signature), not decoded: no bit depth, sample rate or frame count, and silence is not detected (audio.analyze reads WAV: export a WAV alongside to check the level). Completed but not verified: job_failed (an error if nothing was written, else outcome unknown). Bitwig renders into a hidden staging folder in directory; each file is verified there and renamed into place only when every file verifies, so a path never holds a partial file (a failure that changed no target is not_applied, one that moved some is unknown with changedTargets; each files[] row describes its target as it is, the staged file apart under staged, and stagingLeft names a staging folder that could not be removed). The play position is put back to where it was and the result says positionRestored (false with positionReason when it could not be confirmed). On success Bitwig may open the folder in the file manager (mayOpenFileManager). A requested track that has launcher clips but no arranger clip overlapping the range (a group: on none of its tracks) adds a warnings entry to the result (that file would be silent). The call waits up to 180000 ms by default, timeoutMs up to 600000 (a full song takes about a minute); a longer render returns {job:{id, method, state:running, progress}, next} (still running: not an error and not unknown): follow it with jobs.get, which waits and then returns this call's own result; further renders and audio.capture are busy until it completes or you ack its job hold after inspecting. Never resend it; unknown is only a result that cannot be observed. A playing transport is refused rather than stopped. Not covered: compressed-format quality settings, realtime rendering, custom taps, loop/selection-derived ranges, launcher-clip bounce.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 | Range start in quarter-note beats from the project start. |
| `end` | number | yes |  | ≥ 0, ≤ 4259840 | Range end, after start and at most 65536 beats later. |
| `sources` | [TrackRef](#trackref) \| string[] | yes |  | items ≥ 1, items ≤ 1024, each string: = "master" | "master" and/or track refs from tracks.list (audio, instrument, effect or group tracks); one file each, in this order. |
| `directory` | string | yes |  | length ≤ 4096 | Existing absolute folder for the files. No ~ expansion. |
| `baseName` | string | yes |  | length ≥ 1, length ≤ 128 | File name without extension: <baseName>.<fileType> for one source, <baseName>-01, -02, ... for several. |
| `fileType` | wav\|flac\|mp3\|ogg\|opus \| wav\|flac\|mp3\|ogg\|opus[] | yes |  | array<wav\|flac\|mp3\|ogg\|opus>: items ≥ 1 | wav, flac, mp3, ogg (Vorbis) or opus, or a list of distinct types rendered in one pass: one file per source and type. |
| `bitDepth` | 16\|24\|32 |  |  |  | Default 24; 32 = 32-bit float (wav only). Applies to wav/flac; mp3/ogg/opus use Bitwig's high quality setting. |
| `sampleRate` | 44100\|48000 |  |  |  | Omitted: the current engine rate. |
| `tap` | post_fader\|pre_fader |  |  |  | Default post_fader. |
| `dither` | boolean |  |  |  |  |
| `overwrite` | boolean |  |  |  | Allow replacing existing files with the same names. |
| `timeoutMs` | integer |  | `180000` | ≥ 100, ≤ 600000 |  |

```json
{"sources": ["master"], "directory": "/home/me/Music/Exports", "baseName": "Agent Sketch", "start": 0, "end": 64, "fileType": "wav", "bitDepth": 24}
```

```json
{"sources": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "directory": "/home/me/Music/Stems", "baseName": "Stem", "start": 0, "end": 64, "fileType": "flac", "tap": "pre_fader", "overwrite": true}
```

```json
{"sources": ["master"], "directory": "/home/me/Music/Exports", "baseName": "Agent Sketch", "start": 0, "end": 64, "fileType": ["wav", "mp3"]}
```

### `tracks.bounce`

*writes · host call · requires `stopped` · inspect with `jobs.get`*

Bounce a beat range of audio, instrument or group tracks (version-gated; no dialog). inPlace true (default, Bitwig's Bounce in Place): each track's main arranger lane gets one audio clip over [start, end) replacing what was there; an instrument track becomes Hybrid (tracks[].trackTypeBefore/trackTypeAfter, warning), which Undo reverts and deleting the clip does not. A group track (Bitwig 6's group Bounce in Place) gets the audio of its output on its own lane, as Bitwig names it (<group> Master-bounce-1); its tracks keep their clips, which the group clip plays over; arranger.list does not read group lanes. inPlace false (the Bounce dialog with In-Place off, on fresh options: the dialog's remembered settings are untouched): each track is left unchanged and a new audio track right after it (after a group's own tracks), named ^<track name> (^<group> Master for a group), gets one audio clip over the range (tracks[].newTrack); with post_fader its fader is set to 0 dB; it needs the new tracks inside the track window (outside_window). Default-named tracks below a new track are renumbered by Bitwig: re-read tracks.list. Either way one undoable action; the audio lives in the project's managed audio folder. Same refusals as export.audio before dispatch; targets must be distinct. outcome applied only after the job's completion latch and arranger readback of every track: in place, exactly one new audio clip at the range and nothing else overlapping it; to a new track, the track's lane unchanged and the new track holding exactly one audio clip at the range (the clip is in tracks[].clip, its ref in tracks[].clipRef, the track in tracks[].track). Result {outcome applied, tracks [{track, newTrack? (inPlace false), clip, clipRef, clipsBefore, clipsAfter, trackTypeBefore, trackTypeAfter, warning?}], nativeUndo:true}; warning is set when the observed public type changed, and the type can lag the job by a flush: re-read tracks.get. Completed with nothing changed: job_failed (an error, nothing changed); any other readback difference: outcome unknown, reason readback_mismatch, and further bounces are refused (hold render.quarantine, refused unresolved) until you inspect arranger.list and ack the hold; only a job's first verification can hold, later jobs.get reads just report. A bounce that completed after its request returned must be verified with jobs.get before the next render. Not covered: bounce options other than the tap (bit depth, dither, real time), launcher-clip bounce, loop/selection ranges, normalization. The call waits up to 180000 ms by default, timeoutMs up to 600000 (a full song takes about a minute); a longer job returns {job:{id, method, state:running, progress}, next} (still running: not an error and not unknown): follow it with jobs.get, which waits, verifies it and returns this call's own result. Never resend it; unknown is only a result that cannot be observed; undo with the Undo action.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 | Range start in quarter-note beats from the project start. |
| `end` | number | yes |  | ≥ 0, ≤ 4259840 | Range end, after start and at most 65536 beats later. |
| `targets` | [TrackRef](#trackref)[] | yes |  | items ≥ 1, items ≤ 1024 | Audio, instrument or group track refs from tracks.list to bounce: in place each one's main arranger lane gets the audio, otherwise a new track right after each one (after a group's tracks). |
| `tap` | pre_fx\|pre_fader\|post_fader | yes |  |  |  |
| `inPlace` | boolean |  | `true` |  | true: the bounced audio replaces the range in the track's own lane. false: it goes onto a new audio track inserted right after the track, which is left unchanged. |
| `timeoutMs` | integer |  | `180000` | ≥ 100, ≤ 600000 |  |

```json
{"targets": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 0, "end": 16, "tap": "post_fader", "inPlace": true}
```

```json
{"targets": [{"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}], "start": 0, "end": 16, "tap": "post_fader", "inPlace": false}
```

### `audio.route`

*writes · client-side, may call the host*

Client-side on Linux/PipeWire or macOS 14.2+ with Core Audio. On macOS status.instance.pid identifies the Bitwig process. mode=silent keeps a private muted tap on its single active stereo audio engine across CLI calls. status reports the managed mute and links, restore releases it. This needs Apple's Command Line Tools to compile the helper on first use. Other applications and the system output device are unchanged. On Linux, without a host call, mode=silent moves Bitwig Studio's out1/out2 links to a 'bwtest' null sink (created if absent), remembering the previous targets in a state file; restore re-links exactly those and drops the bwtest links, then unloads the bwtest sink if silent created it and nothing else links to it (sinkRemoved; a sink that existed before silent stays; one still linked, or a pactl call that fails, keeps its saved module index and a later restore retries it); status lists savedSinkModule, current links and whether output is silent. Idempotent: silent/restore read the links back and return outcome applied (already_matched when no link changed) with verification system_readback, status carries none; a pw-link that fails, or links that do not read back as requested, return outcome unknown (inspect with mode=status). Only the links of Bitwig Studio:out1/out2 are touched, never other applications; the previous targets are kept in $XDG_CACHE_HOME/bitwig-agent/audio-route.json (default ~/.cache) until restore deletes it. mode=silent is not_ready when Bitwig Studio has no output links and no earlier routing is saved. Result: links[{from, to}], silent. Needs pw-link, pactl and pw-record (else unsupported_platform); each subprocess has a 5 s timeout, and a pw-link that fails or times out after links may have changed is outcome unknown (job_failed or deadline). Restore when done, or Bitwig stays silent.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `mode` | silent\|restore\|status | yes |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"mode": "silent"}
```

### `audio.capture`

*writes · client-side, may call the host*

Client-side on Linux/PipeWire or macOS 14.2+ with Core Audio. Records Bitwig's output into an absolute .wav (existing file refused unless overwrite=true). On macOS a private tap captures only the selected instance's audio engine. Requires one stereo output, Apple Command Line Tools and system audio recording permission. The WAV uses the tap's sample rate and stereo 32-bit PCM. Allow system audio recording for Bitwig Agent Audio.app when prompted. Recorder setup can wait up to 120 seconds. On macOS allZero reports exact silence across both channels. On both platforms silent uses the measured left-channel peak below 0.01. On Linux only links created for the capture are removed. Other applications' audio is excluded on both platforms. Needs audio.route silent (else not_isolated) unless allowAudible=true, which only waives that requirement. fromStart (default true): with the recorder running, stops the transport, seeks to 0 and plays, then stops after seconds; false leaves the transport alone. Isolation: playing launcher clips (scenes 0-15) are read first and the result carries otherTracksPlaying, the names of the other tracks with a playing launcher clip, plus a warning when it is not empty, since those clips may be in the recording; if that read fails, otherTracksPlaying is absent and a warning says so. With soloTrack, other playing tracks are refused with their names in the not_isolated details, or stopped by stopOthers, so a successful capture returns []. soloTrack=<track ref> really solos that track: the solo states of all tracks are read (tracks.list + tracks.get), solo is set on the target and cleared on other soloed tracks (tracks.set), and every changed state is restored afterwards, also on failure; the result carries soloed, unsoloed, previousSolo and restored (restoreFailed if a restore write failed). It refuses (not_isolated, nothing recorded) while other tracks have playing launcher clips; stopOthers=true (with soloTrack) first stops those clips (stoppedTracks lists them). On Linux the recording is a dedicated pw-record node (48 kHz stereo s32, no autoconnect) linked from Bitwig Studio:out1/out2 (not_ready when those ports are missing); a track with a muted or elsewhere-routed clip is still listed in otherTracksPlaying, and arranger clips are not listed. soloTrack: not_ready when a track's solo state cannot be read, target_not_found for an unknown track; the host has no exclusive-solo write, so other solos are cleared one by one. Returns outcome (applied; unknown with a reason when a transport stop or solo restore could not be confirmed), path, durationSeconds, peak, peakDb, rms, rmsDb, clipping (peak >= 0.999), silent, source {ports, node}, and transportStopped: true when fromStart played the project for the recording and a stop was then attempted (outcome unknown when the stop is not confirmed; the levels are then the project playing from beat 0). Grid writes need a stopped transport; this leaves it stopped.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `seconds` | number | yes |  | ≥ 0.5, ≤ 1800 |  |
| `outPath` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `overwrite` | boolean |  |  |  | Replace an existing file; refused by default. |
| `fromStart` | boolean |  |  |  | Default true: stop transport, seek to 0, record, start transport, stop after seconds. false records without touching the transport. |
| `allowAudible` | boolean |  |  |  | Allow recording without a silent route. An existing silent route stays in effect. Capture targets only Bitwig's output. |
| `soloTrack` | [TrackRef](#trackref) |  |  |  | Really solo this track (a track ref; it is written, so its name must still match) for the recording: its solo is set and every other soloed track cleared, then every changed solo is restored afterwards (also on failure); the result reports soloed/unsoloed/restored. Refuses (not_isolated) while other tracks have playing launcher clips unless stopOthers. |
| `stopOthers` | boolean |  |  |  | Stop the launcher clips of every other playing track (launcher.stop) before recording; the result lists them. Without soloTrack, nothing is spared: use it with soloTrack. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"seconds": 8, "outPath": "/tmp/bitwig-capture.wav"}
```

### `audio.analyze`

*read-only · client-side, may call the host*

Offline analysis of one absolute audio file (.wav, .flac, .ogg, .opus, .aiff, .aif or .mp3; the mid signal (L+R)/2 unless channel=left|right|side; 8/16/24/32-bit PCM, float, RF64, FLAC, Ogg/Opus, AIFF or MP3 via libsndfile; no Bitwig needed; needs the optional audio extra, pip install 'bitwig-agent[audio]', else unsupported_platform). mode=level: peak/rms/silenceRatio per window (windowBeats with bpm aligns windows to beats; reference=<other audio file> adds per-window deltaDb and a summary, for A/B such as ducking); onsets: onset times and intervals (method=flux default: spectral flux, handles overlapping long decays; method=envelope: old 5 ms envelope threshold); mono_pitch: per-onset MIDI pitch for monophonic material plus summary (pitch classes, intervals, stepwiseRatio, leaps, range) and 16th-grid positions when bpm is given; probe: signed 10 ms means, for reading a logic/CV signal routed straight to Audio Out as a scope. mode=loudness (all channels): ITU-R BS.1770-4 integrated LUFS (K-weighting, 400 ms blocks, -70 LUFS and -10 LU gates), momentary/short-term maxima, EBU 3342 loudness range, sample peak and a 4x-oversampled true-peak estimate (dBTP) with peak location (truePeakAtSeconds, plus truePeakAtBeat/truePeakAtBar when tempo is given) and truePeakOvers (top exceedance locations above -1.0 dBTP); `limits` in the result lists the approximations; at most 1800 s per call; bars=true with bpm adds per-bar integrated LUFS. bands: per windowSeconds (default 8) band energy relative to the window total in dB (sub <60, low 60-250, mid 250-2k, high 2-8k, air >8k Hz), spectral centroid and RMS, plus stereoCorrelation (L/R over the analyzed span); optional key 'F:aeolian' (ionian/dorian/phrygian/lydian/mixolydian/aeolian/locrian/harmonic_minor) adds in-key chroma share per window and overall and top pitch classes (drums pollute chroma; empty when no pitched energy lies in 50-1500 Hz), optional spectrogramPath writes a log-frequency PNG. Windows sample up to 16 frames each. mode=stereo (needs two channels): over the span, L/R correlation, sideFraction (side power / (mid + side)), sideToMidDb and the BS.1770 mono-fold loss monoFoldLu (monoLufs, the integrated loudness of the mid signal on both channels, minus stereoLufs, that of L and R; negative = the fold loses level; both loudnesses are returned), and the same correlation and side figures per band (bands=[[loHz,hiHz],...], default 0-120, 120-500, 500-2000, 2000-6000, 6000-16000 Hz). mode=pump (needs bpm; offsetBeats places beat 0): per band, the 5 ms RMS envelope in a window of stepBeats (default 1) from every beat of that grid: medianDipDb below the pre-beat level (lowest within dipWindowMs, default 120, of the beat; with dipDbP25/dipDbP75), medianDipMs, medianRecoveryMs (from the dip until within recoveryDb, default 1, of the pre-beat level), recoveredFraction, and envelopeDb, the averaged beat envelope in dB re pre-beat level at envelopeTimesMs; the same bands as stereo. mode=dynamics (all channels, or the one channel named): crestFactorDb (sample peak over RMS), BS.1770 integratedLufs, shortTermMaxLufs and the true-peak estimate, plrLu (true peak minus integrated loudness), psrLu (true peak minus the highest short-term loudness), nearPeakRatio (share of samples within nearPeakDb, default 1, of the peak) and, with bpm, downbeatPunchMedianDb/P25/P75 (peak in the 30 ms after each downbeat of beatsPerBar, default 4, over the RMS 60-10 ms before it). mode=spectrum (all spans and sections; the analyzed channel): ltasDb (1/3-octave levels in dB re total power, 25-16000 Hz, at ltasCentersHz), tiltDbPerOctave (slope of the levels over log2 frequency), and for the high band hfBand (default 4-12 kHz) the 10 ms RMS envelope's hfP50Db, hfP99Db, hfP99MinusP50Db (how far the loudest moments stand above the typical level), hfSpikes (peaks at least spikeDb, default 8, above the local half-second median), hfSpikesPerMinute and spikes[{t, excessDb, beat, bar}] (the maxSpikes strongest, default 10; beat and bar with bpm); a high band with no signal (digital silence) reports those figures as null with a silenceNote. mode=key_fit (all spans and sections; the analyzed channel): polyphonic dual-band harmonic key-fit analyzer splitting 41-260 Hz (bass fundamental) and 260-2200 Hz (harmonic body) after anti-aliased decimation to ~6 kHz, reporting detectedKey, detectedCorrelation (Krumhansl-Schmuckler Pearson r), tonalCrest, isTonal, bassEnergyShare, bodyEnergyShare, bassDominantPitchClass, fifthHarmonicAdjusted and topPitchClasses; with key (e.g. 'D:aeolian'), adds expectedKey, inKeyShare, outOfKeyShare, bassInKeyShare, keyCorrelation and keyClash (true when isTonal and outOfKeyShare exceeds clashThreshold, default 0.28), attenuating 5th-harmonic ((root + 4) % 12) overtones from dominant in-key saturated bass without masking out-of-key mid-band harmony; digital silence returns null measurements with a silenceNote and spans under 1024 samples are invalid_params. mode=hits (needs hits=[{beat|seconds, key?, velocity?}], the note starts of one stem from project data; beats need bpm or tempoChanges=[[beat,bpm],...]): each hit's time is refined to the audio's onset within refineMs (default 20; offsetMs reports the move), windowed to the next sounding hit, the decay to -decayDb (default 30) or maxWindowMs (default 500), and measured: peakDb, rmsDb, 1/3-octave spectrum, bandShares (bands), centroidHz, flatness, attackMs, decayMs and preDb/residueDb before the onset. A hit is clean when no other hit cut its window and its residueDb is at most -cleanMarginDb (default 20); hits with the same onset are coincident (not clean, not attributed) and hits outside the file carry a reason; pads[] (one per key) hold the median features of clean hits (confidence high) or, with none, the spectrum of the hit minus the one before it (confidence low, levels withheld). A hit that does not rise presenceDb (default 6) is detected:false (a chance<1 note that did not play). hits[] holds maxHits rows (default 100, from hitOffset; 0 for none) while hitCount, detectedCount, cleanCount and pads always cover every hit; truncated counts the rows beyond the page and nextHitOffset, present then, is the next page's hitOffset. tempoChanges replaces bpm for beats, bars, downbeats, spectrum bar numbers and pump (pump needs a span inside one tempo); it is refused for mono_pitch and windowBeats. bands also takes bands=[[loHz,hiHz],...] to replace the five default band edges. skipSeconds drops warm-up. Any mode takes a span (startBeat/endBeat with bpm and offsetBeats, or startSeconds/endSeconds) or sections=[{name,startBeat,endBeat}] for one result per section plus whole-span overall. Details. File: a file with NaN or infinite samples is invalid_params; a WAV header left unfinalized by parec/pw-record (data size 0) is read to the end of the file; times are seconds from file start. Every result carries provenance {metric, inputs, method} and units for its main fields, and a value that cannot be measured is null with the reason in a note or reason field (never -inf, inf or NaN; digital silence in loudness and in the spectrum high band returns null figures with a silenceNote; level returns zero peak and rms with null dB values and no silenceNote). Spans: startSeconds/endSeconds are added next to the bounds as given (rounded to 1 ms); a span past either end of the file is clamped (startClamped/endClamped true, a start before the file such as a lead-in beat is clamped, not refused); a span outside the file or empty is invalid_params; a span replaces skipSeconds, and onsets/mono_pitch still see the audio before the span start. sections (1..128) return sections[{name, bounds, startSeconds, endSeconds, ...mode fields}] and overall with the whole-span summary, with fields identical in every section (limits, channelWeights, channelLayout, note, bandEdgesHz, params, thirdOctaveCentersHz) stated once at the top; sections refuse spectrogramPath. Result details. level: peak, rms, silenceRatio, windows[{t, peak, rms, rmsDb}]; windows start at the nearest sample to each exact multiple of the window length, so a long file stays on the beat grid; reference adds per window referenceRmsDb and deltaDb (null when either side is silent or the reference is shorter) and summary {meanDeltaDb, minDeltaDb, maxDeltaDb} (null when no window has a delta). onsets: silent:true below about -40 dBFS. mono_pitch: onsets plus the dominant spectral peak 10 ms later as fractional MIDI (4096-point FFT: monophonic, fundamental-dominant material only), summary {pitchClasses, range, tuneError; with two or more pitched onsets also intervals, stepwiseRatio, repeatRatio, leaps, leapRecoveryRatio} and, with bpm, grid {positions16, offsetSeconds, onBeatRatio}; no summary or grid when no onset has a pitch. probe: signed 10 ms means, at most 2000 (page with skipSeconds). bands: peaks (spectral peaks over the span) and peakResolutionHz (the FFT bin spacing, sample rate / 4096) next to windows[{t, rms, centroidHz, bandsDb}] with each of sub|low|mid|high|air (edges 60/250/2000/8000 Hz) or the custom bands named lo-hi and listed in bandEdgesHz, null when empty; key chroma folds FFT bins at 50-1500 Hz after a low-pass and decimation to about 4 kHz and is empty (inKeyShare null) when that power is 60 dB or more below the window total; spectrogramPath writes a 256-row, 30 Hz to 16 kHz, 80 dB-range PNG of at most 800 columns and returns spectrogram {path, width, height, ...}. loudness: integratedLufs (null when no block passes the gate), momentaryMaxLufs, shortTermMaxLufs (3 s; null under 3 s), loudnessRangeLu (EBU 3342, null under 3 s), samplePeakDbfs, truePeakDbtp, truePeakAtSeconds, truePeakAtBeat/truePeakAtBar (when bpm or tempoChanges is given), truePeakOvers (up to 10 strongest exceedances at least 50 ms apart when true peak exceeds -1.0 dBTP: [{t, truePeakDbtp, beat?, bar?}]), perChannelTruePeakDbtp, gating {blocks, absoluteGated, relativeGated, relativeThresholdLufs}, channelWeights, channelLayout (400 ms blocks at 75% overlap; six channels as 5.1 in WAV order with 1.41 for surrounds and LFE excluded; channel=left|right|mid|side reads one signal as mono); limits[] states the approximations (other sample rates use a bilinear transform of the 48 kHz prototype; mono reads about 3 LU below two speakers; true peak is a 4x polyphase estimate, not a certified meter, wideband content near Nyquist up to about 1 dB low); it measures the file, not Bitwig's meters. stereo: sideFraction is 0 for identical channels, 1 for opposite, 0.5 for independent equal noise; monoFoldLu is null when either loudness is; per-band filters are zero-phase Butterworth (order 4 per edge) started ten periods before the span; a band starting at 0 Hz is a low-pass, an upper edge above 99% of Nyquist is cut there (clamped:true), a band starting above it is listed in skippedBands; a span at the file start under 256 samples is refused; 1..16 bands. hits: 1..4000 hits, times refined by a 2 ms RMS envelope (1 ms hop) to the first sample at 10% of the peak within the frame of the largest rise; a hit sounds (detected) when the peak of its first 30 ms is at least presenceDb over the 15 ms before it and above -80 dBFS, an undetected hit is not measured and does not end another's window; windows end as next, decay, max or file (endedBy); per-hit row: t, detected, clean, plus key and velocity when given; a hit outside the file carries t, key when given, detected:false, clean:false and a reason; otherwise offsetMs, and for a detected hit windowMs, endedBy and preDb; a coincident hit (several notes at one onset) stops there with coincident; otherwise, when the window is at least 5 ms and has signal, residueDb, clean and the features peakDb, rmsDb, attackMs, decayMs (null unless endedBy is decay), centroidHz, flatness (0 tone, near 1 noise), bandShares (default bands as stereo), thirdOctaveDb at thirdOctaveCentersHz; pads[] (one per key, null key allowed) carry hit, detected and clean counts and features with method clean/confidence high, or difference (Welch PSD of the hit minus the pre-hit, spectral features only, confidence low, levelsWithheld true), or method null; a section measures the hits that start in it on the whole file, so a window may run past the section end. pump: the bands are zero-phase order-4 band-passes started at least 30 ms before the span; windows begin on every beat that is a multiple of stepBeats (anchored at beat 0, not the span start) and need a whole window and a pre-beat span inside the audio; a beat whose pre-beat level is under -80 dBFS is not measured; recovery is absent for a beat that does not recover inside the window; when the median dip is shallower than recoveryDb, medianDipMs and medianRecoveryMs are null with a reason; beats is 0 when none was measurable; the result echoes stepBeats, recoveryDb, windowMs, dipWindowMs, referenceLevel and envelopeTimesMs (every 10 ms, or wider so at most 200 points cover the window). dynamics: crestFactorDb is 3.01 dB for a sine, peakDbfs and rmsDbfs are returned, nearPeakRatio echoes nearPeakDb; downbeats are counted only with 60 ms of audio before and 30 ms inside the span (a downbeat after silence is not counted) and reported as downbeats and beatsPerBar; the BS.1770 figures need a span of 0.4 s to 1800 s (shortTermMaxLufs and psrLu 3 s), else they are null with loudnessNote; channel names one signal measured as mono, analyzedChannel is all without it. spectrum: ltasDb is Welch's periodogram (Hann window of at most 8192 samples) in ISO 1/3-octave bands from 25 Hz to under Nyquist relative to their total power, null for silence; tiltDbPerOctave is the slope over log2 centre frequency (white noise +3.0, pink 0; null under three bands); hfBand is clamped under Nyquist, echoed as hfBandHz, with hfNote when the span or sample rate is too small; spikes are envelope peaks at least spikeDb above the median of the half second around them and at least 50 ms apart; a span under 1024 samples is invalid_params. stereo needs two channels (else invalid_params), refuses channel and reports analyzedChannel all. No threshold depends on genre: the defaults are measurement limits; those with a parameter are overridable, fixed internals (the -80 dBFS silence floor, the 15 ms and 30 ms hit windows, the 50 ms spike gap) are not.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sections` | [AnalysisSection](#analysissection)[] |  |  | items ≥ 1, items ≤ 128 | Analyze each [{name, startBeat\|startSeconds, endBeat\|endSeconds}] separately; the result lists sections[] with name, the requested bounds, startSeconds/endSeconds analyzed, startClamped/endClamped where the file clamped it, and the fields of one result, plus overall with the whole-span summary. |
| `startBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze from this beat (see offsetBeats). |
| `endBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze up to this beat. |
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze from this time (seconds from the start). |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze up to this time; an end past the input is clamped to it (endClamped). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in before beat 0). Shifts every beat given or reported. |
| `path` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `mode` | level\|onsets\|mono_pitch\|probe\|loudness\|bands\|stereo\|pump\|dynamics\|spectrum\|hits\|key_fit | yes |  |  |  |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | mono_pitch: adds 16th-grid positions; tempo for windowBeats, startBeat/endBeat and sections in beats. |
| `tempoChanges` | array<number>[] |  |  | items ≥ 1, items ≤ 256, each items ≥ 2, each items ≤ 2 | Tempo map [[beat, bpm], ...] in beat order (each tempo holds until the next) in place of bpm, for beats in sections, spans and hits across tempo changes; offsetBeats is the beat at second 0. |
| `hits` | [AnalysisHit](#analysishit)[] |  |  | items ≥ 1, items ≤ 4000 | hits (required): the note starts of one stem [{beat\|seconds, key?, velocity?}]; muted notes and notes of other tracks must be left out. A hit with chance below 1 counts only where the audio shows it. |
| `refineMs` | number |  |  | ≥ 0, ≤ 100 | hits: each note time is moved to the onset the audio shows within this many ms (default 20); the move is offsetMs. |
| `maxWindowMs` | number |  |  | ≥ 10, ≤ 5000 | hits: a hit's window ends at the next present hit, at the decay to -decayDb or after this many ms (default 500). |
| `decayDb` | number |  |  | ≥ 6, ≤ 80 | hits: the window ends when the 2 ms RMS envelope falls this far below its peak (default 30). |
| `cleanMarginDb` | number |  |  | ≥ 3, ≤ 80 | hits: a hit is clean when its window was not cut by the next hit and the RMS 15 ms before it is at least this far below its peak (default 20). |
| `presenceDb` | number |  |  | ≥ 1, ≤ 40 | hits: a hit sounds when its envelope in the first 30 ms rises this far over the RMS before it (default 6). |
| `maxHits` | integer |  |  | ≥ 0, ≤ 4000 | hits: how many hit rows to return per result (default 100; 0 returns pads and counts only); pads, hitCount, detectedCount and cleanCount always cover every hit. |
| `hitOffset` | integer |  |  | ≥ 0, ≤ 4000 | hits: hit rows to skip, a previous nextHitOffset. |
| `skipSeconds` | number |  |  | ≥ 0, ≤ 3600 | Ignore audio before this time; reported times stay relative to the file start. |
| `method` | flux\|envelope |  |  |  | onsets/mono_pitch: flux (default) = spectral flux, counts overlapping notes with long decays; envelope = rising crossings of a 5 ms peak envelope. |
| `threshold` | number |  |  | ≥ 0.01, ≤ 0.9 | onsets/mono_pitch: flux: how far a flux peak must stand above its neighbourhood, as a fraction of the strongest peak; envelope: fraction of the peak envelope that counts as an onset (default 0.15). |
| `windowSeconds` | number |  |  | ≥ 0.01, ≤ 60 | level: window length (default 0.5); bands: window length (default 8). |
| `windowBeats` | number |  |  | ≥ 0.0625, ≤ 64 | level/bands: window length in beats at bpm (required) instead of windowSeconds; each window gets beat (offsetBeats at file start, default 0). |
| `reference` | string |  |  | length ≥ 1, length ≤ 4096 | level: absolute audio file (.wav/.flac/.ogg/.opus/.aiff/.aif/.mp3) to compare against (same span, channel and windows); each window gets rmsDb, referenceRmsDb and deltaDb, plus summary{meanDeltaDb,minDeltaDb,maxDeltaDb}. |
| `key` | string |  |  |  | bands, key_fit: e.g. 'F:aeolian'; bands adds per-window and overall in-key chroma share (50-1500 Hz peaks folded to pitch classes) and top pitch classes; key_fit evaluates dual-band harmonic key fit and clash detection against this key (optional in key_fit: omitted detects the best-fit key). |
| `clashThreshold` | number |  |  | ≥ 0.05, ≤ 0.95 | key_fit: out-of-key harmonic share above which keyClash is true when the signal is tonal (default 0.28). |
| `spectrogramPath` | string |  |  | length ≥ 1, length ≤ 4096 | bands: absolute .png path to write a log-frequency spectrogram to (an existing file is replaced). |
| `bars` | boolean |  |  | = true | loudness: adds bars[{bar, startBeat, endBeat, integratedLufs}] for every full bar inside the span (bar 1 starts at beat 0; needs bpm or tempoChanges). |
| `beatsPerBar` | number |  |  | ≥ 1, ≤ 32 | bars, dynamics, spectrum: beats per bar (default 4); dynamics reads the downbeats, the beats that are multiples of it; spectrum numbers its spikes' bars with it (needs bpm or tempoChanges). |
| `nearPeakDb` | number |  |  | ≥ 0.1, ≤ 12 | dynamics: nearPeakRatio counts the samples within this many dB of the peak (default 1). |
| `hfBand` | number[] |  |  | items ≥ 2, items ≤ 2, each ≥ 0, each ≤ 96000 | spectrum: [loHz, hiHz] of the high band whose envelope p50/p99 and spikes are measured (default [4000, 12000]). |
| `spikeDb` | number |  |  | ≥ 1, ≤ 40 | spectrum: a high-band spike stands this many dB above the median of the half second around it (default 8). |
| `maxSpikes` | integer |  |  | ≥ 0, ≤ 200 | spectrum: how many of the strongest spikes to list (default 10); hfSpikes counts all. |
| `channel` | mid\|left\|right\|side |  |  |  | Signal analyzed: mid (L+R)/2 (default), left, right or side (L-R)/2; a mono file's one channel is left and right. loudness: default every channel with BS.1770 weights; a channel is measured as mono. |
| `bands` | array<number>[] |  |  | items ≥ 1, items ≤ 16, each items ≥ 2, each items ≤ 2, each each ≥ 0, each each ≤ 96000 | stereo, pump, bands: [[loHz, hiHz], ...] bands (stereo and pump default [[0,120],[120,500],[500,2000],[2000,6000],[6000,16000]]; bands default sub <60, low 60-250, mid 250-2000, high 2000-8000, air above 8000, named by those edges when set); a band starting at 0 is a low-pass, an upper edge is capped just under Nyquist, a band starting above it is listed in skippedBands. |
| `stepBeats` | number |  |  | ≥ 0.25, ≤ 16 | pump: beats between the analysis windows, each starting on a multiple of it (default 1; needs bpm or tempoChanges, and a span or section inside one tempo). |
| `recoveryDb` | number |  |  | ≥ 0.1, ≤ 12 | pump: the dip has recovered when the band's envelope is within this many dB of its pre-beat level (default 1). |
| `dipWindowMs` | number |  |  | ≥ 5, ≤ 4000 | pump: the dip is the lowest envelope within this many ms of the beat (default 120, at most half of the stepBeats window). |
| `referenceLevel` | pre\|settled |  |  |  | pump: the level dips and recovery are measured against: pre (default) = median envelope 30-10 ms before the beat; settled = 90th percentile over the second half of the window (the level the band reaches again when the beat is long enough, for pumps still recovering at the next beat). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"path": "/tmp/bitwig-capture.wav", "mode": "level"}
```

```json
{"path": "/tmp/ducked.wav", "mode": "level", "bpm": 128, "windowBeats": 1, "reference": "/tmp/dry.wav"}
```

### `audio.compare`

*read-only · client-side, may call the host*

Read-only and offline (no Bitwig; the optional audio extra): measure a, and b, with audio.analyze (modes, default loudness; the same span, sections and channel) and compare. Against ranges (reference .json of version 1, and/or inline targets {mode.field: {min, max}}; level picks the reference level; spectrum and hits take bpm or tempoChanges and hits as audio.analyze does, beatsPerBar (default 4) sets the meter for dynamics' downbeat punch and spectrum's spike bars, and the tempo is never estimated): every range of a measured mode is checked, per section; a field outside min..max is a finding in song.diff's shape (id, node, section, kind different, value, range{lo,hi,median,source}, verdict low|high, deviation{units,amount,rangeWidths}, refs{file}, suggestion null), and a field that could not be measured (null, not finite, absent) is a finding of kind unknown, so pass is never true past one. Findings are ranked by range widths outside, at most limit; summary counts in/low/high/unknown, unranged lists measured fields without a range, unmeasuredRanges lists reference ranges of modes not measured. List fields are compared by name: stereo and pump bands as mode.bands[0-120].field, spectrum bands by centre as spectrum.ltasDb[1000], hit pads by key as hits.pads[36].features.peakDb. Against a previous run (a baseline, b the change): deltas{section,field,before,after,noise,verdict} with verdict closed, improved, worsened or moved, and quiet counting the unchanged (no move past the field's resolution), within_noise (moved no more than the noise) and unknown_noise (no repeat) fields; noise = the larger of twice |a - repeat| and the field's resolution, and needs repeat, a second render of a. When no repeat noise model is supplied, noiseModel is null and rawDeltas surfaces measured non-zero before->after deltas (sorted by magnitude, omitting 1/3-octave series bins) with unverified significance. pass is true when no field is outside its range or unknown and no delta worsened. Ranges are data: genre profiles are files, never defaults. Write a reference file with audio.exportReference. Needs at least one of b, reference or targets; a target must name a measured mode. Reference ranges are {min, max, median, n, p10?, p90?} under levels (mix, group:drums, cat:kick, ...); inline targets replace the reference's ranges of the same fields. Every field not in range is a finding; rangeWidths is the distance outside over max - min (null for a zero-width range, which ranks by its absolute deviation) and findings are ranked by it, unknown last. Only fields a metric declares in its resolution are compared: call and file fields (sampleRate, durationSeconds, span, band edges, stepBeats, beatsPerBar), grid or gate counts (downbeats, loudness.gating.*), time-keyed lists (windows, bars, curves), per-hit rows and spikes are not; bands mode is not offered. A delta verdict is unchanged (no move past the resolution), unknown_noise (no repeat), within_noise, then closed (back inside the range), improved or worsened (nearer or farther) or moved (no range, or inside it); a finding outside the range also carries delta. beatsPerBar (1..32) goes only to the modes that read it. pump, beats in a span or section, hits in beats and a range of a grid-dependent field (dynamics.downbeatPunch*) are invalid_params without bpm or tempoChanges (not both).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sections` | [AnalysisSection](#analysissection)[] |  |  | items ≥ 1, items ≤ 128 | Compare each [{name, startBeat\|startSeconds, endBeat\|endSeconds}] separately; findings name their section. |
| `startBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze from this beat (see offsetBeats). |
| `endBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze up to this beat. |
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze from this time (seconds from the start). |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze up to this time; an end past the input is clamped to it (endClamped). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in before beat 0). Shifts every beat given or reported. |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | The tempo of the render, for beats in spans and sections, pump, and dynamics' downbeat punch; it is never estimated from the audio. |
| `tempoChanges` | array<number>[] |  |  | items ≥ 1, items ≤ 256, each items ≥ 2, each items ≤ 2 | Tempo map [[beat, bpm], ...] in beat order in place of bpm, as audio.analyze takes it. |
| `beatsPerBar` | number |  |  | ≥ 1, ≤ 32 | Beats per bar of the render's meter (default 4), for the downbeats of dynamics' punch and the bars of spectrum's spikes; needs bpm or tempoChanges, and a mode of loudness, dynamics or spectrum. |
| `channel` | mid\|left\|right\|side |  |  |  | Signal analyzed, as audio.analyze. |
| `hits` | [AnalysisHit](#analysishit)[] |  |  | items ≥ 1, items ≤ 4000 | mode hits (required with it, refused without): the note starts of one stem [{beat\|seconds, key?, velocity?}], as audio.analyze takes them; the same hits are measured in every render. |
| `a` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac: the render measured first (the baseline when b is given). |
| `b` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac of the changed render; its values are compared with a's and with the ranges. |
| `repeat` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac of a second render of a's state (A/A): the larger of twice the difference per field and 0 is the noise a delta must exceed; without it a delta is unknown_noise. |
| `modes` | loudness\|stereo\|pump\|dynamics\|level\|spectrum\|hits[] |  |  | items ≥ 1, items ≤ 7 | audio.analyze modes measured (default loudness); fields are named mode.field. |
| `reference` | string |  |  | length ≥ 1, length ≤ 4096 | Absolute .json reference (version 1: levels{level{field{min,max,median,n,p10?,p90?}}}, source) holding the ranges. |
| `level` | string |  |  | length ≥ 1, length ≤ 128 | The reference level to use and the node findings name (default mix). |
| `targets` | object |  |  | entries ≥ 1, entries ≤ 256 | Inline {mode.field: {min, max}} ranges for the level; they replace the reference's ranges of those fields. |
| `limit` | integer |  |  | ≥ 1, ≤ 200 | Findings returned, ranked (default 10); truncated counts the rest. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"a": "/tmp/v1.wav", "reference": "/tmp/ref.json", "modes": ["loudness", "dynamics"]}
```

```json
{"a": "/tmp/v1.wav", "b": "/tmp/v2.wav", "repeat": "/tmp/v1-again.wav"}
```

```json
{"a": "/tmp/mix.wav", "targets": {"loudness.integratedLufs": {"min": -12, "max": -8}}}
```

### `audio.exportReference`

*writes · client-side, may call the host*

Offline (no Bitwig; the optional audio extra): measure each of paths with audio.analyze (modes, default loudness; whole span or one start*/end* span, never sections) and write a version 1 reference .json: per mode.field one range {min, max, median, n, p10?, p90?} over the files that measured it, under level (default mix), source kind runs. outPath must not exist unless overwrite. Returns {outcome: applied, verification: file_readback, path, level, files, fields} (the file is read back as audio.compare reads it); median and inclusive p10/p90 come from the files that measured the field. Use the file as audio.compare reference.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `sections` | [AnalysisSection](#analysissection)[] |  |  | items ≥ 1, items ≤ 128 | Named sections [{name, startBeat\|startSeconds, endBeat\|endSeconds}]; a section past either end of the input is clamped to it (startClamped/endClamped), one outside it is refused. |
| `startBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze from this beat (see offsetBeats). |
| `endBeat` | number |  |  | ≥ -65536, ≤ 65536 | Analyze up to this beat. |
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze from this time (seconds from the start). |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Analyze up to this time; an end past the input is clamped to it (endClamped). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in before beat 0). Shifts every beat given or reported. |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | The tempo of the render, for beats in spans and sections, pump, and dynamics' downbeat punch; it is never estimated from the audio. |
| `tempoChanges` | array<number>[] |  |  | items ≥ 1, items ≤ 256, each items ≥ 2, each items ≤ 2 | Tempo map [[beat, bpm], ...] in beat order in place of bpm, as audio.analyze takes it. |
| `beatsPerBar` | number |  |  | ≥ 1, ≤ 32 | Beats per bar of the render's meter (default 4), for the downbeats of dynamics' punch and the bars of spectrum's spikes; needs bpm or tempoChanges, and a mode of loudness, dynamics or spectrum. |
| `channel` | mid\|left\|right\|side |  |  |  | Signal analyzed, as audio.analyze. |
| `hits` | [AnalysisHit](#analysishit)[] |  |  | items ≥ 1, items ≤ 4000 | mode hits (required with it, refused without): the note starts of one stem [{beat\|seconds, key?, velocity?}], as audio.analyze takes them; the same hits are measured in every render. |
| `paths` | string[] | yes |  | items ≥ 1, items ≤ 64, each length ≥ 1, each length ≤ 4096 | Absolute .wav/.flac renders the ranges are built from (the reference tracks, or finished runs). |
| `outPath` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .json path of the reference to write (refused if it exists unless overwrite). |
| `overwrite` | boolean |  |  | = true | Replace an existing outPath. |
| `modes` | loudness\|stereo\|pump\|dynamics\|level\|spectrum\|hits[] |  |  | items ≥ 1, items ≤ 7 | audio.analyze modes measured (default loudness); ranges are named mode.field. |
| `level` | string |  |  | length ≥ 1, length ≤ 128 | The reference level the ranges are stored under (default mix). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"paths": ["/tmp/ref1.wav", "/tmp/ref2.wav"], "outPath": "/tmp/ref.json", "modes": ["loudness"]}
```

### `audio.excerpt`

*writes · client-side, may call the host*

Offline (no Bitwig; the optional audio extra): cut one span of an absolute .wav/.flac into a listenable 32-bit float WAV at outPath (an absolute .wav, or an existing directory that gets a derived name; an existing file is refused unless overwrite). The span is startSeconds/endSeconds or startBar/endBar (bar 1 at beat 0, endBar is where the span ends, so bars 5-8 are 5..9; bars need bpm or tempoChanges, beatsPerBar default 4, offsetBeats), clamped to the file (startClamped/endClamped). channel stereo (default), left, right, mid or side writes 2 or 1 channels; fadeMs adds a linear fade at both edges. The written file is read back before returning: the RIFF size, the data chunk size and the frame count must match what was cut, else the file is deleted and the call fails (job_failed) rather than returning a broken file. Returns outcome applied, verification file_readback, path, startSeconds/endSeconds (exact frames), startFrame/endFrame in the source, startBar/endBar (with tempo), channelMode, channels, sampleRate, frames, durationSeconds. monitor (preset and/or highpassHz, lowpassHz, order, mono, gainDb) simulates a small speaker: mono fold, then the Butterworth filters, then gainDb; the result's monitor holds the effective numbers, simulated true, the output layout and silent (every written float32 sample is exactly 0); peakDbfs and warnings report a peak above full scale (the gain is never changed). Cutoffs are each filter stage's -3 dB points; the slope is nominal and asymptotic; mono with channel=stereo writes 2 identical channels (use channel=mid for one).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Span start in seconds from the file start. |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Span end in seconds. |
| `startBar` | number |  |  | ≥ -4096, ≤ 4096 | Span start at the start of this bar (bar 1 starts at beat 0; needs bpm or tempoChanges). |
| `endBar` | number |  |  | ≥ -4096, ≤ 4096 | Span end at the start of this bar, so startBar 5, endBar 9 is bars 5-8 (needs bpm or tempoChanges). |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | Tempo of the render; places bars and is never estimated. |
| `tempoChanges` | array<number>[] |  |  | items ≥ 1, items ≤ 256, each items ≥ 2, each items ≤ 2 | Tempo map [[beat, bpm], ...] in beat order in place of bpm. |
| `beatsPerBar` | number |  |  | ≥ 1, ≤ 32 | Beats per bar (default 4). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in). |
| `fadeMs` | number |  |  | ≥ 0, ≤ 500 | Fade length in ms (excerpt: linear fade in and out at the edges, default 0; ab: crossfade centered on each switch and fade at the edges, default 20). |
| `monitor` | [MonitorArgs](#monitorargs) |  |  |  | Simulate a small or narrow-band playback device: mono fold, then high-pass and low-pass, then (ab) the loudness match, then gainDb; the same for both sides of ab. Give a preset and/or highpassHz, lowpassHz, order, mono, gainDb. The result echoes the effective numbers under monitor (simulated: true): conclusions hold for that condition only. |
| `outPath` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav path to write, or an existing directory (the file name is then derived from the inputs). |
| `overwrite` | boolean |  |  | = true | Replace an existing file; refused by default. |
| `path` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac to cut from. |
| `channel` | stereo\|left\|right\|mid\|side |  |  |  | stereo (default: left and right), or one mono signal: left, right, mid (L+R)/2 or side (L-R)/2. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"path": "/tmp/mix.wav", "bpm": 128, "startBar": 9, "endBar": 13, "channel": "side", "outPath": "/tmp/listen"}
```

### `audio.ab`

*writes · client-side, may call the host*

Offline (no Bitwig; the optional audio extra): one WAV that switches between two renders of the same music on bar boundaries, level-matched, for a listening A/B. The shared span (startSeconds/endSeconds or startBar/endBar, as audio.excerpt) is cut into segments of segmentBars (default 4, needs bpm or tempoChanges) or segmentSeconds; segment 1 plays a, segment 2 plays b, and so on, all at the same musical time (mode replay plays each segment from a, then from b), with every edge computed from the exact span start and rounded to a frame once. Switches are linear (default) or equal_power crossfades of fadeMs (default 20) centered on the boundary; aOffsetSeconds/bOffsetSeconds align renders with different lead-ins. Segments are counted from the span start. Loudness is the integrated BS.1770 loudness audio.analyze measures: gain fixed (default) = one gain for all of b (a's loudness minus b's over the whole span), segment = each b segment matched to a's segment. a and b need the same sample rate and channel count and must cover the span (else invalid_params); silence in the whole span, or in a segment with gain segment, or a segment under 0.4 s with gain segment, cannot be matched (invalid_params naming it; fixed gain reports lufs null for such a segment); result warnings lists a peak above full scale. blind=true randomizes whether a or b is X, labels the segments X and Y, and keeps the mapping out of the result: it is only in the manifest file (outPath with .json). The manifest is written next to the WAV and is also the result's content when not blind: segments[{index, label, file, outStartFrame, outEndFrame, sourceStartFrame, sourceEndFrame, outStartSeconds, outEndSeconds, sourceStartSeconds, sourceEndSeconds, gainDb (applied), lufs (the segment's source, before the gain)}], loudness {aLufs, bLufs}, gain mode, fadeMs, mode, crossfade, peakDbfs of the output and warnings. The WAV is 32-bit float (no clipping from the gain) and verified by reading it back as audio.excerpt does. Existing files are refused unless overwrite. monitor (as audio.excerpt) is applied to both a and b before the loudness is measured and matched, so the match is on what is heard; gainDb then scales the whole output; the manifest and result carry monitor with the effective numbers and simulated true.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 | Span start in seconds from the file start. |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 | Span end in seconds. |
| `startBar` | number |  |  | ≥ -4096, ≤ 4096 | Span start at the start of this bar (bar 1 starts at beat 0; needs bpm or tempoChanges). |
| `endBar` | number |  |  | ≥ -4096, ≤ 4096 | Span end at the start of this bar, so startBar 5, endBar 9 is bars 5-8 (needs bpm or tempoChanges). |
| `bpm` | number |  |  | ≥ 20, ≤ 666 | Tempo of the render; places bars and is never estimated. |
| `tempoChanges` | array<number>[] |  |  | items ≥ 1, items ≤ 256, each items ≥ 2, each items ≤ 2 | Tempo map [[beat, bpm], ...] in beat order in place of bpm. |
| `beatsPerBar` | number |  |  | ≥ 1, ≤ 32 | Beats per bar (default 4). |
| `offsetBeats` | number |  |  | ≥ -65536, ≤ 65536 | The beat at second 0 (default 0; -4 = one 4/4 bar of lead-in). |
| `fadeMs` | number |  |  | ≥ 0, ≤ 500 | Fade length in ms (excerpt: linear fade in and out at the edges, default 0; ab: crossfade centered on each switch and fade at the edges, default 20). |
| `monitor` | [MonitorArgs](#monitorargs) |  |  |  | Simulate a small or narrow-band playback device: mono fold, then high-pass and low-pass, then (ab) the loudness match, then gainDb; the same for both sides of ab. Give a preset and/or highpassHz, lowpassHz, order, mono, gainDb. The result echoes the effective numbers under monitor (simulated: true): conclusions hold for that condition only. |
| `outPath` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav path to write, or an existing directory (the file name is then derived from the inputs). |
| `overwrite` | boolean |  |  | = true | Replace an existing file; refused by default. |
| `a` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac: the render played in the A segments (the loudness reference). |
| `b` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute .wav/.flac: the render played in the B segments, gained to match a. |
| `segmentBars` | number |  |  | > 0, ≤ 64 | Bars per segment (default 4; needs bpm or tempoChanges). |
| `segmentSeconds` | number |  |  | ≥ 0.5, ≤ 600 | Seconds per segment, in place of segmentBars (no tempo needed). |
| `gain` | fixed\|segment |  |  |  | fixed (default): one gain for all of b, from the integrated loudness of both over the whole span; segment: each b segment is matched to the a segment at the same time. |
| `mode` | alternate\|replay |  |  |  | alternate (default): the music runs on and each segment switches file. replay: each segment plays from a, then again from b, so both sides of a switch are the same music (the output is twice the span). |
| `crossfade` | linear\|equal_power |  |  |  | linear (default; two versions of one mix are correlated, so the sum keeps the level) or equal_power (sin/cos; lifts the level of correlated material by up to 3 dB mid-fade). |
| `aOffsetSeconds` | number |  |  | ≥ -3600, ≤ 3600 | Span time t is at t + this in a (default 0), to align renders with different lead-ins; seconds. |
| `bOffsetSeconds` | number |  |  | ≥ -3600, ≤ 3600 | Span time t is at t + this in b (default 0); b delayed by 0.5 s needs 0.5. |
| `blind` | boolean |  |  | = true | Randomize which render is X and which Y; the result and the audio name only X and Y, the mapping is in the manifest file. |
| `seed` | integer |  |  | ≥ 0, ≤ 2147483648 | Blind: seed of the draw (default random). |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"a": "/tmp/v1.wav", "b": "/tmp/v2.wav", "bpm": 128, "startBar": 9, "endBar": 25, "outPath": "/tmp/ab.wav"}
```

### `actions.list`

*read-only · host call · rows under `actions`*

List native host Action IDs, names and categories (catalog is several hundred rows: filter with query/category). A page holds limit rows (default 100) from offset; total counts every match, complete is true only when one page from offset 0 held them all, rows are {actionId, name, category {id, name} | null} from Application.getActions() (the host's current IDs and localized names, not guessed command names), and nextOffset, present while more follow, is the offset of the next page. Availability does not prove completion in the current UI context.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `query` | string |  |  | length ≥ 1, length ≤ 4096 | Case-insensitive substring of actionId or name. |
| `category` | string |  |  | length ≥ 1, length ≤ 4096 | Exact category id or name, case-insensitive. |
| `limit` | integer |  | `100` | ≥ 1, ≤ 1000 |  |
| `offset` | integer |  | `0` | ≥ 0, ≤ 100000 | Matching actions to skip: a previous nextOffset. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"query": "scene", "limit": 20}
```

### `actions.invoke`

*writes · host call · inspect with `context.get`*

Invoke one exact ID from actions.list in the current host/UI context. May edit the project or open a dialog. Quit closes every open tab and only the current tab is observable, so it always needs discardUnsavedChanges=true; Close needs the current tab observed saved (projectModified=false) or discardUnsavedChanges=true. Consent comes from the user only. New/Open open another tab and are not guarded. An absent ID is unknown_name; Quit without consent is unsaved_changes. Returns {outcome sent, actionId} only, never completion (a dispatched save/export Action is not proof of a written file; actions may depend on selection/focus or open dialogs); no retries, polling or GUI fallback; inspect state before another write and do not blindly retry.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `actionId` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `discardUnsavedChanges` | boolean |  |  |  | Only with explicit user consent: allow Quit/Close/New/Open when the project is not observed saved. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"actionId": "from-actions.list"}
```

### `dialog.answer`

*changes state, not content · host call · inspect with `status`*

Answer the modal dialog Bitwig shows (status.dialog {title, message, buttons}; while one is open status says projectReady=false, projectReadyReason modal_dialog, and project writes are refused dialog_open, the message naming the dialog). Presses button through Bitwig's own dialog actions; pass expect {title} to answer only the dialog you read. What a button does is the dialog's, so ask the user unless the answer is part of their request. Refused (nothing pressed): no dialog open (target_not_found), a button the dialog does not show (invalid_params), another title (target_changed). outcome applied once that dialog is observed closed (verification native_readback); dialog then names one that opened next. Not observed closed: outcome unknown, held until ack after you inspect status (reason not_observed, with the dialog hold); never answer again blindly. The result also carries answered (the dialog pressed).

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `button` | yes\|no\|ok\|cancel | yes |  |  | The button to press, one of status.dialog.buttons. |
| `expect` | [DialogExpect](#dialogexpect) |  |  |  |  |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"button": "no", "expect": {"title": "Import Tempo Automation"}}
```

### `batch`

*writes · client-side, may call the host*

Run several writes in order as one call: calls=[{method, params}]. Every call is validated first; if any is refused nothing runs and the error's entries has one row per call (the refusal, or not_applied/not_reached). Arranger clips.insert calls in the same batch are also checked against each other before dispatch, reporting every overlapping clip in one conflict/overlap refusal. When expectViewHash is given, song.view (level 0) is read before dispatch and a mismatch refuses the batch with stale/target_changed without running any write. Then they run in order, continue past applied, already_matched and sent, and stop at the first error or other outcome. The result has exactly one entry per call, in order: each call's own result, an error as not_applied with its reason and error, and not_applied/not_reached for every call after the stop. outcome is the worst entry and verification follows the leaf rule (repeated only when every applied entry names the same one); a stop carries reason and next (resend only the calls not done; never an unknown one); when the stopping entry has its own next (a composed call whose first step already applied), the batch next quotes it instead of telling you to resend. Reads, ack and batch cannot be batched. Later calls cannot use refs an earlier call returns: send those in a second batch.

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `calls` | [BatchCall](#batchcall)[] | yes |  | items ≥ 1, items ≤ 1024 | The calls, run in this order. Each is a write; never batch, a read or ack. |
| `expectViewHash` | string |  |  | length ≥ 1, length ≤ 4096 | Optional source.viewHash from an earlier song.view (level 0). Checked before any write runs; a mismatch refuses the batch with stale/target_changed and observed.viewHash. |
| `timeoutMs` | integer |  | `5000` | ≥ 100, ≤ 10000 |  |

```json
{"calls": [{"method": "tracks.set", "params": {"target": {"kind": "track", "id": "12345678-1234-1234-1234-123456789abc", "name": "Lead"}, "mute": true}}, {"method": "transport.set", "params": {"tempo": 120.0}}]}
```

### Shared types

#### `AfterDevice`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `after` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |

#### `AfterTrack`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `after` | [TrackRef](#trackref) | yes |  |  |  |

#### `AnalysisHit`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number |  |  | ≥ -65536, ≤ 65536 | Note start in beats (needs bpm or tempoChanges; offsetBeats applies). |
| `seconds` | number |  |  | ≥ 0, ≤ 3600 | Note start in seconds from the file start. |
| `key` | integer |  |  | ≥ 0, ≤ 127 | Pad or note key; hits of one key form one pad. |
| `velocity` | integer |  |  | ≥ 1, ≤ 127 | Echoed in the hit row. |

#### `AnalysisSection`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string | yes |  | length ≥ 1, length ≤ 64 |  |
| `startBeat` | number |  |  | ≥ -65536, ≤ 65536 |  |
| `endBeat` | number |  |  | ≥ -65536, ≤ 65536 |  |
| `startSeconds` | number |  |  | ≥ 0, ≤ 3600 |  |
| `endSeconds` | number |  |  | ≥ 0, ≤ 3600 |  |

#### `ArrangerClipRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "clip" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `lane` | string | yes |  | = "main" |  |
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `ArrangerDestination`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |

#### `ArrangerMove`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |
| `track` | [TrackRef](#trackref) |  |  |  | Another track to move the clip to; omitted keeps its own track. |

#### `ArrangerRange`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `range` | [TimeRange](#timerange) | yes |  |  |  |

#### `AuditionItem`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `insert` | [Insert](#insert) | yes |  |  | The insert object of a presets.search or devices.catalog row, unchanged. |

#### `AuditionScan`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `low` | integer |  |  | ≥ 0, ≤ 127 | Lowest key scanned (default 0). |
| `high` | integer |  |  | ≥ 0, ≤ 127 | Highest key scanned (default 127). |
| `step` | integer |  |  | ≥ 1, ≤ 127 | Keys between scanned keys (default 1). |
| `duration` | number |  |  | > 0, ≤ 64 | Beats each scanned note is held (default 0.5). |
| `gap` | number |  |  | ≥ 0, ≤ 64 | Beats of silence after each scanned note (default 0.5); a long attack or release needs more. |
| `velocity` | integer |  |  | ≥ 1, ≤ 127 | Velocity of every scanned note (default 100). |

#### `AuditionTrackItem`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) | yes |  |  | A track of the project (tracks.list ref): its copy, made by tracks.duplicate, plays the test material through the track's own device chain. |

#### `AutomationClipPlace`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 | Beat (quarter note) where the clip starts on the arrangement. |
| `length` | number | yes |  | ≥ 9.5367431640625e-07, ≤ 4194304 | Its length in beats. |

#### `AutomationPoint`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number | yes |  | ≥ 0, ≤ 4194304 | Position in beats (quarter notes): from the arrangement start; with a launcher scope.clip from the clip start; with scope.automationClip or an arranger scope.clip in the automation clip's content beats (it plays at start + beat - playStart). |
| `value` | number \| [Display](#display) | yes |  | number: ≥ 0, ≤ 1 | The normalized 0..1 value a read returned, or {display: "800 Hz"} in the form the parameter displays (a bare number reads in the unit it shows). |
| `interpolation` | linear\|hold |  |  |  | Omitted: linear for a new point and with range; without range an updated point keeps its interpolation. |
| `curve` | number |  |  | ≥ -1.0, ≤ 1.0 | Bend of the segment from this point to the next, -1..1 (0 straight). Omitted: 0 for a new point and with range; without range an updated point keeps its curve. |
| `spread` | number |  |  | ≥ 0, ≤ 1 | Range, normalized like value, in which the point lands anew on each pass (Bitwig's Spread); 0 none. Continuous lanes only. Omitted: 0 for a new point and with range; without range an updated point keeps its spread. |

#### `AutomationRange`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |
| `end` | number | yes |  | ≥ 0, ≤ 4194304 |  |

#### `AutomationScope`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `clip` | [LauncherClipRef](#launcherclipref) \| [ArrangerClipRef](#arrangerclipref) |  |  |  | A note or audio clip on the target's track, as launcher.list or arranger.list read it: its own automation clip on the target's lane (a launcher clip's in the automation slot under it, an arranger clip's at exactly its place). |
| `automationClip` | [AutomationClipPlace](#automationclipplace) |  |  |  | An arranger automation clip on the target's lane by its place, as automationClips of an arranger read lists it. |

#### `AutomationShift`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `range` | [AutomationRange](#automationrange) | yes |  |  | Beats [start, end] to move, start < end. Steps at the edges preserve the lane outside. At beat 0 only the shifted value is written. |
| `offset` | number |  | `0` |  | Added to each displayed number in its base unit (dB, Hz, s, %; the number of automation.points.get display, kHz counts as 1000 Hz): -3 on a volume lane lowers it by 3 dB. Default 0. |
| `scale` | number |  | `1` |  | Multiplies the displayed number before offset is added (0.5 halves -12 dB to -6 dB). Default 1. |

#### `BarSpan`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `from` | integer | yes |  | ≥ -65536, ≤ 65536 | The first song bar. |
| `to` | integer | yes |  | ≥ -65536, ≤ 65536 | The last song bar. |

#### `BatchCall`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `method` | string | yes |  | length ≥ 1, length ≤ 4096 | A write method, e.g. tracks.set. |
| `params` | object |  |  |  | That method's arguments; omit for none. MCP takes no timeoutMs here. |

#### `BeforeDevice`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `before` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |

#### `BeforeTrack`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `before` | [TrackRef](#trackref) | yes |  |  |  |

#### `ChainDeviceRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "device" |  |
| `chain` | [ChainRef](#chainref) | yes |  |  |  |
| `index` | integer | yes |  | ≥ 0, ≤ 15 |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `ChainExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `volume` | number |  |  | ≥ 0, ≤ 1 |  |
| `pan` | number |  |  | ≥ 0, ≤ 1 |  |
| `mute` | boolean |  |  |  |  |
| `solo` | boolean |  |  |  |  |
| `active` | boolean |  |  |  |  |

#### `ChainRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "chain" |  |
| `device` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `id` | string | yes |  |  |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `ClipExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string |  |  |  |  |
| `length` | number |  |  |  |  |
| `loop` | [LoopExpect](#loopexpect) |  |  |  |  |
| `nextAction` | stop\|return_to_arrangement\|return_to_previous_clip\|play_next\|play_previous\|play_first\|play_last\|play_random\|play_other\|round_robin\|play_first_in_block\|play_last_in_block\|play_random_in_block\|play_other_in_block\|round_robin_in_block\|play_first_in_previous_block\|play_random_in_previous_block\|play_first_in_next_block\|play_random_in_next_block\|play_first_in_other_block\|play_random_in_other_block |  |  |  |  |
| `nextActionEnabled` | boolean |  |  |  |  |
| `nextActionLinkToLoop` | boolean |  |  |  |  |
| `nextActionLoopCount` | integer |  |  |  |  |
| `nextActionDelay` | number |  |  |  |  |

#### `ClipNote`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number | yes |  | ≥ 0, ≤ 4194304 | Onset in beats from the clip start. |
| `pitch` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `velocity` | integer | yes |  | ≥ 1, ≤ 127 | MIDI velocity 1..127. |
| `duration` | number | yes |  | ≥ 9.5367431640625e-07, ≤ 4096 |  |
| `channel` | integer |  |  | ≥ 0, ≤ 15 | MIDI channel 0..15; omitted means 0. |
| `chance` | number \| null |  |  | ≥ 0, ≤ 1 | Chance 0..1 that the note plays (Bitwig rolls it per loop pass); 1 or null: off. |
| `velocitySpread` | number \| null |  |  | ≥ 0, ≤ 1 | Random velocity range 0..1 around velocity; null: 0. |
| `releaseVelocity` | integer \| null |  |  | ≥ 0, ≤ 127 | Note-off velocity 0..127; null: 100. |
| `repeat` | [Repeat](#repeat) \| null |  |  |  | Repeats {count, curve, velocityEnd, velocityCurve}; null: off. |
| `recurrence` | [Recurrence](#recurrence) \| null |  |  |  | Recurrence {length 1..8, mask}; null: off. |
| `occurrence` | always\|first\|not_first\|prev\|not_prev\|prev_channel\|not_prev_channel\|prev_key\|not_prev_key\|fill\|not_fill \| null |  |  |  | Play condition: always, first, not_first, prev, not_prev, prev_channel, not_prev_channel, prev_key, not_prev_key, fill, not_fill; null: off. |
| `muted` | boolean \| null |  |  |  | A muted note does not play; null: false. |
| `timbre` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `pressure` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1; native only; null: 0. |
| `pan` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `gain` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1 (0.5 = 0 dB); native only; null: 0.5. |
| `transpose` | number \| null |  |  | ≥ -96, ≤ 96 | Expression at the note start in semitones -96..96; native only; null: 0. Heard only where the instrument pitches the note: a Sampler sample or zone with keyTracking off, or a slice picked by key, ignores it (devices.sampler.set, devices.sampler.zones.set). |

#### `CollectArgs`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `external` | boolean |  |  |  | Copy samples from outside any project folder or installed package. |
| `packaged` | boolean |  |  |  | Copy samples that belong to an installed package (Bitwig's sound content). |

#### `DeviceParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `name` | string |  |  | length ≤ 4096 |  |

#### `DialogExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `title` | string | yes |  | length ≥ 1, length ≤ 4096 | The title status.dialog showed: another dialog is refused (target_changed). |

#### `Display`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `display` | string | yes |  | length ≥ 1, length ≤ 4096 |  |

#### `ExpectedInputEntry`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) |  |  |  | A track ref in the current 1024-track window (tracks.list), a group included. |
| `name` | string |  |  | length ≤ 4096 | Exact (possibly empty) name of a kind other entry from the get (compared), or a hardware entry's display name (not compared). |
| `nativeType` | string |  |  | length ≥ 1, length ≤ 4096 | nativeType of a kind other entry from the get; optional, only with kind other. |
| `id` | string |  |  | length ≥ 1, length ≤ 256 | The stable id of a hardware entry from tracks.routing.get includeChoices: an audio input bus UUID, or controllerUUID/instance/noteInputIndex for a controller's note input; only with a hardware kind. |
| `kind` | none\|pre_fader\|post_fader\|track_notes\|all_ins\|computer_keyboard\|onscreen_keyboard\|hardware_audio_input\|hardware_note_input\|other | yes |  |  |  |

#### `ExpectedOutputEntry`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) |  |  |  | A track ref in the current 1024-track window (tracks.list), a group included. |
| `name` | string |  |  | length ≤ 4096 | Exact (possibly empty) name of a kind other entry from the get (compared), or a hardware entry's display name (not compared). |
| `nativeType` | string |  |  | length ≥ 1, length ≤ 4096 | nativeType of a kind other entry from the get; optional, only with kind other. |
| `kind` | none\|track_audio_input\|track_note_input\|other | yes |  |  |  |

#### `Fade`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `length` | number |  |  | ≥ 0, ≤ 65536 | Length in beats; 0 is no fade. Fade in plus fade out fit the clip. |
| `shape` | slope\|sCurve |  |  |  | The curve: slope (linear) or sCurve. |
| `level` | number |  |  | ≥ 0, ≤ 4 | The linear gain at the fade's midpoint: 1 (the default) is the Inspector's 0.0 dB, 0.5 is -6 dB, 2 is +6 dB, 0 is -inf dB. |

#### `GridApplyBlock`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `params` | object |  |  |  | Parameter name -> default (a list for step arrays); params values of the form '${name}' (whole value) take it, or the instance's args value. |
| `modules` | [GridApplyModule](#gridapplymodule)[] | yes |  | items ≥ 1, items ≤ 1024 | Modules with local names and positions relative to the instance (no nesting). |
| `connections` | [GridApplyConnection](#gridapplyconnection)[] |  |  | items ≤ 4096 | Cables between the block's own modules, by local names. |

#### `GridApplyConnection`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `from` | string | yes |  | length ≥ 3, length ≤ 2048 | Source output 'module name.PORT_KEY' (split on the last '.'). |
| `to` | string | yes |  | length ≥ 3, length ≤ 2048 | Target input 'module name.PORT_KEY'. |

#### `GridApplyDisplay`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `display` | string | yes |  | length ≥ 1, length ≤ 64 | Text with explicit unit, e.g. '1.2 kHz'; float parameters only. |

#### `GridApplyFile`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `file` | string | yes |  | length ≥ 1, length ≤ 4096 | Absolute path of the file to load. |

#### `GridApplyInstance`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `block` | string | yes |  | length ≥ 1, length ≤ 1024 | Key of a block in blocks. |
| `prefix` | string |  |  | length ≤ 1024 | Prepended to every local module name (e.g. 'D1: '); instances need distinct prefixes. |
| `dx` | integer |  |  | ≥ -2147483648, ≤ 2147483647 | Offset added to every module x (default 0). |
| `dy` | integer |  |  | ≥ -2147483648, ≤ 2147483647 | Offset added to every module y (default 0). |
| `args` | object |  |  |  | Values for the block's params. |

#### `GridApplyLabel`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `label` | string | yes |  | length ≥ 1, length ≤ 1024 | Enum option label, e.g. '16th'. |

#### `GridApplyModule`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string | yes |  | length ≥ 1, length ≤ 1024 | Identity: the module's customName, unique and non-empty within the device. |
| `type` | string |  |  | length ≥ 1, length ≤ 128 | Catalog module name (e.g. 'Multiply'); exactly one of type or typeId. |
| `typeId` | string |  |  |  | Canonical MODULE type UUID discovered with grid.describe, not a module instanceId or file path; the host verifies catalog membership. |
| `x` | integer |  |  | ≥ -2147483648, ≤ 2147483647 | Required with type or typeId; a partial entry has none. |
| `y` | integer |  |  | ≥ -2147483648, ≤ 2147483647 | Required with type or typeId; a partial entry has none. |
| `params` | object |  |  |  | parameterId -> raw value, {display:'1.2 kHz'}, {label:'16th'}, {steps:[1,0,0.5]} (step arrays: first entries written, rest unchanged) or a string (string panels, e.g. Comment TEXT; at most 1024 UTF-16 units, multi-line ok). |
| `replace` | boolean |  |  |  | If a module with this name exists with another type, replace it in place with this type (Bitwig's Replace Module: position and the cords of shared port keys are kept); with sample or wavetable, also reload a module of the same type from the file (default: refuse another type, keep the content of the same type). |
| `sample` | [GridApplyFile](#gridapplyfile) |  |  |  | type Sampler only: {file} of a .multisample or .sfz file the Sampler is loaded from when it is inserted, or replaced (replace:true); plain audio files are refused, the Grid loader does not take them. A .sfz's sample= paths resolve relative to the .sfz's folder (an absolute one is appended to it), as in Bitwig. Not read back: grid.export does not show it and a re-apply keeps an existing module's sample unless replace is true. |
| `wavetable` | [GridApplyFile](#gridapplyfile) |  |  |  | type Wavetable only: {file} of a .wt wavetable, loaded like sample. |

#### `GridApplySteps`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `steps` | number[] \| string | yes |  | string: pattern `^\$\{[A-Za-z0-9_]+\}$` | Step-array parameter (Steps/Pitches/Gates/Probabilities/Accents): entries from step 0, 1..256 finite numbers within -128..128, at most the live arrayLength; or a whole-value '${name}' block placeholder for such a list. |

#### `GridModuleRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "gridModule" |  |
| `device` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `id` | string | yes |  |  |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `GridParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [GridModuleRef](#gridmoduleref) | yes |  |  |  |
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 | The parameter key: a key of the module's params in the grid.export spec (includeParams 'all' lists every one), or of grid.describe. |
| `name` | string |  |  | length ≤ 4096 |  |

#### `GridVoicingFields`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `voices` | integer |  |  | ≥ 1, ≤ 64 | Voice count 1..64. |
| `voiceStacking` | integer |  |  | ≥ 1, ≤ 16 | Voice stacking 1..16. |
| `monoMode` | true_mono\|digi_mono |  |  |  | Stored mono mode: true_mono, or digi_mono (alternating voices). It is what plays when voices is 1. |
| `retriggerMode` | never\|on_note_on\|always |  |  |  | Retrigger: never, on_note_on or always. |
| `notePriority` | last\|high\|low |  |  |  | Note priority: last, high or low. |
| `legatoGlide` | boolean |  |  |  | Legato glide. |
| `stealSameKey` | boolean |  |  |  | Steal voices on the same key. |
| `allowOverlappingNotes` | boolean |  |  |  | Allow overlapping notes. |

#### `InitialMapping`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `amount` | number |  |  |  | Modulation depth in the target's own value units, not normalized (measured audibly on Polysynth Pitch on Bitwig 6.1.4 and 6.1.7: semitones, so 12 is an octave); negative inverts. Up to the target's modulationRange (its whole span in those units, read back on each mapping); beyond it rejects, nothing is clamped. Exactly one of amount or depth. |
| `depth` | number |  |  | ≥ -1, ≤ 1 | Modulation depth as a fraction of the target's whole span (its modulationRange), -1..1: 0.5 sweeps half of the control's range whatever its units, so 0.25 on a filter cutoff is a quarter of its range; negative inverts. The extension writes depth x modulationRange as the amount; the mapping reads back both. Exactly one of amount or depth. |
| `target` | [GridParameterRef](#gridparameterref) \| [ModulatorParameterRef](#modulatorparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [RemoteParameterRef](#remoteparameterref) \| [MixerParameterRef](#mixerparameterref) | yes |  |  | A parameter ref: of the device itself (parameters.list), of its Grid modules (grid.export) or modulators (modulators.list), one of its Remote Controls (devices.remote.get: the parameter the control drives, also one of a device inside it, such as Polymer's filter cutoff), or a parameter of another device, a root device or one inside a chain (parameters.list), as far as Bitwig lets the modulator reach. From a Track Controls modulator: a device parameter, a track's volume or pan (tracks.get) or another of its modulators' controls, anywhere Bitwig lets that modulator reach (its track and the tracks inside it; the master track's: the whole project). |
| `outputId` | string |  |  | length ≤ 1024 | Source output id from modulators.list; may be omitted when the modulator has exactly one output. |
| `transfer` | linear\|rectify_pos\|rectify_neg\|abs_linear\|inv_abs_linear\|cubic\|inv_cubic |  |  |  | linear, rectify_pos/rectify_neg (keep one half), abs_linear, inv_abs_linear, cubic, inv_cubic. Omitted keeps an existing mapping's transfer; a new mapping gets linear. |
| `enabled` | boolean |  |  |  | Omitted keeps an existing mapping's state; a new mapping is enabled. |

#### `InputEntry`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) |  |  |  | A track ref in the current 1024-track window (tracks.list), a group included. |
| `id` | string |  |  | length ≥ 1, length ≤ 256 | The stable id of a hardware entry from tracks.routing.get includeChoices: an audio input bus UUID, or controllerUUID/instance/noteInputIndex for a controller's note input; only with a hardware kind. |
| `name` | string |  |  | length ≤ 4096 | Display name of a hardware entry as the get reported it (informational, not compared). |
| `kind` | none\|pre_fader\|post_fader\|track_notes\|all_ins\|computer_keyboard\|onscreen_keyboard\|hardware_audio_input\|hardware_note_input | yes |  |  | none; pre_fader/post_fader (audio) or track_notes of another track; all_ins, computer_keyboard, onscreen_keyboard (notes); hardware_audio_input (an audio input bus) or hardware_note_input (a controller's note input) by id. |

#### `Insert`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | bitwig\|vst2\|vst3\|clap\|file | yes |  |  |  |
| `id` | string |  |  | length ≥ 1, length ≤ 4096 |  |
| `path` | string |  |  | length ≥ 1, length ≤ 4096 |  |

#### `InsertLoop`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `length` | integer | yes |  | ≥ 1, ≤ 4096 | Loop length and playback stop of the new clip. |

#### `Intent`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `intent` | integer | yes |  | = 1 | The schema version. |
| `timeline` | [IntentTimeline](#intenttimeline) \| null |  |  |  |  |
| `song` | [IntentSong](#intentsong) \| null |  |  |  |  |
| `sections` | [IntentSection](#intentsection)[] |  |  | items ≤ 4096 | Level 0. |
| `tracks` | object |  |  | entries ≤ 4096 | Level 0, by track name. |
| `bars` | object |  |  | entries ≤ 4096 | Level 1, by bar or range. |
| `notes` | object |  |  | entries ≤ 4096 | Level 2, by track name ("*": every track). |
| `mix` | object |  |  | entries ≤ 4096 | Level 3, by track name. |
| `energy` | [IntentEnergy](#intentenergy)[] |  |  | items ≤ 4096 | Relative integrated loudness between sections in LU; compared when song.diff receives audioPath or analyzeTreeRun. |
| `tolerance` | [IntentTolerance](#intenttolerance) \| null |  |  |  | Defaults for this document; the code holds none. |
| `truncated` | [IntentTruncated](#intenttruncated) \| null |  |  |  | A partial lock: the export was cut at a bar line, so the bars in nextBars are not expected (absent means no expectation; the diff ignores this field). Export again with bars/maxNotes to lock them. |

#### `IntentAutomation`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `parameter` | [IntentParameter](#intentparameter) | yes |  |  |  |
| `bars` | string | yes |  | pattern `^-?\d{1,5}(-\d{1,5})?$` |  |
| `direction` | rise\|fall\|flat \| null |  |  |  | The lane's value at the end of the bars against its value at their start, within tolerance.parameter. |
| `range` | number[] \| null |  |  | items ≥ 2, items ≤ 2 | Normalized [low, high]: the lane's lowest and highest value there. |

#### `IntentBar`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `layers` | string[] |  |  | items ≤ 4096, each length ≥ 1, each length ≤ 256 | The complete set of tracks that sound in these bars. |
| `chord` | string \| null |  |  | length ≥ 1, length ≤ 64 | A chord symbol ("F", "Dm7", "Bb/D"): its tones against the bar's chord. |

#### `IntentDevice`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string | yes |  | length ≥ 1, length ≤ 256 |  |

#### `IntentEnergy`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `section` | string | yes |  | length ≥ 1, length ≤ 256 |  |
| `vsSection` | string | yes |  | length ≥ 1, length ≤ 256 |  |
| `deltaLu` | number[] | yes |  | items ≥ 2, items ≤ 2 | [low, high] loudness difference in LU. |

#### `IntentLevel`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `db` | number \| null |  |  | ≥ -120, ≤ 24 | Target level in dB. |
| `value` | number \| null |  |  | ≥ 0, ≤ 1 | Target normalized level 0..1. |

#### `IntentMix`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `volume` | number \| string \| [IntentLevel](#intentlevel) \| null |  |  | number: ≥ -120, ≤ 24 | Track fader level: normalized 0..1, dB (<0 or >1), '-6 dB'/'-inf dB', or {db\|value}. |
| `pan` | number \| null |  |  | ≥ -1, ≤ 1 | Track pan position: -1 (left) .. 0 (centre) .. 1 (right). |
| `sends` | object \| [IntentSend](#intentsend)[] \| null |  |  | array<IntentSend>: items ≤ 4096 | Track sends: {name: level} or [{name\|target, level?, enabled?, preFader?}]. |
| `devices` | [IntentDevice](#intentdevice)[] |  |  | items ≤ 4096 | An ordered subsequence of the chain. |
| `automation` | [IntentAutomation](#intentautomation)[] |  |  | items ≤ 4096 |  |
| `sidechain` | [IntentSidechain](#intentsidechain) \| null |  |  |  | Single sidechain expectation; mutually exclusive with sidechains. |
| `sidechains` | [IntentSidechain](#intentsidechain)[] |  |  | items ≥ 1, items ≤ 4096 | Multiple sidechain expectations on this track; mutually exclusive with sidechain. |

#### `IntentNote`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number | yes |  | ≥ 0, ≤ 65536 | From the bar start, 0-based. |
| `pitch` | integer \| string | yes |  | integer: ≥ 0, ≤ 127, string: pattern `^[A-G](#\|b)?-?\d$` | MIDI number, or a scientific name where 60 is C4 (Bitwig's UI shows 60 as C3). |
| `duration` | number | yes |  | > 0, ≤ 65536 | Beats. |
| `velocity` | integer \| null |  |  | ≥ 0, ≤ 127 | Checked only when given. |
| `channel` | integer \| null |  |  | ≥ 0, ≤ 15 | Default: any. |

#### `IntentNotes`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `exact` | object |  |  | entries ≤ 4096 | Per bar, the complete note list of that track in that bar. |
| `rules` | object |  |  | entries ≤ 4096 | Per bar or range: constraints. |

#### `IntentParameter`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `device` | string \| integer \| null |  |  |  | A device by name or chain position; omit for track-owned or send parameters. |
| `send` | string \| integer \| null |  |  |  | A send by name, destination effect track name, or index for send-level automation. |
| `name` | string \| null |  |  | length ≤ 256 | The parameter name. |
| `id` | string \| null |  |  | length ≤ 256 | The parameter id. |

#### `IntentRule`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `scale` | string \| null |  |  | pattern `^[A-G](#\|b)?:[a-z_]+$` | Every pitch class in the mode. |
| `range` | integer[] \| null |  |  | items ≥ 2, items ≤ 2 | [lowest, highest] MIDI pitch. |
| `onsetsPerBar` | integer[] \| null |  |  | items ≥ 2, items ≤ 2 | [min, max] note onsets in each bar. |
| `grid` | string \| null |  |  | pattern `^1/\d{1,3}$` | Every onset on this grid, such as "1/16". |
| `operators` | string \| null |  |  | = "none" | none: no chance or velocitySpread on any note. |

#### `IntentSection`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `name` | string | yes |  | length ≥ 1, length ≤ 256 | The cue marker name. |
| `bars` | string | yes |  | pattern `^-?\d{1,5}(-\d{1,5})?$` | Song bars the section covers, "5-8" or "5". |

#### `IntentSend`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string \| null |  |  | length ≥ 1, length ≤ 4096 | Send name or destination effect track name. |
| `target` | string \| null |  |  | length ≥ 1, length ≤ 4096 | Destination effect track name. |
| `level` | number \| string \| [IntentLevel](#intentlevel) \| null |  |  | number: ≥ -120, ≤ 24 | Send level: normalized 0..1, dB (<0 or >1), '-12 dB'/'-inf dB', or {db\|value}. |
| `enabled` | boolean \| null |  |  |  | Whether the send is enabled. |
| `preFader` | boolean \| null |  |  |  | Whether the send is pre-fader. |

#### `IntentSidechain`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `device` | string | yes |  | length ≥ 1, length ≤ 256 |  |
| `from` | string | yes |  | length ≥ 1, length ≤ 256 | The source track. |

#### `IntentSong`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `bpm` | number \| null |  |  | > 0, ≤ 999 | Tempo, compared within 0.01. |
| `timeSignature` | string \| null |  |  | pattern `^\d{1,2}/\d{1,2}$` | Such as "4/4". |
| `key` | string \| null |  |  | pattern `^[A-G](#\|b)?:[a-z_]+$` | The declared key, "F:ionian". |
| `bars` | integer \| null |  |  | ≥ 0, ≤ 65536 | Song length in whole bars. |

#### `IntentTimeline`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `originBeat` | number |  |  | ≥ -65536, ≤ 65536 | The project beat where song bar 1 starts (as song.view originBeat). |

#### `IntentTolerance`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `onsetBeats` | number \| null |  |  | ≥ 0, ≤ 4 |  |
| `durationBeats` | number \| null |  |  | ≥ 0, ≤ 16 |  |
| `velocity` | integer \| null |  |  | ≥ 0, ≤ 127 |  |
| `parameter` | number \| null |  |  | ≥ 0, ≤ 1 |  |
| `levelDb` | number \| null |  |  | ≥ 0, ≤ 48 |  |
| `pan` | number \| null |  |  | ≥ 0, ≤ 2 |  |

#### `IntentTrack`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | string \| null |  |  | length ≥ 1, length ≤ 256 | Where the target comes from ("Aiobahn p50", "user"); the diff echoes it. |
| `kind` | string \| null |  |  | length ≥ 1, length ≤ 32 | The track type as song.view shows it, any case (instrument, group, ...). |
| `drums` | boolean \| null |  |  |  | Whether it is a drum machine track. |
| `role` | string \| null |  |  | length ≤ 256 | A free label, never checked. |

#### `IntentTruncated`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `shown` | integer | yes |  | ≥ 0 | Notes locked. |
| `total` | integer | yes |  | ≥ 0 | Notes in the view's span. |
| `nextBars` | string | yes |  | length ≤ 16 | The bars left out of notes.exact: no expectation there. |

#### `Label`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `label` | string | yes |  | length ≥ 1, length ≤ 4096 |  |

#### `LauncherClipRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "clip" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `slot` | [LauncherSlot](#launcherslot) | yes |  |  |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `LauncherSlot`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `scene` | [SceneRef](#sceneref) | yes |  |  |  |

#### `LoopExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `length` | number | yes |  |  |  |

#### `MappingExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `amount` | number | yes |  |  |  |

#### `MarkerRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "marker" |  |
| `index` | integer | yes |  | ≥ 0, ≤ 2147483647 |  |
| `name` | string | yes |  | length ≤ 4096 |  |
| `beat` | number | yes |  | ≥ 0, ≤ 4194304 |  |

#### `MixerParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [TrackRef](#trackref) | yes |  |  |  |
| `id` | volume\|pan | yes |  |  |  |

#### `ModulatorParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [ModulatorRef](#modulatorref) | yes |  |  |  |
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `name` | string |  |  | length ≤ 4096 |  |

#### `ModulatorRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "modulator" |  |
| `device` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  |  |
| `id` | string | yes |  |  |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `MonitorArgs`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `preset` | phone\|laptop\|small_speaker |  |  |  | A device approximation (its numbers are echoed in the result): phone, laptop, small_speaker. |
| `highpassHz` | number |  |  | > 0, < 24000 | High-pass cutoff in Hz (the filter stage's -3 dB point). |
| `lowpassHz` | number |  |  | > 0, < 24000 | Low-pass cutoff in Hz (the filter stage's -3 dB point). |
| `order` | integer |  |  | ≥ 1, ≤ 8 | Butterworth order of each filter (nominal asymptotic slope 6 dB per octave per order) (default 2). |
| `mono` | boolean |  |  |  | Fold to one channel, the mean of all source channels ((L+R)/2 for stereo), before the filters (false overrides a preset). excerpt channel=stereo then writes it on 2 identical channels (3.01 LU louder than one channel; use channel=mid for one channel); ab writes one channel. |
| `gainDb` | number |  |  | ≥ -60, ≤ 24 | Output gain in dB after filtering, applied to the whole output after any loudness match (default 0). |

#### `NotePatch`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `beat` | number | yes |  | ≥ 0, ≤ 4194304 | Onset in beats from the clip start. |
| `pitch` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `velocity` | integer |  |  | ≥ 1, ≤ 127 | Required for a new note; omitted keeps an existing note's velocity. |
| `duration` | number |  |  | ≥ 9.5367431640625e-07, ≤ 4096 | Required for a new note; omitted keeps an existing note's duration. |
| `channel` | integer |  |  | ≥ 0, ≤ 15 | MIDI channel 0..15; omitted means 0. |
| `chance` | number \| null |  |  | ≥ 0, ≤ 1 | Chance 0..1 that the note plays (Bitwig rolls it per loop pass); 1 or null: off. |
| `velocitySpread` | number \| null |  |  | ≥ 0, ≤ 1 | Random velocity range 0..1 around velocity; null: 0. |
| `releaseVelocity` | integer \| null |  |  | ≥ 0, ≤ 127 | Note-off velocity 0..127; null: 100. |
| `repeat` | [Repeat](#repeat) \| null |  |  |  | Repeats {count, curve, velocityEnd, velocityCurve}; null: off. |
| `recurrence` | [Recurrence](#recurrence) \| null |  |  |  | Recurrence {length 1..8, mask}; null: off. |
| `occurrence` | always\|first\|not_first\|prev\|not_prev\|prev_channel\|not_prev_channel\|prev_key\|not_prev_key\|fill\|not_fill \| null |  |  |  | Play condition: always, first, not_first, prev, not_prev, prev_channel, not_prev_channel, prev_key, not_prev_key, fill, not_fill; null: off. |
| `muted` | boolean \| null |  |  |  | A muted note does not play; null: false. |
| `timbre` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `pressure` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1; native only; null: 0. |
| `pan` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `gain` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1 (0.5 = 0 dB); native only; null: 0.5. |
| `transpose` | number \| null |  |  | ≥ -96, ≤ 96 | Expression at the note start in semitones -96..96; native only; null: 0. Heard only where the instrument pitches the note: a Sampler sample or zone with keyTracking off, or a slice picked by key, ignores it (devices.sampler.set, devices.sampler.zones.set). |

#### `NoteRange`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 | Onset in beats from the clip start. |
| `end` | number | yes |  | ≥ 9.5367431640625e-07, ≤ 4194304 |  |
| `pitches` | integer[] |  |  | items ≥ 2, items ≤ 2, each ≥ 0, each ≤ 127 | [low, high], both included: only these pitches belong to the range. |

#### `NoteUpdate`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `chance` | number \| null |  |  | ≥ 0, ≤ 1 | Chance 0..1 that the note plays (Bitwig rolls it per loop pass); 1 or null: off. |
| `velocitySpread` | number \| null |  |  | ≥ 0, ≤ 1 | Random velocity range 0..1 around velocity; null: 0. |
| `releaseVelocity` | integer \| null |  |  | ≥ 0, ≤ 127 | Note-off velocity 0..127; null: 100. |
| `repeat` | [Repeat](#repeat) \| null |  |  |  | Repeats {count, curve, velocityEnd, velocityCurve}; null: off. |
| `recurrence` | [Recurrence](#recurrence) \| null |  |  |  | Recurrence {length 1..8, mask}; null: off. |
| `occurrence` | always\|first\|not_first\|prev\|not_prev\|prev_channel\|not_prev_channel\|prev_key\|not_prev_key\|fill\|not_fill \| null |  |  |  | Play condition: always, first, not_first, prev, not_prev, prev_channel, not_prev_channel, prev_key, not_prev_key, fill, not_fill; null: off. |
| `muted` | boolean \| null |  |  |  | A muted note does not play; null: false. |
| `timbre` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `pressure` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1; native only; null: 0. |
| `pan` | number \| null |  |  | ≥ -1, ≤ 1 | Expression at the note start -1..1; native only; null: 0. |
| `gain` | number \| null |  |  | ≥ 0, ≤ 1 | Expression at the note start 0..1 (0.5 = 0 dB); native only; null: 0.5. |
| `transpose` | number \| null |  |  | ≥ -96, ≤ 96 | Expression at the note start in semitones -96..96; native only; null: 0. Heard only where the instrument pitches the note: a Sampler sample or zone with keyTracking off, or a slice picked by key, ignores it (devices.sampler.set, devices.sampler.zones.set). |
| `velocity` | integer |  |  | ≥ 1, ≤ 127 | Set every matched note to this velocity (before velocityScale and velocityAdd). |
| `velocityScale` | number |  |  | > 0, ≤ 16 | Multiply each matched note's velocity, after velocity (result rounded, kept within 1..127). |
| `velocityAdd` | integer |  |  | ≥ -126, ≤ 126 | Add to each matched note's velocity, after velocityScale (result kept within 1..127). |
| `pitchShift` | integer |  |  | ≥ -127, ≤ 127 | Transpose each matched note by this many semitones; the result must stay within 0..127. |

#### `OutputEntry`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) |  |  |  | A track ref in the current 1024-track window (tracks.list), a group included. |
| `kind` | none\|track_audio_input\|track_note_input | yes |  |  | none, or the audio/note input of another track (a group, an effect track or master by its track ref). |

#### `ParameterExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `value` | boolean \| integer \| number | yes |  |  |  |

#### `PointsExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `pointsHash` | string | yes |  | pattern `^[0-9a-f]{64}$` | lane.pointsHash from a fresh automation.points.get. |

#### `Recurrence`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `length` | integer | yes |  | ≥ 1, ≤ 8 | Loop passes in the cycle, 1..8. |
| `mask` | boolean[] | yes |  | items ≥ 1, items ≤ 8 | Per pass of the cycle, whether the note plays. |

#### `RemotePageRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "remotePage" |  |
| `device` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) \| [TrackControlsRef](#trackcontrolsref) | yes |  |  |  |
| `index` | integer | yes |  | ≥ 0, ≤ 2147483647 |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `RemoteParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [RemotePageRef](#remotepageref) | yes |  |  |  |
| `id` | string | yes |  | pattern `^(0\|1\|2\|3\|4\|5\|6\|7)$` |  |
| `name` | string | yes |  | length ≤ 4096 | The control's name, always compared: a remapped control is a different target. |

#### `RemoteSlot`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `parameter` | [GridParameterRef](#gridparameterref) \| [DeviceParameterRef](#deviceparameterref) \| [MixerParameterRef](#mixerparameterref) | yes |  |  | A parameter ref of the target device itself (parameters.list) or, on a Grid device, of one of its modules (grid.export refs[name] with the parameter id). |
| `label` | string |  |  | length ≤ 256 | Knob label shown instead of the parameter's own name. Left out: Bitwig's default for a new mapping, an existing label is kept. |

#### `Repeat`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `count` | integer |  |  | ≥ -127, ≤ 127 | Repeats: positive adds that many after the note (Bitwig shows count + 1); negative is Bitwig's rate-based repeat; 0 is off. |
| `curve` | number |  |  | ≥ -1, ≤ 1 | Timing curve of the repeats -1..1. |
| `velocityEnd` | number |  |  | ≥ -1, ≤ 1 | Velocity change toward the last repeat -1..1. |
| `velocityCurve` | number |  |  | ≥ -1, ≤ 1 | Curve of that velocity change -1..1. |

#### `RoutingExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `output` | [ExpectedOutputEntry](#expectedoutputentry) |  |  |  |  |
| `input` | [ExpectedInputEntry](#expectedinputentry) |  |  |  |  |

#### `SceneRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "scene" |  |
| `index` | integer | yes |  | ≥ 0, ≤ 2147483647 |  |
| `name` | string \| null | yes |  | length ≤ 4096 | null for an unnamed scene, which then has no rename protection. |

#### `SelectionRange`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `tracks` | [TrackRef](#trackref)[] | yes |  | items ≥ 1, items ≤ 1024 | Audio/instrument/hybrid tracks whose main clip lanes the time selection covers. |
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |
| `end` | number | yes |  | ≥ 0, ≤ 4194304 |  |

#### `SendExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `value` | number |  |  | ≥ 0, ≤ 1 |  |
| `enabled` | boolean |  |  |  |  |
| `mode` | string |  |  | length ≥ 1, length ≤ 4096 |  |

#### `SendParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [SendRef](#sendref) | yes |  |  |  |
| `id` | string | yes |  | = "level" | level: the send's level, as tracks.get reads it. |

#### `SendRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "send" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `index` | integer | yes |  | ≥ 0, ≤ 31 |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `SetLoop`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number |  |  | ≥ 0, ≤ 4194304 | Arranger clip only: the loop start, in clip time. |
| `length` | number |  |  | ≥ 0.0078125, ≤ 4096 | Loop length; on a launcher clip the play stop moves to the new loop end. |

#### `SidechainExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `source` | [ExpectedInputEntry](#expectedinputentry) | yes |  |  |  |

#### `SidechainRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "sidechain" |  |
| `device` | [TrackDeviceRef](#trackdeviceref) \| [ChainDeviceRef](#chaindeviceref) | yes |  |  |  |
| `index` | integer | yes |  | ≥ 0, ≤ 2147483647 |  |
| `id` | string | yes |  | length ≥ 1, length ≤ 4096 |  |
| `modulatorId` | string |  |  |  |  |
| `moduleId` | string |  |  |  |  |

#### `SlicesExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `starts` | number[] | yes |  | items ≤ 4096 | The start of every slice, in order, exactly as a fresh devices.sampler.get returned them. |

#### `SlotRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "slot" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `scene` | [SceneRef](#sceneref) | yes |  |  |  |

#### `SourceEntry`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) |  |  |  | A track ref in the current 1024-track window (tracks.list), a group included. |
| `kind` | none\|pre_fader\|post_fader\|track_notes\|all_ins\|computer_keyboard\|onscreen_keyboard | yes |  |  | none; pre_fader/post_fader (audio) or track_notes of another track; all_ins, computer_keyboard, onscreen_keyboard (notes). |

#### `StepsExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `values` | number[] | yes |  | items ≥ 1, items ≤ 256, each ≥ -128.0, each ≤ 128.0 |  |

#### `TimeRange`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `tracks` | [TrackRef](#trackref)[] | yes |  | items ≥ 1, items ≤ 1024 | Audio/instrument/hybrid tracks from tracks.list; only their main clip lanes change. |
| `start` | number | yes |  | ≥ 0, ≤ 4194304 |  |
| `end` | number | yes |  | ≥ 0, ≤ 4194304 |  |

#### `TimelineStart`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number | yes |  | ≥ 0, ≤ 4194304 | Where each clip lands on its own track's arranger timeline (beats). |

#### `TrackControlsRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "device" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `role` | string | yes |  | = "controls" |  |

#### `TrackDeviceRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "device" |  |
| `track` | [TrackRef](#trackref) | yes |  |  |  |
| `index` | integer | yes |  | ≥ 0, ≤ 15 |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `TrackExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string |  |  | length ≥ 1, length ≤ 4096 |  |
| `volume` | number |  |  | ≥ 0, ≤ 1 |  |
| `pan` | number |  |  | ≥ 0, ≤ 1 |  |
| `mute` | boolean |  |  |  |  |
| `solo` | boolean |  |  |  |  |
| `arm` | boolean |  |  |  |  |
| `color` | string |  |  | pattern `^#[0-9a-fA-F]{6}$` |  |
| `activated` | boolean |  |  |  |  |
| `monitorMode` | string |  |  | length ≥ 1, length ≤ 4096 |  |
| `crossFadeMode` | string |  |  | length ≥ 1, length ≤ 4096 |  |
| `groupExpanded` | boolean |  |  |  |  |

#### `TrackParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [TrackRef](#trackref) | yes |  |  |  |
| `id` | volume\|pan \| string | yes |  |  | volume, pan, or a MIDI automation lane: midi/<channel 1-16>/cc/<0-119>, midi/<channel>/pitchBend or midi/<channel>/pressure. |

#### `TrackRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "track" |  |
| `id` | string | yes |  |  |  |
| `name` | string | yes |  | length ≤ 4096 |  |

#### `TransportGroove`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `enabled` | boolean |  |  |  | Groove on/off (Play menu: Enable Groove). |
| `shuffleAmount` | number |  |  | ≥ 0, ≤ 1 | Shuffle amount: the normalized value transport.get returned. |
| `shuffleRate` | 0.0\|1.0 |  |  |  | Shuffle rate: 0 (1/8) or 1 (1/16). |
| `accentAmount` | number |  |  | ≥ 0, ≤ 1 | Accent amount: the normalized value transport.get returned. |
| `accentRate` | 0.0\|0.5\|1.0 |  |  |  | Accent rate: 0 (1/4), 0.5 (1/8) or 1 (1/16). |
| `accentPhase` | number |  |  | ≥ 0, ≤ 1 | Accent phase: the normalized value transport.get returned. |

#### `TransportLoop`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `start` | number |  |  | ≥ 0 |  |
| `length` | number |  |  | > 0 |  |

#### `TransportParameterRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "parameter" |  |
| `owner` | [TransportRef](#transportref) | yes |  |  |  |
| `id` | tempo\|timeSignature\|rootKey\|scale | yes |  |  |  |

#### `TransportRef`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `kind` | string | yes |  | = "transport" |  |

#### `TreeOverride`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `track` | [TrackRef](#trackref) | yes |  |  | The track or group (a ref from tracks.list) the override is for. |
| `role` | drums\|bass\|harmony\|lead\|vocals\|fx |  |  |  | The track's role, in place of its group's or its name's. |
| `category` | kick\|snare_clap\|hats\|cymbals\|toms\|perc |  |  |  | A drum track's category, in place of its name's. |

#### `TreeSection`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `name` | string | yes |  | length ≥ 1, length ≤ 64 |  |
| `start` | number | yes |  | ≥ -65536, ≤ 65536 | Section start in beats. |
| `end` | number | yes |  | ≥ -65536, ≤ 65536 | Section end in beats. |

#### `ZoneExpect`

| Field | Type | Required | Default | Limits | Description |
|---|---|---|---|---|---|
| `count` | integer | yes |  | ≥ 1 | The number of zones, as devices.sampler.get returned them. |
| `lowKey` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `highKey` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `lowVelocity` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `highVelocity` | integer | yes |  | ≥ 0, ≤ 127 |  |
| `rootKey` | integer | yes |  | ≥ 0, ≤ 127 | The zone's sample.rootKey. |
| `keyTracking` | boolean |  |  |  | The zone's sample.keyTracking; left out, it is not compared. |
| `start` | number | yes |  | ≥ 0 | The zone's sample.start. |
| `end` | number | yes |  | ≥ 0 | The zone's sample.end. |

<!-- END METHOD REFERENCE -->
