"""The harness commands: init, up, down, reset, status, cli, shot and proof."""

import contextlib
import json
import os
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from tooling import sha256_of

import build
from bitwig_agent.audio import pipewire

from . import audio, bitwig, doctor, evidence, lock, monitor, sandbox
from .config import Config, Host

EXTENSION = "BitwigAgent.bwextension"
# Activation, EULA and first-run markers: without has-opened-dashboard Bitwig 6.1.7 shows its first-run welcome
# and never starts the audio engine (measured 2026-11-27).
SEED_FILES = (".activation-*", ".eula-agreed-*", "has-*")
PORTS_SECONDS = 60
STATUS_SECONDS = 180
LOCK_SECONDS = 30
MONITOR_SECONDS = 10
KILL_SECONDS = 10
SHOT_SECONDS = 10
CLOSING_SECONDS = 10  # a monitor that ends itself holds the closing lock until it exits
UNCLOSED = "not closed before the next run took the harness lock"
LATE = "closed late without the harness lock"
TOKEN = "BWA_NATIVE_RUN"  # the run id native-up prints; down, reset, cli and shot require it
REFUSED_CLI = ("allowAudible", "restore")  # audible captures and route restores never go through the harness


if sys.platform != "win32":

    def account() -> pwd.struct_passwd:
        """Java reads user.home from passwd, so the sandbox binds over the passwd home, never $HOME."""
        return pwd.getpwuid(os.getuid())
else:  # pragma: no cover

    def account() -> Any:
        raise RuntimeError("native harness requires Linux")


def java_tmpdir(user: str) -> Path:
    """Bitwig's java.io.tmpdir."""
    return Path(f"/tmp/bitwig-{user}")


def host_mounts(config: Config, host: Host) -> list[sandbox.Mount]:
    user = account()
    return sandbox.mounts(host.root, config.iso(host), Path(user.pw_dir), java_tmpdir(user.pw_name))


def snapshot_roots(table: list[sandbox.Mount]) -> list[Path]:
    return [m.target for m in table if m.snapshot]


def init(config: Config, name: str) -> None:
    """Build the isolated home of a host from your own installation; never runs Bitwig, never overwrites."""
    host = config.host(name)
    iso = config.iso(host)
    for path in sandbox.iso_dirs(host_mounts(config, host), iso):
        path.mkdir(parents=True, exist_ok=True)
    (iso / "BWS/Extensions").mkdir(exist_ok=True)
    real = Path(account().pw_dir) / ".BitwigStudio"
    for pattern in SEED_FILES:
        for source in real.glob(pattern):
            if not (iso / "BitwigStudio" / source.name).exists():
                shutil.copy2(source, iso / "BitwigStudio" / source.name)
                print(f"copied {source.name}")
    if not (iso / "BitwigStudio/prefs").exists():
        shutil.copytree(host.prefs_seed, iso / "BitwigStudio/prefs")
        print(f"copied prefs from {host.prefs_seed}")
    if not config.fixture.exists():
        shutil.copytree(config.fixture_seed, config.fixture)
        print(f"copied fixture to {config.fixture}")
    print(f"{name}: isolated home {iso}")


def install_extension(iso: Path, extension: str) -> str | None:
    """Copy the extension (relative to the caller's directory) into the isolated Extensions; returns its sha256."""
    target = iso / "BWS/Extensions" / EXTENSION
    if extension:
        shutil.copy2(Path(os.environ.get("INIT_CWD", ".")) / extension, target)
    return sha256_of(target) if target.is_file() else None


def require_adapter(host: Host, extension: Path) -> None:
    """Refuse an extension built without the per-host adapter of this host (the default build leaves it out)."""
    entry = build.adapter_class(host.name)
    if entry not in zipfile.ZipFile(extension).namelist():
        raise SystemExit(
            f"refusing: {extension} has no {entry}, so host-specific features are unavailable; "
            "build it with BITWIG_HOST_JARS=<dir with <version>.jar files> python scripts/build.py --release"
        )


def refuse_running() -> None:
    running = bitwig.processes()
    if running:
        listed = ", ".join(f"pid {p.pid} on {p.display or 'no display'}" for p in running)
        raise SystemExit(f"refusing: Bitwig already running ({listed}); quit it first")


