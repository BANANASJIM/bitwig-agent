# Contributing

Participation follows the [Code of Conduct](CODE_OF_CONDUCT.md). Keep changes focused on helping agents complete real Bitwig tasks. Domain operations belong in their existing modules; transport, validation and native bindings remain separate. Do not add automatic retries or GUI fallback for uncertain writes.

## Source setup

End users should use the [released wheel and extension](README.md#quickstart) when its host boundary fits. Current source requires a checkout, [pixi](https://pixi.sh/latest/installation/), and your own licensed **Bitwig 6.1.4, 6.1.7 or 6.1.10 / API 25** installation. Pixi supplies Python, JDK 25 and PMD from conda-forge; the extension's loader superclass uses class-file version 69, so JDK 25 is needed to compile/run Java checks, while generated extension classes still target Java 11.

From the repository root:

```sh
pixi install --locked
pixi run install
```

`install` builds `build/BitwigAgent.bwextension` and copies it into your Bitwig Extensions directory. The extension build compiles against your installed host JAR, `/opt/bitwig-studio/bin/bitwig.jar` unless `BITWIG_API_JAR` names another; that JAR must be one `src/bitwig_agent/shared/host.json` lists by SHA-256, and only that version's Grid insertion adapter is built. A release build (`python scripts/build.py --release`) needs every listed version: set `BITWIG_HOST_JARS` to a directory of `<version>.jar` files (one `<version>.jar` per Bitwig version in `host.json`, for example `6.1.4.jar`, `6.1.7.jar`, `6.1.10.jar`; a version with entries for several platforms takes any one of its listed JARs); each adapter is compiled against its own JAR after a SHA-256 check. The build downloads and verifies pinned Gson on first use. The proprietary host JAR is not bundled. Installation does not enable the controller: follow [the enable/connect steps](README.md#2-enable-in-bitwig). The checkout's CLI and MCP server run from its editable pixi environment (`pixi run bitwig-agent --help`). For a checkout-based MCP configuration, run `pixi run bitwig-agent-install --mcp-config`; keep the checkout's `.pixi` environment available to the client. Pixi cannot install PyPI-only applications globally, so there is no pixi equivalent of a tool install.

## Documentation

Edit the guides in the repository root or `docs/`. Stage your changes before you [preview the site locally](doc/README.md). The preview uses the Git index.

## Development checks

Everything runs through pixi tasks; the default environment includes the optional audio-analysis dependencies, so the offline suite exercises its PCM checks rather than skipping them.

| Task | Does |
|---|---|
| `pixi run test` | host-free Python tests |
| `pixi run lint` | static gates below |
| `pixi run fmt` | apply ruff fixes and reformat Python and Java |
| `pixi run test-java` | simulated-host Java tests (JUnit 5, one JVM) |
| `pixi run fixture` | real MCP/Java fixture |
| `pixi run check` | the layers the changed paths need, classified by `scripts/changes.py` against `origin/main` (docs only: lint and the doc tests); `pixi run check --all` runs lint, offline, Java and fixture regardless, and is the pre-merge and release gate |
| `pixi run dist` | sdist and wheel in `dist/` |
| `pixi run extension` | `build/BitwigAgent.bwextension` |
| `pixi run build` | `dist` and `extension` |
| `pixi run install` | build and install the extension, see above |
| `pixi run smoke-dist` | install each built distribution into a fresh venv and smoke it (`--mcp VERSION` pins the MCP SDK) |
| `pixi run validate-skills` | Agent Skills format check |

`extension` (and so `build` and `install`) needs your own compatible Bitwig host JAR (default `/opt/bitwig-studio/bin/bitwig.jar`; override with `BITWIG_API_JAR`). `test-java` and `fixture` use the checksum-pinned public extension API unless `BITWIG_API_JAR` is set. Pixi provides JDK 25 and PMD, so no Java toolchain setup is needed. CI's other environments (`py311`, `py314`, `py311-mcp-min`, which pins the minimum supported MCP SDK) run with `pixi run -e ENVIRONMENT test`.

The `lint` task needs neither the API jar nor Bitwig; it downloads only the checksum-pinned palantir-java-format (native binary, or the pinned JVM jars where none exists for the host) into `build/deps`. All pinned downloads, including the Java jars, are listed in `extension/deps.toml`. Lint covers tracked and untracked-but-not-ignored files. Run a single layer through `pixi run python scripts/check.py --layer lint`.

Any duplicate at the configured CPD token threshold fails lint. `git config blame.ignoreRevsFile .git-blame-ignore-revs` hides the mechanical format commit from blame.

The default checks do not launch Bitwig. See [VERIFICATION.md](VERIFICATION.md) for layer boundaries. CI ([workflow](.github/workflows/ci.yml)) first classifies the change with the same `scripts/changes.py`; a pull request that touches only `*.md`, `docs/` or `skills/` runs `Lint` plus the doc-example and generated-doc tests and skips the other jobs (a job skipped by `if` reports success, so the required checks do not hang), and `main` always runs everything. For code changes, the jobs include `Lint`, `Java unit tests`, `Java tests and fixture`, the Python matrix (`py311`, `py314`, `py311-mcp-min`), `Check` on Linux arm64 (blocking; x64 is covered by the jobs above) and, on `main` only, Windows and macOS runners (informational); `Package` (distribution build, `smoke-dist`, `validate-skills`); and a reachable-history secret scan. Arch packaging is a separate downstream check ([`aur.yml`](.github/workflows/aur.yml), on release). [CodeQL](.github/workflows/codeql.yml) scans the workflows, Python and Java sources on every PR and weekly, and [OpenSSF Scorecard](.github/workflows/scorecard.yml) checks the repository's supply-chain practices on `main`; both report to the repository's code scanning alerts. [Dependabot](.github/dependabot.yml) proposes updates to the SHA-pinned actions; it cannot read `pixi.lock`, so the lockfile is updated by hand. None claims to build against or test a live proprietary host. Consult actual workflow output rather than treating configured jobs as passing evidence.

## Mapping a new Bitwig release

Native bindings use obfuscated host names that change with every Bitwig release and platform. Binding code names them only by semantic keys; each `host.json` entry selects a name table, `src/bitwig_agent/shared/names_<version>.json` (`names_<version>_<platform>.json` for another platform's jar of that version): `classes` maps a key to a host class, `members` maps a key to `{owner, name, desc}`, where `owner` is a class key and `desc` the member's JVM descriptor in that jar. `scripts/remap` maps the table from one `bitwig.jar` to another (a new release, or the same release on another platform) offline: it parses class files as data and never loads or runs host code. Use absolute paths (the tasks run from the repository root).

1. Generate the new table from the latest maintained one. New keys are found and natively checked on the latest version first and mapped back to the previous one the same way (swap the jars); a key that does not map back is decided by a person, as an explicit `null` for that version, never left out.

   ```sh
   pixi run remap -- LATEST/bitwig.jar NEW/bitwig.jar --from-table src/bitwig_agent/shared/names_6_1_10.json \
       --out src/bitwig_agent/shared/names_<new>.json --report build/remap-<new>.md
   ```

   Any key not mapped `exact` or `confident` fails the run and writes no table; read the report before going on.
2. Verify the table on its jar and record that check (offline CI compares the table and jar hashes with the record):

   ```sh
   PYTHONPATH=scripts pixi run python -m remap.table verify src/bitwig_agent/shared/names_<new>.json \
       NEW/bitwig.jar --record tests/fixtures/names_verified.json
   ```

3. Add the `host.json` entry (`version`, `platform`, `apiVersion`, `jarSha256`, `names`, `tier`; a table that is not natively verified yet is `untested`, see [the release procedure](docs/name-tables.md#maintainer-release-procedure)) and the entry's `extension/src/host/<version>/BitwigAgentGridInsertion_<version>.java`, with the override names from the new table.
4. Bind every native port on the new jar, the bindings resolved on first use included, and compare the types the code binds each member with against its `desc`: `pixi run test-java --host-jar NEW/bitwig.jar` (the jar joins only the test classpath; no host code runs). `BITWIG_HOST_JARS=NEW/bitwig.jar pixi run test tests/test_names_tables.py` repeats step 2's resolution check.
5. Native smoke on the test instance, then fix only the ports that fail; a structural change gets a new adapter, chosen for that entry in the port's method of `nativehost.NativePorts`.

A table's key that was added after an entry shipped is resolved where it is first used (`nativehost.LazyBinding`), not in its adapter's constructor, so an older entry without it fails only that feature with `native_unavailable`.

The older harness mode maps symbols from a harness log plus a hand-written list of symbols the harness cannot see (`--harness run.txt --extra extra.tsv --map map.json --report map.md`); both formats are described in `scripts/remap/inventory.py`. Bitwig keeps the numbers of its model types, properties and operations across releases, so `scripts/remap` pairs classes by type number before any fingerprint (`typenumbers.py`), their supertypes by the numbered types below them (`subtypes.py`), and members by property or operation number before matching by shape alone (`propertynumbers.py`). Each member is matched inside its own declaring class, because obfuscated names are not consistent across classes. Every symbol gets a status (`exact`, `confident`, `uncertain`, `unmapped`), its evidence and a body comparison (`identical`, `renamed-only`, `no-body`, `changed`); the report lists everything that is not `exact`, changed bodies and structural checks. `--no-order` repeats the run without declaration-order anchoring as a control. The report contains symbol names and jar hashes only. Never commit a Bitwig jar or decompiled code: the tests build tiny synthetic class files instead.

## Code style

The tools decide formatting, types, duplicate code, the `protocol/` import direction and warnings: run `pixi run fmt`, then `pixi run check`. Fix the cause; a suppression needs a reason the tool cannot infer. Everything below is judgment the tools cannot check. When rules conflict, earlier wins:

1. **Correct and fail-closed.**
2. **Optimal design.** Never keep a worse design for temporary or historical reasons; diff size, old wording and existing call sites are not reasons.
3. **Minimal.** The least code that is clear, correct and complete. Not terse, not clever.
4. **One responsibility** per module, class and function.
5. **One source per fact.** No duplicated logic, no hardcoded values.
6. **Decoupled.** Depend inward through narrow interfaces.

- **Structure.** The directory tree is documentation ([layers and ownership](docs/architecture.md)). Put new code where its layer and domain live; if nothing fits, fix the structure instead of adding a misc module. Native bindings return plain data; they do not parse requests, build JSON or apply domain rules.
- **Facts.** Method metadata and request shapes are defined once in `protocol/`; Java consumes the generated `protocol.json`. Derive method lists, timeouts, enums and limits instead of restating them. A number in a message comes from the constant that enforces it. One concept has one name across Python, Java and the wire.
- **Changing code.** Refactor fully to the right design and update every call site: no shims, aliases, re-exports or legacy paths. A behaviour-preserving refactor proves it (for example, exported schemas byte-identical); a behaviour change is explicit and versioned.
- **Comments.** Add none, and remove the comments in code you touch (older code still has some; a full cleanup is separate work). Put the reason for a change in the commit message and PR description; move reverse-engineered native names to the name tables and measured host behaviour to PROTOCOL.md or VERIFICATION.md.
- **Errors and writes.** Writes compare-and-set, read back, and never retry `unknown` (outcomes are defined in [PROTOCOL.md](PROTOCOL.md#results-errors-and-recovery)). Build failures only through `Errors` with a `Reason` (Java) and `bridge_error` / `unknown_result` (Python); an error means nothing changed, a possible change is an `unknown` result. A safety gate must answer a failure that was actually observed; no gates against imagined ones.
- **Coverage.** Lines a PR changes must be at least 90% covered by Python or Java tests; there is no global target. Native bindings (`nativehost/Native*` and `extension/src/host/`) are excluded because native E2E covers them. Run `pixi run coverage` (also `check.py --layer coverage`, off by default since it repeats the test runs); On PRs, the Python 3.14 and Java tests each produce their coverage report in one run. The required `Java tests and fixture` job checks both reports against the base branch. The threshold and exclusions live in `scripts/coverage-gate.py`.
- **Tests.** Test every layer. Shared fakes live in `tests/fakes.py` and the composed-write fakes in `tests/composed_support.py` (one strict fake host in Java); never import from another test file. Tests use synthetic data generated in the test; they never read files outside the repository (the user's home, another project's or a dogfood run's artifacts) and never skip on what one machine happens to have, so a skipped test is not a green one. A test that needs a real local resource is opt-in and outside the default run: it carries the `local_resource` marker and reads the resource from an explicit variable (`pytest -m local_resource -o addopts=`); a fixture empties the home and the `BITWIG_*` variables for every other test. A change to native bindings needs native E2E on an isolated test instance.
- **Language.** English everywhere in this repository. Commit subjects are imperative; no AI attribution in commits or PRs.

## Changes and bug reports

Pull requests follow [the template](.github/pull_request_template.md): why, a before/after diagram, what changes for users, evidence, risks. Record user-visible changes under `Unreleased` in [CHANGELOG.md](CHANGELOG.md). Write for a human reader; leave exhaustive detail to the code and tests. Evidence must be reproducible: link the CI run or give the command and its key output; never pipe a check through `tail` or similar without preserving its exit status.

- Describe the observable behavior, affected methods and checks actually run. Add a deterministic regression test for a consumer-visible bug when practical.
- Keep MCP and CLI schemas consistent with Java validation and [PROTOCOL.md](PROTOCOL.md).
- Distinguish dispatch, model readback, GUI completion, audio output and persistence. Do not report an unknown write as failed-and-safe-to-repeat.
- Native work requires a disposable project and one designated writer. Never use a user's active project as an automatic test fixture.
- Review staged files before committing. Do not submit credentials, private conversations, raw machine/process snapshots, original tool-call identifiers, personal paths, Bitwig host binaries or proprietary factory assets. Use minimal synthetic reproductions and redacted diagnostics.
- Preserve third-party notices. Project contributions are distributed under the [MIT License](LICENSE); third-party material retains its own applicable license.

### Before you open a native-write PR

Each class below has been found repeatedly in review.

- An unknown outcome never tells the caller to resend or finish the unknown step (the contract test enforces this).
- A failure after dispatch is `unknown` with the hold's `next`, never `not_applied`.
- Check every target before any write in a batch: kind, window, slot occupancy, refs.
- Resolve by the identity the request saw (captured id, ticket), never by a live slot index.
- Wait for an observed transition before trusting a cursor or selection follow.
- A restore runs on its own short operation and never changes the outcome; report it honestly.
- Bind new native keys lazily so a missing key fails only its own feature.
- Degrade only on named reasons, never on a catch-all `RuntimeException`.
- The capability map never claims more than the methods do.
- No ops that are not shown to work natively.

For security-sensitive issues, use the private route in [SECURITY.md](SECURITY.md), not a public issue containing exploit details or private data.

## Contributing a platform name table

The native test harness runs on Linux. Each platform's `bitwig.jar` is obfuscated separately, so Windows and macOS support needs a name table made from that platform's jar. See [macOS smoke tests](VERIFICATION.md#macos-smoke-tests) for the manual checks. The [name table guide](docs/name-tables.md) covers the steps (built on [Mapping a new Bitwig release](#mapping-a-new-bitwig-release)), what to submit, how it is reviewed and a prompt for your coding agent.

## Releases

See the [release procedure](docs/packaging.md#release-procedure).

## Agent skill maintenance

The portable skill is [`skills/bitwig-agent`](https://github.com/BANANASJIM/bitwig-agent/tree/main/skills/bitwig-agent). Keep its main `SKILL.md` short; place focused guidance one directory level down in `references/`, with every reference directly reachable from `SKILL.md`. Bundle its MIT `LICENSE` so the folder can be copied alone. Links outside that folder must use public repository URLs, not checkout-relative paths. Do not embed host identities, private paths, credentials, global client configuration changes or a tool permission grant.

Use the [Agent Skills specification](https://agentskills.io/specification) and the demonstration `agentskills` reference validator (conda-forge `skills-ref`, version-locked in `pixi.lock`):

```sh
pixi run validate-skills
```

`pixi run test` also parses every `bitwig-agent ...` example in the Skill and the public docs with the CLI's own rules (`tests/test_skill_commands.py`), so an example must be a command the CLI accepts. The validator is a development dependency, not a production DAW dependency. Format/frontmatter validation does **not** establish correct tool use, native behavior, compatibility, permissions or musical acceptance. Separately review the copied folder's local references and safety instructions: fresh schema/target discovery, explicit permission, unknown-stop discipline and no implicit GUI fallback.

## Architecture

See [architecture and ownership](docs/architecture.md), including the [repository map](docs/architecture.md#repository-map).
