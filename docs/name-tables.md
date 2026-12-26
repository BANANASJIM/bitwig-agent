# Name tables: a new platform or Bitwig version

Private features (Grid, modulators, routing and sidechains, layer chains, native note writes and the other version-gated methods) are maintained on Linux. Windows and macOS support, and each new Bitwig release, depend on a name table made from that platform's and version's `bitwig.jar`. Contributions are welcome: you need your own licensed Bitwig installation and a checkout of this repository, and you never share Bitwig's files. Open a [name table issue](https://github.com/BANANASJIM/bitwig-agent/issues/new?template=name-table.yml) first so the work is not done twice.

## Current coverage

| Bitwig | Linux | Windows | macOS |
|---|---|---|---|
| 6.1.4 (best-effort) | public + private | public; private welcome | public; private welcome |
| 6.1.7 (maintained) | public + private | public; private welcome | public; private welcome |
| 6.1.10 (maintained) | public + private | public + private (best-effort) | public + private (best-effort, 0.8.0) |

"Public" covers Bitwig's Controller API. "Private" covers version-gated native features. The macOS and Windows tables target Bitwig Studio 6.1.10 with manual smoke coverage ([macOS](../VERIFICATION.md#macos-smoke-tests), [Windows](../VERIFICATION.md#windows-smoke-tests)). The 0.7.1 release supports only the public API on macOS.

## Start with your coding agent

If you work with a coding agent, paste this prompt into it from the repository root. It is self-contained; it tells the agent what to read, what to run and where to stop.

```text
You are helping me contribute a Bitwig Agent name table for a new platform or Bitwig version.
Repository: https://github.com/BANANASJIM/bitwig-agent (I have a checkout; work from its root).

1. Read AGENTS.md, CONTRIBUTING.md and docs/name-tables.md before doing anything else. Follow them;
   where this prompt and those files disagree, the files win.
2. Find my local bitwig.jar (search the Bitwig Studio installation directory; do not guess a path).
   Ask me to confirm the Bitwig version shown in Bitwig's About dialog, determine the platform
   (Linux, Windows or macOS), and compute the jar's SHA-256. Report the version, platform and hash.
3. Check src/bitwig_agent/shared/host.json. If this exact jar hash is already listed, stop and tell me.
4. Get the Linux bitwig.jar of the source version named in docs/name-tables.md and check its SHA-256
   against host.json. Do not continue with a jar whose hash does not match.
5. Remap from the matching Linux table (names_<version>.json) and read the report.
   Ask me about any key below confident. Verify the table, register the jar in host.json,
   then run both real-jar checks in docs/name-tables.md, checklist steps 3–6.
6. Never commit, upload, paste or attach bitwig.jar, any other Bitwig file, decompiled code or other
   proprietary bytes. Commit only the name table, the verification record and the files the guide
   lists. Do not include personal paths, user names, machine snapshots or process listings in files,
   commits, issues or the pull request; write paths as placeholders such as NEW/bitwig.jar.
7. The native smoke runs against a live Bitwig. Run it only if I agree, only on a project I can lose
   (never my active project), with one writer. It can produce sound: ask me to mute or turn down the
   audio output first, and stop on any unknown outcome instead of retrying.
8. Before committing, run `pixi run check` and keep its exit status. Open the pull request with
   .github/pull_request_template.md. Under Evidence, give each command with its key output: the jar
   SHA-256, the remap summary, the verify result, the test-java result, and the native smoke result
   or "not run".
9. When anything is ambiguous (a mapping, a file name, where a new entry belongs, whether to run a
   step), stop and ask me. Do not invent a value to get past it.
```

## What a name table is

Bitwig's `bitwig.jar` is obfuscated: its internal classes and members have short generated names (`Zsf`, `beI`) that change with every release and differ between platforms. Binding code never uses those names. It uses stable semantic keys, and a name table translates them for one jar:

- `classes` maps a key to a host class;
- `members` maps a key to `{owner, name, desc}`: the owner class key, the member's obfuscated name and its JVM descriptor in that jar.

