# Homebrew recipe for Apple Silicon

The [project tap](https://github.com/BANANASJIM/homebrew-bitwig-agent) targets Apple Silicon, macOS 14 or later and Homebrew Python 3.13. See the [installation guide](../../INSTALL.md#homebrew-on-apple-silicon) for the controller copy and MCP setup.

```sh
brew install bananasjim/bitwig-agent/bitwig-agent
```

This directory supplies the pins and template for the tap. On macOS, the [0.10.2 release](https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.10.2) supports private features only with Bitwig Studio 6.1.10 (best-effort). Live capture and Grid probes require [macOS 14.2+ and Core Audio setup](../../INSTALL.md#live-capture-and-grid-probes).

## Build and test locally

Use a disposable Mac test environment with a short Homebrew prefix, Python 3.13 and no conflicting commands. The standard Apple Silicon prefix is `/opt/homebrew`. In a long custom prefix, Homebrew can fail to fit the relocated Pillow library ID into its Mach-O header. The recipe has been tested in a short isolated prefix on macOS 15.1.1.

Run from the repository root. Start with a fresh local tap directory. Inspect the generated formula before trusting it. These commands do not create a remote repository.

```sh
formula=local/bitwig-smoke/bitwig-agent
tap="$(brew --repository)/Library/Taps/local/homebrew-bitwig-smoke"
mkdir -p "$(dirname "$tap")"
mkdir "$tap" &&
  git -C "$tap" init &&
  mkdir "$tap/Formula" &&
  python3.13 scripts/homebrew.py > "$tap/Formula/bitwig-agent.rb" &&
  cat "$tap/Formula/bitwig-agent.rb"
```

On Homebrew versions that require [explicit trust](https://docs.brew.sh/Manpage), trust only the reviewed formula in the test environment. Then fetch all pinned resources before building with network access disabled for the formula.

```sh
brew trust --formula "$formula"
brew fetch --build-from-source "$formula"
HOMEBREW_FORMULA_BUILD_NETWORK=deny PIP_NO_INDEX=1 brew install --build-from-source "$formula"
brew test "$formula"
prefix="$(brew --prefix "$formula")"
"$prefix/libexec/bin/python" -I scripts/smoke-package.py --expected-version "$(python3.13 -c 'import json; print(json.load(open("packaging/homebrew/wheels.json"))["version"])')"
```

Homebrew itself may fetch metadata and its own prerequisites. The formula installs only the fetched wheels, using a private environment and `pip --no-index --no-deps`, then runs `pip check`. The smoke script initializes MCP and lists tools without connecting to a running Bitwig instance. No step above copies a controller into Bitwig.

## Refresh the pins

On every published `vX.Y.Z` GitHub release, [`.github/workflows/homebrew.yml`](../../.github/workflows/homebrew.yml) runs automatically on `macos-15` (`arm64`) to resolve the Python 3.13 wheel pins, render `bitwig-agent.rb`, test the formula offline with `brew test` and `scripts/smoke-package.py`, and upload `wheels.json` and `bitwig-agent.rb` as workflow artifacts. If `HOMEBREW_TAP_TOKEN` is configured in the tag-restricted `homebrew` environment, it dispatches `update.yml` in `BANANASJIM/homebrew-bitwig-agent` immediately; otherwise the tap's own `update.yml` workflow checks for new releases on schedule (or via `gh workflow run update.yml -R BANANASJIM/homebrew-bitwig-agent -f tag=vX.Y.Z`) using its built-in `GITHUB_TOKEN`.

To refresh and test manually on a local Apple Silicon Mac, keep this separate from tagging and publishing the upstream package. Use a clean directory and the [GitHub CLI](https://cli.github.com/manual/gh_release_download) on the target Mac. Choose the release tag explicitly.

```sh
tag=v0.10.2
work=$(mktemp -d)
gh release download "$tag" --repo BANANASJIM/bitwig-agent --dir "$work" \
  --pattern '*.whl' --pattern 'BitwigAgent.bwextension' --pattern SHA256SUMS
wheel="$work/bitwig_agent-${tag#v}-py3-none-any.whl"
python3.13 -I -m pip --isolated install --dry-run --ignore-installed --only-binary=:all: \
  --platform macosx_14_0_arm64 --report "$work/report.json" "${wheel}[audio,analysis]"
python3.13 scripts/homebrew.py --lock-from "$work" > "$work/wheels.json"
diff -u packaging/homebrew/wheels.json "$work/wheels.json"
```

Review every new URL, version, digest and platform tag. The [pip report](https://pip.pypa.io/en/stable/cli/pip_install/#installation-report) stays local. The generator verifies both release assets against `SHA256SUMS`, checks their embedded versions and records only hashes and public wheel URLs. Accept a reviewed update by copying `$work/wheels.json` to `packaging/homebrew/wheels.json`, then repeat the installation checks. Submit only the generated `Formula/bitwig-agent.rb` for review in the tap. Check it on a clean Apple Silicon runner before publishing.

## Updating an existing installation

Check `type -a bitwig-agent` first. A pipx or uv command earlier on PATH can hide the Homebrew version. After upgrading the formula, use the same prefix for the CLI, installer and MCP configuration. The controller copy is an explicit user action.

```sh
formula=bananasjim/bitwig-agent/bitwig-agent
brew upgrade "$formula"
prefix="$(brew --prefix "$formula")"
"$prefix/bin/bitwig-agent-install" --extension "$prefix/share/bitwig-agent/BitwigAgent.bwextension"
"$prefix/bin/bitwig-agent-install" --mcp-config
```

The installer keeps a content-addressed backup outside Extensions and refuses a conflicting backup. Restart Bitwig, then run `"$prefix/bin/bitwig-agent" status --detail=full` and check the loaded extension version and any `extensionMismatch` warning. A rollback needs the matching client and controller together.
