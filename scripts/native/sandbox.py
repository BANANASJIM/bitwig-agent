"""The bwrap sandbox of one host: its mount table, the launch command and environment, and the mount proof.

Java takes `user.home` from passwd, not $HOME, so the isolated directories are bound over the real
paths instead of changing HOME. Audio guard: hiding audio-host-api-plugins leaves Bitwig only JACK
(served by pipewire-jack), and PIPEWIRE_PROPS makes pipewire-jack drop every connect request Bitwig
makes (self/other connect modes) and keeps the session manager from linking it (node.autoconnect).
node.force-quantum fixes the buffer size of the graph Bitwig runs in, so a desktop stream that asks for another latency
cannot change it under Bitwig's audio thread, which dies on any buffer size change.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

INSTALL = Path("/opt/bitwig-studio")
SESSION_ENV = (
    "HOME",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LANGUAGE",
    "XAUTHORITY",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)
VULKAN_ICD_ENV = ("VK_DRIVER_FILES", "VK_ICD_FILENAMES")
SYSTEM_PATH = "/usr/local/bin:/usr/bin:/bin"
QUANTUM = 1024
PIPEWIRE_PROPS = (
    "{ jack.self-connect-mode=ignore-all jack.other-connect-mode=ignore node.autoconnect=false "
    f"node.force-quantum={QUANTUM} }}"
)
USER_DIRS = ("Projects", "Library")  # Bitwig's projects folder and user library inside ~/Bitwig Studio
CONFIG = ".BitwigStudio"
ISO_CONFIG = "BitwigStudio"
PACKAGES = "installed-packages"


@dataclass(frozen=True)
class Mount:
    kind: str  # bwrap option without dashes: bind, ro-bind or tmpfs
    target: Path
    source: Path | None = None
    snapshot: bool = False  # a real directory the run must leave unchanged


def mounts(root: Path, iso: Path, home: Path, tmp: Path) -> list[Mount]:
    config = home / CONFIG
    table = [] if root == INSTALL else [Mount("bind", INSTALL, root)]
    return [
        *table,
        Mount("tmpfs", INSTALL / "lib/audio-host-api-plugins"),
        Mount("bind", config, iso / ISO_CONFIG, snapshot=True),
        Mount("ro-bind", config / PACKAGES, config / PACKAGES),
        Mount("bind", home / "Bitwig Studio", iso / "BWS", snapshot=True),
        Mount("bind", home / ".cache", iso / "cache"),  # every desktop application writes here: no snapshot
        Mount("bind", home / ".java", iso / "java", snapshot=True),
        Mount("bind", tmp, iso / "tmp", snapshot=True),
    ]


def refuse_real_user_dirs(bws: Path) -> None:
    """Refuse an isolated home whose user-dir entry is still a real directory (made before #202)."""
    legacy = [bws / name for name in USER_DIRS if (bws / name).exists() and not (bws / name).is_symlink()]
    if legacy:
        raise SystemExit(f"refusing: {legacy} are real directories; move them aside once (see VERIFICATION.md)")


def link_user_dirs(bws: Path, user: Path) -> None:
    """Make bws/<name> (~/Bitwig Studio/<name> in the sandbox) a symlink to a new, empty user/<name> of the run.

    A bind mount would give the folder a second name; through the symlink a path under user names the same file inside
    the sandbox and for the CLI outside it, and Bitwig's projects-folder check (ProjectSaveAsPlan.real) resolves it.
    """
    user = user.resolve()
    for name in USER_DIRS:
        (user / name).mkdir(parents=True)
        (bws / name).unlink(missing_ok=True)
        (bws / name).symlink_to(user / name)


def client_environment(user: Path, iso: Path, home: Path) -> dict[str, str]:
    """The CLI's file roots outside the sandbox, the folders Bitwig uses inside it: the run's user library and the
    read-only bound installed packages for presets.search, the isolated log for diagnostics.get."""
    roots = [user / "Library", home / CONFIG / PACKAGES]
    return {
        "BITWIG_PRESET_ROOTS": os.pathsep.join(str(r) for r in roots),
        "BITWIG_LOG_PATH": str(iso / ISO_CONFIG / "log/BitwigStudio.log"),
    }


def iso_dirs(table: list[Mount], iso: Path) -> list[Path]:
    return [m.source for m in table if m.source is not None and m.source.is_relative_to(iso)]


def argv(table: list[Mount], project: Path) -> list[str]:
    args = ["bwrap", "--dev-bind", "/", "/"]
    for m in table:
        args += [f"--{m.kind}", *([str(m.source)] if m.source else []), str(m.target)]
    return [*args, str(INSTALL / "bitwig-studio"), str(project)]


def environment(base: Mapping[str, str], display: str, port: int, vulkan_icd: Path | None = None) -> dict[str, str]:
    """A desktop session's environment from an allowlist: the caller's (pixi-activated) variables never reach Bitwig."""
    kept = {k: v for k, v in base.items() if k in SESSION_ENV or k.startswith("LC_")}
    icd = {name: str(vulkan_icd) for name in VULKAN_ICD_ENV} if vulkan_icd else {}
    return {
        **kept,
        **icd,
        "PATH": SYSTEM_PATH,
        "DISPLAY": display,
        "PIPEWIRE_PROPS": PIPEWIRE_PROPS,
        "BITWIG_AGENT_PORT": str(port),
    }


def mount_points(mountinfo: str) -> set[str]:
    """Mount points from /proc/<pid>/mountinfo (fifth field, octal escapes such as \\040 decoded)."""
    return {
        re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), line.split()[4]) for line in mountinfo.splitlines() if line
    }


def missing_mounts(mountinfo: str, targets: list[str]) -> list[str]:
    present = mount_points(mountinfo)
    return [t for t in targets if t not in present]