Tables live in `src/bitwig_agent/shared/` as `names_<version>.json` for the Linux jar and `names_<version>_<platform>.json` for another platform's jar of the same version (`names_6_1_10_windows.json`). Each entry in `host.json` names one supported jar by its exact SHA-256 and the table that goes with it. The gate selects the entry by the loaded jar's SHA-256, never by the version the host reports. When Bitwig loads a jar whose hash is not listed, private features fail closed and report the native gate as unavailable; the public Controller API keeps working.

Each entry has a support `tier`: `maintained` (latest and previous version, natively tested), `best-effort` (mapped with limited testing) or `untested` (generated by the remap tool, not yet natively verified). `bitwig-agent status` reports the tier of the running version as `bitwigSupport`.

A table is all-or-nothing at its core: if the keys the gate itself binds (`app.singleton`, `app.asyncExec`, `app.isDocumentThread`, `model.executor.isModelThread`) cannot be mapped, the remap run fails, no table is written and that version has no tier. A later key that is `null` or fails to bind turns off only the features that use it.

## Maintainer release procedure

For each new Bitwig release the maintainer ships a table quickly, then verifies it:

1. Get the new Linux `bitwig.jar` from the official package and compute its SHA-256.
2. Remap from the latest maintained table, verify it, add the `host.json` entry with `"tier": "untested"` and the Grid insertion adapter, then run the real-jar checks (checklist steps 3–6).
3. Update the README versions table and badge, add a CHANGELOG line, and release. Users on that version now get private features with the `untested` note in `status`.
4. Native-verify on the test instance (checklist step 7), fix what fails, then change the tier to `maintained` and move the version that is no longer one of the two newest to `best-effort`.

## Why each platform and version needs its own

The obfuscator runs separately for every Bitwig release and for every platform build. For 6.1.7 the Linux, Windows and macOS jars differ, and so do their member names. A table made on the Linux jar therefore does not bind on the Windows or macOS jar of the same version, and no table carries over to the next release.

The mapping is mechanical but not blind: `scripts/remap` parses both jars as data (it never loads or runs host code), pairs what it can by the type and property numbers Bitwig keeps across releases, matches each remaining member inside its own declaring class, and reports how confident each match is.

## Checklist

Use absolute paths for the jars; `NEW/bitwig.jar` is your platform's or version's jar, `SOURCE/bitwig.jar` the Linux jar the existing table was made on. Neither is ever committed.

1. **Identify your jar.** Confirm the Bitwig version (About dialog) and platform, and compute the SHA-256 (`sha256sum`, `shasum -a 256` or `Get-FileHash`). If `host.json` already lists the hash, there is nothing to do.
2. **Get the source jar.** For a new platform, the source is the Linux jar of the same version; for a new release, the latest maintained version's Linux jar. Get it from Bitwig's official downloads and extract `bitwig.jar` from the package without installing it. Its SHA-256 must equal the one in `host.json`.
3. **Remap.** Generate the table from the matching Linux table:

   ```sh
   pixi run remap -- SOURCE/bitwig.jar NEW/bitwig.jar --from-table src/bitwig_agent/shared/names_<version>.json \
       --out src/bitwig_agent/shared/names_<new>.json --report build/remap-<new>.md
   ```

   No environment variable is needed here; `pixi run remap` sets its own. Any key not mapped `exact` or `confident` fails the run and writes no table. Read the report; raise the remaining keys in the issue instead of guessing them.
4. **Verify the table on its jar** and record the check (offline CI compares the table and jar hashes with the record):

   ```sh
   PYTHONPATH=scripts pixi run python -m remap.table verify src/bitwig_agent/shared/names_<new>.json \
       NEW/bitwig.jar --record tests/fixtures/names_verified.json
   ```

   On Windows PowerShell, set the variable first and drop the prefix: `$env:PYTHONPATH="scripts"; pixi run python -m remap.table verify ...`

