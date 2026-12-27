"""The native test harness without Bitwig: config, mount table, audio guard, evidence and the up/down flow.

The flow test replaces only the system boundary (processes under a fake /proc, PipeWire CLIs, the
bitwig-agent CLI); every decision runs in the harness code itself.
"""

import gzip
import io
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from bitwig_agent.audio import pipewire
from bitwig_agent.errors import BridgeError, bridge_error
from bitwig_agent.protocol.shared import shared
from bitwig_agent.protocol.verification import Record, Verdicts, contract_hashes

if sys.platform != "linux":
    pytest.skip("the native harness needs Linux (bwrap, /proc, flock)", allow_module_level=True)

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from fakes import FakePW
from native import __main__ as entry
from native import audio, bitwig, config, doctor, evidence, harness, lock, monitor, record, sandbox, scenario
from replay import Replay, listening
from tooling import sha256_of

INSTALL = str(sandbox.INSTALL)
SILENT = json.dumps({"outcome": "applied", "silent": True})
BUILD = "2e1bd8c9+0123456789ab"
STATUS = json.dumps({"hostVersion": "6.1.7", "extension": {"version": "0.5.0", "build": BUILD}})


def write_config(path: Path, state: Path, root: Path) -> Path:
    path.write_text(
        f"""
state_root = "{state}"
display = ":9"
port = 61174
fixture_seed = "{state}/seed/BWA Test"
[hosts."6.1.7"]
root = "{root}"
prefs_seed = "{state}/seed/prefs"
""",
        encoding="utf-8",
    )
    return path


# config


def test_parse_expands_home_and_derives_paths(monkeypatch):
    monkeypatch.setenv("HOME", "/home/someone")
    data = {
        "state_root": "~/hosts",
        "display": ":1",
        "port": "61174",
        "fixture_seed": "~/seed/BWA Test",
        "hosts": {"6.1.4": {"root": "/opt/bitwig-studio", "prefs_seed": "~/seed/prefs"}},
    }
    parsed = config.parse(data, ":0")
    host = parsed.host("6.1.4")
    assert parsed.port == 61174
    assert host.prefs_seed == Path("/home/someone/seed/prefs")
    assert parsed.iso(host) == Path("/home/someone/hosts/iso/6.1.4")
    assert parsed.fixture == Path("/home/someone/hosts/fixtures/BWA Test")
    assert parsed.runs == Path("/home/someone/hosts/runs")
    with pytest.raises(SystemExit, match=re.escape("Unknown host '6.1.9'; configured: 6.1.4")):
        parsed.host("6.1.9")


