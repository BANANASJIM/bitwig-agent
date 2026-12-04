"""The Keep a Changelog 1.1.0 edits of a release: date the Unreleased section and move the comparison links."""

import re

from . import ReleaseError

UNRELEASED = "## [Unreleased]\n"
NEXT = re.compile(r"^(## \[|\[[^\]]+\]: )", re.MULTILINE)  # the next version heading or the link definitions
COMPARE = re.compile(r"^\[Unreleased\]: (?P<repo>\S+)/compare/v(?P<previous>\S+)\.\.\.HEAD$", re.MULTILINE)


def _body(text: str, heading: str) -> tuple[int, int]:
    """Start and end offsets of the section below `heading`, up to the next version heading or the links."""
    start = text.find(heading)
    if start < 0:
        raise ReleaseError(f"CHANGELOG.md has no {heading.strip()!r} heading")
    start += len(heading)
    end = NEXT.search(text, start)
    return start, end.start() if end else len(text)


def released(text: str, version: str, date: str) -> str:
    """Rename the Unreleased section to `## [version] - date` under a new empty Unreleased, and relink both."""
    start, end = _body(text, UNRELEASED)
    if not text[start:end].strip():
        raise ReleaseError("CHANGELOG.md Unreleased section is empty: nothing to release")
    link = COMPARE.search(text)
    if link is None:
        raise ReleaseError("CHANGELOG.md has no [Unreleased]: <repo>/compare/v<previous>...HEAD link")
    repo = link["repo"]
    links = f"[Unreleased]: {repo}/compare/v{version}...HEAD\n[{version}]: {repo}/releases/tag/v{version}"
    text = text[: link.start()] + links + text[link.end() :]
    return text.replace(UNRELEASED, f"{UNRELEASED}\n## [{version}] - {date}\n", 1)


def section(text: str, version: str) -> str:
    """The body of the `## [version]` section, the source of the release notes."""
    match = re.search(rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}\n", text, re.MULTILINE)
    if match is None:
        raise ReleaseError(f"CHANGELOG.md has no dated [{version}] section")
    start, end = _body(text, match[0])
    return text[start:end].strip()
