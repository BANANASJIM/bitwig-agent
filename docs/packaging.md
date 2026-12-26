# Packaging and release promotion

This guide separates **building/installing a package**, **publishing reviewed release artifacts**, and **operating Bitwig**. None implies the others. For ordinary installation use [INSTALL.md](../INSTALL.md); source prerequisites and contributor checks are in [CONTRIBUTING.md](../CONTRIBUTING.md).

## Distribution status and version contract

The package version is `version` in `pyproject.toml`; this guide writes it as `X.Y.Z`. The project remains experimental/Alpha, and the GitHub release retains its prerelease badge; packaging work does not promote native maturity.

Distribution channels are [PyPI](https://pypi.org/project/bitwig-agent/), [GitHub release assets](https://github.com/BANANASJIM/bitwig-agent/releases), the [project Homebrew tap](https://github.com/BANANASJIM/homebrew-bitwig-agent) and the [AUR package `bitwig-agent`](https://aur.archlinux.org/packages/bitwig-agent), maintained by `bananasjim`. Check the version available from each channel separately before announcing a release there.

Python and Java are a matched release pair. The installer derives the GitHub release tag from its installed Python package version. Keep package metadata, MCP server version, extension definition and release links aligned. Never replace the contents of an existing release with a different build under the same version; make a new version for changed artifacts.

| Asset | Role |
|---|---|
| `bitwig_agent-X.Y.Z-py3-none-any.whl` | Installable Python MCP adapter, CLI and extension installer |
| `bitwig_agent-X.Y.Z.tar.gz` | Python source distribution for independent package building/installing |
| `BitwigAgent.bwextension` | Same-version prebuilt Java extension |
| `SHA256SUMS` | Exactly three unique SHA-256 entries using the three bare asset filenames above |

The Python wheel is not a bundle of the Java extension, Bitwig, a JDK or all transitive Python dependencies. The installer downloads the extension and manifest separately, or copies an explicitly supplied local extension. Manual `--extension` installation trusts the caller's provenance/checksum check. A hash in the same release manifest checks integrity against that manifest, not an independent signing authority or native compatibility.

## Python tools: pipx and the lockfile

`pipx install bitwig-agent` is the persistent PyPI installation: isolated dependencies, exposed entrypoints and a stable environment from which to generate MCP configuration. `pipx run --spec bitwig-agent==X.Y.Z <entrypoint>` is version-pinned ephemeral/cached execution, not persistent configuration. Both can fetch dependencies and neither installs/enables a Bitwig controller merely by resolving the Python package. See [working commands](../INSTALL.md#persistent-pipx-installation-and-one-off-runs).

The package declares Python 3.11+, `mcp>=2.3.0,<3`, `pydantic>=2.12,<3` and `wcwidth>=0.3,<1`. Version `0.2.0` and later use the [MCP 2 low-level API](https://github.com/modelcontextprotocol/python-sdk/blob/v2.3.0/docs/migration.md#lowlevel-server), matching Arch's current system SDK; it does not retain an SDK 1 compatibility path or bundle a private Python environment. [`pixi.lock`](https://github.com/BANANASJIM/bitwig-agent/blob/main/pixi.lock) pins the source/development environments, not downstream installations. Use `pixi install --locked` for reproducible contribution; the `py311-mcp-min` environment pins the minimum supported MCP SDK in the lock itself.

`README.md` is also the PyPI long description. Use absolute public URLs for repository files: relative links resolve beneath the PyPI project page, not GitHub. Changing that embedded description requires a new package version, never replacement files under an existing version.

## Homebrew tap for Apple Silicon

The [project tap](https://github.com/BANANASJIM/homebrew-bitwig-agent) targets macOS 14+ on Apple Silicon. The formula pins the released wheel, its audio and analysis dependencies and the matching controller. The tap's `Install.command` verifies and copies the matching controller automatically; after a manual `brew install` or `brew upgrade`, [copy the controller separately](../INSTALL.md#homebrew-on-apple-silicon). Live capture and Grid probes require [macOS 14.2+ and Core Audio setup](../INSTALL.md#live-capture-and-grid-probes).

When a `vX.Y.Z` GitHub release is published, [`homebrew.yml`](https://github.com/BANANASJIM/bitwig-agent/blob/main/.github/workflows/homebrew.yml) resolves Apple Silicon Python 3.13 wheel pins on a `macos-15` runner, renders `Formula/bitwig-agent.rb`, installs and smoke-tests it offline (`HOMEBREW_FORMULA_BUILD_NETWORK=deny PIP_NO_INDEX=1`, `brew test` and `scripts/smoke-package.py`), and uploads the verified `wheels.json` and formula artifacts. If `HOMEBREW_TAP_TOKEN` is configured in the tag-restricted `homebrew` environment (`v*` tags, fine-grained PAT scoped to `BANANASJIM/homebrew-bitwig-agent` with Contents write), it immediately dispatches the tap's `update.yml` workflow; otherwise the tap's scheduled `update.yml` (or a manual dispatch) updates and tests `Formula/bitwig-agent.rb` with its own `GITHUB_TOKEN`. For manual local pin refreshes and tests, see [packaging/homebrew/README.md](../packaging/homebrew/README.md).

## Arch/AUR recipe

The reviewed recipe lives in [`packaging/aur`](https://github.com/BANANASJIM/bitwig-agent/tree/main/packaging/aur) and is published through the separate [AUR package repository](https://aur.archlinux.org/packages/bitwig-agent). Review it before executing `makepkg`; build as a normal user. [INSTALL.md](../INSTALL.md#arch-linux-aur) gives helper/manual installation and the explicit user-extension copy.

### Package layout and dependencies

The package is named `bitwig-agent`, not `bitwig-agent-bin`: its Python component is built from the versioned Python source distribution. The same-version prebuilt Java extension uses the Arch Java packaging exception for Java artifacts. This avoids requiring a user's proprietary Bitwig host JAR merely to package the public Python tools.

- Build Python with the standard `python-build --no-isolation` / `python-installer --destdir` path and declared build dependencies.
- Use Arch's system `python-mcp`, `python-pydantic` and `python-wcwidth` at runtime; `python-numpy`, `python-scipy` and `python-soundfile` (the wheel's `audio` extra, for `audio.analyze` and the tools that measure through it) are `optdepends`. No runtime pipx, embedded private virtualenv or pip-driven package-manager hook is needed.
- Put the prebuilt extension at `/usr/share/bitwig-agent/BitwigAgent.bwextension`, with license/notices in the package's standard shared locations.
- Install public guides under `/usr/share/doc/bitwig-agent/`, retaining their `docs/` subdirectory, and the copyable skill under `/usr/share/bitwig-agent/skills/bitwig-agent/`. A skill consumer copies the whole skill directory rather than only `SKILL.md`.
- Do not run network package resolution from `package()` or a post-install hook. Source retrieval and hash verification belong to `makepkg`'s source phase.
- Never write into user homes from a privileged package install. Each user explicitly copies the packaged extension with `bitwig-agent-install --extension /usr/share/bitwig-agent/BitwigAgent.bwextension` and enables it in Bitwig.
- Keep Bitwig as an optional host dependency. Do not force installation or upgrade of the proprietary host, or imply that its AUR version is natively accepted here.

The Python sdist excludes downstream `packaging/` so that the AUR recipe can record the sdist's real checksum without recursively changing that same sdist. The public repository remains the source of the downstream recipe and `.SRCINFO`. For the same reason the sdist excludes the tests of repository-only files (`tests/test_aur_workflow.py`, `tests/test_coverage_gate.py`, `tests/test_homebrew.py`, `tests/test_release.py`), and `check()` explicitly ignores the AUR workflow and release tests for older source distributions that still included them. Any new test that reads a path outside `src/`, `tests/`, `docs/`, `skills/`, `scripts/` or `examples/` must be excluded the same way. The `tests/test_song_view.py` cases that need music21 skip without it (Arch's `python-music21` is older than the 10.5 the analysis extra needs). The [release-tag workflow](#release-procedure) runs `check()`'s pytest on a fresh sdist outside the checkout and fails the tag if one slips through.

### Maintaining the recipe

The [release command](#release-procedure) sets the recipe's version and source hashes from the **exact built candidate artifacts** and commits the final recipe with the release source before tagging. To test the recipe before publication, prefill `makepkg`'s source cache with that sdist and version-aliased extension. Build/check and rebuild without `--cleanbuild` in an isolated official Arch environment, inspect installed file ownership/dependencies/notices, exercise offline entrypoints and smoke the real installed Python package outside the checkout. After any other `PKGBUILD` change, regenerate `.SRCINFO` from it:

```sh
cd packaging/aur
makepkg --printsrcinfo > .SRCINFO
```

Keep `PKGBUILD` and `.SRCINFO` synchronized. After the matching GitHub release and Arch checks pass, copy only `PKGBUILD`, `.SRCINFO` and `LICENSE` into a separate checkout of `ssh://aur@aur.archlinux.org/bitwig-agent.git`. Review and commit that update, then push its `master` branch; AUR does not accept another branch. Never push build outputs, the upstream code history or private evidence into the AUR repository. Confirm the public package's version and maintainer after pushing; a local recipe or successful build alone does not establish publication.

Changes to the system package do not update an already-copied user extension. Users repeat the opt-in copy and reload the controller while keeping versions matched.

The separate [`aur.yml` workflow](https://github.com/BANANASJIM/bitwig-agent/blob/main/.github/workflows/aur.yml) runs on a published GitHub release or explicit manual dispatch, **not** on each main-branch push: its immutable release sources must already exist. It checks tag/Python/recipe version agreement, then builds and rebuilds as an unprivileged user inside a digest-pinned disposable official Arch container. It checks `.SRCINFO`, rejects namcap errors, installs with documentation extraction enabled, verifies owned files and exercises the matching installed Python/MCP consumer plus the explicit user-extension copy. The release run verifies real published downloads; updating main afterward cannot repair a stale recipe in an existing tag. It never uploads to AUR, installs Bitwig or changes a real user's extension directory. Consult actual workflow output; configured checks are not proof of success. The job installs the recipe's dependencies from `.SRCINFO`; to re-validate an existing release with the current workflow, run it manually from `main` with the `tag` input (for example `v0.6.0`), which checks out that tag's recipe.

The 0.10.2 extension maps three Bitwig versions on Linux (6.1.4, 6.1.7 and 6.1.10) and a separate 6.1.10 build on each of Windows and macOS. See [supported versions](../README.md#supported-bitwig-versions). Older artifacts and pinned recipes remain unchanged. Never replace their bytes or relax the loaded-JAR gate to accommodate a host upgrade.

## Build once, promote the same artifacts

The maintainer builds the Python wheel, Python sdist and Java extension from one reviewed source/version snapshot. Java building requires the maintainer's own licensed host JAR (pixi supplies JDK 25); public CI is not supplied with the proprietary JAR. The extension targets Java 11 bytecode but its Bitwig loader superclass requires JDK 25 to read during building/checking.

1. Merge the version-scoped edits and native records, resolve the lockfile, and run the applicable [verification layers](../VERIFICATION.md). Record which layers actually ran.
2. Run the [release command](#release-procedure): it builds the wheel, sdist and extension (against one registered JAR per Bitwig version) from one commit, records `SHA256SUMS` and the Arch recipe's hashes from those same bytes, and tags the source and recipe. The recipe's exclusion from the sdist avoids checksum recursion.
3. Inspect packaged contents and licenses. Do not include the host JAR, proprietary factory assets, credentials, private diagnostics or machine configuration.
4. Publish all four unchanged assets on the matching `vX.Y.Z` GitHub release.
5. Consume the real downloaded artifacts in isolated environments outside the checkout and confirm the release-triggered Arch workflow checks that version. Extension download/copy checks must use an isolated destination, not a user's native controller directory. Package/MCP startup checks do not authorize or establish native DAW behavior.
6. If PyPI publication is authorized and configured, promote the same wheel/sdist through the workflow below. Do not rebuild a different wheel under the same version for a different registry.

## Release procedure

A local release build needs one licensed JAR per Bitwig version in `host.json`. For 6.1.10 any one of the registered platform builds can compile the shared adapter. The extension bundles all platform name tables and selects one at runtime by the loaded JAR’s hash. Public CI has no access to the proprietary JARs.

**Before the command**, in an ordinary pull request merged to `main`:

- Choose `X.Y.Z` by [Semantic Versioning](https://semver.org/spec/v2.0.0.html). While the version is `0.y.z`, a `Breaking changes` or `Added` entry under `Unreleased` bumps the minor version; fixes alone bump the patch version.
- Edit the `Unreleased` entries of [CHANGELOG.md](../CHANGELOG.md) into their released form (merge duplicates, move breaking changes), but leave the heading `## [Unreleased]`: the command dates it.
- Update the release-scoped support statements, which name the version: `git grep -nF` the previous version (for example `0.6.0`) finds them in the README (warning, badge, supported-versions table), INSTALL, USAGE, VERIFICATION, the docs index, the architecture guide, this guide, the skill's version reference and the bug-report form.
- Run `pixi run capabilities --to-verify` for the latest supported host and verify every listed capability natively on an isolated test instance with the native harness (`pixi run native-*`): during the run, `pixi run native-verdict <capability> pass|fail` (add `--judgement=tester` when a person judged it) records each verdict; after `native-down`, `pixi run native-record <run id>` writes the run's record to `docs/verification/`. Commit it and regenerate the map. Never write a record by hand. A capability left unverified keeps its "not yet verified" status. Nothing ships with a claim the records do not back.

**The command**, from a clean checkout of the updated `main`:

```sh
pixi install --locked
BITWIG_HOST_JARS=/path/to/host-jars pixi run release X.Y.Z --dry-run   # 6.1.4.jar, 6.1.7.jar, ... ; changes no tracked file and builds into build/release/X.Y.Z.dry-run
BITWIG_HOST_JARS=/path/to/host-jars pixi run release X.Y.Z
```

`pixi run release` ([`scripts/release`](https://github.com/BANANASJIM/bitwig-agent/tree/main/scripts/release)) stops at the first failed check and prints what it found. In order, it:

1. Checks the tree is clean and `HEAD` is `origin/main` (or the commit `--commit` names), no tag at or above `X.Y.Z` exists, `Unreleased` has entries, and `pyproject.toml`, `PKGBUILD` and `.SRCINFO` agree on the current version.
2. Renames `## [Unreleased]` to `## [X.Y.Z] - YYYY-MM-DD` under a new empty `Unreleased`, points `[Unreleased]` at `compare/vX.Y.Z...HEAD`, adds the `[X.Y.Z]` release link ([Keep a Changelog 1.1.0](https://keepachangelog.com/en/1.1.0/)), sets the version in `pyproject.toml` and the recipe, and commits `Release X.Y.Z` on a new `release-X.Y.Z` branch.
3. Builds the wheel and sdist (`python -m build`) and the extension (`scripts/build.py --release`) from that commit, and checks each carries `X.Y.Z`, the extension's build names the commit and every sdist member is a file git tracks (a stray local cache, even one with its own `.gitignore`, fails the cut, dry run included).
4. Writes `SHA256SUMS` (exactly the three bare asset filenames), records the sdist and extension hashes in `PKGBUILD` and `.SRCINFO` (what `updpkgsums` and `makepkg --printsrcinfo` would write), checks none is the previous release's, and commits the recipe. `packaging/` is excluded from the sdist, so this commit does not change it: the command rebuilds the sdist and requires the same bytes. That relies on the locked hatchling: do not refresh `pixi.lock` between the release commit and the tag (the command also ignores `SOURCE_DATE_EPOCH`).
5. Tags that commit `vX.Y.Z` (annotated) and checks the tag carries the version and the built hashes.
6. Writes `build/release/X.Y.Z/notes.md`: the changelog's `X.Y.Z` section, the checks it ran with the extension build, the native verification records added since the previous release, a link to the [capability map](capabilities.md), and `SHA256SUMS`. The changelog is the source of the release notes; do not add notes that are not in it. Add the verification the command cannot see (for example `pixi run check --all` and the native runs' outcome) by editing the draft.

It pushes nothing. It prints the remaining commands: push the tag and the branch, then `gh release create vX.Y.Z --verify-tag --draft` (plus `--prerelease` for a `0.y.z` release) with the four assets, which creates the draft on the pushed tag and never a new tag. `--push` runs them and checks the draft has exactly the four assets. Pushing the tag starts the [release-tag workflow](https://github.com/BANANASJIM/bitwig-agent/blob/main/.github/workflows/release-tag.yml): it rebuilds the sdist from the tag and requires the recipe's hash, requires one version in `pyproject.toml`, `PKGBUILD` and `.SRCINFO`, rejects any recipe hash of the previous release, and runs the recipe's pytest on that sdist outside the checkout, and diffs `.SRCINFO` against `makepkg --printsrcinfo`. The extension needs the proprietary host JARs and cannot be rebuilt in CI; its hash is checked against the published asset by `aur.yml`'s `makepkg`.

**After the command**, by hand:

- Open a pull request from `release-X.Y.Z` and merge it with a merge commit (not squash), so `main` contains the tagged commit.
- Check the release-tag workflow passed, download and verify the draft's assets, edit the notes if needed, then publish the release. Publishing starts `publish-pypi.yml` and `aur.yml`; once the `vX.Y.Z` release artifacts pass verification, `publish-pypi.yml` publishes automatically to PyPI through the tag-restricted `pypi` environment ([prerequisites](#external-accountenvironment-prerequisites)). A manual `publish=false` run on the tag remains available for validation only.
- After `aur.yml` passes, publish the recipe through the separate AUR Git repository's `master` branch ([maintenance](#maintaining-the-recipe)); confirm the public package version and maintainer before announcing helper-based installation.
- Neither a pending PyPI publisher nor an AUR recipe establishes public package availability; retain GitHub release assets as an alternative installation source.

If a step fails before the first commit, the command restores the edited files and removes the new branch. After it, nothing has been pushed: `git checkout -`, delete the `release-X.Y.Z` branch (and the `vX.Y.Z` tag if it was created), fix the cause on `main` and run the command again. If a `--push` command fails, the command prints what was already pushed, the commands that remain, and how to delete what this run pushed (and a draft `gh release create` may have left).

## PyPI Trusted Publishing

[`publish-pypi.yml`](https://github.com/BANANASJIM/bitwig-agent/blob/main/.github/workflows/publish-pypi.yml) runs automatically when a GitHub release is published, and publishes to PyPI (still behind the `pypi` environment and Trusted Publisher). It can also be dispatched manually; a manual run's `publish` boolean defaults to **false** (validation only). Ordinary pushes never trigger it. It requires an exact `refs/tags/vX.Y.Z` ref and matching package versions. The default validation run downloads the published GitHub wheel, sdist, extension and manifest, verifies the three unambiguous checksum entries, and exercises installed wheel and sdist consumption outside the checkout. Only the Python artifacts are staged for PyPI.

A published non-draft GitHub release may retain its prerelease badge. The workflow still requires a stable-form `vX.Y.Z` tag and matching Python distribution metadata; a GitHub UI badge does not change the Python package version.

Run validation-only from the release tag:

```sh
gh workflow run publish-pypi.yml --ref vX.Y.Z -f publish=false
```

The separate publish job runs automatically on `release: published` or an explicit `publish=true` dispatch (never on `publish=false`), uses GitHub environment **`pypi`** (restricted to `v*` tags), and receives `id-token: write` there for short-lived OIDC credentials. The validation job has read-only permissions. No long-lived PyPI API token should be introduced. The publication job promotes the validated Python artifacts instead of checking out and rebuilding project source.

### External account/environment prerequisites

An authorized maintainer must confirm these bindings before promotion; the workflow file does not create registry ownership:

| PyPI Trusted Publisher field | Value |
|---|---|
| Project name | `bitwig-agent` |
| Owner | `BANANASJIM` |
| Repository | `bitwig-agent` |
| Workflow filename | `publish-pypi.yml` |
| Environment name | `pypi` |

For this existing PyPI project, confirm ownership by `bananasjim` and the configured publisher above. For a new project only, use PyPI's **pending publisher** setup under the intended account; it does not reserve or publish a project name. Never create a new pending publisher instead of confirming an existing project's ownership.

The repository's GitHub `pypi` environment is configured with deployment tag pattern `v*` (not branches) and no manual reviewer gate, so publishing a `vX.Y.Z` GitHub release promotes the verified artifacts to PyPI automatically. The workflow itself additionally enforces the stricter `vX.Y.Z` tag syntax. Reconfirm environment protections before publishing because account settings are mutable and are not created by the workflow file.

To re-run publication manually on an already-published tag:

```sh
gh workflow run publish-pypi.yml --ref vX.Y.Z -f publish=true
```

Observe the workflow result, then check the actual PyPI project/version and consume its artifacts before announcing index-based installation. OIDC setup and a successful upload are separate evidence. GitHub attestation/provenance does not establish native DAW acceptance.

## Packaging verification is not host acceptance

The public CI and local checks cover package content, dependencies, CLI discovery, MCP handshake, checksum handling, Arch packaging and skill format in their own scopes. Read the current workflow output for the revision being released; configuration alone is not passing evidence. Matching Python/extension versions also do not establish all-method host support. Native testing requires explicit permission, one writer and a disposable project; audio, GUI and save/reopen remain separate evidence layers.

## Primary references

- [pipx documentation](https://pipx.pypa.io/stable/)
- [pixi documentation](https://pixi.sh/latest/)
- [Arch Python package guidelines](https://wiki.archlinux.org/title/Python_package_guidelines)
- [Arch Java package guidelines](https://wiki.archlinux.org/title/Java_package_guidelines)
- [AUR submission guidelines](https://wiki.archlinux.org/title/AUR_submission_guidelines)
- [PyPI Trusted Publishers](https://docs.pypi.org/trusted-publishers/)
- [Creating a PyPI project through a pending publisher](https://docs.pypi.org/trusted-publishers/creating-a-project-through-oidc/)
- [GitHub deployment environments](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)