def test_vulkan_icd_is_optional_expanded_and_must_exist(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    icd = tmp_path / "icd.json"
    icd.write_text("{}", encoding="utf-8")
    data = {"state_root": "/s", "display": ":1", "port": 1, "fixture_seed": "/s/P", "hosts": {}}
    assert config.parse(data, "").vulkan_icd is None
    assert config.parse({**data, "vulkan_icd": "~/icd.json"}, "").vulkan_icd == icd
    with pytest.raises(SystemExit, match=re.escape(f"vulkan_icd {tmp_path}/absent.json is not a file")):
        config.parse({**data, "vulkan_icd": "~/absent.json"}, "")


@pytest.mark.parametrize(
    ("display", "caller"),
    [
        (":0", ""),
        (":0.0", ":1"),
        (":2", ":2.0"),
        (":2.0", ":2"),
        ("localhost:0", ""),
        ("unix:0", ""),
        ("127.0.0.1:0.0", ""),
        (":3", "localhost:3"),
    ],
)
def test_parse_refuses_the_desktop_or_the_callers_display(display, caller):
    data = {"state_root": "/s", "display": display, "port": 1, "fixture_seed": "/s/P", "hosts": {}}
    with pytest.raises(SystemExit, match=f"refusing display {re.escape(display)}"):
        config.parse(data, caller)


def test_load_reads_the_selected_file_and_refuses_a_missing_one(tmp_path, monkeypatch):
    monkeypatch.setenv("BWA_NATIVE_CONFIG", str(write_config(tmp_path / "c.toml", tmp_path, tmp_path / "root")))
    assert config.load().hosts["6.1.7"].root == tmp_path / "root"
    monkeypatch.setenv("BWA_NATIVE_CONFIG", str(tmp_path / "absent.toml"))
    with pytest.raises(SystemExit, match="No harness config"):
        config.load()


def test_load_falls_back_from_the_checkout_to_the_per_user_file(tmp_path, monkeypatch):
    monkeypatch.delenv("BWA_NATIVE_CONFIG", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setattr(config, "LOCAL", tmp_path / "checkout/native-hosts.local.toml")
    with pytest.raises(SystemExit, match=re.escape(f"copy native-hosts.example.toml to {tmp_path}/xdg/bitwig-agent/")):
        config.load()
    (tmp_path / "xdg/bitwig-agent").mkdir(parents=True)
    write_config(tmp_path / "xdg/bitwig-agent/native-hosts.toml", tmp_path, tmp_path / "user-root")
    assert config.load().hosts["6.1.7"].root == tmp_path / "user-root"  # what a worktree without a copy finds
    (tmp_path / "checkout").mkdir()
    write_config(config.LOCAL, tmp_path, tmp_path / "checkout-root")
    assert config.load().hosts["6.1.7"].root == tmp_path / "checkout-root"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("BWA_NATIVE_CONFIG", "~/xdg/bitwig-agent/native-hosts.toml")
    assert config.load().hosts["6.1.7"].root == tmp_path / "user-root"


def test_the_per_user_file_defaults_to_dot_config(monkeypatch):
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("HOME", "/home/someone")
    assert config.user_config() == Path("/home/someone/.config/bitwig-agent/native-hosts.toml")


def test_example_config_parses():
    with (config.ROOT / "native-hosts.example.toml").open("rb") as handle:
        import tomllib  # noqa: PLC0415 - only this test reads TOML directly

        parsed = config.parse(tomllib.load(handle), "")
    assert set(parsed.hosts) == {entry["version"] for entry in doctor.shared("host")}


# sandbox


def test_environment_pins_the_vulkan_driver_only_when_configured():
    caller = {"VK_DRIVER_FILES": "/amd.json", "VK_ICD_FILENAMES": "/amd.json"}
    assert not any(k.startswith("VK_") for k in sandbox.environment(caller, ":1", 1))
    env = sandbox.environment(caller, ":1", 1, Path("/icd/nvidia_icd.json"))
    assert env["VK_DRIVER_FILES"] == env["VK_ICD_FILENAMES"] == "/icd/nvidia_icd.json"


def test_doctor_reports_the_configured_vulkan_icd(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: None)
    monkeypatch.setattr(doctor, "pixi_version", lambda: None)
    monkeypatch.setattr(doctor.build, "host_jars", lambda release: {})
    data = {"state_root": str(tmp_path), "display": ":9", "port": 1, "fixture_seed": "x", "hosts": {}}
    assert not any("vulkan_icd" in text for _, text in doctor.checks(config.parse(data, "")))
    icd = tmp_path / "icd.json"
    icd.write_text("{}", encoding="utf-8")
    rows = doctor.checks(config.parse({**data, "vulkan_icd": str(icd)}, ""))
    assert (True, f"vulkan_icd {icd} (VK_DRIVER_FILES and VK_ICD_FILENAMES of the host)") in rows


def test_mount_table_binds_the_isolated_home_over_the_passwd_home():
    iso, home = Path("/s/iso/6.1.4"), Path("/home/u")
    table = sandbox.mounts(sandbox.INSTALL, iso, home, Path("/tmp/bitwig-u"))
    assert [(m.kind, str(m.target)) for m in table] == [
        ("tmpfs", f"{INSTALL}/lib/audio-host-api-plugins"),
        ("bind", "/home/u/.BitwigStudio"),
        ("ro-bind", "/home/u/.BitwigStudio/installed-packages"),
        ("bind", "/home/u/Bitwig Studio"),
        ("bind", "/home/u/.cache"),
        ("bind", "/home/u/.java"),
        ("bind", "/tmp/bitwig-u"),
    ]
    assert [str(m.target) for m in table if m.snapshot] == [
        "/home/u/.BitwigStudio",
        "/home/u/Bitwig Studio",
        "/home/u/.java",
        "/tmp/bitwig-u",
    ]
    assert sandbox.iso_dirs(table, iso) == [iso / d for d in ("BitwigStudio", "BWS", "cache", "java", "tmp")]


def test_a_second_install_is_bound_over_the_install_path_before_anything_inside_it():
    table = sandbox.mounts(Path("/s/6.1.7/root"), Path("/s/iso/6.1.7"), Path("/home/u"), Path("/tmp/bitwig-u"))
    command = sandbox.argv(table, Path("/s/runs/r/project/P/P.bwproject"))
    assert command[:8] == ["bwrap", "--dev-bind", "/", "/", "--bind", "/s/6.1.7/root", INSTALL, "--tmpfs"]
    assert command[8] == f"{INSTALL}/lib/audio-host-api-plugins"
    assert command[-2:] == [f"{INSTALL}/bitwig-studio", "/s/runs/r/project/P/P.bwproject"]
    assert "/s/6.1.7/root" not in [str(p) for p in sandbox.iso_dirs(table, Path("/s/iso/6.1.7"))]


def test_user_dirs_are_fresh_folders_of_the_run_under_one_name_inside_and_outside(tmp_path):
    bws = tmp_path / "iso/BWS"
    bws.mkdir(parents=True)
    sandbox.link_user_dirs(bws, tmp_path / "runs/a/user")
    (bws / "Projects/Song").mkdir()
    sandbox.link_user_dirs(bws, tmp_path / "runs/b/user")
    for name in sandbox.USER_DIRS:
        assert (bws / name).readlink() == tmp_path / "runs/b/user" / name
        assert list((bws / name).iterdir()) == []
    assert (tmp_path / "runs/a/user/Projects/Song").is_dir()
    assert (bws / "Library/x.bwpreset").resolve() == tmp_path / "runs/b/user/Library/x.bwpreset"


def test_user_dirs_refuse_a_real_directory_and_change_nothing(tmp_path):
    bws = tmp_path / "iso/BWS"
    (bws / "Library").mkdir(parents=True)
    with pytest.raises(SystemExit, match="are real directories; move them aside once"):
        sandbox.refuse_real_user_dirs(bws)
    assert not (bws / "Projects").exists()
    assert (bws / "Library").is_dir()
    assert not (bws / "Library").is_symlink()


def test_user_dirs_link_to_an_absolute_path(tmp_path, monkeypatch):
    (tmp_path / "iso/BWS").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    sandbox.link_user_dirs(Path("iso/BWS"), Path("runs/a/user"))
    assert (tmp_path / "iso/BWS/Projects").readlink() == tmp_path / "runs/a/user/Projects"


def test_the_client_reads_the_run_library_the_bound_packages_and_the_isolated_log():
    env = sandbox.client_environment(Path("/s/runs/r/user"), Path("/s/iso/6.1.7"), Path("/home/u"))
    assert env == {
        "BITWIG_PRESET_ROOTS": "/s/runs/r/user/Library:/home/u/.BitwigStudio/installed-packages",
        "BITWIG_LOG_PATH": "/s/iso/6.1.7/BitwigStudio/log/BitwigStudio.log",
    }


def test_environment_selects_the_test_display_port_and_jack_guard():
    caller = {
        "WAYLAND_DISPLAY": "wayland-0",
        "DISPLAY": ":0",
        "PATH": "/pixi/env/bin:/usr/bin",
        "JAVA_HOME": "/pixi/env/lib/jvm",
        "CONDA_PREFIX": "/pixi/env",
        "XDG_DATA_DIRS": "/pixi/env/share:/usr/share",
        "PYTHONPATH": "scripts",
        "HOME": "/home/u",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "LC_TIME": "C",
    }
    env = sandbox.environment(caller, ":1", 61174)
    assert env == {
        "HOME": "/home/u",
        "XDG_RUNTIME_DIR": "/run/user/1000",
        "LC_TIME": "C",
        "DISPLAY": ":1",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "PIPEWIRE_PROPS": "{ jack.self-connect-mode=ignore-all jack.other-connect-mode=ignore node.autoconnect=false "
        "node.force-quantum=1024 }",
        "BITWIG_AGENT_PORT": "61174",
    }


def test_missing_mounts_decodes_mountinfo_escapes():
    mountinfo = (
        "36 35 0:1 / / rw - ext4 /dev/a rw\n"
        "40 36 0:2 /x /home/u/Bitwig\\040Studio rw - ext4 /dev/a rw\n"
        "41 36 0:3 / /home/u/.java rw - ext4 /dev/a rw\n"
    )
    assert sandbox.missing_mounts(mountinfo, ["/home/u/Bitwig Studio", "/home/u/.java", "/tmp/bitwig-u"]) == [
        "/tmp/bitwig-u"
    ]


# audio guard


def test_stray_links_flags_any_bitwig_peer_but_the_sink_in_both_directions():
    listing = (
        "Bitwig Studio:out1\n  |-> bwtest:playback_FL\n"
        "Bitwig Studio:out2\n  |-> alsa_output.pci:playback_FR\n"
        "alsa_output.pci:playback_FR\n  |<- Bitwig Studio:out2\n"
        "alsa_input.usb:capture_FL\n  |-> Bitwig Studio:in1\n"
        "Firefox:output_FL\n  |-> alsa_output.pci:playback_FL\n"
    )
    assert audio.stray_links(listing) == [
        ("Bitwig Studio:out2", "alsa_output.pci:playback_FR"),
        ("alsa_input.usb:capture_FL", "Bitwig Studio:in1"),
    ]
    assert audio.stray_links("Bitwig Studio:out1\n  |-> bwtest:playback_FL\n") == []
    assert not audio.outside_sink("Bitwig Studio", "Bitwig Studio")
    assert audio.outside_sink("Bitwig Studio", "alsa_output.pci")


def test_a_link_to_the_capture_node_is_inside_and_any_real_output_is_still_flagged():
    capture = pipewire.capture_node()
    listing = (
        f"Bitwig Studio:out1\n  |-> {capture}:input_FL\n"
        "Bitwig Studio:out2\n  |-> alsa_output.pci:playback_FR\n"
        "Bitwig Studio:out1\n  |-> bluez_output.headset:playback_FL\n"
    )
    assert audio.stray_links(listing) == [
        ("Bitwig Studio:out2", "alsa_output.pci:playback_FR"),
        ("Bitwig Studio:out1", "bluez_output.headset:playback_FL"),
    ]
    assert not audio.outside_sink("Bitwig Studio", capture)


@pytest.mark.parametrize(
    "name", ["bwagent-capture-speaker", "bwagent-capture-12-3ed18fc8.sink", "x-bwagent-capture-12-3ed18fc8"]
)
def test_a_node_only_named_like_a_capture_is_still_flagged(name):
    assert audio.outside_sink("Bitwig Studio", name)


class GuardPW(FakePW):
    """FakePW whose `pw-link -l` lists only the links it holds."""

    def run(self, args, timeout=5.0):
        if args[:2] == ["pw-link", "-l"]:
            return 0, "".join(f"{a}\n  |-> {b}\n" for a, b in sorted(self.links)), ""
        return super().run(args, timeout)


def test_connect_links_both_outputs_to_the_sink_and_reads_them_back(monkeypatch):
    pw = GuardPW(set(), sink=True)
    monkeypatch.setattr(pipewire, "run", pw.run)
    assert audio.ports_ready()
    listing = audio.connect()
    assert audio.stray_links(listing) == []
    assert set(pipewire.OUT_PORTS.items()) == pw.links
    assert "Bitwig Studio:out1\n  |-> bwtest:playback_FL" in listing


def test_disconnect_strays_removes_only_links_outside_the_sink(monkeypatch):
    pw = GuardPW({("Bitwig Studio:out1", "alsa_output.pci:playback_FL"), ("Bitwig Studio:out2", "bwtest:playback_FR")})
    monkeypatch.setattr(pipewire, "run", pw.run)
    assert audio.disconnect_strays() == [("Bitwig Studio:out1", "alsa_output.pci:playback_FL")]
    assert pw.links == {("Bitwig Studio:out2", "bwtest:playback_FR")}


def test_connect_stops_when_the_links_cannot_be_read_back(monkeypatch):
    pw = GuardPW(set())
    monkeypatch.setattr(pipewire, "run", lambda a, t=5.0: (1, "", "no daemon") if a == ["pw-link", "-l"] else pw.run(a))
    with pytest.raises(BridgeError, match="pw-link -l failed: no daemon"):
        audio.connect()


# monitor


def node(oid, name):
    return {"id": oid, "type": "PipeWire:Interface:Node", "info": {"props": {"node.name": name}}}


def link(oid, out, sink):
    return {"id": oid, "type": "PipeWire:Interface:Link", "info": {"output-node-id": out, "input-node-id": sink}}


def test_graph_reports_each_bitwig_link_outside_the_sink_once():
    graph = monitor.Graph()
    objects = [node(1, "Bitwig Studio"), node(2, "alsa_output.pci"), node(3, "bwtest"), link(10, 1, 3)]
    assert graph.apply(objects) == []
    assert graph.apply([link(11, 1, 2)]) == ["pw-dump link 11: Bitwig Studio -> alsa_output.pci"]
    assert graph.apply([link(11, 1, 2)]) == []
    assert graph.apply([node(4, "easyeffects_sink"), link(12, 4, 1)]) == [
        "pw-dump link 12: easyeffects_sink -> Bitwig Studio"
    ]
    graph.apply([{"id": 11, "info": None}, {"id": 2, "info": None}])
    assert graph.seen == {
        "Bitwig Studio -> bwtest",
        "Bitwig Studio -> alsa_output.pci",
        "easyeffects_sink -> Bitwig Studio",
    }
    assert list(graph.bad) == [11, 12]
    assert graph.events == 10


def test_graph_accepts_a_capture_node_but_not_a_real_output():
    graph = monitor.Graph()
    capture = pipewire.capture_node()
    objects = [node(1, "Bitwig Studio"), node(2, capture), node(3, "bluez_output.headset"), link(10, 1, 2)]
    assert graph.apply(objects) == []
    assert graph.apply([link(11, 1, 3)]) == ["pw-dump link 11: Bitwig Studio -> bluez_output.headset"]


def test_split_dump_keeps_an_incomplete_array_for_later():
    objects, rest = monitor.split_dump('[{"id": 1}]\n[{"id": 2}, {"id": 3}]\n[{"id": 4')
    assert [o["id"] for o in objects] == [1, 2, 3]
    assert rest == '[{"id": 4'
    assert len(monitor.stamp()) == len("12:00:00.000")


def test_monitor_reads_both_sources_and_summarises(monkeypatch, capsys):
    watch = monitor.Monitor("r")
    dump = [node(1, "Bitwig Studio"), node(2, "alsa_output.pci"), link(10, 1, 2)]
    watch.read_dump(io.StringIO(json.dumps(dump, indent=2) + "\n"))
    assert watch.ready.is_set()
    listing = "Bitwig Studio:out1\n  |-> alsa_output.pci:playback_FL\n  |-> bwtest:playback_FL\n"

    def run(command, timeout=5.0):
        watch.stop.set()
        return 0, listing, ""

    monkeypatch.setattr(pipewire, "run", run)
    watch.poll()
    out = capsys.readouterr().out
    assert "pw-dump link 10: Bitwig Studio -> alsa_output.pci" in out
    assert "pw-link: Bitwig Studio:out1 |-> alsa_output.pci:playback_FL" in out
    summary = watch.summary()
    assert "pw-dump events=3 pw-link polls=1 bitwig links outside bwtest: dump=1 poll=1; " in summary
    assert "pw-dump exited early: yes;" in summary  # the stream ended before the stop
    assert not evidence.MONITOR_CLEAN.search(summary)
    assert evidence.MONITOR_CLEAN.search(monitor.Monitor("clean").summary())


def test_a_dead_poller_fails_the_monitor_proof(monkeypatch):
    watch = monitor.Monitor("r")

    def broken(args, timeout=5.0):
        raise bridge_error("deadline", "pw-link did not finish")

    monkeypatch.setattr(pipewire, "run", broken)
    with pytest.raises(BridgeError):
        watch.poll()
    assert "pw-link poller died: yes;" in watch.summary()
    assert not evidence.MONITOR_CLEAN.search(watch.summary())


def test_a_pw_dump_exit_fails_the_monitor_proof():
    watch = monitor.Monitor("r")
    watch.read_dump(io.StringIO(""))
    assert "dump=0 poll=0; pw-dump exited early: yes;" in watch.summary()
    assert not evidence.MONITOR_CLEAN.search(watch.summary())
    stopped = monitor.Monitor("r")
    stopped.stop.set()
    stopped.read_dump(io.StringIO(""))
    assert evidence.MONITOR_CLEAN.search(stopped.summary())


# processes and RPC


def write_stat(path: Path, pid: int, session: int, state: str = "S") -> None:
    (path / "stat").write_text(f"{pid} (Bitwig (x)) {state} 1 {pid} {session} 0 -1", encoding="utf-8")


def fake_process(proc: Path, pid: int, *, session=None, mounts="", comm=bitwig.COMM, **env):
    path = proc / str(pid)
    path.mkdir(parents=True)
    (path / "comm").write_text(f"{comm}\n", encoding="utf-8")
    variables = {"DISPLAY": ":9", "HOME": "/home/u", **env}
    (path / "environ").write_bytes("".join(f"{k}={v}\0" for k, v in variables.items()).encode())
    write_stat(path, pid, session or pid)
    (path / "mountinfo").write_text(mounts, encoding="utf-8")
    return path


def test_processes_reads_display_port_and_session(tmp_path, monkeypatch):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    fake_process(tmp_path, 7, BITWIG_AGENT_PORT=61174, session=5)
    fake_process(tmp_path, 8, DISPLAY=":0")
    other = tmp_path / "9"
    other.mkdir()
    (other / "comm").write_text("bash\n", encoding="utf-8")
    assert sorted(bitwig.processes(), key=lambda p: p.pid) == [
        bitwig.Process(7, ":9", 61174, 5),
        bitwig.Process(8, ":0", 61172, 8),
    ]
    assert bitwig.alive(7)
    assert not bitwig.alive(10)


def test_processes_skips_a_process_that_exits_during_the_scan(tmp_path, monkeypatch):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    (fake_process(tmp_path, 7) / "environ").unlink()
    assert bitwig.processes() == []


def test_session_alive_sees_any_process_of_the_session(tmp_path, monkeypatch):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    fake_process(tmp_path, 7, session=5)
    (tmp_path / "8").mkdir()
    (tmp_path / "8/stat").symlink_to(tmp_path / "gone")  # exited between listing and reading
    assert bitwig.session_alive(5)
    assert not bitwig.session_alive(6)


def test_a_zombie_leader_does_not_keep_its_session_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    leader = fake_process(tmp_path, 5, comm="bwrap")
    assert bitwig.session_alive(5)
    write_stat(leader, 5, 5, "Z")  # dead, not reaped by the harness that spawned it
    assert not bitwig.session_alive(5)


def completed(args, rc=0, out=""):
    return subprocess.CompletedProcess(args, rc, out, "")


def test_cli_logs_the_command_status_and_output(tmp_path, monkeypatch):
    seen: dict[str, str] = {}

    def run(command, **kwargs):
        env = kwargs["env"]
        seen.update(
            command=command,
            port=env["BITWIG_AGENT_PORT"],
            cache=env["XDG_CACHE_HOME"],
            roots=env["BITWIG_PRESET_ROOTS"],
        )
        return completed(command, 1, '{"code":"unavailable"}\n')

    monkeypatch.setattr(subprocess, "run", run)
    evidence.update_run(tmp_path, client={"BITWIG_PRESET_ROOTS": "/r/user/Library"})
    assert bitwig.cli(["status"], 61174, tmp_path).returncode == 1
    assert seen == {
        "command": ["bitwig-agent", "status"],
        "port": "61174",
        "cache": str(tmp_path),
        "roots": "/r/user/Library",
    }
    log = (tmp_path / "cli.log").read_text(encoding="utf-8")
    assert log.startswith("$ bitwig-agent status  # ")
    assert "port=61174 rc=1\n" in log
    assert '{"code":"unavailable"}' in log


def recorder(commands, out):
    """A subprocess.run that records each command and answers out."""

    def run(command, **kwargs):
        commands.append(command)
        return completed(command, 0, out)

    return run


@pytest.fixture
def quiet(monkeypatch):
    """No sleeping and no real subprocesses; returns the list of commands run."""
    commands: list[list[str]] = []
    monkeypatch.setattr(bitwig.time, "sleep", lambda s: None)
    monkeypatch.setattr(subprocess, "run", recorder(commands, ""))
    return commands


def test_quit_saves_then_quits_and_terminates_a_bitwig_that_stays(tmp_path, monkeypatch, quiet):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    monkeypatch.setattr(bitwig, "QUIT_SECONDS", 0)
    fake_process(tmp_path, 7)
    killed = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: killed.append((pid, sig)))
    assert bitwig.quit_bitwig(bitwig.Process(7, ":9", 61174, 7), None) == "alive"
    assert killed == [(7, signal.SIGTERM)]
    assert quiet[0][:3] == ["xdotool", "search", "--name"]
    assert quiet[1:] == [
        ["bitwig-agent", "project", "save"],
        ["bitwig-agent", "actions", "invoke", "--actionId=Quit", "--discardUnsavedChanges=true"],
    ]


def test_quit_reports_a_clean_exit(tmp_path, monkeypatch, quiet):
    monkeypatch.setattr(bitwig, "PROC", tmp_path)
    assert bitwig.quit_bitwig(bitwig.Process(7, ":9", 61174, 7), None) == "clean"


# lock


def test_lock_is_exclusive_until_the_descriptor_closes(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    fd = lock.acquire()
    assert fd is not None
    assert lock.acquire() is None
    assert lock.held(lock.lock_path())
    os.close(fd)
    assert not lock.held(lock.lock_path())
    sandbox_fd = lock.hold(lock.sandbox_path(tmp_path))
    assert lock.held(lock.sandbox_path(tmp_path))
    os.close(sandbox_fd)
    assert not lock.held(lock.sandbox_path(tmp_path))


def test_the_monitor_waits_for_the_sandbox_and_any_closing_down_before_it_ends(tmp_path):
    sandbox_fd = lock.hold(lock.sandbox_path(tmp_path))
    closing = lock.take(lock.closing_path(tmp_path))
    ended = threading.Event()

    def watch() -> None:
        lock.wait_ended(tmp_path)
        ended.set()

    threading.Thread(target=watch, daemon=True).start()
    assert not ended.wait(0.2)
    os.close(sandbox_fd)  # the sandbox is gone, but a native-down is still closing the run
    assert not ended.wait(0.2)
    assert closing is not None
    os.close(closing)
    assert ended.wait(5)
    assert lock.held(lock.closing_path(tmp_path))  # kept while the monitor ends, so no down can start closing


def test_a_monitor_ends_itself_once_its_run_has_ended(tmp_path, monkeypatch):
    """A crashed sandbox or an abandoned run must not keep the harness lock through its monitor."""
    signals = []
    monkeypatch.setattr(monitor.os, "kill", lambda pid, sig: signals.append((pid, sig)))
    monitor.end_with_run(tmp_path)  # no sandbox and no native-down hold the run's locks
    assert signals == [(os.getpid(), signal.SIGTERM)]


def test_closing_a_run_never_removes_the_owner_of_a_newer_run(tmp_path, monkeypatch):
    """Regression: the down of one run deleted the owner.json a run started right after it had just written."""
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert lock.owner() is None
    lock.write_owner({"run": str(tmp_path / "runs/new")})
    lock.clear_owner(tmp_path / "runs/old")
    assert lock.owner() == {"run": str(tmp_path / "runs/new")}
    lock.clear_owner(tmp_path / "runs/new")
    assert lock.owner() is None


HOLDER = """
import os, sys, time
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from native import lock
fd = lock.take(Path(sys.argv[3])) if len(sys.argv) > 3 else lock.acquire()
print("held" if fd is not None else "busy", flush=True)
time.sleep(float(sys.argv[2]))
"""


def hold_in_another_process(tmp_path: Path, seconds: float, *path: Path) -> subprocess.Popen[str]:
    """A separate process (another agent's run, or a monitor) that takes the harness lock, or the lock at path, and
    keeps it for seconds."""
    holder = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(Path(lock.__file__).parents[1]), str(seconds), *map(str, path)],
        env={**os.environ, "XDG_RUNTIME_DIR": str(tmp_path)},
        stdout=subprocess.PIPE,
        text=True,
    )
    assert holder.stdout is not None
    assert holder.stdout.readline() == "held\n"
    return holder


