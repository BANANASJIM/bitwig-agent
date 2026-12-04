"""The release assets: their SHA-256 manifest and the versions their metadata carries."""

import hashlib
import tarfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

from . import ReleaseError

SUMS = "SHA256SUMS"
EXTENSION = "BitwigAgent.bwextension"
PROPERTIES = "bitwig-agent-build.properties"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def names(version: str) -> tuple[str, str, str]:
    """Wheel, sdist and extension asset names; SHA256SUMS names exactly these."""
    return f"bitwig_agent-{version}-py3-none-any.whl", f"bitwig_agent-{version}.tar.gz", EXTENSION


def write_sums(directory: Path, assets: list[str]) -> dict[str, str]:
    """Write SHA256SUMS (`<digest>  <bare name>`, the sha256sum format) for the assets in `directory`."""
    digests = {name: sha256(directory / name) for name in assets}
    (directory / SUMS).write_text("".join(f"{digest}  {name}\n" for name, digest in digests.items()), encoding="utf-8")
    return digests


def _metadata_version(data: bytes, source: str) -> str:
    metadata = BytesParser().parsebytes(data)
    if metadata.get_all("Name") != ["bitwig-agent"] or len(metadata.get_all("Version") or []) != 1:
        raise ReleaseError(f"{source} is not one bitwig-agent distribution")
    return str(metadata["Version"])


def wheel_version(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        (entry,) = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
        return _metadata_version(archive.read(entry), path.name)


def sdist_version(path: Path) -> str:
    """The sdist's PKG-INFO version; the sdist must not contain packaging/, so recipe commits leave it unchanged."""
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getnames()
        (top,) = {name.split("/", 1)[0] for name in members}
        if any(name.startswith(f"{top}/packaging/") for name in members):
            raise ReleaseError(f"{path.name} contains packaging/: its checksum would depend on the recipe")
        stream = archive.extractfile(f"{top}/PKG-INFO")
        if stream is None:
            raise ReleaseError(f"{path.name} has no regular PKG-INFO")
        return _metadata_version(stream.read(), path.name)


def extension_properties(path: Path) -> dict[str, str]:
    """The extension's build properties: `version` and `build` (`<git short SHA>[-dirty]+<classes digest>`)."""
    with zipfile.ZipFile(path) as archive:
        text = archive.read(PROPERTIES).decode("utf-8")
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)