def stop_sandbox(run: Path, session: int, reason: str, display: str) -> bool:
    """Fail closed: cut every Bitwig link outside the sink first, screenshot Bitwig's window, then end the whole
    sandbox (TERM, then KILL).

    Returns whether the sandbox is confirmed gone; a failed cut or screenshot is recorded and never skips the kill.
    """
    evidence.update_run(run, aborted=reason)
    try:
        evidence.update_run(run, strayLinksCut=audio.disconnect_strays())
    except Exception as exc:  # noqa: BLE001 - whatever the cut raised is recorded; the kill below must run
        evidence.update_run(run, cutFailed=f"{type(exc).__name__}: {exc}")
    try:
        evidence.update_run(run, abortShot=str(capture(display, run) or "no window"))  # the GUI state before the kill
    except Exception as exc:  # noqa: BLE001 - a missing screenshot tool must not skip the kill
        evidence.update_run(run, abortShot=f"{type(exc).__name__}: {exc}")
    if sys.platform == "win32":  # pragma: no cover
        raise RuntimeError("native harness requires Linux")
    for sig in (signal.SIGTERM, signal.SIGKILL):
        if bitwig.session_alive(session):
            with contextlib.suppress(ProcessLookupError):  # the last process exited after the check
                os.killpg(session, sig)
        if bitwig.wait_until(lambda: not bitwig.session_alive(session), KILL_SECONDS):
            return True
    return False


def spawn(argv: list[str], output: Path, **options: Any) -> int:
    with output.open("ab") as handle:
        child = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=handle, stderr=subprocess.STDOUT, start_new_session=True, **options
        )
    return child.pid


def managed(session: int) -> bitwig.Process | None:
    return next((p for p in bitwig.processes() if p.session == session), None)


def start_monitor(run: Path, fd: int) -> int:
    """The link monitor, holding the harness lock fd until native-down ends it, once it holds its first pw-dump
    snapshot (before Bitwig starts)."""
    log = run / "monitor.log"
    pid = spawn([sys.executable, "-m", "native.monitor", run.name, str(run)], log, pass_fds=(fd,))
    if not bitwig.wait_until(lambda: monitor.STARTED in log.read_text(encoding="utf-8"), MONITOR_SECONDS, 0.1):
        os.kill(pid, signal.SIGTERM)
        raise SystemExit(f"refusing: the link monitor did not start within {MONITOR_SECONDS}s; see {log}")
    return pid


def start_run(config: Config, host: Host, extension: str, jar: str | None) -> tuple[Path, list[sandbox.Mount]]:
    """The run directory with its project copy, run.json and the real-directory snapshot before launch.

    The run id starts with the time, so ids sort by start, and ends in a unique suffix, so two starts in one second
    get two directories."""
    config.runs.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=f"{time.strftime('%Y-%m-%d-%H%M%S')}-{host.name}-", dir=config.runs))
    shutil.copytree(config.fixture, run / "project" / config.fixture.name)
    table = host_mounts(config, host)
    iso, user = config.iso(host), run / "user"
    sandbox.link_user_dirs(iso / "BWS", user)
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=Path(__file__).parent, capture_output=True, text=True, check=False
    ).stdout.strip()
    evidence.update_run(
        run,
        host=host.name,
        root=str(host.root),
        jarSha256=jar,
        expectedJarSha256=doctor.expected_jar(host),
        extensionSha256=install_extension(config.iso(host), extension),
        commit=commit,
        port=config.port,
        display=config.display,
        mounts=[str(m.target) for m in table],
        client=sandbox.client_environment(user, iso, Path(account().pw_dir)),
        started=time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    )
    for path in snapshot_roots(table):
        path.mkdir(parents=True, exist_ok=True)  # bwrap would create a missing mount point during the run
    evidence.write_snapshot(run / "real-before.tsv.gz", evidence.snapshot(snapshot_roots(table)))
    return run, table


def guard_audio(run: Path) -> None:
    """Link Bitwig to the silent sink from outside; a link anywhere else fails the run."""
    if not bitwig.wait_until(audio.ports_ready, PORTS_SECONDS, 0.1):
        raise RuntimeError(f"no '{pipewire.NODE}' output ports within {PORTS_SECONDS}s")
    listing = audio.connect()
    (run / "pw-link.txt").write_text(listing, encoding="utf-8")
    stray = [f"{out} -> {target}" for out, target in audio.stray_links(listing)]
    evidence.update_run(run, strayLinks=stray)
    if stray:
        raise RuntimeError(f"Bitwig linked outside {pipewire.SINK}: {stray}")