def test_a_waiting_acquire_takes_the_lock_once_the_other_process_releases_it(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    holder = hold_in_another_process(tmp_path, 0.5)
    assert lock.acquire() is None
    fd = lock.acquire(math.inf)
    assert fd is not None
    assert holder.wait(5) == 0  # the lock came only after the holder exited
    os.close(fd)


def test_a_waiting_acquire_gives_up_after_its_timeout_and_restores_the_alarm(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    holder = hold_in_another_process(tmp_path, 30)
    try:
        before = signal.getsignal(signal.SIGALRM)
        assert lock.acquire(0.2) is None
        assert signal.getsignal(signal.SIGALRM) is before
        assert signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0)
    finally:
        holder.kill()
        holder.wait()


# evidence


def test_snapshot_and_diff_report_changed_entries(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a/f").write_text("x", encoding="utf-8")
    before = evidence.snapshot([tmp_path / "a", tmp_path / "missing"])
    assert [row.split("\t")[:2] for row in before] == [[str(tmp_path / "a/f"), "1"]]
    evidence.write_snapshot(tmp_path / "s.gz", before)
    assert evidence.read_snapshot(tmp_path / "s.gz") == before
    (tmp_path / "a/f").write_text("xy", encoding="utf-8")
    (tmp_path / "a/g").write_text("", encoding="utf-8")
    changed = evidence.diff(before, evidence.snapshot([tmp_path / "a"]))
    assert [row[0] + row[1:].split("\t")[1] for row in changed] == ["-1", "+2", "+0"]


def finished_run(run: Path, **overrides) -> Path:
    run.mkdir(parents=True)
    data = {
        "host": "6.1.7",
        "port": 61174,
        "jarSha256": "a",
        "expectedJarSha256": "a",
        "extensionSha256": "e",
        "mounts": ["/home/u/.java"],
        "strayLinks": [],
        "lockReleased": True,
        "quit": "clean",
    }
    evidence.update_run(run, **{**data, **overrides})
    (run / "mountinfo.txt").write_text("41 36 0:3 / /home/u/.java rw - ext4 /dev/a rw\n", encoding="utf-8")
    evidence.write_snapshot(run / "real-before.tsv.gz", [])
    evidence.write_snapshot(run / "real-after.tsv.gz", [])
    (run / "real.diff").write_text("", encoding="utf-8")
    (run / "monitor.log").write_text(
        "[r] 10:00:00.000 monitor stopped after 9.0s: pw-dump events=4 pw-link polls=9 "
        "bitwig links outside bwtest: dump=0 poll=0; pw-dump exited early: no; pw-link poller died: no; "
        "bitwig links seen: none\n",
        encoding="utf-8",
    )
    (run / "silent-route.json").write_text(SILENT, encoding="utf-8")
    return run


def test_summary_passes_a_clean_run(tmp_path):
    passed, text = evidence.summary(finished_run(tmp_path / "r"))
    assert passed
    assert text.startswith("run r: host 6.1.7 port 61174 extension sha256 e\n")
    assert text.count("PASS") == 10
    assert "PASS  run closed by its native-down\n" in text


@pytest.mark.parametrize("missing", ["real-before.tsv.gz", "real-after.tsv.gz", "real.diff"])
def test_missing_directory_evidence_cannot_prove_a_clean_run(tmp_path, missing):
    run = finished_run(tmp_path / "r")
    (run / missing).unlink()
    passed, text = evidence.summary(run)
    assert not passed
    assert f"missing {missing}" in text
    assert "0 diff lines" not in text
    with pytest.raises(SystemExit, match="does not pass"):
        record.make_record(run)


def test_summary_fails_each_broken_proof(tmp_path):
    run = finished_run(
        tmp_path / "r", jarSha256="b", strayLinks=["x"], lockReleased=False, quit="alive", mounts=["/x"], abandoned="x"
    )
    (run / "real.diff").write_text("+/home/u/.java/f\t1\t2\n", encoding="utf-8")
    (run / "monitor.log").write_text("links: dump=1 poll=0;", encoding="utf-8")
    (run / "silent-route.json").write_text("not json", encoding="utf-8")
    passed, text = evidence.summary(run)
    assert not passed
    assert text.count("FAIL") == 10
    assert "FAIL  run abandoned, not closed: x\n" in text


# doctor


def test_doctor_checks_tools_pixi_jars_and_homes(tmp_path, monkeypatch):
    root = tmp_path / "root"
    (root / "bin").mkdir(parents=True)
    (root / "bin/bitwig.jar").write_bytes(b"jar")
    cfg = config.parse(
        {
            "state_root": str(tmp_path),
            "display": ":9",
            "port": 61174,
            "fixture_seed": str(tmp_path / "seed/P"),
            "hosts": {"6.1.7": {"root": str(root), "prefs_seed": "x"}, "6.1.4": {"root": "/absent", "prefs_seed": "x"}},
        },
        "",
    )
    monkeypatch.setattr(
        doctor, "shared", lambda name: [{"version": "6.1.7", "jarSha256": sha256_of(root / "bin/bitwig.jar")}]
    )
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: None if tool == "magick" else f"/usr/bin/{tool}")
    monkeypatch.setattr(doctor.sandbox, "INSTALL", tmp_path)
    monkeypatch.setenv("PIXI_EXE", "/usr/bin/pixi")
    monkeypatch.setattr(subprocess, "run", lambda c, **k: completed(c, 0, "pixi 0.84.2\n"))
    monkeypatch.setattr(doctor.build, "host_jars", lambda release: (_ for _ in ()).throw(SystemExit("Missing")))
    failed = [text for ok, text in doctor.checks(cfg) if not ok]
    assert failed == [
        "tool magick: None",
        f"6.1.7 isolated home {tmp_path}/iso/6.1.7 (native-init)",
        "6.1.4 jar None expected None",
        f"6.1.4 isolated home {tmp_path}/iso/6.1.4 (native-init)",
        "complete extension build (BITWIG_HOST_JARS=<dir of <version>.jar>): Missing",
        f"fixture {tmp_path}/fixtures/P (native-init)",
    ]
    monkeypatch.setattr(doctor.build, "host_jars", lambda release: {})
    assert doctor.release_jars() == (True, "complete extension build: every host jar present in BITWIG_HOST_JARS")
    monkeypatch.delenv("PIXI_EXE")
    monkeypatch.setattr(doctor.shutil, "which", lambda tool: None)
    assert doctor.pixi_version() is None


# the flow


class Desktop:
    """The system boundary of one run: a fake /proc, PipeWire, spawned children and the CLI."""

    def __init__(self, tmp_path, monkeypatch):
        self.proc = tmp_path / "proc"
        self.proc.mkdir()
        self.home = tmp_path / "home"
        self.pw = GuardPW(set(), sink=True)
        self.spawned: list[list[str]] = []
        self.calls: list[list[str]] = []
        self.killed: list[tuple[int, int]] = []
        self.fds: list[int] = []  # descriptors the sandbox inherited
        self.monitor_fds: dict[int, list[int]] = {}  # descriptors each monitor inherited
        self.bitwig_links: set[tuple[str, str]] = set()
        self.ignores: tuple = ()  # signals the sandbox survives
        self.monitor_starts = True
        self.events: list[str] = []
        self.leader = 0
        monkeypatch.setattr(bitwig, "PROC", self.proc)
        monkeypatch.setattr(pipewire, "run", self.run)
        monkeypatch.setattr(harness, "KILL_SECONDS", 0)
        monkeypatch.setattr(harness, "capture", self.capture)
        monkeypatch.setattr(harness, "account", lambda: SimpleNamespace(pw_dir=str(self.home), pw_name="u"))
        monkeypatch.setattr(harness, "java_tmpdir", lambda user: tmp_path / f"tmp-bitwig-{user}")
        monkeypatch.setattr(harness, "spawn", self.spawn)
        monkeypatch.setattr(bitwig, "cli", self.cli)
        monkeypatch.setattr(bitwig, "dismiss_modal", lambda display: None)
        monkeypatch.setattr(harness.time, "sleep", lambda s: None)
        monkeypatch.setattr(os, "killpg", self.killpg)
        monkeypatch.setattr(os, "kill", self.kill)
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))

    def spawn(self, argv, output, **options):
        self.spawned.append(argv)
        pid = 100 + len(self.spawned)
        if argv[0] == "bwrap":
            self.fds += [os.dup(fd) for fd in options["pass_fds"]]  # its own copies, as on fork
            options_at = [i for i in range(4, len(argv) - 2) if argv[i].startswith("--")]
            targets = [argv[i + 1] if argv[i] == "--tmpfs" else argv[i + 2] for i in options_at]
            mounts = "".join(f"1 1 0:1 / {t.replace(' ', chr(92) + '040')} rw - x y rw\n" for t in targets)
            self.leader = pid
            fake_process(self.proc, pid, comm="bwrap")
            fake_process(self.proc, pid + 1000, session=pid, mounts=mounts, BITWIG_AGENT_PORT=61174)
            self.pw.links |= self.bitwig_links
            output.write_text("started\n", encoding="utf-8")
        else:
            self.monitor_fds[pid] = [os.dup(fd) for fd in options["pass_fds"]]  # its own copy, as on fork
            (self.proc / str(pid)).mkdir()
            (self.proc / str(pid) / "cmdline").write_bytes("\0".join(map(str, argv)).encode() + b"\0")
            (self.proc / str(pid) / "comm").write_text("python\n", encoding="utf-8")
            output.write_text(f"[r] {monitor.STARTED}\n" if self.monitor_starts else "", encoding="utf-8")
        return pid

    def run(self, args, timeout=5.0):
        if args[:2] == ["pw-link", "-d"]:
            self.events.append("cut")
        return self.pw.run(args, timeout)

    def capture(self, display, run):
        self.events.append("shot")
        return run / "shot-01.png"

    def killpg(self, session, sig):
        self.killed.append((session, sig))
        self.events.append(f"kill {sig}")
        if sig not in self.ignores:
            self.end_bitwig()

    def end_bitwig(self):
        """Bitwig exits; bwrap follows and stays a zombie, since the harness never reaps it."""
        for comm in self.proc.glob("*/comm"):
            if comm.read_text(encoding="utf-8").strip() == bitwig.COMM:
                shutil.rmtree(comm.parent)
        write_stat(self.proc / str(self.leader), self.leader, self.leader, "Z")
        for fd in self.fds:
            os.close(fd)
        self.fds.clear()

    def cli(self, args, port, run=None):
        self.calls.append(args)
        if args[:1] == ["actions"] and "quit" not in self.ignores:
            self.end_bitwig()
        return completed(args, 0, {"audio": SILENT, "status": STATUS}.get(args[0], "{}"))

    def kill(self, pid, sig):
        self.killed.append((pid, sig))
        shutil.rmtree(self.proc / str(pid))
        for fd in self.monitor_fds.pop(pid, []):
            os.close(fd)


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    fake = Desktop(tmp_path, monkeypatch)
    yield fake
    for fd in [*fake.fds, *(fd for fds in fake.monitor_fds.values() for fd in fds)]:
        os.close(fd)


