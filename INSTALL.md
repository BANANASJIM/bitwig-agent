# Installation details

Start with the [three-step quickstart](README.md#quickstart). Choose [pipx](https://pipx.pypa.io/) with [PyPI](https://pypi.org/project/bitwig-agent/), [Homebrew on Apple Silicon](#homebrew-on-apple-silicon) or the [Arch/AUR package](#arch-linux-aur). Each uses a prebuilt controller extension matched to your Python package. Check the [platform and Bitwig version](README.md#supported-bitwig-versions) before installing. Private features require an exact match to the running host’s loaded JAR.

Bitwig documents its platform extension directories and manual controller registration in its [official controller-extension installation guide](https://www.bitwig.com/support/technical_support/how-do-i-add-a-controller-extension-or-script-17/).

## Persistent pipx installation and one-off runs

`pipx install` creates a persistent isolated environment and exposes the package's entrypoints on your `PATH`. Use it for normal MCP configuration and repeated CLI use (plain `pip install` into a virtual environment of your choice works the same way):

```sh
pipx install bitwig-agent
bitwig-agent-install
bitwig-agent-install --mcp-config
```

On first install, use `pipx install 'bitwig-agent[audio]'` for the `audio` extra. Its dependencies are required for `audio capture`, `grid probe`, `project analyzeTree`, `presets audition` and the offline tools `audio analyze`, `audio compare`, `audio exportReference`, `audio excerpt` and `audio ab`. Without them, those commands report `unsupported_platform`.

The harmony analysis of `project analyze` and `song view` (key, chords, Roman numerals) needs the `analysis` extra, music21. Use `pipx install 'bitwig-agent[analysis]'` on first install. Without it `project analyze` skips the harmony metric and `song view` reports chords as unknown. Both extras combine as `'bitwig-agent[audio,analysis]'`. To [add extras to an existing installation](#custom-location-and-existing-installations), include every extra you want to keep.

The first installer command changes your user extension directory; run it only when you intend to install/replace that extension. The second only prints MCP configuration. Neither starts Bitwig or enables the controller.

`pipx run` instead runs a command in a cached, disposable environment without a persistent installation. It is useful for a one-off **offline** discovery command:

```sh
pipx run --spec bitwig-agent==X.Y.Z bitwig-agent --help
```

Here `--spec` identifies the distribution; `bitwig-agent` identifies the entrypoint (the MCP server is `bitwig-agent-mcp`). Do not assume a generated absolute interpreter path inside an ephemeral cache is durable MCP configuration; prefer the persistent installation above.

For a reproducible installation, pin a reviewed version with `pipx install bitwig-agent==X.Y.Z`. The Python tools come from [this PyPI project](https://pypi.org/project/bitwig-agent/); the matching controller extension is downloaded separately from GitHub by the installer.

## macOS

Private features require Bitwig Studio **6.1.10** and a matching client and extension starting at **0.8.0**. Support is best-effort. [Live capture and Grid probes](#live-capture-and-grid-probes) require macOS 14.2 or later.

### Homebrew on Apple Silicon

On macOS 14 or later, the [project tap](https://github.com/BANANASJIM/homebrew-bitwig-agent) installs Python 3.13, the CLI, the MCP server and both audio and harmony analysis dependencies. Review the [formula](https://github.com/BANANASJIM/homebrew-bitwig-agent/blob/main/Formula/bitwig-agent.rb) before installing.

**Quick install.** With [Homebrew](https://brew.sh/) installed, [review and run `Install.command`](https://github.com/BANANASJIM/homebrew-bitwig-agent#quick-install). It installs or upgrades the formula, then verifies and copies the matching controller. Restart Bitwig after installation. On first use, [enable the controller](README.md#2-enable-in-bitwig). Run the printed status command. If you use MCP, paste the installer's separate JSON configuration into your client.

**Manual install.** Use these commands if you prefer the terminal or macOS blocks the shortcut.

```sh
brew install bananasjim/bitwig-agent/bitwig-agent
```

Homebrew keeps the matching controller in its own directory. Copy it into your Bitwig Extensions directory as your normal user. Use the same Homebrew prefix for all commands, especially if `type -a bitwig-agent` lists a pipx or uv installation first.

```sh
prefix="$(brew --prefix bananasjim/bitwig-agent/bitwig-agent)"
"$prefix/bin/bitwig-agent-install" --extension "$prefix/share/bitwig-agent/BitwigAgent.bwextension"
```

Restart Bitwig and [enable the controller](README.md#2-enable-in-bitwig). Check the loaded version and print your MCP configuration.

```sh
"$prefix/bin/bitwig-agent" status --detail=full
"$prefix/bin/bitwig-agent-install" --mcp-config
```

After `brew upgrade bananasjim/bitwig-agent/bitwig-agent`, repeat the controller copy and restart Bitwig. Refresh your MCP configuration if the Python path changed.

### pipx or source checkout

For live capture and Grid probes, choose the [pipx](#persistent-pipx-installation-and-one-off-runs) command that fits your installation. To keep or add harmony analysis, replace `[audio]` with `[audio,analysis]` in either command.

- **New installation** — `pipx install 'bitwig-agent[audio]>=0.8.0'`
- **Existing PyPI installation missing audio or older than 0.8.0** — `pipx install --force 'bitwig-agent[audio]>=0.8.0'`. This replaces the saved package specification. If you pin a version, [review the pin](#custom-location-and-existing-installations) first.

After the command succeeds, run `bitwig-agent-install` to install the matching controller. Restart Bitwig after an upgrade.

To build from source, use a [source checkout with Pixi](CONTRIBUTING.md#source-setup). Run these commands from the repository root, adjusting the app path to your installation. The last command installs the extension in your user account.

```sh
pixi install --locked
JAR="/Applications/Bitwig Studio 6.1.10.app/Contents/Java/bitwig.jar"
BITWIG_API_JAR="$JAR" pixi run install
```

[Enable the controller](README.md#2-enable-in-bitwig) or restart Bitwig after an update. Run `pixi run bitwig-agent status --detail=full` from the same checkout and inspect `bitwigSupport`. For MCP, run `pixi run bitwig-agent-install --mcp-config` and keep the checkout available to the client.

### Live capture and Grid probes

Live capture and Grid probes require the `audio` dependencies, macOS 14.2 or later and a single active stereo Bitwig audio engine. They use Apple's [Core Audio process taps](https://developer.apple.com/documentation/coreaudio/capturing-system-audio-with-core-audio-taps). Install Xcode Command Line Tools (`xcode-select --install`) or Xcode. Either installation must include a macOS 14.2+ SDK. The first silent route or audible recording builds and ad hoc signs **Bitwig Agent Audio.app** under `~/Library/Caches/bitwig-agent/audio/` from the bundled Objective-C source. No developer account is needed. LaunchServices opens the helper in the logged-in user's desktop session. The first capture may prompt for system audio recording permission for this helper. A helper update may require a new grant. See [silent output verification](USAGE.md#verify-output-silently) for permissions, supported outputs and recovery.

## Windows

Private features target Bitwig Studio **6.1.10** (`best-effort`). Install with `pipx install 'bitwig-agent[audio]'` (or `'bitwig-agent[audio,analysis]'` for harmony analysis), then run `bitwig-agent-install`.

**Close Bitwig Studio before upgrading or replacing the extension.** Windows locks the loaded `BitwigAgent.bwextension` while Bitwig is running, so replacing it fails with `Access is denied` until Bitwig exits. Reopen Bitwig afterward and check `bitwig-agent status --detail=full`.

To build and install from a source checkout in PowerShell (with Bitwig Studio closed):

```powershell
pixi install --locked
$env:BITWIG_API_JAR="C:\Program Files\Bitwig Studio\bin\bitwig.jar"
pixi run install
```

Offline audio analysis (`export.audio`, `tracks.bounce`, `audio.analyze`, `project.analyzeTree`, `presets.audition`) works on Windows with the `audio` extra regardless of audio driver. Live output capture and silent routing (`audio.route`, `audio.capture`, `grid.probe`) are not supported on Windows and fail closed with `unsupported_platform`; see [Windows live audio boundaries](VERIFICATION.md#windows-live-audio-boundaries).

## Arch Linux (AUR)

[`bitwig-agent`](https://aur.archlinux.org/packages/bitwig-agent) is published on AUR and maintained by `bananasjim`. Review its `PKGBUILD` and `.SRCINFO` before building. With an AUR helper:

```sh
yay -S bitwig-agent
```

Without a helper, install Arch's `base-devel` prerequisites, then build as a regular user:

```sh
git clone https://aur.archlinux.org/bitwig-agent.git
cd bitwig-agent
makepkg -si
```

This builds the Python component from release source and packages the matching prebuilt Java extension. Runtime dependencies come from pacman; there is no runtime pipx/private-venv requirement. For `audio capture`, `grid probe` and the other audio tools listed above, install `python-numpy python-scipy python-soundfile`. `makepkg` may request privilege for dependency/package installation through pacman; **never run makepkg itself as root**.

Maintainers can also build the mirrored recipe in the source repository's [`packaging/aur`](https://github.com/BANANASJIM/bitwig-agent/tree/main/packaging/aur) directory. The published AUR repository contains only the recipe, generated metadata and license.

Public guides are installed under `/usr/share/doc/bitwig-agent/` and the portable Agent Skills folder under `/usr/share/bitwig-agent/skills/bitwig-agent/`. Copy the whole skill directory to your client's chosen skill location; installing the package does not register a skill or change client settings.

The package places the extension at `/usr/share/bitwig-agent/BitwigAgent.bwextension`. Package installation does not enable it or write into any user's home directory. As the user who runs Bitwig, explicitly opt in:

```sh
bitwig-agent-install --extension /usr/share/bitwig-agent/BitwigAgent.bwextension
bitwig-agent-install --mcp-config
```

Do not run this user-extension installation with `sudo`. Repeat the explicit copy after upgrading the system package, then restart Bitwig to load the new extension; the system asset and already-copied user extension are separate files. Avoid leaving a pipx-installed command ahead of the Arch package on `PATH`; choose one Python installation and regenerate MCP configuration from it.

Bitwig is an optional host dependency, not a forced host upgrade. Installing a newer `bitwig-studio` package does not update your copied extension or relax its private version/hash gate. Keep your licensed, compatible host under your control. See [package design and publication boundaries](docs/packaging.md).

## Release artifacts and integrity

Choose the [GitHub release](https://github.com/BANANASJIM/bitwig-agent/releases) matching your Python package. Replace `X.Y.Z` below with the version number from its tag, omitting the leading `v`.

- `bitwig_agent-X.Y.Z-py3-none-any.whl`: Python MCP server, diagnostic CLI and installer.
- `bitwig_agent-X.Y.Z.tar.gz`: Python source distribution.
- `BitwigAgent.bwextension`: prebuilt Bitwig controller extension.
- `SHA256SUMS`: SHA-256 hashes for all three artifacts.

`bitwig-agent-install` fetches the extension and checksum manifest from the installed Python package's versioned release, checks the extension hash before replacing anything, and installs atomically. A checksum checks integrity against that release manifest; it is not an independent signature or a native-compatibility test. Do not mix Python and extension versions.

If you prefer to download the assets manually, verify their hashes against `SHA256SUMS` using your platform's SHA-256 utility before installation. On Linux, from the directory containing all four assets:

```sh
sha256sum --check SHA256SUMS
pipx install ./bitwig_agent-X.Y.Z-py3-none-any.whl
bitwig-agent-install --extension ./BitwigAgent.bwextension
```

`--extension FILE` copies a local artifact without a release download; its provenance and checksum verification are your responsibility. Installing the wheel on a fully offline machine also requires its Python dependencies already available locally; the wheel alone is not an offline dependency bundle.

## Custom location and existing installations

Use the installer destination reported for your platform and compare it with Bitwig's configured extension location. The default is `~/Bitwig Studio/Extensions/` on Linux and `Documents/Bitwig Studio/Extensions/` under your home directory on Windows and macOS. To use another directory:

```sh
bitwig-agent-install --destination "/absolute/path/to/Extensions"
```

Both options may be combined:

```sh
bitwig-agent-install --extension ./BitwigAgent.bwextension --destination "/absolute/path/to/Extensions"
```

A different existing extension is backed up to `DESTINATION_PARENT/.bitwig-agent-backups/OLD_SHA256/BitwigAgent.bwextension`, outside Bitwig's extension scan directory. Installing identical bytes preserves the existing file. After replacing a loaded extension, restart Bitwig before expecting the new code to run: on 6.1.4 the Settings controller toggle does not load a replaced `.bwextension` (check `status.extension.build`). Keep the Python package and extension matched when upgrading or restoring a backup.

For a PyPI installation, review the new release's compatibility before upgrading both components:

```sh
pipx upgrade bitwig-agent
bitwig-agent-install
```

`pipx upgrade` respects an existing version pin. To change the pin or add extras, specify the version and all extras you want to keep. For example, `pipx install --force 'bitwig-agent[audio,analysis]==X.Y.Z'` selects both extras at a reviewed version. To switch an older GitHub-wheel installation to PyPI, use `pipx install --force bitwig-agent` with your chosen extras. For intentional direct-wheel installations, use `pipx install --force <new-wheel-URL>`. Run `bitwig-agent-install` after a successful change.

Do not upgrade only the Python half. A restore similarly requires both matching versions; an extension backup alone is not a full rollback. Regenerate MCP configuration after replacing or moving the environment, then restart Bitwig. Verify the loaded `extension.version` and `extension.build` with `bitwig-agent status` and investigate any `extensionMismatch` before writing.

## Troubleshooting

### `pipx` or a tool command is not found

Follow the official [pipx installation instructions](https://pipx.pypa.io/stable/installation/), then open a new shell. If pipx is available but `bitwig-agent-install`, `bitwig-agent` or `bitwig-agent-mcp` is not:

```sh
pipx ensurepath
```

Restart the shell afterward.

### Terminal works, GUI MCP client does not

Generate configuration from the installed environment:

```sh
bitwig-agent-install --mcp-config
```

Use that JSON rather than a bare executable name: GUI clients may not inherit the shell's tool `PATH`. The generated command is an absolute Python interpreter path that starts the MCP server (`python -m bitwig_agent.frontends.mcp`; `python -m bitwig_agent` is the CLI, the same as `bitwig-agent`); keep the virtual-environment path intact rather than replacing it with a resolved system-Python symlink. For clients with a 128-tool cap or smaller context windows, add `--profile=compact` (or `core`, `mix`, `grid`, or set `BITWIG_AGENT_MCP_PROFILE` in `env`) and optionally `--read-only` to `args`. If you move/reinstall the tool environment, regenerate the configuration. The static [example](examples/mcp-config.json) uses `bitwig-agent-mcp` and therefore needs that executable on the client's `PATH` (or an absolute executable path substituted). No configuration is installed automatically. Do not replace an existing client configuration wholesale if it contains other servers.

### Writes refused after an unresolved write

An unknown write may leave a hold that blocks further writes in its domain with `pending` / `unresolved`. Inspect the affected state using the read named by `next`. Check `bitwig-agent status` for `holds`. After inspection, release only the relevant hold with `ackable: true` using `bitwig-agent ack --id="$HOLD_ID"`. Restarting Bitwig cannot settle the pending native work. See [recovery](PROTOCOL.md#results-errors-and-recovery).

### `project.save` returns `unknown` / `not_observed`

Stop and keep the response. Check the current project, `projectModified`, the file on disk and any open dialog, including **Save As** or **Recover Projects**. Check the Dashboard visually even if `dialogOpen` is false. The save may still complete. Never resend it or repeat it through the GUI. If the response contains a running job, follow its `next` instead.

### Controller missing or connection refused

1. Confirm the extension is installed in the directory Bitwig scans, then restart Bitwig if necessary.
2. Add/enable vendor **Bitwig Agent**, model **Local API bridge** under Settings → Controllers. No MIDI ports are needed.
3. Run `bitwig-agent status`. Unlike `--help` and `help`, this contacts the host.
4. The default endpoint is `127.0.0.1:61172`; the generated MCP configuration sets `BITWIG_AGENT_PORT=61172`. To run a separate host instance, launch that Bitwig process with a distinct `BITWIG_AGENT_PORT` (for example, `61174`), and set the same value on its MCP/CLI client. The extension reads its process environment during controller initialization. Changing only the client's variable does not reconfigure an already running host.

`BITWIG_AGENT_PORT` is optional. When present in the host environment it must contain one to five ASCII decimal digits representing a port in `1..65535`; empty, signed, whitespace-padded and out-of-range values fail initialization before host bridge construction. The listening address remains fixed at `127.0.0.1`, with no external-interface or automatic port-selection option. Choose distinct ports for separate Bitwig processes; multiple controller instances in one process share its environment and therefore cannot use the same port concurrently.

A stdio adapter starting successfully is not proof that the extension is reachable. An observed status response is connection evidence, not full tool acceptance. Private Grid operations may still be unavailable because their separate version/hash gates fail closed. Do not bypass those gates or expose the unauthenticated endpoint to a network. See [usage safety](USAGE.md) and [verification limits](VERIFICATION.md).

For source builds and local development, use [CONTRIBUTING.md](CONTRIBUTING.md), not the release quickstart.
