"""The harness configuration: machine paths from a git-ignored TOML file outside the code."""

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
LOCAL = ROOT / "native-hosts.local.toml"


@dataclass(frozen=True)
class Host:
    name: str
    root: Path
    prefs_seed: Path


@dataclass(frozen=True)
class Config:
    state_root: Path
    display: str
    port: int
    fixture_seed: Path
    hosts: dict[str, Host]
    vulkan_icd: Path | None = None

    def host(self, name: str) -> Host:
        if name not in self.hosts:
            raise SystemExit(f"Unknown host {name!r}; configured: {', '.join(self.hosts)}")
        return self.hosts[name]

    def iso(self, host: Host) -> Path:
        return self.state_root / "iso" / host.name

    @property
    def fixture(self) -> Path:
        return self.state_root / "fixtures" / self.fixture_seed.name

    @property
    def runs(self) -> Path:
        return self.state_root / "runs"


def _path(value: str) -> Path:
    return Path(value).expanduser()


LOCAL_HOSTS = ("", "localhost", "unix", "127.0.0.1")


def local_display(display: str) -> str:
    """The display number in `:N` form when the display is on this machine (`localhost:0.0` is `:0`)."""
    host, _, number = display.rpartition(":")
    return f"{'' if host in LOCAL_HOSTS else host}:{number.partition('.')[0]}"


def parse(data: dict[str, Any], caller_display: str) -> Config:
    """The configuration; refuses a test display that is :0 or the caller's own display."""
    display = data["display"]
    if local_display(display) in {":0", local_display(caller_display)}:
        raise SystemExit(f"refusing display {display}: the test instance needs its own display, not :0 or yours")
    icd = _path(data["vulkan_icd"]) if "vulkan_icd" in data else None
    if icd is not None and not icd.is_file():
        raise SystemExit(f"vulkan_icd {icd} is not a file: point it at a Vulkan ICD manifest such as nvidia_icd.json")
    return Config(
        state_root=_path(data["state_root"]),
        display=display,
        port=int(data["port"]),
        fixture_seed=_path(data["fixture_seed"]),
        hosts={
            name: Host(name, _path(host["root"]), _path(host["prefs_seed"])) for name, host in data["hosts"].items()
        },
        vulkan_icd=icd,
    )


def user_config() -> Path:
    """The per-user location every checkout and worktree finds: $XDG_CONFIG_HOME/bitwig-agent/native-hosts.toml."""
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "bitwig-agent/native-hosts.toml"


def config_path() -> Path:
    """BWA_NATIVE_CONFIG, else native-hosts.local.toml of this checkout, else the per-user file."""
    if os.environ.get("BWA_NATIVE_CONFIG"):
        return _path(os.environ["BWA_NATIVE_CONFIG"])
    return LOCAL if LOCAL.is_file() else user_config()


def load() -> Config:
    path = config_path()
    if not path.is_file():
        raise SystemExit(
            f"No harness config at {path}: copy native-hosts.example.toml to {user_config()} (every checkout) "
            f"or {LOCAL} (this checkout) and edit it, or point BWA_NATIVE_CONFIG at your copy"
        )
    with path.open("rb") as handle:
        return parse(tomllib.load(handle), os.environ.get("DISPLAY", ""))
