"""Read and update the AUR recipe (packaging/aur/PKGBUILD and its .SRCINFO) without Arch tools.

A release changes only the version, pkgrel and source checksums; the field edits below keep .SRCINFO what
`makepkg --printsrcinfo` prints for the edited PKGBUILD, and the release-tag workflow diffs it against makepkg.
"""

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import ReleaseError

DIRECTORY = Path("packaging/aur")
CHECKSUMS = re.compile(r"^sha256sums=\((?P<values>[^)]*)\)", re.MULTILINE)
SRCINFO_LINE = re.compile(r"^(?P<indent>\s*)(?P<key>\w+) = (?P<value>.*)$")


def _version_pattern(version: str) -> re.Pattern[str]:
    """The version as a whole dotted number: 0.6.0 matches in "-0.6.0.tar.gz" but not in "10.6.0" or "0.6.0.1"."""
    return re.compile(rf"(?<!\d)(?<!\d\.){re.escape(version)}(?!\.?\d)")


@dataclass(frozen=True)
class Recipe:
    pkgbuild: str
    srcinfo: str

    @classmethod
    def read(cls, root: Path) -> "Recipe":
        directory = root / DIRECTORY
        return cls(
            (directory / "PKGBUILD").read_text(encoding="utf-8"), (directory / ".SRCINFO").read_text(encoding="utf-8")
        )

    def write(self, root: Path) -> None:
        directory = root / DIRECTORY
        (directory / "PKGBUILD").write_text(self.pkgbuild, encoding="utf-8")
        (directory / ".SRCINFO").write_text(self.srcinfo, encoding="utf-8")

    def fields(self, key: str) -> list[str]:
        """Every value of a .SRCINFO key, in order."""
        lines = (SRCINFO_LINE.match(line) for line in self.srcinfo.splitlines())
        return [line["value"] for line in lines if line and line["key"] == key]

    @property
    def version(self) -> str:
        """The pkgver PKGBUILD and .SRCINFO agree on."""
        match = re.search(r"^pkgver=(\S+)$", self.pkgbuild, re.MULTILINE)
        if match is None or self.fields("pkgver") != [match[1]]:
            raise ReleaseError("PKGBUILD and .SRCINFO disagree on pkgver")
        return match[1]

    @property
    def checksums(self) -> list[str]:
        """The sha256sums PKGBUILD and .SRCINFO agree on, in source order."""
        match = CHECKSUMS.search(self.pkgbuild)
        values = re.findall(r"'([0-9a-f]{64})'", match["values"]) if match else []
        if values != self.fields("sha256sums") or len(values) != len(self.assets):
            raise ReleaseError("PKGBUILD and .SRCINFO disagree on sha256sums, or not one per source")
        return values

    @property
    def assets(self) -> list[str]:
        """The release asset name each source downloads (the URL's last segment), in source order."""
        tag = f"v{self.version}"
        assets = []
        for source in self.fields("source"):
            url = source.rpartition("::")[2]
            directory, _, asset = urlsplit(url).path.rpartition("/")
            if not directory.endswith(f"/releases/download/{tag}") or not asset:
                raise ReleaseError(f"AUR source must download a release asset from tag {tag}: {url}")
            assets.append(asset)
        return assets

    def digests(self) -> dict[str, str]:
        return dict(zip(self.assets, self.checksums, strict=True))

    def with_version(self, version: str) -> "Recipe":
        """Set pkgver (and pkgrel 1); the version-named sources and noextract entries follow."""
        old = _version_pattern(self.version)
        pkgbuild = re.sub(r"^pkgver=.*$", f"pkgver={version}", self.pkgbuild, count=1, flags=re.MULTILINE)
        pkgbuild = re.sub(r"^pkgrel=.*$", "pkgrel=1", pkgbuild, count=1, flags=re.MULTILINE)

        def field(line: str) -> str:
            match = SRCINFO_LINE.match(line)
            if match is None:
                return line
            key, value = match["key"], match["value"]
            if key == "pkgver":
                value = version
            elif key == "pkgrel":
                value = "1"
            elif key in {"source", "noextract"}:
                value = old.sub(version, value)
            return f"{match['indent']}{key} = {value}"

        return Recipe(pkgbuild, "\n".join(map(field, self.srcinfo.splitlines())) + "\n")

    def with_checksums(self, digests: dict[str, str]) -> "Recipe":
        """Set each source's sha256sum to the digest of the asset it downloads (what updpkgsums writes)."""
        missing = [asset for asset in self.assets if asset not in digests]
        if missing:
            raise ReleaseError(f"No built asset for the recipe sources {missing}")
        values = [digests[asset] for asset in self.assets]
        indent = "\n" + " " * len("sha256sums=(")
        pkgbuild = CHECKSUMS.sub(
            "sha256sums=(" + indent.join(f"'{value}'" for value in values) + ")", self.pkgbuild, count=1
        )
        remaining = iter(values)

        def field(line: str) -> str:
            match = SRCINFO_LINE.match(line)
            if match is None or match["key"] != "sha256sums":
                return line
            return f"{match['indent']}sha256sums = {next(remaining)}"

        return Recipe(pkgbuild, "\n".join(map(field, self.srcinfo.splitlines())) + "\n")