def prepared(tmp_path: Path, desktop: Desktop, monkeypatch) -> config.Config:
    root = tmp_path / "root"
    (root / "bin").mkdir(parents=True)
    (root / "bin/bitwig.jar").write_bytes(b"jar")
    monkeypatch.setattr(
        doctor, "shared", lambda name: [{"version": "6.1.7", "jarSha256": sha256_of(root / "bin/bitwig.jar")}]
    )
    state = tmp_path / "state"
    (state / "seed/prefs").mkdir(parents=True)
    (state / "seed/prefs/6.1.7.prefs").write_text("jack", encoding="utf-8")
    (state / "seed/BWA Test").mkdir()
    (state / "seed/BWA Test/BWA Test.bwproject").write_bytes(b"p")
    real = desktop.home / ".BitwigStudio"
    real.mkdir(parents=True)
    for name in (".activation-12", ".eula-agreed-X", "has-opened-dashboard", "telemetry-id"):
        (real / name).write_text(name, encoding="utf-8")
    cfg = config.parse(
        {
            "state_root": str(state),
            "display": ":9",
            "port": 61174,
            "fixture_seed": str(state / "seed/BWA Test"),
            "hosts": {"6.1.7": {"root": str(root), "prefs_seed": str(state / "seed/prefs")}},
        },
        "",
    )
    harness.init(cfg, "6.1.7")
    return cfg


def test_init_copies_licence_prefs_and_fixture_once(tmp_path, desktop, monkeypatch, capsys):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    iso = cfg.iso(cfg.host("6.1.7"))
    assert sorted(p.name for p in (iso / "BitwigStudio").iterdir()) == [
        ".activation-12",
        ".eula-agreed-X",
        "has-opened-dashboard",
        "prefs",
    ]
    assert (iso / "BWS/Extensions").is_dir()
    assert (cfg.fixture / "BWA Test.bwproject").is_file()
    capsys.readouterr()
    harness.init(cfg, "6.1.7")
    assert capsys.readouterr().out == f"6.1.7: isolated home {iso}\n"


def test_up_and_down_record_a_passing_run(tmp_path, desktop, monkeypatch, capsys):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    extension = tmp_path / "BitwigAgent.bwextension"
    with zipfile.ZipFile(extension, "w") as archive:
        archive.writestr("BitwigAgentGridInsertion_6_1_7.class", b"adapter")
    monkeypatch.setenv("INIT_CWD", str(tmp_path))
    run = harness.up(cfg, "6.1.7", extension.name)
    assert capsys.readouterr().out.endswith(f"export BWA_NATIVE_RUN={run.name}\n")
    data = evidence.read_run(run)
    assert data["extensionSha256"] == sha256_of(extension)
    assert data["pid"] == 1102
    assert data["strayLinks"] == []
    assert data["extensionBuild"] == BUILD
    assert desktop.spawned[0][-2:] == [run.name, str(run)]
    assert desktop.spawned[1][0] == "bwrap"
    assert desktop.calls == [["status"], ["audio", "route", "--mode=silent"]]
    assert (lock.owner() or {})["session"] == 102
    assert lock.held(lock.lock_path())
    with pytest.raises(SystemExit, match="another run holds the harness lock"):
        harness.up(cfg, "6.1.7", "")
    assert list(cfg.runs.iterdir()) == [run]
    harness.status(cfg)
    assert "managed; missing mounts []" in capsys.readouterr().out
    monkeypatch.setenv("BWA_NATIVE_RUN", run.name)
    assert harness.cli(["tracks", "list"]) == 0
    bws = cfg.iso(cfg.host("6.1.7")) / "BWS"
    assert data["client"]["BITWIG_PRESET_ROOTS"].split(os.pathsep)[0] == str(run / "user/Library")
    (bws / "Projects/Song").mkdir()  # what Bitwig writes into ~/Bitwig Studio/Projects lands in the run
    (bws / "Projects/Song/Song.bwproject").write_bytes(b"p")
    harness.down(cfg)
    assert (run / "user/Projects/Song/Song.bwproject").is_file()
    assert desktop.home / "Bitwig Studio" in harness.snapshot_roots(harness.host_mounts(cfg, cfg.host("6.1.7")))
    assert desktop.killed == [(101, signal.SIGTERM)]
    assert lock.owner() is None
    assert not lock.held(lock.lock_path())  # ending the monitor handed the lock to the next run
    assert evidence.read_run(run)["quit"] == "clean"
    proof = (run / "proof.txt").read_text(encoding="utf-8")
    assert "FAIL  audio monitor" in proof  # the fake monitor wrote no summary line
    assert proof.count("FAIL") == 2
    assert harness.proof(cfg, "") is False