5. **Register the jar before running the tests.** Add the exact hash and table name to `src/bitwig_agent/shared/host.json`. Without a matching entry the Java test only exercises rejection of the unknown jar. For a new platform, add an entry with the existing `version`, its `platform` (`linux`, `macos`, or `windows`), its own `jarSha256`, `"names": "names_<version>_<platform>"` and the agreed tier. The platforms share a Grid insertion adapter, so `tests/test_shared_data.py` checks that its classes and members agree across tables. If they differ, discuss a separate adapter with a maintainer. For a new Bitwig version, follow [Mapping a new Bitwig release](../CONTRIBUTING.md#mapping-a-new-bitwig-release).

6. **Bind every native port and check the table on the real jar.** Keep the installation's sibling jars beside `bitwig.jar`. Bitwig Studio 6.1.10 on macOS needs both `bitwig.jar` and `libs.jar` from the app's `Contents/Java` directory. The Java test loads the bindings and checks descriptors without starting Bitwig. The default Python run checks recorded hashes and excludes `local_resource`. Select the new table explicitly to check it against the jar.

   For Bitwig Studio 6.1.10 on macOS, adjust the app path to your installation.

   ```sh
   JAR="$HOME/Applications/Bitwig Studio 6.1.10.app/Contents/Java/bitwig.jar"
   pixi run test-java --host-jar "$JAR"
   BITWIG_HOST_JARS="$JAR" pixi run python -m pytest -q -m local_resource -o addopts= \
       -k names_6_1_10_macos tests/test_names_tables.py
   ```

   On Windows, use PowerShell with the corresponding path and table.

   ```powershell
   $env:BITWIG_HOST_JARS="NEW\bitwig.jar"
   pixi run test-java --host-jar $env:BITWIG_HOST_JARS
   pixi run python -m pytest -q -m local_resource -o addopts= -k names_6_1_10_windows tests/test_names_tables.py
   ```

   Check that pytest ran the intended case. For a table name that also matches other platforms, replace `-k NAME tests/test_names_tables.py` with the exact test ID `'tests/test_names_tables.py::test_every_member_resolves_on_the_entry_jar[NAME]'`. Set `BITWIG_HOST_JARS` only for the tests. The build uses that variable for a directory of versioned jars, so clear it before step 7.

7. **Native smoke on your platform.** Build and install the extension against your jar (`BITWIG_API_JAR=NEW/bitwig.jar pixi run install`; on Windows PowerShell close Bitwig Studio first since Windows locks the loaded `.bwextension`, then run `$env:BITWIG_API_JAR="NEW\bitwig.jar"; pixi run install`), enable it in Bitwig, open a project you can lose, and check `pixi run bitwig-agent status --detail=full`: the version-gated bindings should be available. Then exercise a few private features, for example a Grid read and a small `grid.apply` on a new Poly Grid. Use one writer, mute or turn down the audio output, and stop on any `unknown` outcome instead of retrying. The `scripts/native` harness runs on Linux only; on Windows and macOS record the calls and their results yourself.
8. **Run `pixi run check`** and open the pull request with [the template](../.github/pull_request_template.md).

## What to submit

Submit only data you produced from the jar, never the jar:

- the name table `names_<new>.json` (key names, obfuscated names and descriptors);
- the updated `tests/fixtures/names_verified.json` record;
- the `host.json` entry and adapter changes agreed in the issue;
- in the pull request, the evidence: the jar's version, platform and SHA-256, the remap summary (which keys were not `exact`), the verify and `test-java` results, and what the native smoke did.

Never submit `bitwig.jar`, any other Bitwig file, decompiled or disassembled code, factory content, or excerpts of them. The remap report contains symbol names and hashes only; attach it if useful, after checking it holds no local paths. Leave out personal paths, user names and machine or process snapshots.

## How maintainers review

- The table must bind and verify on the jar with the stated hash; CI checks the record offline.
- Every key in the source table is present: mapped, or an explicit `null` decided by a person with a reason. A key is never silently left out.
- Keys that were not `exact` in the report get a second look against the report's evidence.
- The pull request contains no proprietary bytes, personal paths or machine data.
- Report the scope of your native smoke separately. Offline binding checks establish that members resolve. Only a running Bitwig can verify their behavior.
