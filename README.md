<p align="center">
  <img src="https://raw.githubusercontent.com/BANANASJIM/bitwig-agent/main/.github/assets/bitwig-agent-mark.png" width="208" height="208" alt="Bitwig Agent logo">
</p>

# Bitwig Agent

[![macOS](https://img.shields.io/badge/macOS-333333?logo=apple&logoColor=white)](#supported-bitwig-versions)
[![Windows](https://custom-icon-badges.demolab.com/badge/Windows-1263C0?logo=windows11&logoColor=white)](#supported-bitwig-versions)
[![Linux](https://img.shields.io/badge/Linux-116B63?logo=linux&logoColor=white)](#supported-bitwig-versions)

[![CI](https://github.com/BANANASJIM/bitwig-agent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/BANANASJIM/bitwig-agent/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/bitwig-agent)](https://pypi.org/project/bitwig-agent/)
[![AUR version](https://img.shields.io/aur/version/bitwig-agent)](https://aur.archlinux.org/packages/bitwig-agent)
[![Bitwig Studio 6.1.10, 6.1.7 and 6.1.4](https://img.shields.io/badge/Bitwig-6.1.10%20%7C%206.1.7%20%7C%206.1.4-orange)](#supported-bitwig-versions)
[![MIT license](https://img.shields.io/github/license/BANANASJIM/bitwig-agent)](https://github.com/BANANASJIM/bitwig-agent/blob/main/LICENSE)

Write music, build Grid patches and check your mix in Bitwig Studio on **macOS, Linux and Windows**. Connect an AI agent through MCP, the command line, or the Python API.

Bitwig Agent is an independent community project. It is not affiliated with or endorsed by Bitwig.

[Quickstart](#quickstart) · [Platform support](#platform-support) · [Documentation](https://bananasjim.github.io/bitwig-agent/) · [Capability map](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/capabilities.md) · [Roadmap](https://github.com/BANANASJIM/bitwig-agent/issues/369)

**Linux** is maintained on Bitwig Studio 6.1.10 and 6.1.7. Private features on **Windows** and **macOS** target 6.1.10 only (best-effort). Private Mac features require Bitwig Agent 0.8.0 or later.

> **Experimental.** Work in a disposable project and keep backups.

Found a problem? [Open an issue](https://github.com/BANANASJIM/bitwig-agent/issues/new/choose). We welcome [contributions](https://github.com/BANANASJIM/bitwig-agent/blob/main/CONTRIBUTING.md), from documentation fixes to new workflows.

[![Watch Signal Path, a 30-second Bitwig Agent demo on macOS](https://raw.githubusercontent.com/BANANASJIM/bitwig-agent/main/.github/assets/signal-path.jpg)](https://bananasjim.github.io/bitwig-agent/#watch)

[Watch **Signal Path**](https://bananasjim.github.io/bitwig-agent/#watch) · See an original 15-track arrangement, a Grid patch and automation in Bitwig Studio on Mac.

## What an agent can do

- **Read the project.** `project.read` returns tracks, clips, notes and devices together, with [coverage and paging](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#discover-the-installed-interface). `song.view` shows the song as bars, sections, chords and layers.
- **Write music.** Create and edit clips and notes, arrange the timeline, add markers and scenes, draw automation.
- **Shape sound.** Insert native devices, plug-ins and presets, set parameters, add and map modulators, and build The Grid patches from a spec.
- **Mix and render.** Volume, pan, sends, routing and sidechains; export audio and bounce tracks.
- **Listen back.** `audio.analyze` measures a render; `project.analyzeTree` renders and measures the mix, every group and every track in one pass; `presets.audition` plays the same phrase through several presets or tracks and measures each one.

Every method works from an MCP client, from the shell, or from Python (`bitwig_agent.connect`). Which tasks are verified on a real Bitwig, version by version, is in the [capability map](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/capabilities.md).

Earlier demo · [Rebuilding the instrumental of DEMON'S SHOT](https://youtu.be/gNSSVgI3Syc) by Aiobahn +81 feat. DEMONDICE with Astra 6.3 and Bitwig Agent.

## Quickstart

You need your own [supported version of Bitwig Studio](#supported-bitwig-versions). Choose one installation method below.

### 1. Install

**pipx** works across platforms with Python 3.11+.

```sh
pipx install bitwig-agent
bitwig-agent-install
```

This installs the CLI and MCP server, then downloads, verifies and copies the matching extension into your Bitwig Extensions directory. For `audio.capture`, `grid.probe` or file analysis, use `pipx install 'bitwig-agent[audio]'` on first install. Add harmony analysis with `'bitwig-agent[audio,analysis]'`. For an existing installation, see [upgrades and optional dependencies](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md#custom-location-and-existing-installations).

**Homebrew on Apple Silicon** (macOS 14+) includes audio and harmony analysis. With Homebrew installed, [review and run `Install.command`](https://github.com/BANANASJIM/homebrew-bitwig-agent#quick-install) to install or upgrade Bitwig Agent and copy the controller. Restart Bitwig. For steps 2 and 3, use the status command and MCP configuration printed by the installer.

To install manually from the [project tap](https://github.com/BANANASJIM/homebrew-bitwig-agent), run these commands as your normal user.

```sh
brew install bananasjim/bitwig-agent/bitwig-agent
prefix="$(brew --prefix bananasjim/bitwig-agent/bitwig-agent)"
"$prefix/bin/bitwig-agent-install" --extension "$prefix/share/bitwig-agent/BitwigAgent.bwextension"
```

Keep this terminal open for steps 2 and 3. Using `$prefix` selects the Homebrew installation even if [pipx or uv comes first on PATH](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md#homebrew-on-apple-silicon). Live capture and Grid probes require [macOS 14.2+ and Core Audio setup](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md#live-capture-and-grid-probes).

On **Arch Linux**, install the AUR package with `yay -S bitwig-agent`, then run `bitwig-agent-install --extension /usr/share/bitwig-agent/BitwigAgent.bwextension` without `sudo`.

See [installation details](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md) for upgrades, other destinations and offline installs.

### 2. Enable in Bitwig

Open **Settings → Controllers → Add controller** and pick **Bitwig Agent → Local API bridge** (no MIDI ports). Open a disposable project and check the connection using your installation method.

- **pipx or Arch Linux** — `bitwig-agent status`
- **Homebrew** — `"$prefix/bin/bitwig-agent" status --detail=full`

Controller missing? See [troubleshooting](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md#troubleshooting).

### 3. Connect your MCP client

- **pipx or Arch Linux** — `bitwig-agent-install --mcp-config`
- **Homebrew** — `"$prefix/bin/bitwig-agent-install" --mcp-config`

Paste the printed JSON into your client's MCP configuration. The command only prints; it changes no settings. To shrink the MCP tool list under 128 tools with a generic `call` tool, add `--profile=compact|core|mix|grid` (or set `BITWIG_AGENT_MCP_PROFILE`) to the MCP server `args` (`bitwig-agent-mcp` / `python -m bitwig_agent.frontends.mcp`), and add `--read-only` to hide and refuse mutating tools. Agents that use a shell can call `bitwig-agent` directly.

## How it works

A controller extension inside Bitwig listens on `127.0.0.1`. The `bitwig-agent` CLI and MCP server send it structured calls and return each result as JSON. Read each [write result](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#target-safely-then-read-the-outcome) before continuing. Even a `not_applied` result can include earlier steps that succeeded.

The toolkit carries out calls; it does not plan music on its own. The rare steps it has no method for are left to your agent's own computer use.

## Try it

```sh
bitwig-agent --help
bitwig-agent help notes.set
bitwig-agent song view
bitwig-agent tracks list --format=tsv --fields=ref.id,name
```

The last command prints a table of track IDs and names. The CLI defaults to JSON on stdout, sends errors and warnings to stderr and uses stable exit codes; pass `--read-only` to refuse mutating calls before opening TCP, or `--wait` before the subcommand to follow running jobs until completion instead of exiting 4. See the [command line guide](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#the-command-line).

From Python (install `bitwig-agent` into your script's Python environment, e.g. `pip install bitwig-agent`, rather than an isolated `pipx` tool env), use the thin public API (`bitwig_agent.connect(read_only=...)`, `bw.batcher()`, `bitwig_agent.validate_batch`):

```python
import bitwig_agent

with bitwig_agent.connect(read_only=True) as bw:
    tracks = bw.tracks.list()
```

See the [Python API guide](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#python-api) for `AsyncBitwig`, offline batch validation, and outcome exceptions.

## Agent skill

The [portable skill](https://github.com/BANANASJIM/bitwig-agent/tree/main/skills/bitwig-agent) teaches an agent production workflows, sound design, mixing and troubleshooting with these tools. Copy the whole `bitwig-agent` folder into your client's skill location ([details](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#portable-agent-skill)).

## Safety

- **Local only.** The extension listens on unauthenticated `127.0.0.1:61172`; any local process can control Bitwig through it. Never expose or forward it.
- **Use a disposable project.** Keep backups of anything you care about.
- **Never repeat an unknown write.** Stop and inspect the project. A failed configuration with `created: true` already inserted the object. Keep its `ref` to avoid creating a duplicate.

More in [targeting safely](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#target-safely-then-read-the-outcome).

## Supported Bitwig versions

| bitwig-agent | Bitwig Studio |
|---|---|
| 0.10.3 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.10.2 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.10.1 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.10.0 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.9.0 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.8.0 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows/macOS 6.1.10 (best-effort) |
| 0.7.1 | Linux 6.1.10 and 6.1.7 (maintained), Linux 6.1.4 and Windows 6.1.10 (best-effort) |
| 0.7.0 | 6.1.10, 6.1.7 (maintained); 6.1.4 (best-effort) |
| 0.6.0 | 6.1.10, 6.1.7 (maintained); 6.1.4 (best-effort) |
| 0.5.0 | 6.1.4, 6.1.7 |
| 0.2.0 – 0.4.0 | 6.1.4 |
| 0.1.0 – 0.1.2 | 6.1.3 |

- **Maintained** versions receive ongoing testing and development on Linux.
- **Best-effort** covers older versions and additional platforms with a name table and limited testing.
- **Untested**: a name table generated right after a Bitwig release and not yet natively verified. Private features may misbehave until it is verified and promoted; please report problems in an [issue](https://github.com/BANANASJIM/bitwig-agent/issues).

Private features (Grid, modulators and other version-gated methods) run only on the exact host JARs a release maps; other versions fail closed. `bitwig-agent status` lists them as `supportedBitwig` and shows the running version's tier as `bitwigSupport`.

### Platform support

Bitwig’s public Controller API works on Linux, Windows and macOS. Private features such as Grid editing, routing and native note writes require a [name table](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/name-tables.md) for the exact platform build. Check the active host with `bitwig-agent status --detail=full`.

- **Linux** supplies the [capability map](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/capabilities.md) results. Live output capture uses PipeWire.
- **Windows** supports private features on 6.1.10 starting with 0.7.1. [Windows smoke tests](https://github.com/BANANASJIM/bitwig-agent/blob/main/VERIFICATION.md#windows-smoke-tests) covered reads, notes, clip seed, automation, devices, modulators, Grid display-domain edits, MIDI/audio export, offline `audio.analyze`, bounce and save/reopen. Close Bitwig Studio before replacing an installed `.bwextension`. Live capture (`audio.route`, `audio.capture`, `grid.probe`) is not supported on Windows ([boundaries](https://github.com/BANANASJIM/bitwig-agent/blob/main/VERIFICATION.md#windows-live-audio-boundaries)); use `export.audio`, `tracks.bounce`, `audio.analyze`, `project.analyzeTree` or `presets.audition` instead.
- **macOS** requires 0.8.0 or later for private features on 6.1.10. [M4 tests](https://github.com/BANANASJIM/bitwig-agent/blob/main/VERIFICATION.md#macos-smoke-tests) covered notes, automation, Grid edits, saving a copy and MIDI and audio export. [Live capture and Grid probes](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md#verify-output-silently) use Core Audio on macOS 14.2+ with a single stereo Bitwig engine, the `audio` extra, Xcode Command Line Tools with a macOS 14.2+ SDK and system audio recording permission.

With multiple installs, when neither an explicit root (`--installationRoot` / `BITWIG_INSTALLATION_ROOT`) nor `BITWIG_API_JAR` selects an install, Grid and modulator help prefer the versioned 6.1.10 install (`Bitwig Studio 6.1.10.app` in `~/Applications` or `/Applications` on macOS; `%ProgramFiles%\Bitwig Studio 6.1.10` or `%ProgramFiles%\Bitwig Studio\6.1.10` on Windows) before falling back to the unversioned install (`Bitwig Studio.app` / `%ProgramFiles%\Bitwig Studio`). Set `BITWIG_INSTALLATION_ROOT` to override discovery.

## Documentation

| Need | Guide |
|---|---|
| What it can do, and what is verified | [Capability map](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/capabilities.md) |
| Another path when a method is partial | [Recipes](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/recipes.md) |
| Installation, upgrades, troubleshooting | [Installation](https://github.com/BANANASJIM/bitwig-agent/blob/main/INSTALL.md) |
| Operations, targeting and Grid workflows | [Usage](https://github.com/BANANASJIM/bitwig-agent/blob/main/USAGE.md) · [Protocol](https://github.com/BANANASJIM/bitwig-agent/blob/main/PROTOCOL.md) |
| How the bridge works | [Architecture](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/architecture.md) |
| Tests and evidence | [Verification](https://github.com/BANANASJIM/bitwig-agent/blob/main/VERIFICATION.md) |
| Changes per version | [Changelog](https://github.com/BANANASJIM/bitwig-agent/blob/main/CHANGELOG.md) |
| Private vulnerability reports | [Security](https://github.com/BANANASJIM/bitwig-agent/blob/main/SECURITY.md) |

[Full documentation index](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/README.md)

## Contributing

Issues and pull requests are welcome. Report bugs, missing workflows or Bitwig versions you need in [Issues](https://github.com/BANANASJIM/bitwig-agent/issues); [Contributing](https://github.com/BANANASJIM/bitwig-agent/blob/main/CONTRIBUTING.md) lists the checks to run before a PR, and [Getting help](https://github.com/BANANASJIM/bitwig-agent/blob/main/SUPPORT.md) says where questions go.

**Help wanted:** if your licensed Windows or macOS build is missing from the table above, a [name table](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/name-tables.md) for your platform unlocks the private features there. Contributions never include Bitwig's own files.

## License

Project code is [MIT licensed](https://github.com/BANANASJIM/bitwig-agent/blob/main/LICENSE). Gson is Apache-2.0; see [third-party notices](https://github.com/BANANASJIM/bitwig-agent/blob/main/THIRD_PARTY_NOTICE.md). Bitwig Studio and its proprietary host JAR are separate dependencies and are not bundled.