def answered(answers: list[subprocess.CompletedProcess[str]], port: int, run: Path) -> bool:
    """Whether the extension answers status; the answer is appended to answers."""
    answers.append(bitwig.cli(["status"], port, run))
    return answers[-1].returncode == 0


def settle(config: Config, run: Path, session: int) -> int:
    """Everything between launch and a usable instance; returns the Bitwig pid. Any failure raises."""
    guard_audio(run)
    process = managed(session)
    if process is None:
        raise RuntimeError("the sandboxed BitwigStudio process is gone")
    mountinfo = (bitwig.PROC / str(process.pid) / "mountinfo").read_text(encoding="utf-8")
    (run / "mountinfo.txt").write_text(mountinfo, encoding="utf-8")
    evidence.update_run(run, pid=process.pid)
    answers: list[subprocess.CompletedProcess[str]] = []
    if not bitwig.wait_until(lambda: answered(answers, config.port, run), STATUS_SECONDS, 3):
        raise RuntimeError(f"the extension did not answer status on port {config.port}")
    evidence.update_run(run, extensionBuild=json.loads(answers[-1].stdout)["extension"]["build"])
    time.sleep(2)
    bitwig.dismiss_modal(config.display)  # a stale crash-recovery dialog would block Save and focus-dependent Actions
    silent = bitwig.cli(["audio", "route", "--mode=silent"], config.port, run)
    (run / "silent-route.json").write_text(silent.stdout, encoding="utf-8")
    return process.pid


def take_lock(wait: float) -> int:
    """The harness lock, waiting up to wait seconds for it (see lock.acquire)."""
    fd = lock.acquire()
    if fd is None and wait:
        print(f"waiting for the harness lock; owner {json.dumps(lock.owner())}", flush=True)
        fd = lock.acquire(wait)
    if fd is None:
        raise SystemExit(f"refusing: another run holds the harness lock: {lock.owner()}")
    return fd


def preflight(config: Config, host: Host, extension: str) -> str | None:
    """Refuse a host, home or extension the run cannot use; returns the host jar's sha256."""
    expected, found = doctor.expected_jar(host), doctor.jar_sha(host)
    if found != expected:
        raise SystemExit(f"refusing: {host.root}/bin/bitwig.jar sha256 {found} is not {host.name}'s {expected}")
    if not (config.iso(host) / "BitwigStudio/prefs").is_dir():
        raise SystemExit(f"refusing: {config.iso(host)} is not initialised; run native-init {host.name}")
    installed = (
        Path(os.environ.get("INIT_CWD", ".")) / extension
        if extension
        else config.iso(host) / "BWS/Extensions" / EXTENSION
    )
    if extension and not installed.is_file():
        raise SystemExit(f"refusing: no extension at {installed}")
    if installed.is_file():
        require_adapter(host, installed)
    sandbox.refuse_real_user_dirs(config.iso(host) / "BWS")
    return found


def abandon_unclosed() -> str | None:
    """Under the harness lock: an owner.json still naming a run means that run was never closed, so it is marked
    abandoned. An owner.json that cannot be read, or whose run no longer exists, is removed; the returned note goes
    into the new run's evidence."""
    path = lock.owner_path()
    if not path.is_file():
        return None
    try:
        stale = Path(json.loads(path.read_text(encoding="utf-8"))["run"])
    except (ValueError, KeyError, TypeError) as exc:
        path.unlink()
        return f"removed an unreadable owner.json ({type(exc).__name__}: {exc})"
    if not stale.is_dir():
        path.unlink()
        return f"removed the owner.json of {stale}, which no longer exists"
    evidence.update_run(stale, abandoned=UNCLOSED)
    lock.clear_owner(stale)
    print(f"marked {stale} abandoned: {UNCLOSED}")
    return None


