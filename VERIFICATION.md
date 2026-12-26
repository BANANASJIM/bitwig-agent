# Verification

Checks prove only their exercised layer. Neither the number of implemented methods nor passing fixtures establishes comprehensive native acceptance. [PROTOCOL.md](PROTOCOL.md) defines requests, units, side effects and bounded semantics. This guide is not approval to operate a live DAW; use the actual check output for the revision being evaluated.

## Reproducible host-free checks

Run from the repository root. Prerequisites are [pixi](https://pixi.sh/latest/installation/); building the extension also needs your own installed Bitwig 6.1.4, 6.1.7 or 6.1.10 / API 25 JAR. Pixi supplies Python and JDK 25 (the loader superclass requires JDK 25 to read; generated extension classes target Java 11). The host JAR is not redistributed. The build downloads and verifies pinned Gson on first use, so that first build requires network access.

```sh
pixi install --locked
pixi run build
pixi run python scripts/check.py --report build/checks.json
```

`pixi run build` compiles against `/opt/bitwig-studio/bin/bitwig.jar` unless `BITWIG_API_JAR` names another; the Java and fixture layers use the checksum-pinned public extension API unless it is set. `pixi run check` without a report runs the layers the changed paths need (`scripts/changes.py`; any unclassified path or an unresolvable `origin/main` selects all of them), and `pixi run check --all` runs these default layers regardless. Building creates `build/BitwigAgent.bwextension`; it does not install or activate it. The default check runs the offline Python, simulated-host Java and MCP/Java fixture layers. It never starts or manipulates Bitwig; the extension layer is never implicit, request it with `--layer extension`. Missing prerequisites for a requested layer are failures, not a skipped success.

Run layers individually when diagnosing a failure:

```sh
pixi run test
pixi run test-java
pixi run fixture
```

Or select layers with `scripts/check.py --layer offline`, `--layer java`, or `--layer fixture`; repeat `--layer` to combine them. Keep the generated report with the exact source snapshot and prerequisites used. These instructions require no historical test artifacts.

| Layer | What it exercises | What it does not prove |
|---|---|---|
| Build/package | Java compilation and extension packaging | Activation, native observer ordering or host behavior |
| Python tests | Schemas, catalog, client/CLI/MCP envelopes and regression controls | Actual Bitwig mutations or sound |
| Java tests | Simulated host/domain semantics and actual loopback transport | Native private-model compatibility or DAW acceptance |
| MCP/Java fixture | Real Python MCP adapter and Java transport with a fixture handler | A live Bitwig project or a native effect |
| Installed wheel/sdist | Distribution metadata, real offline entrypoints and MCP stdio discovery outside checkout | Extension activation, host connection or actual edits |
| Local Arch package | System dependency/build layout and installed Python consumer behavior | Availability in AUR, compatibility of the separately installed Bitwig host |
| Skill format | Agent Skills naming/frontmatter conventions | Safe model behavior, authorization or any DAW outcome |

Offline interface discovery is also available without the extension:

```sh
pixi run bitwig-agent --help
pixi run bitwig-agent tracks set --help
pixi run bitwig-agent help notes.set
```

These commands describe the implemented surface, not a successful native operation. `status` and other host-facing commands require the running extension.

### Native name tables

CI has no proprietary jar. There, `tests/test_names_tables.py` checks each shipped table's shape (every member has an owner class key, a name and a well-formed JVM descriptor) and that the table and its `host.json` jar hash equal the record of its last real-jar verification (`tests/fixtures/names_verified.json`), so a table edited without re-verification fails; `NativePortsTest` checks that every native port fails closed (`native_unavailable` or `host_mismatch`, never an internal error) when the gate does not open. Where the jars are installed, two offline checks use them without running host code:

```sh
BITWIG_HOST_JARS=/path/6.1.4/bitwig.jar:/path/6.1.7/bitwig.jar pixi run test tests/test_names_tables.py
pixi run test-java --host-jar /path/to/bitwig.jar   # once per host.json entry
```

The first resolves every member's name and descriptor on its owner class in the entry's jar. The second binds every port of `NativePorts`, and the bindings they resolve on first use, through the real gate on that jar; it fails when the types the code binds a member with differ from the table's descriptor. For the 6.1.4 and 6.1.7 tables both pass, and `scripts/remap` regenerates each table from the other and the two jars with no difference. A table that binds is not native behavior: that still needs the native smoke.

### Optional music-analysis dependencies

The default pixi environment already includes them (numpy, scipy, soundfile), so `pixi run test` runs the PCM checks.

NumPy, SciPy and SoundFile are optional numeric/file-decoding dependencies, not production adapter requirements. Install this group to exercise optional audio-analysis tests; inspect the test report rather than interpreting omitted dependency-dependent checks as coverage.

## Continuous integration

[CI](https://github.com/BANANASJIM/bitwig-agent/actions/workflows/ci.yml) runs on pull requests and pushes to `main`. The `Python` matrix runs `pixi run test` on Python 3.11 and 3.14 with the locked MCP SDK and on Python 3.11 with the minimum supported MCP SDK 2.3.0. `Lint` runs `pixi run lint`. The Java tests and fixture use the public extension API. On pull requests the Python 3.14 matrix entry and `Java unit tests` run with coverage enabled. Each uploads only its XML report. The required `Java tests and fixture` job checks that both test jobs succeeded, runs the fixture and compares the two reports together against the base branch at a 90% changed-line threshold. Missing reports fail the job. Run `pixi run coverage` locally to run both suites and the same comparison. On Linux arm64, `Check` runs offline Python tests in parallel with lint, Java tests and the fixture. Windows and macOS run the four layers on `main` as informational checks. Tests do not read the machine they run on: an autouse fixture gives each an empty home and no `BITWIG_*` or `BWA_*` variable, and tests that need a real Bitwig install or jar carry the `local_resource` marker and run only on request (`pytest -m local_resource -o addopts=` with `BITWIG_INSTALLATION_ROOT` or `BITWIG_HOST_JARS` set). `Package` builds the Python source and wheel distributions, exercises both installed consumers' offline CLI and generated configuration's MCP stdio handshake outside the checkout (Python 3.14 with the current MCP SDK, and Python 3.11 with MCP 2.3.0) and validates the skills folder. The [package smoke test](scripts/smoke-package.py) also checks the installed Core Audio source and the name tables selected by the package’s macOS host entries.

The workflow also scans reachable Git history for credentials with checksum-pinned Gitleaks. The handshake tests Python packaging and MCP startup, not a connection to Bitwig; consult actual workflow results rather than treating this configuration as passing evidence.

The separate [Arch workflow](https://github.com/BANANASJIM/bitwig-agent/actions/workflows/aur.yml) runs on `release: published` or manual dispatch, not main-branch pushes, because its release assets must already exist. In a digest-pinned disposable official Arch container it checks `.SRCINFO`, builds/checks the real recipe as an unprivileged user, runs namcap, installs the package, exercises the installed MCP consumer and verifies an explicit extension copy into the container builder's home. This does not touch a native host/user installation or upload to AUR. See [packaging](docs/packaging.md#archaur-recipe) for the build/layout contract and actual workflow output for evidence.

Checkout is pinned to the `v7.0.1` commit, uses Node 24, and does not persist Git credentials. Standard `pull_request` events are used; untrusted fork code is not run under privileged `pull_request_target` or `workflow_run` triggers.

The workflow has read-only repository permissions and does not require repository secrets. GitHub-hosted runners are not supplied with the proprietary Bitwig host JAR: Java compilation uses the public extension API, never the host jar, and the extension build against a host jar is a local check (`check.py --layer extension`). CI does not launch Bitwig or establish native, GUI, audio or persistence acceptance. A secret scanner is one check, not a guarantee that all private information has been identified.

### Release promotion checks

The [PyPI workflow](https://github.com/BANANASJIM/bitwig-agent/actions/workflows/publish-pypi.yml) runs when a GitHub release is published, or by manual dispatch on a `vX.Y.Z` tag, which defaults to validation-only (`publish=false`). It verifies the published GitHub wheel, sdist and extension against the release manifest, checks Python package/tag versions and smokes installed wheel/sdist consumers. The separate `pypi` environment/OIDC publication job runs after those checks on a published release or an explicit `publish=true`. These checks do not install the extension, contact Bitwig, publish to AUR or prove native compatibility. See [promotion and account prerequisites](docs/packaging.md#pypi-trusted-publishing).

To smoke a separately installed Python consumer, invoke the shared script with **that environment's Python**, not the checkout's editable installation:

```sh
/absolute/path/consumer/bin/python -I scripts/smoke-package.py --expected-version X.Y.Z
```

The script runs its CLI/MCP consumers from a temporary directory outside the checkout. It performs discovery only, with no extension download, controller installation or native-host calls. A clean sdist-consumption check must actually build the sdist rather than reuse a cached wheel; the CI/promotion workflows install with `--no-cache`.

During `0.2.0` preparation, the initial Arch candidate failed dependency resolution after the official system package moved to MCP `2.3.0`: the old `<2` constraint could not be satisfied. The adapter and active smoke clients were then migrated to the documented SDK 2 handlers/fields, rather than merely removing the upper bound. With MCP `2.3.0`, **1,161 Python tests** and the **45-tool / 50-example Java–MCP fixture** passed, including strict no-dispatch validation and unknown-outcome preservation. Raw MCP evidence still uses wire aliases. These are source/transport checks, not a fresh native Bitwig run or proof of registry publication; the rejected candidate's failure remains retained.

### Skill validation

Use the [pinned skills-ref command](CONTRIBUTING.md#agent-skill-maintenance) to validate `skills/bitwig-agent`, and inspect a standalone copy with its bundled references and license. The offline suite (`tests/test_skill_commands.py`) runs every `bitwig-agent ...` example in the Skill, `README.md`, `USAGE.md` and `docs/` through the CLI's own parser and argument validation without sending anything, and checks that the methods, fields and reasons the Skill names exist and that its links resolve. `skills-ref` is a demonstration format validator, not a production dependency or an execution harness. A pass does not establish that an agent respects user permission, discovers fresh bindings, stops after unknown outcomes or handles actual Bitwig safely. Those require separate behavioral review and, only when authorized, bounded native evidence.

## Native test boundaries

Native testing is explicitly opt-in and runs through the harness in `scripts/native` (`pixi run native-doctor`, `native-up`, `native-down` and the other `native-*` tasks). It is not music, GUI, write or persistence acceptance by itself. The local endpoint is unauthenticated: keep it on trusted loopback and never forward it to a network. A matching window title or project name is **not** proof of the loaded full project path; exact file identity and actual reopen behavior need independent evidence.

Before any native operation, designate one exclusive writer and freshly identify the disposable project, process lifetime, actual window, endpoint and extension build. Preserve user projects; display isolation does not imply profile/audio isolation. Version `0.10.2` gates private Grid and modulator access by the exact loaded host JAR SHA-256 in `src/bitwig_agent/shared/host.json`. It maps Linux builds of Bitwig Studio 6.1.4, 6.1.7 and 6.1.10 and Windows and macOS builds of 6.1.10. Inspect each independent read/write gate; do not bypass mismatches or substitute an unrelated installed JAR's hash.

A result's `outcome` can be `unknown` and stops the writer (a preflight refusal changes nothing). Dispatch-only Actions/selection (`sent`) and confirmed queued Launcher operations need explicit expectations and separate observation; a queue is not actual playback/stop. External image-tool failure must also stop the writer. A later healthy read establishes neither reset, cancellation, cleanup nor acknowledgement of an earlier write. **Never retry an unknown outcome**, including through the GUI; release its hold with `ack` only after inspecting (see [recovery](PROTOCOL.md#results-errors-and-recovery)).

GUI receipts, independent renders, isolated Undo/Redo and save/reopen comparisons are separate evidence layers. Observe clip Fade and other experiment state before sealing audio predictions, retain full-tail tolerances, and compare authenticated immutable bytes. Reacquire module/modulator UUIDs after reopening and declare every normalization/exclusion. Native undo-aware dispatch does not promise one-call/one-Undo grouping. Model readback does not establish DSP or saved persistence.

Launcher regressions in `ClipModuleTest` and `LauncherModuleTest` cover queued and immediately observed launch/stop, plus missing observations without re-dispatch. For a native queued case, inspect the slot separately from transport: a saved Launcher clip can remain engaged while transport is stopped. Declare any preparatory stop before writing and separately observe disengagement. Then verify queued launch and actual playing, stop the Launcher while transport still runs, and finally stop transport, retaining full receipts. Static GUI frames alone do not establish queue timing.

### Core Audio smoke test

A manual run on macOS 15.1.1, Apple Silicon and Bitwig Studio 6.1.10 used a disposable project and the matching macOS name table for the Grid portion. These observations are separate from the Linux harness verdicts. Keep the physical output muted for the entire test, disable monitoring, disarm the tracks and keep other writers out of the project.

1. Import a stereo tone with 440 Hz on the left and 660 Hz on the right. Confirm the input source is the arrangement and check the rendered file independently. Run `bitwig-agent audio route --mode=status`, then `--mode=silent` and `--mode=status` on the same instance. Verify that the private route points to the engine child of the PID in `status.instance`.
2. Run `bitwig-agent audio capture --seconds=1.5 --outPath=/absolute/path/to/a-new-file.wav`. Grant system audio recording to **Bitwig Agent Audio.app** in the system prompt. A development build started directly under SSH had yielded only zeros even though the rendered reference contained both tones. Launching the dedicated app through LaunchServices and granting it permission yielded 44.1 kHz stereo, 1.718 s, with peaks at 440 and 660 Hz. The measured levels were −48.049 and −54.064 dBFS, within 0.01 dB of the rendered reference. The left peak was below the existing `silent` threshold.
3. On a separate controlled Grid patch, export its graph. Probe a known oscillator port with `grid.probe` and compare the export afterwards. Two probes each temporarily changed one cable, reported `restored=true` and returned to the same exported spec. The bands run measured 440 Hz (A4) at −32.8 dBFS over 1.207 s without clipping.
4. Check that the transport is stopped. Run `bitwig-agent audio route --mode=restore` and verify `--mode=status` reports `silent=false`. The run observed both states. On an unknown outcome inspect the route, cables and transport before any further action.

The synthetic tests exercise permission timeouts, target changes, failed file publication, solo restoration and cable cleanup. This run did not test competing instances, a second application's audio, hardware changes, multichannel interfaces or process crashes.

### Native test harness

Native E2E runs on an isolated test instance through `scripts/native` (Linux only; it needs `bwrap`, `xdotool`, `pw-link`, `pw-dump`, `pactl` and `magick` from the system). Copy `native-hosts.example.toml` to `~/.config/bitwig-agent/native-hosts.toml` (`$XDG_CONFIG_HOME/bitwig-agent/native-hosts.toml`; every checkout and worktree finds it) or to `native-hosts.local.toml` of one checkout (git-ignored, and preferred over the per-user file), or point `BWA_NATIVE_CONFIG` at your copy; then point it at your own install roots (and, optionally, `vulkan_icd = "<icd manifest>"`, which must exist and becomes `VK_DRIVER_FILES` and `VK_ICD_FILENAMES` of the host process only, to pin its Vulkan driver, for example to `/usr/share/vulkan/icd.d/nvidia_icd.json`; `native-doctor` reports it), a dedicated test display, a disposable project and a state directory outside any repository. `pixi run native-init <host>` builds that host's isolated home there by copying the activation and EULA files, the first-run markers (`has-*`; without them Bitwig shows its first-run welcome and never starts the audio engine) and JACK prefs from your own installation; licence copies, fixtures and evidence never enter a repository.

Native E2E needs the complete extension: the default `pixi run extension` build leaves out the per-host adapters (on 6.1.7 every grid insert is then refused as unavailable). Build it with `BITWIG_HOST_JARS=<dir> python scripts/build.py --release`, the directory holding one `<version>.jar` per `host.json` entry; `native-up` refuses an extension without the adapter of its host, and `native-doctor` reports whether `BITWIG_HOST_JARS` holds every jar.

```sh
pixi run native-doctor               # tools, pixi, host jar sha256 against shared/host.json, initialised homes
pixi run native-up 6.1.7 build/BitwigAgent.bwextension -- --wait   # queue for the harness lock; --wait 600 gives up after 600 s
export BWA_NATIVE_RUN=<run id>       # printed by native-up; down, reset, cli and shot refuse without it
                                     # a shell that keeps no exports prefixes each call: BWA_NATIVE_RUN=<run id> pixi run native-cli -- status
pixi run native-cli -- status        # every CLI call of a run goes to its cli.log
pixi run native-shot
pixi run native-verdict project.save pass   # your verdict on a capability, into the run's verdicts.jsonl
pixi run native-scenario scripts/native/scenarios/project.key-signature/set-and-read.json   # calls, transcript, readback verdict
pixi run native-down                 # save, Quit (TERM fallback), close the evidence, print the proof
pixi run native-record <run id>      # the run's verification record, docs/verification/<date>-<time>-<host>.json
```

Rules the harness enforces: one run at a time and only its owner may change it. The harness lock is held by the launched Bitwig and the run's link monitor, and `native-down` releases it last, by ending the monitor once the evidence is closed and its own `owner.json` removed (a down never removes another run's owner), so the next run cannot start while the previous one is still closing. Two locks in the run directory: the sandbox lock, held by the sandbox alone, tells `native-down` that every sandbox process is gone, and the closing lock is held by `native-down` while it closes the run; once both are free the monitor ends itself, so a crashed Bitwig or an abandoned run still releases the harness lock. `native-down` reads the shared real directories and isolated log and clears `owner.json` only under the harness lock: when its monitor already ended, it takes the free lock, and when a new run holds it, it only marks its own run abandoned. A new `native-up` that finds `owner.json` still naming an unclosed run marks that run abandoned before it clears the owner, and the proof reports such a run as `run abandoned, not closed`. `native-down` ends a monitor only while that pid still runs `native.monitor` for its run. `native-status` shows the lock and the owner. Without `--wait`, `native-up` refuses while the lock is held; with `--wait` it blocks in `flock` until the lock is free (no polling), then checks again that no Bitwig runs. Every refusal of `native-up` (a missing extension file included) comes before it creates the run directory, and a queued run repeats the checks once it holds the lock, and run ids (`<date>-<time>-<host>-<suffix>`) are unique even for two starts in one second. Further rules: only one Bitwig on the machine during a run; the test display is never `:0` or the caller's own display; the host jar must match `host.json`; the test instance listens on the configured port (not the default 61172), so a client that was not told the port cannot reach it. Bitwig runs in `bwrap` with a desktop-session environment built from an allowlist (nothing of the pixi activation) and its config, user library, Java prefs and temp directories bound to the isolated home, so the real ones stay untouched. Audio fails closed: only JACK is left, Bitwig's own connect requests are dropped, its JACK client forces the graph quantum to 1024 so a desktop stream cannot change its buffer size, the harness links its outputs to the `bwtest` null sink, and any failure after launch (a Bitwig link anywhere else included) screenshots Bitwig's window, cuts the stray links and kills the whole sandbox; `audio route --mode=silent` follows as a second guard. CLI calls keep their client-side route state in the run directory, and `native-cli` refuses route restores and audible captures. `native-down` stops without closing the evidence while the sandbox is still running. Each run gets its own empty Bitwig projects folder and user library, `<run>/user/Projects` and `<run>/user/Library` (`native-up` prints both): inside the sandbox `~/Bitwig Studio/Projects` and `~/Bitwig Studio/Library` are symlinks to them, so a path under `<run>/user` names the same file for Bitwig and for `native-cli`, whose `presets.search` reads that library and the installed packages and whose `diagnostics.get` reads the isolated log. Save projects and presets there; the real `~/Bitwig Studio` stays in the unchanged-directories proof. The harness code must be at or after #202 for an isolated home in this layout: older code runs Bitwig with these symlinks still pointing into the previous run's folder. An isolated home made before #202 holds `BWS/Projects` and `BWS/Library` as real directories, and `native-up` refuses it until they are moved aside once, for example to `<state_root>/iso/<host>/BWS-before-run-folders/` (done for 6.1.4 and 6.1.7 on the maintainer machine on 2026-12-02).

Each run writes `<state_root>/runs/<time>-<host>/`: `run.json` (host, jar and extension sha256, extension build, commit, port, pid, quit kind), `bwrap-argv.txt`, `/proc/<pid>/mountinfo` (structural isolation proof), real-directory snapshots before and after with their diff, the PipeWire link monitor log (any Bitwig link outside `bwtest`, and whether `pw-dump` ran throughout), `pw-link.txt`, `silent-route.json`, `cli.log`, `verdicts.jsonl`, scenario `transcripts/`, Bitwig's output and log, and screenshots. `pixi run native-proof [RUN]` summarises them as PASS/FAIL lines. A passing proof establishes isolation and silence for that run only; it is not evidence of the behaviour under test.

Boot note: On an isolated headless display the Recover Projects dialog after a forced exit is dismissed with `xdotool windowactivate` plus Escape (keys work, mouse clicks do not).

### Native scenarios and transcripts

Bitwig is the only source of host behaviour; a new test that stands in for the host may only replay what Bitwig answered. The older hand-written fakes (`tests/fakes.py` and the simulated Java host) are regression checks awaiting replacement by recordings, never native evidence. A scenario is `scripts/native/scenarios/<capability>/<name>.json` (the folder is the capability id):

```json
{
  "format": 1,
  "setup": [{"method": "project.key.set", "params": {"root": "C", "scale": "Major"}}],
  "steps": [
    {"method": "project.key.set", "params": {"root": "G", "scale": "Major"},
     "capture": {"scale": "result.scale.value"},
     "expect": [{"path": "result.fields.root.outcome", "op": "equals", "value": "applied"}]},
    {"method": "project.key.get",
     "expect": [{"path": "result.root.value", "op": "equals", "value": 7}]},
    {"method": "project.key.set", "params": {"root": "G", "scale": "${scale}"},
     "expect": [{"path": "result.undoLabel", "op": "absent"}]}
  ]
}
```

Each call is a method with its params (`rc`, the exit code it must end with, defaults to 0); `capture` names values by a dotted path into `{rc, result, error}` (list items by index), and a param string that is exactly `${name}` (at any depth, never a key) takes a captured value, embedded forms stay literal; `expect` checks a path with `equals`, `present`, `absent` or `near` (`value` within `tolerance`). A scenario is refused before any call when its capability is unknown, a method is unknown, a call expects exit code 3 (an unknown outcome stops the run), a variable is used before it is captured, a `near` has no number, or it never calls a method tagged with the capability (it could not pass). `pixi run native-scenario <file>` runs it against the current run: each call goes through the CLI, so it lands in `cli.log` like a `native-cli` call, and through a loopback recorder in front of the extension's port. It stops at the first call that breaks its exit code, an expectation or a capture, without retrying: a setup failure gives no verdict (except exit 3, an unknown outcome, which gives a `fail` in setup or step alike), a step failure a `fail`, all held a `pass`, each written with `native-verdict`'s checks and judgement `readback`. MCP tools are the same methods over the same bridge, so a scenario covers both frontends.

The transcript goes to `<run>/transcripts/<capability>/<name>.json` and `native-record` copies it to `docs/verification/transcripts/<capability>/<name>.json` with the run's record, replacing an earlier recording of the scenario. Schema (format 1, [`scripts/native/transcript.py`](scripts/native/transcript.py)): `provenance` (`native`, or `fixture` for a hand-built format fixture that is never evidence), `scenario`, `run` (the record's run id), `host {version, jarSha256, platform}`, `extension {commit, build}`, and `calls[{phase, argv, at, rc, exchanges[{at, ms, request, response}]}]`: every request line and its answer as the extension saw them, without the random request id, in the order they were answered, `at` in seconds since the scenario started. The protocol has no callback stream: what the extension observed is in each response (its `verification`, readback fields). Before it is written, the run directory, state root, host roots, Java temp directory and home are replaced by `<run>`, `<state>`, `<host-root>`, `<java-tmp>` and `~`, the user name by `<user>`, and any field named like a licence, activation, serial or e-mail is blanked; a transcript still holding an absolute path is refused. The host JAR SHA-256 and version stay.

`tests/replay.py` serves a committed transcript to the client: `Replay("<capability>/<name>")` answers each recorded request once, matched exactly apart from its id (equal requests in recorded order), through `reply` for the `host` fixture, `call` in place of `BridgeClient`, or `listening(replay)` on a port for a client in another thread or process; any other request raises, and `check()` raises it again for a test whose client only saw a dropped connection. A protocol change makes every recorded request differ, so transcripts are recorded again with it.

### Launcher creation and empty MIDI import regression — 2026-11-08

A native music workflow exposed two issues in the previously installed extension: a requested 16-beat launcher clip reported a 16-beat loop but retained a four-beat playback stop, and importing an EOT-only MIDI file produced no observed clip, leaving the dispatched mutation unresolved. Creation now explicitly initializes and verifies playback stop. MIDI preflight rejects malformed, metadata-only and note-off-only files before dispatch while permitting positive-velocity notes and other channel events. It does not clear an existing unresolved mutation or prove the host accepts every eligible MIDI file.

The playback-stop regression failed against the old implementation after the fake host's playback stop was separated from loop length. After the fixes, all 14 Java simulated-host test mains passed, including 435 launcher assertions; 1,038 focused Python schema, CLI and MCP tests passed. Independent source review identified the potential rejection of controller-only MIDI; the implementation and regression test were corrected, then re-reviewed without further blockers. Extension compilation/package build passed. These fixes were not installed or exercised in the running native host, and no live GUI, playback, render or persistence checks were performed for the candidate. Next Action and scene configuration remain native-interface gaps, not implemented by these fixes.

Superseded since: `clips.import` now reads a MIDI file in the client and writes its notes, the host refuses `.mid` files, and `clips.set` and `scenes.*` cover Next Action and scenes.

### Native 6.1.4 production check — pre-release candidates

An isolated Linux / Bitwig **6.1.4 / API 25** session exercised the public clip, note and transport path. Creation and exact eight-note window readback were observed; the saved eight-beat phrase was then reopened and independently verified with the final transport candidate. The temporary installed Python consumer came from commit `8d5137a`; the private candidate extension SHA-256 was `5488139de5fcef455a6f1057ab109d6afc327e881bc8ff6d8e8ca29c7d16f95f`.

The original combined stop/seek case **failed**: stop was observed, position remained nonzero, and the outcome was `unknown`. Its writer stopped and the failure was retained. The fix observes the asynchronous stop before dispatching remaining fields, under one bounded observation window and existing cancellation/safety guards. Regression tests fail against the earlier code and cover delayed stop, cancellation, a changed safety mode and an already-expired observation window.

The transport candidate's independent native case observed quantized launch → playing, quantized clip stop → stopped while global transport kept running, then exactly one `transport.set` with `playing:false, position:0`. Both fields reported `observer_after_write`; independent reads remained stopped at zero, including one 2.57 seconds later. The actual GUI showed `1.1.1.00 / 0:00.000`; all three recording/automation flags remained false and the target mix was unchanged.

This was a muted, bounded production-path observation, **not audio audition, universal timing proof or private Grid acceptance**. That earlier candidate's private gate rejected 6.1.4; the subsequent private-binding cutover is recorded separately below. Raw fixture/project/screenshots remain private rather than being redistributed. The transport fix is included in `0.2.0`, not the older `0.1.2` release. These observations belong to the recorded pre-release candidate, not a new native run of the release artifact.

#### GUI-assisted A/B and reopen navigation

In the same isolated 6.1.4 fixture, GUI operation preserved the original Poly Grid pluck as A and duplicated an independent B, with the same eight-note phrase and eight-beat loop. The deliberately changed ADSR Decay was **180 ms on A / 360 ms on B**; actual canvas titles and hovered values were inspected independently. This used desktop input/capture outside the bridge, not a private-API gate bypass or a shipped automatic GUI fallback.

Separate non-destructive Pre-Fader bounces produced stereo 48 kHz, 32-bit-float files of eight seconds each. The observed repeating loop occupied seconds **[4, 8)**, distinct from the full file/event. File-only comparison cropped that same passage and applied constant attenuation, without compression, limiting or dynamic normalization:

| Measurement | A | B |
|---|---:|---:|
| Raw loop integrated loudness | −19.38 LUFS | −17.66 LUFS |
| Constant preview gain | −3.64 dB | −5.36 dB |
| Measured preview integrated loudness | −23.04 LUFS | −23.02 LUFS |
| Preview true peak | −9.78 dBTP | −11.48 dBTP |

The previews differed by **0.02 LU** and source files remained unchanged. **No audio audition or preference decision was performed.** Uncontrolled oscillator phase/voice state means these renders do not establish decay-only causality. A temporary desktop driver's same-position synchronized mouse move had timed out in the original GUI case; that failure remains retained. A separately planned case used explicit pointer-position observation before clicking. This helper correction is not a bridge feature or proof of a general desktop-automation solution.

Save, actual close/reopen, bounded note readback and inspection preserved the A/B tracks, renders and phrase. A subsequent owning-track selection exposed a separate failure: the legacy selected-state callback could remain unreadable after rebind, so the old setter-style wait returned `unknown` even though the UI navigated and auto-armed the track. Writes stopped; the original failed receipt remains failed.

The corrected `tracks.select` explicitly requests navigation once and returns **`sent`** (protocol 0.5; `dispatched` / `not_observed` in earlier builds), not a fabricated observer acknowledgement; see [the selection contract](PROTOCOL.md#domain-controls). A new private candidate, SHA-256 `a25af7abda2e4b9a03c23c58cd4135deb65fb33136b8eb9d1539ef8dd6db7938`, independently exercised both intentional reselection and missing callbacks after another actual close/reopen. Actual GUI inspection established navigation; observed auto-arm was cleared, and saved A/B decay values remained 180/360 ms. The expanded Grid canvas could retain A while the lower device panel showed B: the canvas's own title, followed by closing the old editor and opening B's preview, established the correct target before any prospective edit.

That candidate also repeated quantized launch/stop and exactly one combined stop/seek. Both fields reported `observer_after_write`; independent reads more than two seconds apart and the actual GUI remained stopped at zero. All four source/render tracks ended muted, source arms and global record/write flags were false, mix values were preserved, and the saved project file was unchanged. These are bounded native observations, not universal selection/timing/persistence guarantees. **Both fixes are included in `0.2.0`, not the older `0.1.2` release**; the observations above are from the recorded pre-release candidates.

### Native 6.1.4 private bindings — pre-release candidates

The active adapter was cleanly migrated to the exact 6.1.4 host JAR above, including the shared read-only modulator bindings. No second version bridge, compatibility alias or gate bypass was added. Exact classfile descriptors and selected native dispatch bodies were inspected privately; no proprietary JAR/decompiled source is redistributed. The 210 public Controller API classes were byte-identical between the inspected 6.1.3 and 6.1.4 JARs; this is not evidence that private APIs or native behavior are unchanged.

The source build, **1,161 Python tests**, **14 Java test mains**, and the **45-tool / 50-example Java–MCP fixture** passed. Independent code review found no actionable migration defect. These checks remain separate from the following independent Linux native run, which used a disposable A/B project, a private profile/library and an isolated X11 display—not the user's main compositor.

The first candidate, SHA-256 `9e930c3df0b510fa20211a086811b09060cc4fb2ea260525a1894ccfbfdf7d6c`, established these bounded observations:

- The real version/hash gate, Grid and modulator binding capabilities, catalog, graph and typed parameter/context reads were available.
- On independent B, ADSR Decay changed from its previous **360 ms to 512 ms** by raw CAS (`0.7113786608980126` → `0.8`). A's 180 ms patch and source notes were preserved.
- An owned Attenuate's exact `BIPOLAR` boolean panel changed false → true, with its uniquely coupled VALUE range changing 0..1 → −1..1. This did not test negative-value coercion on the reverse transition.
- Owned Button/Attenuate insertion, custom naming, move, connect, disconnect and deletion returned observed results. The actual **Pluck B / Poly Grid** canvas showed the cable and then the restored three-module patch. Insertion reported native lifetime settlement, not a general cleanup/rollback guarantee.
- Fresh non-destructive Pre-Fader, 32-bit-float, offline A/B renders used exactly matching eight-note, eight-beat sources. Both stereo files were 48 kHz and eight seconds; file-only analysis used their same-start mono projections.

| Full-render mono analysis | A | B |
|---|---:|---:|
| RMS | 0.104351 | 0.173047 |
| Sample peak | 0.697707 | 0.699244 |
| Constant analysis gain | 1 | 0.603024 |

The RMS difference after that analysis gain was **0.141389**. This is RMS scaling over the full render, **not perceptual loudness matching, oscillator-phase alignment, decay-only causality or listening**. No audio audition or preferred candidate was claimed.

After successful save and actual host exit, the final candidate, SHA-256 `90028aec6ded0a2190315a4a3c4f9ac78cbd42b9f1b62c70b6760646d7cd7602`, was installed **only in the private test library**. It differs in an obsolete type-name diagnostic/comment, not native dispatch behavior. Fresh-host verification passed five persistence comparisons: A/B graphs, A/B notes and loop lengths. Graph comparison excluded current module UUIDs/paths and keyed connections by unique module types; names, layout and typed values were retained. On the final candidate, Decay `0.8` → `0.79` → `0.8` dispatched and was observed on both writes.

All six source/render tracks ended muted and disarmed, with transport stopped at zero and recording/automation-write flags false. The owned host and display then exited. Across the retained cases, raw aggregation counted **67 RPC responses: 64 observed, three explicitly expected dispatch-only, zero RPC errors**. This is accumulated operation coverage, **not an all-cases-pass claim**:

- Case 01 stopped on an `xprop` identity-preflight failure. Missing inherited private X authority was inferred; the missing captured exception stderr remains an evidence limitation.
- Case 02 stopped when an unfocused key dispatch did not open the device panel. Case 03 stopped when double-clicking the draggable preview did not open the expanded Grid; one read-only call also preceded external screenshot assessment. A later separately authorized case used explicit window focus and the observed **Show Expanded Device View** control.
- Case 04 stopped on a locally rejected note-read request missing `channel`, before host dispatch.
- Case 05's original failed dirty-marker assessment and latch remain retained. Independent enlargement of its original screenshot showed no asterisk, only the separate close **X**. A separate correction records the dirty-marker claim as an operator reporting mistake, **not a native Save defect**. The final closure case did not repeat Save.

Native calls used the current Python schemas/parser and direct loopback transport, not an installed CLI/MCP E2E consumer. Modulator capability initialization is not real modulator-instance/string-panel coverage. Undo, exhaustive module families, forced rejection/cleanup/races and general DSP/persistence guarantees remain unverified. Raw projects, audio, screenshots and research stay private. This pre-release verification round did not change published `0.1.2`, PyPI/AUR assets or global extension/client settings. The `0.2.0` release packages this implementation; its package verification is separate from the native candidate evidence above.

## macOS smoke tests

The macOS name table in 0.10.2 targets Bitwig Studio 6.1.10 only. Manual tests on an M4 Mac used matching local builds of the client and extension. See the separate [Core Audio smoke test](#core-audio-smoke-test) for live capture and Grid probes. The Linux-only native harness supplies the [capability map](docs/capabilities.md) totals. Keep Mac call logs private and report each operation and its observed result separately.

To repeat the smoke test from this checkout, run `pixi install --locked` and follow steps 6 and 7 of the [name table checklist](docs/name-tables.md#checklist). Use the `JAR` path from step 6 in `BITWIG_API_JAR="$JAR" pixi run install`. Enable or restart the controller in Bitwig and use the client in the same Pixi environment. Use a disposable project, muted output and one writer. Stop on any unknown outcome and inspect the state before continuing.

1. Run `pixi run bitwig-agent status --detail=full`. Check the version, private bindings and `bitwigSupport` (`best-effort`). Check that `diagnostics.get` reads `~/Library/Logs/Bitwig/BitwigStudio.log`.
2. On a new instrument track, create a launcher clip, write four notes and compare each note's pitch, position, duration and velocity with the readback. Copy the clip to the arranger and check the main lane.
3. Write automation points, read the envelope and use the returned `pointsHash` to replace the points. Compare the new readback with the request.
4. Insert Poly Grid from a factory file. Insert modules, connect them and set an SVF cutoff to 800 Hz. Check the exported graph and SVG. The M4 run read back five modules, three connections and the cutoff setting.
5. Check `devices.catalog` separately. The initial build searched the app root and returned no factory rows. After the fix the same Mac listed 152 factory devices from `Contents/Resources/Library/devices` with device texts available, plus two VST3 and two CLAP rows from `~/Library/Caches/Bitwig`. The default `grid.describe` lookup also found Union in the versioned app. This catalog check did not cover VST2 or third-party plug-in insertion.
6. Save a copy with `project.saveAs` and check the resulting file. Export the four-note clip to MIDI and a four-beat range to audio. The M4 test read back four notes at 960 PPQ and a stereo 24-bit 48 kHz file. `audio.analyze` found a non-silent signal with no clipping.

A separate pan automation test shifted beats 0–4. The point at zero moved from 0.3 to 0.325. The two values at the end stayed at 0.625 and 0.6. A shift over beats 2–4 preserved both boundaries. Both edits returned `applied` with `native_readback`. A request for two points at zero was refused with the lane hash and point count unchanged and no hold.

In a separate save check, the startup Dashboard was visible even though `status` reported `dialogOpen=false`. After a key change, `project.save` returned `unknown/not_observed`. The project remained modified and the file modification time was unchanged. The write was not retried. Check the Dashboard visually before a save test.

## Windows smoke tests

The Windows name table targets Bitwig Studio **6.1.10** only (`best-effort`). Manual checks on Windows (x64, ASIO audio driver) used matching local builds of the client and extension against the Windows 6.1.10 host JAR (`7095e738b5b6e7dcf15c160f271d1ad6a729c0f189318329ad7df27c60fa4cb3`). These results are recorded separately from the Linux-only native harness that supplies the [capability map](docs/capabilities.md) totals. Keep Windows call logs private and report each operation and its observed result separately.

### Offline JAR verification

Remapping `src/bitwig_agent/shared/names_6_1_10_windows.json` from `names_6_1_10.json` (Linux 6.1.10 JAR `0246df65520ba556f5f0c30c45a2ed391ad562a7d32c3a7d61dd2223440e80fe`) synced the display-domain (`parameter.domain`, `parameter.unitOwner.domain`) and clip-seed (`clip.launch.seed`, `clip.launch.setSeed`) entries:

- `scripts/remap`: 1,097 symbols mapped (972 `exact`, 125 `confident`, 0 `uncertain`, 0 `unmapped`), including all four added keys as `exact`.
- `remap.table verify --record tests/fixtures/names_verified.json`: 436 classes and 666 members resolve (table SHA-256 `5443bc8c45837ef6679d47858e5c073b78a5ee1b85e421f660f2fdaab1f1d741`, LF line endings).
- `BITWIG_HOST_JARS="NEW\bitwig.jar" pixi run python -m pytest -q -m local_resource -o addopts= -k names_6_1_10_windows tests/test_names_tables.py`: passed.
- `pixi run test-java --host-jar "NEW\bitwig.jar"`: 1,786 passed, 1 skipped by Windows read-only-directory assumption (`PresetSaveModuleTest`), 0 failed, including `NativeTrackResolverTest` binding every native port on the Windows JAR.

### Live workflow smoke test

To repeat from this checkout on Windows PowerShell, run `pixi install --locked`, **close Bitwig Studio** (Windows locks the loaded `BitwigAgent.bwextension` while Bitwig is running), then build and install:

```powershell
$env:BITWIG_API_JAR="C:\Program Files\Bitwig Studio\bin\bitwig.jar"
pixi run install
```

Reopen Bitwig Studio 6.1.10 on a disposable project with audio output muted and the Dashboard closed, then use one writer and stop on any `unknown` outcome:

1. **Status, diagnostics, catalog, docs and presets.** `status --detail=full` matched Bitwig 6.1.10 (`jarSha256: 7095e738...`, `bitwigSupport: best-effort`) with `grid`, `projectSaveAs` and `render` gates passing. `diagnostics.get` read `%LOCALAPPDATA%\Bitwig Studio\BitwigStudio.log` while Bitwig was running (`engineReady: true`), attributing by `latest_section` (`instance start time unavailable`, because process-start inspection is Linux/macOS only). `devices.catalog` listed 152 factory devices with `textsAvailable: true` plus 58 VST2, 200 VST3 and 29 CLAP rows from `%LOCALAPPDATA%\Bitwig Studio\cache`. `presets.search` scanned 5,381 package presets under `%LOCALAPPDATA%\Bitwig Studio\installed-packages`. `grid.describe` (`Union`) and `modulators.describe` (`LFO`) found `%ProgramFiles%\Bitwig Studio\resources\localization` automatically without `BITWIG_INSTALLATION_ROOT`. `project.read` and `song.view` completed cleanly.
2. **Key signature, tracks, clips, notes and clip seed.** `project.key.set` switched C Major to D Minor with readback. Inserting an instrument track, creating a four-beat launcher clip with four notes (`clips.insert`) and reading back with `notes.get` returned exact notes (`exact: true`); a `notes.set --range=all` round trip matched. `clips.set --seed=42` read back `seed: 42` on the launcher clip; `clips.copy` copied it to the arranger main lane preserving `seed: 42`, and `clips.set --seed=77` updated and read back `seed: 77` on the arranger clip.
3. **Automation.** Writing three track-pan points, reading back `pointsHash`, replacing with two points guarded by `expect.pointsHash` and listing lanes (`automation.lanes.list`) all returned `applied` with matching readback.
4. **Devices, modulators and The Grid.** Inserting Poly Grid from `devices.catalog`, applying a four-module / three-connection patch (`Sine` → `SVF` → `ADSR` → `Audio Out`) with `CUTOFF: {display: "800 Hz"}` and native numeric-domain display writes (`ATTACK: "10 ms"`, `DECAY: "250 ms"`, `RELEASE: "120 ms"`, plus a partial update `DECAY: "0.35 s"`), exporting back (`grid.export`), rendering an SVG (`grid.render`, 2,752 bytes), inserting `Classic LFO` (`modulators.insert`) and mapping it to `Filt.CUTOFF` (`modulators.map`) all returned `applied`.
5. **Export, bounce and offline audio analysis.** `export.midi` wrote four notes at 960 PPQ. `export.audio` rendered a stereo 24-bit 44.1 kHz WAV (2.182 s, 96,219 frames). `audio.analyze` (`mode=level` and `mode=loudness`) decoded it through `libsndfile.dll` cleanly (non-silent, peak 0.0 dB, RMS −6.84 dB, −4.41 LUFS). `tracks.bounce` (`inPlace=false`, `tap=post_fader`) created the bounced audio track and clip. `playback.check` ran cleanly and reported `audioRoute: null`.
6. **Save, save-as and reopen.** `project.saveAs` wrote a disposable `.bwproject` (44,561 bytes, `projectModified: false`). Changing the key to A Minor and running `project.save` updated it in place (`file_readback`, `projectModified: false`). Saving a second copy and opening the first with `project.open`, followed by `project.activateEngine`, read back A Minor, the arranger clip with `seed: 77` and the four-module / three-connection Poly Grid patch.

#### Windows-specific differences observed

- **Extension replacement lock:** replacing `BitwigAgent.bwextension` while Bitwig Studio is running fails on Windows with `PermissionError` (`WinError 5: Access is denied`). Close Bitwig before running `bitwig-agent-install` or `pixi run install`.
- **Log attribution:** `diagnostics.get` reads `%LOCALAPPDATA%\Bitwig Studio\BitwigStudio.log` without locking issues, but uses `latest_section` attribution (`certain: false`) because process-start-time matching is not implemented on Windows.
- **Hardware audio inputs under ASIO:** `tracks.routing.get --includeChoices=true` on an Audio track reported `hardwareInputs.audio = "audio_backend_has_no_named_busses"` (the active hardware input reads as `kind: "other"`, read-only), while track-to-track audio and note routing choices work normally.
- **No native harness:** `scripts/native` is Linux-only (`bwrap`/`xdotool`/PipeWire).

### Windows live audio boundaries

`audio.route`, `audio.capture` and `grid.probe` fail closed on Windows with `unsupported_platform`. Bitwig Agent's live-audio contract requires per-instance isolation (only the connected Bitwig engine) and silent routing (`audio.route --mode=silent`) without muting other apps or changing global system volume:

- **ASIO (typical Windows DAW setup):** ASIO drivers communicate directly with the audio hardware and bypass the Windows audio mixer (`audiosrv`). Neither system WASAPI loopback nor per-process WASAPI loopback can see, capture or mute Bitwig's ASIO output. Live loopback under ASIO requires hardware/driver loopback (for example interface mixer loopback channels) or a third-party virtual ASIO bridge/cable configured manually in Bitwig.
- **WASAPI Exclusive Mode:** likewise bypasses the Windows mixer and cannot be tapped or muted by OS loopback.
- **WASAPI Shared Mode (Windows 10 build 20348+ / Windows 11):** Windows provides per-process loopback capture (`ActivateAudioInterfaceAsync` with `VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK` / `AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS`), which isolates a process tree's rendered audio. Unlike macOS Core Audio's `CATapMutedWhenTapped`, however, WASAPI process loopback copies audio without muting audible output, so silent capture still requires routing Bitwig to a separate virtual null render endpoint (an OS-level virtual audio driver and manual output selection in Bitwig) — and it remains unavailable whenever Bitwig uses ASIO or WASAPI Exclusive.
- **What works today without OS audio setup:** offline rendering and analysis work identically on Windows regardless of audio driver: `export.audio`, `tracks.bounce`, `audio.analyze` (including `--mode=probe` on rendered files), `audio.compare`, `audio.ab`, `audio.excerpt`, `audio.exportReference`, `project.analyzeTree` and `presets.audition`. `playback.check` reports `audioRoute: null` while checking engine, transport, meters, mutes/solos, overrides and `diagnostics.get`.

## Capability verification records

[docs/capabilities.md](docs/capabilities.md) is generated by `pixi run capabilities` from the capability table in [`protocol/capabilities.py`](src/bitwig_agent/protocol/capabilities.py) and the records in `docs/verification/`; `tests/test_capability_map.py` fails when the committed map is out of date. A record (`docs/verification/<date>-<label>-<host>.json`, the `Record` schema in [`protocol/verification.py`](src/bitwig_agent/protocol/verification.py)) holds verdicts only: the host version, JAR SHA-256 and platform, the extension commit and build, the date, and for each check the capability, the result (`pass` or `fail`), who judged it and the contract hash of every method it exercised. `evidence` is an opaque reference to the run's private evidence (`cli.log` and the rest of the run directory stay out of this repository); only scenario transcripts, scrubbed, are committed beside the records ([Native scenarios and transcripts](#native-scenarios-and-transcripts)). Records are written by the native harness, never by hand: `native-verdict` takes the capability id (refused when unknown; a method name such as `transport.get` is refused with the capabilities it is tagged with), `pass` or `fail` and `--judgement` (`agent` by default; `tester` when a person judged), refuses a `pass` unless the run's `cli.log` has a successful call (rc 0, not `--help`) of every method tagged with the capability, and stores the contract hashes of those methods, computed in a checkout at the extension's commit with unchanged `src/`. `native-record` refuses a run whose proof does not pass or whose extension build is not of a clean commit; it takes the host version and JAR SHA-256 from `run.json`, the extension build from the run's `status`, the capability's last verdict, and as `evidence` the SHA-256 prefix of the run's `cli.log`. It writes `docs/verification/<date>-<time>-<host>.json` (the run id) with no path or free text.

A capability counts as verified on a host only while its newest current check there passes: the platform, Bitwig version and loaded JAR hash match one entry in `shared/host.json`, and every method now tagged with the capability carries its current contract hash (input schema, requirements, read-only and host; not the description). Anything else shows as "not yet verified", and `pixi run capabilities --to-verify` (`--json` for tools) lists every available or partial capability without such a check, with the reason, and prints the headline counts, also weighted by the weighted task list. A behaviour change that leaves the contract alone is caught by the native smoke run before each release ([release procedure](docs/packaging.md#release-procedure)).

## Coverage limits and unresolved results

This source snapshot supplies reproducible host-free checks, not a redistributable native acceptance corpus. Which tasks are natively verified now, per host, is in the generated [capability map](docs/capabilities.md), backed by the [verification records](#capability-verification-records); where a bullet below and the map differ, the map is current. The limitations below summarize prior bounded native observations and what those records do not cover (a verdict says a task worked, not that Undo grouping, save/reopen or every variant was observed); they are not a fresh native rerun or independently reproducible native pass claim from this checkout. Previous failures remain failures even where a separate correction or later case succeeded.

- **Host and scope** — The [capability map](docs/capabilities.md) reports Linux harness results. The [macOS smoke tests](#macos-smoke-tests) and [Windows smoke tests](#windows-smoke-tests) cover selected operations on Bitwig Studio 6.1.10 on Apple Silicon and Windows x64 respectively.
- **Identity and safety:** public index/name/context observations are not persistent physical-device identities or locks. Same-metadata replacement, native ABA, general races, atomic transport exclusion and project-wide routing preservation are not guaranteed. A chain UUID names the host's chain object, not its content: loading another preset onto a layer device keeps the existing chains and their UUIDs (observed natively on 6.1.4, with the devices in them kept as objects too), so a chain or chain-device ref read before the load still resolves and, when the device at that index has the same name, writes the new content. Module/modulator UUIDs can change on reopen. Topology quarantine can survive extension reload; full JVM restart does not prove rollback. Follow the exact recovery boundaries in [PROTOCOL.md](PROTOCOL.md).
- **MIDI (public note grid, hosts without the native note binding):** grid settling is scheduled, not acknowledged. A connection case failed full MIDI preservation when one sentinel was observed at beat 1 initially versus beat 2 finally. A later first-read correction does not retroactively pass that case or prove a general callback barrier. Sub-step/multiple-onset cell data and whole-clip completeness are not established.
- **Device-modulator edits:** `modulators.get/insert/delete/parameters.set/map/unmap` are checked only by host-free fakes, the Python/Java generated-vector parity fixture ([scripts/vector_parity.py](scripts/vector_parity.py)) and an offline descriptor probe against the 6.1.4 JAR; since 2026-12-02 the native harness records cover reading, inserting, deleting and mapping modulators on 6.1.4 and 6.1.7; see the capability map for which mapping targets are verified. Undo grouping of modulator inserts is not established by those records.
- **Grid reads and modulators:** stored cables need not be active signal paths. Unknown native children remain unsupported. Real Grid-family string-panel coverage is absent; materialized Macro string-panel observations from 6.1.3 do not establish 6.1.4 instance coverage, Grid ownership or native unmaterialized-content behavior. Nonempty FX numeric Remote Controls, the native track-alias branch and forced conflict/unavailable-context cases lack comprehensive coverage. Selection and sends can remain partial or unreadable after reopen.
- **Insertion:** prior protected-return equality, wrong FX bounce tap, then-unsupported VALUE eligibility and continued writes after unknown outcomes were failed criteria. Subsequent model/audio observations do not excuse the continued writes or retroactively pass them.
- **Move/delete and audio:** six of 48 near-silent envelope windows failed the original relative criterion. Later absolute-error descriptions are not passage, waveform equivalence or a changed threshold. Disabled Note Grid DSP, rejected-cycle repair, general Undo grouping and injected-failure/race behavior remain unproved.
- **Boolean panels and layers:** earlier selection-derived aggregate and audio-alignment criteria failed. Earlier layer residual limits also failed; a separate zero-Fade case does not repair the earlier result or uniquely establish causality. Layer cold-start/index failures likewise are not erased by later corrected observations.
- **Naming:** bounded exact-name reopen observations do not supply missing BEFORE direct-device controls, controlled-source naming audio acceptance, or general Undo/persistence guarantees. Earlier pending-save failure remains distinct.
- **Remote Controls pages:** `devices.remote.define`/`delete` bindings were resolved offline against the gated 6.1.4 JAR and their semantics, including slots on a device's own parameters and pages on devices without a Grid, are covered by fake-model tests; the native harness records since 2026-12-02 verify defining and deleting pages on top-level devices and track and project pages on 6.1.4 and 6.1.7 (see the capability map). Label display, Undo steps and save/reopen persistence are not established by those records.
- **Arranger clips and track groups:** the `arranger.list` and arranger `clips.*` and `tracks.group` bindings (`NativeArrangerAccess`, `NativeTrackGroupAccess`) were resolved offline against the gated 6.1.4 JAR, and the module guards are covered by fake-host tests only. The track tree relies on public `createParentTrack` proxies. A native run on 6.1.4 (build 0fcbad3) found two defects fixed since: `clips.insert` (then `arranger.clips.create`) wrote note rows with key and channel swapped (Bitwig's editor later crashed; readback used the same swapped lookup and passed), and the new group's own parent proxy matched neither the root nor a group, so `tracks.group` reported `group_membership_not_observed`. That run also observed one Undo removing a whole grouping and arranger clips listed in creation order. Not yet observed: undo grouping of arranger edits, plug-in-state deferral during grouping, and the raw parent value of a group (now reported as `parentObserved`).
- **Automation points:** the `automation.points.*` bindings (`NativeAutomationAccess`) were resolved offline against the gated 6.1.4 JAR, and the display bindings (format, parse, normalize, denormalize) against both 6.1.4 and 6.1.7, where they format and parse synthetic float definitions identically; the module guards and the planner (`AutomationPlan`: expect, display values, curve, readback verification) are covered by fake-lane tests only; the range rule, curve and display round trips and display resolution as a fixed point by jqwik property tests on a fake lane. Since 2026-12-02 the native harness records verify reading and writing arranger automation (linear and hold, track volume and pan, device and Grid parameters), transport lanes, MIDI lanes and automation clips on 6.1.4 and 6.1.7 (see the capability map). Not established by those records: lane creation without the seed point, readback precision, undo grouping and whether lane values equal public normalized volume/pan.
- **Routing and sidechains:** the `tracks.routing.*` and `devices.sidechain.*` bindings (`NativeRoutingAccess`) were constructed offline through the real runtime gate against the gated 6.1.4 JAR, and the module guards are covered by fake-host tests. Native runs on 6.1.4 observed: output/input writes read back by identity, kind mismatches and cycles refused before dispatch, each write one Undo step with working Redo, audio reaching the destination on the meters, and sidechain writes on Dynamics, Gate, Compressor+, the Audio Sidechain modulator and the Grid Audio Sidechain module (meter silent after Undo, back after Redo). Bitwig's own output menu offers Notes to Tracks for every track kind, gated by the same accept check the tool reports. Not yet observed: save/reopen persistence of routing and tracks outside the track window.
- **Layers, Selectors and new chains:** the `chains.set`, `chains.insert` and `chains.list` strip bindings (`NativeChainAccess.Layers`) resolve offline with the exact-descriptor rules on the 6.1.4 and 6.1.7 JARs, and the module is covered by simulated-host tests. Native E2E on Bitwig 6.1.7 passed: inserts into Instrument/FX Layer, both Selectors and a Drum Machine pad (one Undo step each, none for `already_matched`), strip readback against the GUI, volume+pan+mute and a display volume (one Undo step each), sibling solo kept, Selector `active` equal to the chain's `chains.list` position (one Undo step); solo is not an Undo step, as in Bitwig's own GUI. Not observed: render differences after a Selector switch.
- **Scratch recipe:** authoring graph/control/MIDI readback is not audio acceptance. The original Mono Pad case lacked three chord fundamentals. Set voices to 8 (`grid.apply` with `voicing: {voices: 8}`, or the recipe's reported GUI step) and use the recipe's Triangle Level `0.125` headroom setting; there is no automatic GUI fallback. A separate corrected Pad case does not retroactively pass Mono behavior, uniquely isolate the two simultaneous corrections, or establish whole-recipe persistence or physical listening.
- **Bounce extent:** full audio-event/file duration can differ from the repeating loop region. An original maximum-seven-second duration criterion failed; later inspection of a sixteen-beat event with an eight-beat loop does not change that failure or establish a universal bounce-generation rule. Inspect initial Start, full event and loop separately; `export.audio`, `tracks.bounce` and `project.saveAs` exist but no recipe runs them automatically.

Passing build, Python, Java or MCP fixtures must not be promoted to native music/UI/persistence acceptance. Reviews are scoped analysis, not fresh execution or human approval.