def test_up_refuses_an_extension_without_the_adapter_of_the_host(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    extension = tmp_path / "BitwigAgent.bwextension"
    with zipfile.ZipFile(extension, "w") as archive:
        archive.writestr("BitwigAgentGridInsertion_6_1_4.class", b"other host")
    monkeypatch.setenv("INIT_CWD", str(tmp_path))
    with pytest.raises(SystemExit, match=r"no BitwigAgentGridInsertion_6_1_7\.class.*scripts/build\.py --release"):
        harness.up(cfg, "6.1.7", extension.name)
    assert desktop.spawned == []


def install(cfg: config.Config, entry: str) -> None:
    """An extension holding only entry, installed in the isolated home."""
    with zipfile.ZipFile(cfg.iso(cfg.host("6.1.7")) / "BWS/Extensions" / harness.EXTENSION, "w") as archive:
        archive.writestr(entry, b"")


def test_up_refuses_an_installed_extension_without_the_adapter(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    install(cfg, "META-INF/MANIFEST.MF")
    with pytest.raises(SystemExit, match=re.escape("has no BitwigAgentGridInsertion_6_1_7.class")):
        harness.up(cfg, "6.1.7", "")


def test_up_refuses_a_missing_extension_before_it_creates_anything(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setenv("INIT_CWD", str(tmp_path))
    with pytest.raises(SystemExit, match=re.escape(f"no extension at {tmp_path}/absent.bwextension")):
        harness.up(cfg, "6.1.7", "absent.bwextension")
    assert not cfg.runs.exists()
    assert not lock.held(lock.lock_path())


def test_a_queued_up_checks_the_extension_again_once_it_holds_the_lock(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    install(cfg, "BitwigAgentGridInsertion_6_1_7.class")
    take_lock = harness.take_lock

    def previous_run_swaps_the_extension(wait):
        install(cfg, "META-INF/MANIFEST.MF")
        return take_lock(wait)

    monkeypatch.setattr(harness, "take_lock", previous_run_swaps_the_extension)
    with pytest.raises(SystemExit, match=re.escape("has no BitwigAgentGridInsertion_6_1_7.class")):
        harness.up(cfg, "6.1.7", "", math.inf)
    assert not cfg.runs.exists()
    assert not lock.held(lock.lock_path())


def test_down_refuses_while_another_down_closes_the_run(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run = owned(desktop, monkeypatch, cfg)
    closing = lock.take(lock.closing_path(run))
    monkeypatch.setattr(harness, "CLOSING_SECONDS", 0.1)
    with pytest.raises(SystemExit, match=f"another native-down is closing {run.name}"):
        harness.down(cfg)
    assert closing is not None
    os.close(closing)
    harness.down(cfg)
    assert lock.owner() is None


def owned(desktop, monkeypatch, cfg):
    run = harness.up(cfg, "6.1.7", "")
    monkeypatch.setenv("BWA_NATIVE_RUN", run.name)
    return run


def test_state_changing_commands_need_the_run_id(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run = owned(desktop, monkeypatch, cfg)
    monkeypatch.setenv("BWA_NATIVE_RUN", "someone-else")
    for command in (lambda: harness.down(cfg), lambda: harness.cli(["status"]), lambda: harness.shot(cfg)):
        with pytest.raises(SystemExit, match="the current run is not yours"):
            command()
    monkeypatch.delenv("BWA_NATIVE_RUN")
    with pytest.raises(SystemExit, match="the current run is not yours"):
        harness.reset(cfg, "6.1.7", "")
    assert (lock.owner() or {})["run"] == str(run)
    assert bitwig.processes()


@pytest.mark.parametrize("args", [["audio", "route", "--mode=restore"], ["audio", "capture", "--allowAudible=true"]])
def test_cli_refuses_audible_routes(tmp_path, desktop, monkeypatch, args):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    owned(desktop, monkeypatch, cfg)
    desktop.calls.clear()
    with pytest.raises(SystemExit, match="the test instance stays silent"):
        harness.cli(args)
    assert desktop.calls == []


def test_down_keeps_a_run_that_does_not_end(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run = owned(desktop, monkeypatch, cfg)
    monkeypatch.setattr(harness, "LOCK_SECONDS", 0)
    monkeypatch.setattr(bitwig, "quit_bitwig", lambda process, run: "clean")
    with pytest.raises(
        SystemExit, match=re.escape("FAIL: the sandbox is still running (quit: clean, sandbox lock held)")
    ):
        harness.down(cfg)  # a child of the fake sandbox still holds the lock

    def quit_but_stay(process, run):
        desktop.end_bitwig()  # the lock is released, yet quit reports Bitwig still running
        return "alive"

    monkeypatch.setattr(bitwig, "quit_bitwig", quit_but_stay)
    with pytest.raises(SystemExit, match=re.escape("FAIL: the sandbox is still running (quit: alive")):
        harness.down(cfg)
    assert not lock.held(lock.sandbox_path(run))  # refused on the quit result alone
    assert lock.held(lock.lock_path())  # the monitor keeps the run's place: no next run starts
    assert lock.owner() is not None
    assert bitwig.alive(101)  # the monitor keeps recording
    assert not (run / "real-after.tsv.gz").exists()


def test_up_aborts_on_a_stray_link_by_cutting_it_then_killing_the_sandbox(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    desktop.bitwig_links = {("Bitwig Studio:out1", "alsa_output.pci:playback_FL")}
    desktop.ignores = (signal.SIGTERM,)
    with pytest.raises(SystemExit, match="ABORTED: Bitwig linked outside bwtest") as raised:
        harness.up(cfg, "6.1.7", "")
    run = Path((lock.owner() or {})["run"])
    assert "; sandbox stopped;" in str(raised.value)
    assert str(raised.value).endswith(f"export BWA_NATIVE_RUN={run.name}\npixi run native-down")
    assert ("Bitwig Studio:out1", "alsa_output.pci:playback_FL") not in desktop.pw.links
    assert desktop.events == ["cut", "shot", f"kill {signal.SIGTERM}", f"kill {signal.SIGKILL}"]
    assert not bitwig.session_alive(102)
    assert bitwig.alive(102)  # the leader is a zombie, which counts as ended
    data = evidence.read_run(run)
    assert data["strayLinksCut"] == [["Bitwig Studio:out1", "alsa_output.pci:playback_FL"]]
    assert data["abortShot"] == str(run / "shot-01.png")
    assert data["aborted"].startswith("RuntimeError: Bitwig linked outside bwtest")


def test_a_failed_cut_keeps_the_abort_reason_and_still_kills(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    desktop.bitwig_links = {("Bitwig Studio:out1", "alsa_output.pci:playback_FL")}

    def cut_fails():
        raise bridge_error("job_failed", "pw-link -d failed: 1")

    monkeypatch.setattr(audio, "disconnect_strays", cut_fails)
    with pytest.raises(SystemExit, match="ABORTED: Bitwig linked outside bwtest"):
        harness.up(cfg, "6.1.7", "")
    data = evidence.read_run(Path((lock.owner() or {})["run"]))
    assert data["aborted"].startswith("RuntimeError: Bitwig linked outside bwtest")
    assert data["cutFailed"] == "BridgeError: pw-link -d failed: 1"
    assert desktop.killed == [(102, signal.SIGTERM)]
    assert not bitwig.session_alive(102)


def test_a_cut_that_cannot_run_pw_link_still_kills(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    desktop.bitwig_links = {("Bitwig Studio:out1", "alsa_output.pci:playback_FL")}

    def no_pw_link():
        raise FileNotFoundError(2, "No such file or directory", "pw-link")

    monkeypatch.setattr(audio, "disconnect_strays", no_pw_link)
    with pytest.raises(SystemExit, match=r"ABORTED: Bitwig linked outside bwtest.*; sandbox stopped;"):
        harness.up(cfg, "6.1.7", "")
    data = evidence.read_run(Path((lock.owner() or {})["run"]))
    assert data["cutFailed"].startswith("FileNotFoundError: ")
    assert desktop.killed == [(102, signal.SIGTERM)]
    assert not bitwig.session_alive(102)


def test_an_abort_without_a_window_records_no_window(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setattr(audio, "ports_ready", lambda: False)
    monkeypatch.setattr(harness, "PORTS_SECONDS", 0)
    monkeypatch.setattr(harness, "capture", lambda display, run: None)
    with pytest.raises(SystemExit, match="sandbox stopped"):
        harness.up(cfg, "6.1.7", "")
    assert evidence.read_run(Path((lock.owner() or {})["run"]))["abortShot"] == "no window"


def test_capture_times_out_its_tools(tmp_path, monkeypatch):
    timeouts = []

    def run(command, **kwargs):
        timeouts.append(kwargs["timeout"])
        return completed(command, 0, "4194305\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert harness.capture(":9", tmp_path) == tmp_path / "shot-01.png"
    assert timeouts == [harness.SHOT_SECONDS, harness.SHOT_SECONDS]


def test_a_failed_screenshot_still_kills(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setattr(audio, "ports_ready", lambda: False)
    monkeypatch.setattr(harness, "PORTS_SECONDS", 0)

    def no_xdotool(display, run):
        raise FileNotFoundError(2, "No such file or directory", "xdotool")

    monkeypatch.setattr(harness, "capture", no_xdotool)
    with pytest.raises(SystemExit, match="sandbox stopped"):
        harness.up(cfg, "6.1.7", "")
    assert evidence.read_run(Path((lock.owner() or {})["run"]))["abortShot"].startswith("FileNotFoundError: ")
    assert desktop.killed == [(102, signal.SIGTERM)]


def test_an_unkillable_sandbox_is_reported_not_stopped(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    desktop.bitwig_links = {("Bitwig Studio:out1", "alsa_output.pci:playback_FL")}
    desktop.ignores = (signal.SIGTERM, signal.SIGKILL)
    with pytest.raises(SystemExit, match="sandbox NOT stopped: session 102 is still running") as raised:
        harness.up(cfg, "6.1.7", "")
    assert "sandbox stopped" not in str(raised.value)


def test_a_failure_writing_the_owner_still_stops_the_sandbox(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)

    def full_disk(data):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(lock, "write_owner", full_disk)
    with pytest.raises(SystemExit, match=r"ABORTED: .*No space left on device"):
        harness.up(cfg, "6.1.7", "")
    assert desktop.killed == [(102, signal.SIGTERM)]


def test_kill_tolerates_a_session_that_ends_after_the_check(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setattr(audio, "connect", lambda: (_ for _ in ()).throw(RuntimeError("boom")))

    def already_gone(session, sig):
        desktop.end_bitwig()
        raise ProcessLookupError

    monkeypatch.setattr(os, "killpg", already_gone)
    with pytest.raises(SystemExit, match="ABORTED: boom; sandbox stopped"):
        harness.up(cfg, "6.1.7", "")


def fail(*args):
    raise bridge_error("job_failed", "pw-link -l failed: 1")


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ((audio, "connect", fail), "pw-link -l failed"),
        ((audio, "ports_ready", lambda: False), "no 'Bitwig Studio' output ports within 0s"),
        ((harness, "managed", lambda session: None), "the sandboxed BitwigStudio process is gone"),
        ((harness, "STATUS_SECONDS", 0), "the extension did not answer status on port 61174"),
        ((harness.time, "sleep", lambda s: (_ for _ in ()).throw(KeyboardInterrupt())), "ABORTED"),
    ],
)
def test_every_failure_after_launch_stops_the_sandbox(tmp_path, desktop, monkeypatch, patch, message):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setattr(harness, "PORTS_SECONDS", 0)
    monkeypatch.setattr(*patch)
    if patch[1] == "STATUS_SECONDS":
        monkeypatch.setattr(desktop, "cli", lambda args, port, run=None: completed(args, 1))
        monkeypatch.setattr(bitwig, "cli", desktop.cli)
    with pytest.raises(SystemExit, match=re.escape(message)):
        harness.up(cfg, "6.1.7", "")
    assert desktop.killed == [(102, signal.SIGTERM)]
    assert not bitwig.session_alive(102)


@pytest.mark.parametrize("target", ["argv", "environment", "spawn"])
def test_a_failure_before_bitwig_launches_ends_the_monitor_and_frees_the_lock(tmp_path, desktop, monkeypatch, target):
    """Review regression: the monitor kept the harness lock with no owner.json when the launch itself failed."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    fake_spawn = harness.spawn

    def spawn_without_bwrap(argv, output, **options):
        if argv[0] == "bwrap":
            raise FileNotFoundError("bwrap")
        return fake_spawn(argv, output, **options)

    failing = {"argv": (sandbox, "argv", fail), "environment": (sandbox, "environment", fail)}
    module, name, replacement = failing.get(target, (harness, "spawn", spawn_without_bwrap))
    monkeypatch.setattr(module, name, replacement)
    with pytest.raises((BridgeError, FileNotFoundError)):
        harness.up(cfg, "6.1.7", "")
    assert desktop.killed == [(101, signal.SIGTERM)]
    assert not lock.held(lock.lock_path())
    assert lock.owner() is None
    assert not bitwig.processes()


def test_up_refuses_when_the_monitor_does_not_start(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    desktop.monitor_starts = False
    monkeypatch.setattr(harness, "MONITOR_SECONDS", 0)
    with pytest.raises(SystemExit, match="the link monitor did not start within 0s"):
        harness.up(cfg, "6.1.7", "")
    assert desktop.killed == [(101, signal.SIGTERM)]
    assert [argv[0] for argv in desktop.spawned] == [sys.executable]


def test_up_refuses_a_running_bitwig_a_held_lock_an_uninitialised_home_and_a_wrong_jar(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    running = fake_process(desktop.proc, 5, DISPLAY=":0")
    with pytest.raises(SystemExit, match=re.escape("Bitwig already running (pid 5 on :0)")):
        harness.up(cfg, "6.1.7", "")
    assert not lock.held(lock.lock_path())
    assert not cfg.runs.exists()
    (running / "comm").write_text("bash\n", encoding="utf-8")
    projects = cfg.iso(cfg.host("6.1.7")) / "BWS/Projects"
    projects.symlink_to(tmp_path / "runs/other/user/Projects")
    desktop.fds.append(lock.acquire())
    with pytest.raises(SystemExit, match="another run holds the harness lock"):
        harness.up(cfg, "6.1.7", "")
    assert projects.readlink() == tmp_path / "runs/other/user/Projects"  # the holder's run keeps its folders
    assert not cfg.runs.exists()
    shutil.rmtree(cfg.iso(cfg.host("6.1.7")) / "BitwigStudio/prefs")
    with pytest.raises(SystemExit, match=re.escape("is not initialised; run native-init 6.1.7")):
        harness.up(cfg, "6.1.7", "")
    monkeypatch.setattr(doctor, "shared", lambda name: [{"version": "6.1.7", "jarSha256": "other"}])
    with pytest.raises(SystemExit, match=re.escape("is not 6.1.7's other")):
        harness.up(cfg, "6.1.7", "")


def test_up_refuses_real_user_dirs_before_it_creates_or_locks_anything(tmp_path, desktop, monkeypatch):
    """Regression G-H1: the refusal came after the run directory and the project copy existed."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    (cfg.iso(cfg.host("6.1.7")) / "BWS/Library").mkdir()
    with pytest.raises(SystemExit, match="are real directories"):
        harness.up(cfg, "6.1.7", "")
    assert not cfg.runs.exists()
    assert not lock.held(lock.lock_path())
    assert desktop.spawned == []


def test_two_runs_started_in_the_same_second_get_their_own_directories(tmp_path, desktop, monkeypatch):
    """Regression G-H2: run ids had one-second resolution, so the second start crashed with FileExistsError."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setattr(harness.time, "strftime", lambda fmt: "2026-12-02-120000")
    first, _ = harness.start_run(cfg, cfg.host("6.1.7"), "", None)
    second, _ = harness.start_run(cfg, cfg.host("6.1.7"), "", None)
    assert first != second
    assert first.name.startswith("2026-12-02-120000-6.1.7-")
    assert second.name.startswith("2026-12-02-120000-6.1.7-")
    assert sorted(cfg.runs.iterdir()) == sorted([first, second])


def test_a_waiting_up_starts_once_the_other_run_releases_the_lock(tmp_path, desktop, monkeypatch, capsys):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    capsys.readouterr()
    holder = hold_in_another_process(tmp_path, 0.5)
    other = tmp_path / "runs/other"
    other.mkdir(parents=True)
    lock.write_owner({"run": str(other)})  # the other run's owner, removed by its own down
    run = harness.up(cfg, "6.1.7", "", math.inf)
    assert holder.wait(5) == 0
    out = capsys.readouterr().out
    assert out.startswith(f'waiting for the harness lock; owner {{"run": "{other}"}}\n')
    assert (lock.owner() or {})["run"] == str(run)
    assert evidence.read_run(other)["abandoned"] == harness.UNCLOSED  # its owner never closed it


def test_a_queued_up_waits_for_the_previous_down_to_finish_not_for_bitwig_to_exit(tmp_path, desktop, monkeypatch):
    """Regression: Bitwig's exit released the lock, so the next run started and wrote its owner.json while the
    previous native-down was still closing its evidence, and that down then deleted the new run's owner."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    first = owned(desktop, monkeypatch, cfg)
    desktop.end_bitwig()  # the sandbox has exited; native-down has not closed the run yet
    with pytest.raises(SystemExit, match="another run holds the harness lock"):
        harness.up(cfg, "6.1.7", "", 0.2)
    assert (lock.owner() or {})["run"] == str(first)
    assert list(cfg.runs.iterdir()) == [first]
    harness.down(cfg)
    assert lock.owner() is None
    monkeypatch.delenv("BWA_NATIVE_RUN")
    second = harness.up(cfg, "6.1.7", "", 0.2)
    assert (lock.owner() or {})["run"] == str(second)
    monkeypatch.setenv("BWA_NATIVE_RUN", first.name)
    with pytest.raises(SystemExit, match="the current run is not yours"):
        harness.down(cfg)  # the first run's owner cannot close the second run
    assert (lock.owner() or {})["run"] == str(second)


def crashed(desktop, monkeypatch, cfg) -> tuple[Path, int]:
    """A run whose sandbox crashed and whose monitor then ended itself, before its owner ran native-down."""
    run = owned(desktop, monkeypatch, cfg)
    monitor_pid = (lock.owner() or {})["monitor"]
    desktop.end_bitwig()
    desktop.kill(monitor_pid, signal.SIGTERM)
    desktop.killed.clear()
    return run, monitor_pid


def test_a_new_run_marks_an_unclosed_run_abandoned_and_its_late_down_leaves_the_new_run_alone(
    tmp_path, desktop, monkeypatch
):
    """Review regression: after the monitor ended itself, a late down of the old run closed it without the lock."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    old, _ = crashed(desktop, monkeypatch, cfg)
    monkeypatch.delenv("BWA_NATIVE_RUN")
    new = harness.up(cfg, "6.1.7", "")
    assert evidence.read_run(old)["abandoned"] == harness.UNCLOSED
    before = (new / "run.json").read_text(encoding="utf-8")
    monkeypatch.setenv("BWA_NATIVE_RUN", old.name)
    with pytest.raises(SystemExit, match="the current run is not yours"):
        harness.down(cfg)
    assert (lock.owner() or {})["run"] == str(new)
    assert (new / "run.json").read_text(encoding="utf-8") == before
    assert not (old / "real-after.tsv.gz").exists()


def test_a_late_down_without_the_harness_lock_touches_no_shared_path(tmp_path, desktop, monkeypatch, capsys):
    """Review regression: a new run took the lock but has not yet replaced the old owner.json."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    old, _ = crashed(desktop, monkeypatch, cfg)
    holder = hold_in_another_process(tmp_path, 1)  # os.kill is the fake's here, so it ends on its own
    with pytest.raises(SystemExit, match=f"ABANDONED: another run holds the harness lock; {old.name}"):
        harness.down(cfg)
    assert holder.wait(10) == 0
    assert evidence.read_run(old)["abandoned"] == harness.LATE
    assert not (old / "real-after.tsv.gz").exists()
    assert not (old / "bitwig-log").exists()
    assert (lock.owner() or {})["run"] == str(old)  # owner.json changes only under the lock
    assert f"FAIL  run abandoned, not closed: {harness.LATE}" in capsys.readouterr().out


def test_a_late_down_takes_the_free_lock_and_closes_normally(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run, _ = crashed(desktop, monkeypatch, cfg)
    harness.down(cfg)
    assert lock.owner() is None
    assert "abandoned" not in evidence.read_run(run)
    assert (run / "real-after.tsv.gz").is_file()
    assert not lock.held(lock.lock_path())


def test_down_never_kills_a_process_that_reused_the_monitor_pid(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run, monitor_pid = crashed(desktop, monkeypatch, cfg)
    fake_process(desktop.proc, monitor_pid, comm="bash")
    (desktop.proc / str(monitor_pid) / "cmdline").write_bytes(b"bash\0")
    harness.down(cfg)
    assert desktop.killed == []
    assert bitwig.alive(monitor_pid)
    assert lock.owner() is None
    assert (run / "real-after.tsv.gz").is_file()  # closed under the free harness lock instead


def test_a_down_waits_out_a_monitor_that_is_ending_itself(tmp_path, desktop, monkeypatch):
    """Review regression: a down that took the closing lock while the monitor was ending itself counted on that
    monitor's harness lock, which the monitor then released."""
    cfg = prepared(tmp_path, desktop, monkeypatch)
    run, _ = crashed(desktop, monkeypatch, cfg)
    harness_holder = hold_in_another_process(tmp_path, 0.5)  # the ending monitor's harness lock and closing lock
    closing_holder = hold_in_another_process(tmp_path, 1, lock.closing_path(run))
    harness.down(cfg)
    assert closing_holder.wait(5) == 0
    assert harness_holder.wait(5) == 0
    assert "abandoned" not in evidence.read_run(run)
    assert (run / "real-after.tsv.gz").is_file()
    assert lock.owner() is None


@pytest.mark.parametrize("stale", ["{not json", '{"run": "/gone/run"}'])
def test_up_removes_an_unusable_owner_and_notes_it_in_the_new_run(tmp_path, desktop, monkeypatch, stale):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    lock.owner_path().write_text(stale, encoding="utf-8")
    run = harness.up(cfg, "6.1.7", "")
    assert (lock.owner() or {})["run"] == str(run)
    assert re.match(
        r"removed (an unreadable owner\.json|the owner\.json of /gone/run)", evidence.read_run(run)["staleOwner"]
    )


def test_down_refuses_while_a_starting_run_holds_the_lock_without_an_owner(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    fake_process(desktop.proc, 6, DISPLAY=":9")
    desktop.fds.append(lock.acquire())
    monkeypatch.setattr(bitwig, "quit_bitwig", lambda process, log: pytest.fail("quit a starting run's Bitwig"))
    with pytest.raises(SystemExit, match="has not written its owner yet"):
        harness.down(cfg)


def test_down_without_a_run_quits_only_bitwig_on_the_test_display(tmp_path, desktop, monkeypatch):
    cfg = prepared(tmp_path, desktop, monkeypatch)
    fake_process(desktop.proc, 5, DISPLAY=":0")
    fake_process(desktop.proc, 6, DISPLAY=":9")
    quit_calls: list[int] = []

    def quit_bitwig(process, log):
        quit_calls.append(process.pid)
        return "clean"

    monkeypatch.setattr(bitwig, "quit_bitwig", quit_bitwig)
    harness.down(cfg)
    assert quit_calls == [6]


def test_entry_point_dispatches_commands(tmp_path, desktop, monkeypatch, capsys):
    prepared(tmp_path, desktop, monkeypatch)
    monkeypatch.setenv(
        "BWA_NATIVE_CONFIG", str(write_config(tmp_path / "c.toml", tmp_path / "state", tmp_path / "root"))
    )
    monkeypatch.setattr(doctor, "checks", lambda cfg: [(True, "tool bwrap"), (False, "tool magick")])
    capsys.readouterr()
    assert entry.main(["doctor"]) == 1
    assert capsys.readouterr().out == "ok    tool bwrap\nFAIL  tool magick\n"
    assert entry.main(["status"]) == 0
    with pytest.raises(SystemExit, match="no harness run"):
        entry.main(["cli", "status"])
    with pytest.raises(SystemExit, match="no harness run"):
        entry.main(["shot"])
    finished_run(tmp_path / "state/runs/r")
    assert entry.main(["proof", str(tmp_path / "state/runs/r")]) == 0
    calls = []
    monkeypatch.setattr(harness, "up", lambda cfg, host, ext, wait: calls.append((host, ext, wait)))
    monkeypatch.setattr(harness, "reset", lambda cfg, host, ext, wait: calls.append((host, ext, wait)))
    for argv in (["up", "6.1.7"], ["up", "6.1.7", "", "--wait"], ["reset", "6.1.7", "x", "--wait", "90"]):
        assert entry.main(argv) == 0
    assert calls == [("6.1.7", "", 0), ("6.1.7", "", math.inf), ("6.1.7", "x", 90.0)]
    for bad in ("-1", "nan", "soon"):
        with pytest.raises(SystemExit) as refused:
            entry.main(["up", "6.1.7", "", "--wait", bad])
        assert refused.value.code == 2


def test_shot_captures_the_bitwig_window_into_the_run(tmp_path, monkeypatch, quiet):
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    lock.write_owner({"run": str(tmp_path), "port": 61174})
    monkeypatch.setenv("BWA_NATIVE_RUN", tmp_path.name)
    monkeypatch.setattr(subprocess, "run", recorder(quiet, "4194305\n"))
    cfg = config.parse({"state_root": "/s", "display": ":9", "port": 1, "fixture_seed": "/s/P", "hosts": {}}, "")
    assert harness.shot(cfg) == tmp_path / "shot-01.png"
    assert quiet[-2] == ["xdotool", "search", "--onlyvisible", "--name", bitwig.WINDOW]
    assert quiet[-1] == ["magick", "import", "-window", "4194305", str(tmp_path / "shot-01.png")]
    monkeypatch.setattr(subprocess, "run", recorder(quiet, ""))
    with pytest.raises(SystemExit, match="no screenshot of display :9"):
        harness.shot(cfg)


def test_capture_reports_a_failed_import(tmp_path, monkeypatch):
    def run(command, **kwargs):
        return completed(command, int(command[0] == "magick"), "4194305\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert harness.capture(":9", tmp_path) is None


def test_snapshots_are_gzip_text(tmp_path):
    evidence.write_snapshot(tmp_path / "s.gz", ["a\t1\t2"])
    assert gzip.decompress((tmp_path / "s.gz").read_bytes()) == b"a\t1\t2\n"


# verdicts and records

JAR = next(entry["jarSha256"] for entry in shared("host") if entry["version"] == "6.1.7")
RUN_ID = "2026-12-01-120000-6.1.7"


CLI_LOG = f"""$ bitwig-agent status  # 12:00:01 port=61174 rc=0
{STATUS}

$ bitwig-agent project key get  # 12:00:02 port=61174 rc=0
{{"key":"C","mode":"major"}}

$ bitwig-agent project key set '--key="D"'  # 12:00:03 port=61174 rc=0
{{"outcome":"applied","verification":"observer_after_write"}}

$ bitwig-agent project save  # 12:00:04 port=61174 rc=0
{{"outcome":"applied"}}

"""
"""Calls in bitwig.cli's cli.log format."""


def recordable_run(tmp_path: Path, monkeypatch, **overrides) -> Path:
    """A finished run of a clean build, with this checkout at the build's commit and records going to tmp_path."""
    fields = {
        "jarSha256": JAR,
        "expectedJarSha256": JAR,
        "extensionBuild": BUILD,
        "started": "2026-12-01T12:00:00+0100",
    }
    run = finished_run(tmp_path / "state/runs" / RUN_ID, **{**fields, **overrides})
    (run / "cli.log").write_text(CLI_LOG, encoding="utf-8")
    git = {"rev-parse": "2e1bd8c9" + "0" * 32, "status": ""}
    monkeypatch.setattr(record.build, "git_output", lambda *args: git[args[0]])
    monkeypatch.setattr(record, "RECORDS", tmp_path / "verification")
    monkeypatch.setattr(record, "PACKAGE", record.ROOT / "src/bitwig_agent")  # CI installs a wheel
    (tmp_path / "verification").mkdir()
    return run


def runs_config(tmp_path: Path) -> config.Config:
    return config.parse(
        {"state_root": str(tmp_path / "state"), "display": ":9", "port": 1, "fixture_seed": "/s/P", "hosts": {}}, ""
    )


def test_a_record_from_a_fixture_run_validates_and_holds_no_path(tmp_path, monkeypatch):
    run = recordable_run(tmp_path, monkeypatch)
    record.verdict(run, "project.save", "fail", "agent")
    record.verdict(run, "project.save", "pass", "agent")
    record.verdict(run, "project.key-signature", "pass", "tester")
    [path] = record.write_record(runs_config(tmp_path), RUN_ID)
    assert path == tmp_path / "verification" / f"{RUN_ID}.json"
    text = path.read_text(encoding="utf-8")
    written = Record.model_validate_json(text)
    assert "/" not in text
    assert str(tmp_path) not in text
    assert written.date.isoformat() == "2026-12-01"
    assert (written.host.version, written.host.jarSha256, written.host.platform) == ("6.1.7", JAR, "linux")
    assert (written.extension.commit, written.extension.build) == ("2e1bd8c9", BUILD)
    assert written.evidence == "sha256:" + sha256_of(run / "cli.log")[:16]
    hashes = contract_hashes()
    assert [(c.capability, c.result, c.judgement, c.methods) for c in written.checks] == [
        ("project.save", "pass", "agent", {"project.save": hashes["project.save"]}),
        (
            "project.key-signature",
            "pass",
            "tester",
            {name: hashes[name] for name in ("project.key.get", "project.key.set")},
        ),
    ]
    assert Verdicts([written]).passes("project.save", "6.1.7 linux")


def test_a_failing_proof_is_refused(tmp_path, monkeypatch):
    run = recordable_run(tmp_path, monkeypatch, quit="alive")
    record.verdict(run, "project.save", "pass", "agent")
    with pytest.raises(SystemExit, match=f"refusing: the proof of {RUN_ID} does not pass"):
        record.write_record(runs_config(tmp_path), RUN_ID)
    assert not list((tmp_path / "verification").iterdir())


def test_an_unknown_capability_is_refused(tmp_path, monkeypatch):
    run = recordable_run(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match=re.escape("unknown capability project.nothing (the ids are in docs/")):
        record.verdict(run, "project.nothing", "pass", "agent")
    assert not (run / record.VERDICTS).exists()


def test_a_method_name_is_refused_with_its_capabilities(tmp_path, monkeypatch):
    run = recordable_run(tmp_path, monkeypatch)
    hint = "transport.get (a method; give one of its capabilities: concepts.transport, concepts.groove)"
    with pytest.raises(SystemExit, match=re.escape(hint)):
        record.verdict(run, "transport.get", "pass", "agent")
    assert not (run / record.VERDICTS).exists()


@pytest.mark.parametrize("build", ["2e1bd8c9-dirty+0123456789ab", "unknown+0123456789ab"])
def test_a_build_of_no_clean_commit_is_refused(tmp_path, monkeypatch, build):
    run = recordable_run(tmp_path, monkeypatch, extensionBuild=build)
    with pytest.raises(SystemExit, match=f"extension build {re.escape(build)} is not of a clean commit"):
        record.verdict(run, "project.save", "pass", "agent")


@pytest.mark.parametrize("git", [{"rev-parse": "ffffffff", "status": ""}, {"rev-parse": "2e1bd8c9", "status": " M x"}])
def test_hashes_are_refused_from_a_checkout_other_than_the_build(tmp_path, monkeypatch, git):
    run = recordable_run(tmp_path, monkeypatch)
    monkeypatch.setattr(record.build, "git_output", lambda *args: git[args[0]])
    with pytest.raises(SystemExit, match="at the extension's commit 2e1bd8c9"):
        record.verdict(run, "project.save", "pass", "agent")


def test_entry_point_records_verdicts_of_the_current_run(tmp_path, desktop, monkeypatch, capsys):
    run = recordable_run(tmp_path, monkeypatch)
    monkeypatch.setenv(
        "BWA_NATIVE_CONFIG", str(write_config(tmp_path / "c.toml", tmp_path / "state", tmp_path / "root"))
    )
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    lock.write_owner({"run": str(run), "port": 61174})
    monkeypatch.setenv("BWA_NATIVE_RUN", RUN_ID)
    assert entry.main(["verdict", "project.save", "pass", "--judgement=tester"]) == 0
    assert json.loads(capsys.readouterr().out)["judgement"] == "tester"
    lock.clear_owner(run)
    assert entry.main(["record", RUN_ID]) == 0
    assert capsys.readouterr().out == f"{tmp_path / 'verification' / RUN_ID}.json\n"


@pytest.mark.parametrize("help_flag", ["-h", "--help"])
def test_a_pass_is_refused_for_a_method_the_run_never_called_successfully(tmp_path, monkeypatch, help_flag):
    run = recordable_run(tmp_path, monkeypatch)
    (run / "cli.log").write_text(
        f"$ bitwig-agent status  # 12:00:01 port=61174 rc=0\n{STATUS}\n\n"
        "$ bitwig-agent project key get  # 12:00:02 port=61174 rc=0\n{}\n\n"
        f"$ bitwig-agent project key set {help_flag}  # 12:00:03 port=61174 rc=0\nusage\n\n"
        "$ bitwig-agent project key set '--key=\"D\"'  # 12:00:04 port=61174 rc=1\n{}\n\n"
        "$ bitwig-agent project key set\n",  # output that only looks like a call
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match=re.escape("each of ['project.key.set'] in cli.log")):
        record.verdict(run, "project.key-signature", "pass", "agent")
    assert record.verdict(run, "project.key-signature", "fail", "agent").result == "fail"


def test_hashes_are_refused_from_another_checkouts_environment(tmp_path, monkeypatch):
    run = recordable_run(tmp_path, monkeypatch)
    monkeypatch.setattr(record, "PACKAGE", tmp_path / "site-packages/bitwig_agent")
    with pytest.raises(SystemExit, match="run from this checkout's environment"):
        record.verdict(run, "project.save", "pass", "agent")


# scenarios

KEY_SCENARIO = "project.key-signature/set-and-read"
READ = {"method": "project.key.get"}
WRITE = {"method": "project.key.set", "params": {"root": "G", "scale": "Major"}}


def recorded_calls() -> list[dict]:
    """The committed transcript's requests as scenario calls, each expecting the root label Bitwig answered."""
    return [
        {
            "method": exchange.request["method"],
            "params": exchange.request["params"],
            "expect": [
                {"path": "result.root.label", "op": "equals", "value": exchange.response["result"]["root"]["label"]}
            ],
        }
        for call in Replay(KEY_SCENARIO).transcript.calls
        for exchange in call.exchanges
    ]


def scenario_file(tmp_path: Path, body: dict, capability: str = "project.key-signature") -> str:
    """The scenario under tmp_path, which is the caller's directory; returns its path relative to it."""
    path = tmp_path / "scenarios" / capability / "replayed.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"format": 1, **body}), encoding="utf-8")
    return str(path.relative_to(tmp_path))


def run_replayed(tmp_path: Path, monkeypatch, body: dict) -> tuple[Path, Replay, int | str]:
    """Run a scenario through the real CLI against the committed key-signature transcript; returns the run, the
    replay and the exit code (the message of a refusal)."""
    run = recordable_run(tmp_path, monkeypatch)
    (run / "cli.log").write_text("", encoding="utf-8")
    monkeypatch.setenv("BWA_NATIVE_CONFIG", str(write_config(tmp_path / "c.toml", tmp_path / "state", tmp_path)))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("BWA_NATIVE_RUN", RUN_ID)
    monkeypatch.setenv("INIT_CWD", str(tmp_path))
    replay = Replay(KEY_SCENARIO)
    with listening(replay) as port:
        lock.write_owner({"run": str(run), "port": port})
        try:
            code: int | str = entry.main(["scenario", scenario_file(tmp_path, body)])
        except SystemExit as exc:
            code = str(exc)
    replay.check()
    return run, replay, code


def written_transcript(run: Path):
    return scenario.transcript.Transcript.model_validate_json(
        (run / "transcripts/project.key-signature/replayed.json").read_text(encoding="utf-8")
    )


def test_a_scenario_records_every_exchange_and_gives_a_readback_verdict_the_record_commits(
    tmp_path, monkeypatch, capsys
):
    calls = recorded_calls()
    body = {"setup": calls[:1], "steps": [*calls[1:-1], {**calls[-1], "capture": {"m": "result"}}]}
    run, replay, code = run_replayed(tmp_path, monkeypatch, body)
    assert code == 0
    written = written_transcript(run)
    assert [(c.phase, c.argv[:3], c.rc) for c in written.calls] == [
        ("setup" if i == 0 else "step", call["method"].split("."), 0) for i, call in enumerate(calls)
    ]
    recorded = [(e.request, e.response) for c in replay.transcript.calls for e in c.exchanges]
    assert [(e.request, e.response) for c in written.calls for e in c.exchanges] == recorded
    assert (written.provenance, written.run, written.host.version, written.extension.build) == (
        "native",
        RUN_ID,
        "6.1.7",
        BUILD,
    )
    assert str(tmp_path) not in (run / "transcripts/project.key-signature/replayed.json").read_text(encoding="utf-8")
    verdict = json.loads((run / record.VERDICTS).read_text(encoding="utf-8"))
    assert (verdict["capability"], verdict["result"], verdict["judgement"]) == (
        "project.key-signature",
        "pass",
        "readback",
    )
    lock.clear_owner(run)
    capsys.readouterr()
    assert entry.main(["record", RUN_ID]) == 0
    committed = tmp_path / "verification/transcripts/project.key-signature/replayed.json"
    assert capsys.readouterr().out.splitlines() == [f"{tmp_path / 'verification' / RUN_ID}.json", str(committed)]
    assert committed.read_bytes() == (run / "transcripts/project.key-signature/replayed.json").read_bytes()


def test_a_failed_step_is_a_fail_verdict_and_stops_the_scenario(tmp_path, monkeypatch, capsys):
    first, *rest = recorded_calls()
    answered = first["expect"][0]["value"]
    wrong = {**first, "expect": [{"path": "result.root.label", "op": "equals", "value": f"not {answered}"}]}
    run, _, code = run_replayed(tmp_path, monkeypatch, {"steps": [wrong, *rest]})
    assert code == 1
    assert len(written_transcript(run).calls) == 1
    assert json.loads((run / record.VERDICTS).read_text(encoding="utf-8"))["result"] == "fail"
    assert f'result.root.label equals "not {answered}": got "{answered}"' in capsys.readouterr().out


def test_a_failed_setup_gives_no_verdict(tmp_path, monkeypatch):
    missing = {**READ, "expect": [], "capture": {"x": "result.nothing"}}
    run, _, code = run_replayed(tmp_path, monkeypatch, {"setup": [missing], "steps": [WRITE]})
    assert str(code).startswith("setup failed, no verdict:\nproject key get: capture x: nothing at result.nothing")
    assert not (run / record.VERDICTS).exists()
    assert [c.phase for c in written_transcript(run).calls] == ["setup"]


@pytest.mark.parametrize(
    ("capability", "body", "message"),
    [
        ("project.nothing", {"steps": [READ]}, "unknown capability project.nothing"),
        ("project.key-signature", {"steps": [{"method": "no.such"}]}, "unknown method no.such"),
        ("project.key-signature", {"steps": [{"method": "grid.catalog"}]}, "unknown method grid.catalog"),
        ("project.key-signature", {"steps": [{**WRITE, "rc": 3}]}, "rc 3 is an unknown outcome"),
        (
            "project.key-signature",
            {"steps": [{**WRITE, "params": {"root": "${鼓}"}}]},
            "project.key.set uses ['鼓'] before a call captures them",
        ),
        ("project.key-signature", {"steps": [READ]}, "never calls ['project.key.set']"),
        (
            "project.key-signature",
            {"steps": [{**READ, "expect": [{"path": "result.root.value", "op": "near", "value": "7"}]}]},
            "near on result.root.value needs a number as value",
        ),
        (
            "project.key-signature",
            {"steps": [{**WRITE, "params": {"root": "${root}"}}, {**READ, "capture": {"root": "result.root"}}]},
            "project.key.set uses ['root'] before a call captures them",
        ),
    ],
)
def test_a_scenario_that_cannot_pass_is_refused_before_any_call(tmp_path, capability, body, message):
    with pytest.raises(SystemExit, match=re.escape(message)):
        scenario.load(tmp_path / scenario_file(tmp_path, body, capability))


def test_committed_scenarios_load():
    found = sorted((record.ROOT / "scripts/native/scenarios").rglob("*.json"))
    assert found
    for path in found:
        scenario.load(path)


@pytest.mark.parametrize(
    ("expect", "value", "held"),
    [
        ({"op": "near", "value": 120, "tolerance": 0.01}, 120.005, True),
        ({"op": "near", "value": 120, "tolerance": 0.01}, 120.5, False),
        ({"op": "near", "value": 1}, True, False),
        ({"op": "present"}, None, True),
        ({"op": "absent"}, scenario.MISSING, True),
        ({"op": "equals", "value": [1]}, [1], True),
        ({"op": "equals", "value": True}, 1, False),
        ({"op": "equals", "value": 0}, False, False),
        ({"op": "equals", "value": {"a": [1, {"b": False}]}}, {"a": [1, {"b": 0.0}]}, False),
        ({"op": "equals", "value": {"a": [1], "b": True}}, {"b": True, "a": [1.0]}, True),
        ({"op": "equals", "value": [True]}, [True, 1], False),
        ({"op": "equals", "value": None}, scenario.MISSING, False),
    ],
)
def test_expectations(expect, value, held):
    assert scenario.holds(scenario.Expect(path="x", **expect), value) is held


def test_paths_index_lists_and_variables_keep_their_type():
    document = {"result": {"tracks": [{"ref": {"kind": "track", "index": 0}}]}}
    assert scenario.field(document, "result.tracks.0.ref.index") == 0
    assert scenario.field(document, "result.tracks.1") is scenario.MISSING
    ref = scenario.field(document, "result.tracks.0.ref")
    assert scenario.substitute({"target": "${t}", "list": ["${t}", "x${t}"]}, {"t": ref}) == {
        "target": ref,
        "list": [ref, "x${t}"],
    }


def test_embedded_and_key_forms_are_not_variables():
    params = {"${k}": "x${a}", "list": ["${b}", {"n": "${鼓}"}]}
    assert list(scenario.variables(params)) == ["b", "鼓"]


@pytest.mark.parametrize("phase", ["setup", "steps"])
def test_an_unknown_outcome_stops_the_scenario_without_a_retry(tmp_path, monkeypatch, capsys, phase):
    sent: list[list[str]] = []

    def fake(args, port, run=None):
        sent.append(args)
        code = 3 if len(sent) == 1 else 0
        return subprocess.CompletedProcess(args, code, json.dumps({"outcome": "unknown"} if code else {}), "")

    monkeypatch.setattr(scenario.bitwig, "cli", fake)
    body = {"setup": [WRITE], "steps": [WRITE, READ]} if phase == "setup" else {"steps": [WRITE, WRITE, READ]}
    run, _, code = run_replayed(tmp_path, monkeypatch, body)
    assert code == 1
    assert len(sent) == 1
    assert [c.rc for c in written_transcript(run).calls] == [3]
    assert json.loads((run / record.VERDICTS).read_text(encoding="utf-8"))["result"] == "fail"
    assert "outcome unknown, stopped without retrying" in capsys.readouterr().out


def test_the_verification_example_loads(tmp_path):
    text = (record.ROOT / "VERIFICATION.md").read_text(encoding="utf-8")
    block = re.search(r"```json\n(\{\n  \"format\": 1.*?\n\})\n```", text, re.S)
    assert block
    scenario.load(tmp_path / scenario_file(tmp_path, json.loads(block.group(1))))