def up(config: Config, name: str, extension: str, wait: float = 0) -> Path:
    """Every refusal comes before the run directory exists; wait is how long to queue for the lock."""
    host = config.host(name)
    preflight(config, host, extension)
    fd = take_lock(wait)
    try:  # again under the lock: while this run queued, the previous one may have changed the home or extension
        found = preflight(config, host, extension)
        refuse_running()
    except SystemExit:
        os.close(fd)
        raise
    stale_owner = abandon_unclosed()
    run, table = start_run(config, host, extension, found)
    if stale_owner:
        evidence.update_run(run, staleOwner=stale_owner)
    pipewire.ensure_sink()
    sandbox_fd = lock.hold(lock.sandbox_path(run))  # held before the monitor starts, which waits for its release
    monitor_pid = start_monitor(run, fd)
    try:
        argv = sandbox.argv(table, run / "project" / config.fixture.name / f"{config.fixture.name}.bwproject")
        (run / "bwrap-argv.txt").write_text(subprocess.list2cmdline(argv) + "\n", encoding="utf-8")
        env = sandbox.environment(os.environ, config.display, config.port, config.vulkan_icd)
        session = spawn(argv, run / "bitwig.out", env=env, pass_fds=(fd, sandbox_fd))
    except BaseException:  # nothing runs: end the monitor so it releases the harness lock
        os.kill(monitor_pid, signal.SIGTERM)
        raise
    finally:  # the children hold their own copies
        os.close(sandbox_fd)
        os.close(fd)
    try:
        lock.write_owner(
            {"run": str(run), "host": name, "session": session, "monitor": monitor_pid, "port": config.port}
        )
        pid = settle(config, run, session)
    except BaseException as exc:  # any failure, Ctrl-C included, must not leave a running sandbox
        stopped = stop_sandbox(run, session, f"{type(exc).__name__}: {exc}", config.display)
        state = "sandbox stopped" if stopped else f"sandbox NOT stopped: session {session} is still running"
        raise SystemExit(
            f"ABORTED: {exc}; {state}; close the evidence in {run} with\n"
            f"export {TOKEN}={run.name}\npixi run native-down"
        ) from exc
    print(f"up: {name} pid {pid} port {config.port} display {config.display}; evidence {run}")
    print(f"Bitwig's projects folder {run / 'user/Projects'}, user library {run / 'user/Library'}")
    print(f"export {TOKEN}={run.name}")
    return run


def owned_run() -> tuple[dict[str, Any], Path]:
    """The current run, refused unless the caller holds its id in BWA_NATIVE_RUN."""
    owner = lock.owner()
    if owner is None:
        raise SystemExit("no harness run; start one with native-up")
    run = Path(owner["run"])
    if os.environ.get(TOKEN) != run.name:
        raise SystemExit(
            f"refusing: the current run is not yours; native-up printed its id as {TOKEN}=<run id>: export it, "
            f"or prefix each call with it where the shell keeps no exports ({TOKEN}=<run id> pixi run native-cli ...)"
        )
    return owner, run


def down(config: Config) -> None:
    if lock.owner() is None:
        if lock.held(lock.lock_path()):
            raise SystemExit("refusing: a native-up holds the harness lock and has not written its owner yet; retry")
        for unmanaged in bitwig.processes():
            if unmanaged.display == config.display:
                print(f"no harness run; quit unmanaged Bitwig {unmanaged.pid}: {bitwig.quit_bitwig(unmanaged, None)}")
        return
    owner, run = owned_run()
    # keeps the monitor, and so the harness lock, until the run is closed; waits out a monitor that is ending itself
    closing = lock.take(lock.closing_path(run), CLOSING_SECONDS)
    if closing is None:
        raise SystemExit(f"refusing: another native-down is closing {run.name}")
    try:
        close(config, owner, run)
    finally:
        os.close(closing)


def monitor_of(run: Path, pid: int) -> bool:
    """Whether pid is still the link monitor of run (an exited monitor's pid can be reused)."""
    try:
        cmdline = (bitwig.PROC / str(pid) / "cmdline").read_bytes()
    except FileNotFoundError:
        return False
    return f"native.monitor\0{run.name}\0{run}\0".encode() in cmdline


def close(config: Config, owner: dict[str, Any], run: Path) -> None:
    process = managed(owner["session"])
    quit_kind = bitwig.quit_bitwig(process, run) if process else evidence.read_run(run).get("aborted", "gone")
    sandbox_lock = lock.sandbox_path(run)
    if quit_kind == "alive" or not bitwig.wait_until(lambda: not lock.held(sandbox_lock), LOCK_SECONDS):
        raise SystemExit(
            f"FAIL: the sandbox is still running (quit: {quit_kind}, sandbox lock held); the monitor keeps recording "
            "and the run stays owned. Inspect with native-status, end it, then run native-down again."
        )
    monitor_pid = owner["monitor"]
    # holding the closing lock, a live monitor is not ending itself (it would hold that lock), so it holds the
    # harness lock until it is ended below
    through_monitor = monitor_of(run, monitor_pid)
    fd = None if through_monitor else lock.acquire()  # the monitor ended itself: the lock is free or a new run's
    if fd is None and not through_monitor:
        evidence.update_run(run, quit=quit_kind, lockReleased=True, abandoned=LATE)
        proof(config, str(run))
        raise SystemExit(f"ABANDONED: another run holds the harness lock; {run.name} is marked {LATE!r}")
    try:
        close_shared(config, owner, run, quit_kind)
        if through_monitor:  # ending the monitor releases the harness lock to the next run
            os.kill(monitor_pid, signal.SIGTERM)
            bitwig.wait_until(lambda: not monitor_of(run, monitor_pid), 5)
    finally:
        if fd is not None:
            os.close(fd)
    proof(config, str(run))


def close_shared(config: Config, owner: dict[str, Any], run: Path, quit_kind: str) -> None:
    """The steps that read paths every run shares (the real directories, the isolated log, owner.json); only under
    the harness lock."""
    host = config.host(owner["host"])
    after = evidence.snapshot(snapshot_roots(host_mounts(config, host)))
    evidence.write_snapshot(run / "real-after.tsv.gz", after)
    changed = evidence.diff(evidence.read_snapshot(run / "real-before.tsv.gz"), after)
    (run / "real.diff").write_text("".join(f"{row}\n" for row in changed), encoding="utf-8")
    log_dir = config.iso(host) / "BitwigStudio/log"
    if log_dir.is_dir():
        shutil.copytree(log_dir, run / "bitwig-log", dirs_exist_ok=True)
    evidence.update_run(run, quit=quit_kind, lockReleased=True, ended=time.strftime("%Y-%m-%dT%H:%M:%S%z"))
    lock.clear_owner(run)


def reset(config: Config, name: str, extension: str, wait: float = 0) -> None:
    down(config)
    up(config, name, extension, wait)


def refuse_cli(args: list[str]) -> None:
    refused = [word for word in REFUSED_CLI if word in " ".join(args)]
    if refused:
        raise SystemExit(f"refusing: {refused} through native-cli; the test instance stays silent")


def cli(args: list[str]) -> int:
    owner, run = owned_run()
    refuse_cli(args)
    done = bitwig.cli(args, owner["port"], run)
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return done.returncode


def capture(display: str, run: Path) -> Path | None:
    """A screenshot of Bitwig's window (it draws its dialogs inside it) into the run; None without one.

    The root window of a nested Xwayland display cannot be captured (import fails), so the window is.
    """
    env = {**os.environ, "DISPLAY": display}
    search = ["xdotool", "search", "--onlyvisible", "--name", bitwig.WINDOW]
    windows = subprocess.run(
        search, env=env, capture_output=True, text=True, check=False, timeout=SHOT_SECONDS
    ).stdout.split()
    if not windows:
        return None
    path = run / f"shot-{len(list(run.glob('shot-*.png'))) + 1:02d}.png"
    command = ["magick", "import", "-window", windows[0], str(path)]
    done = subprocess.run(command, env=env, check=False, timeout=SHOT_SECONDS)
    return path if done.returncode == 0 else None


def shot(config: Config) -> Path:
    _, run = owned_run()
    path = capture(config.display, run)
    if path is None:
        raise SystemExit(f"no screenshot of display {config.display}")
    print(path)
    return path


def status(config: Config) -> None:
    """Read-only: the harness owner, the lock and every Bitwig process with its sandbox mounts."""
    owner = lock.owner()
    print(f"lock {'held' if lock.held(lock.lock_path()) else 'free'}; owner {json.dumps(owner)}")
    for process in bitwig.processes():
        line = f"Bitwig pid {process.pid} display {process.display or '-'} port {process.port}"
        if owner and process.session == owner["session"]:
            targets = evidence.read_run(Path(owner["run"])).get("mounts", [])
            mountinfo = (bitwig.PROC / str(process.pid) / "mountinfo").read_text(encoding="utf-8")
            line += f" managed; missing mounts {sandbox.missing_mounts(mountinfo, targets)}"
        print(line)


def proof(config: Config, run: str) -> bool:
    path = Path(run) if run else max(config.runs.iterdir())
    passed, text = evidence.summary(path)
    (path / "proof.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return passed
