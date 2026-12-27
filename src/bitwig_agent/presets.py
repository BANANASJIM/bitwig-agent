"""Offline preset search over the user's Bitwig library and installed packages.

Reads file names, folders and, where a .bwpreset header is plain, its meta block. Package presets are
encrypted, so for them only the path (creator, package, folders, name) is known. Nothing here talks to
the host: each hit's `insert` goes into devices.insert unchanged.
"""

from __future__ import annotations

import os
import re
import struct
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bitwig_agent.protocol.base import Verification

DEVICE_TYPES = {"note_to_audio": "instrument", "audio_to_audio": "audio-effect", "note_to_note": "note-effect"}
HEADER_BYTES = 65536
PROBE_BYTES = 128
COMMENT_CHARS = 200
_KEY_RE = re.compile(rb"[A-Za-z0-9_]{1,64}")
_NON_ALNUM = re.compile(r"[\W_]+")
_INT, _STRING, _BLOB, _STRING_LIST = 0x03, 0x08, 0x0D, 0x19


CREATOR_AND_PACKAGE_PARTS = 2


def default_roots() -> list[tuple[str, Path]]:
    """(source, root) pairs: BITWIG_PRESET_ROOTS (os.pathsep list) replaces the defaults."""
    if os.environ.get("BITWIG_PRESET_ROOTS"):
        roots = []
        for r in os.environ["BITWIG_PRESET_ROOTS"].split(os.pathsep):
            if r:
                resolved = Path(r).resolve()
                roots.append(("package" if "installed-packages" in resolved.parts else "user", resolved))
        return roots
    home = Path.home()
    user = [home / "Bitwig Studio" / "Library", home / "Documents" / "Bitwig Studio" / "Library"]
    packages = [
        home / ".BitwigStudio" / "installed-packages",
        home / "Library" / "Application Support" / "Bitwig" / "Bitwig Studio" / "installed-packages",
    ]
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA"):
        packages.append(Path(os.environ["LOCALAPPDATA"]) / "Bitwig Studio" / "installed-packages")
    return [("user", p) for p in user] + [("package", p) for p in packages]


def _take(data: bytes, pos: int) -> tuple[bytes, int]:
    """One length-prefixed run of bytes and the position after it; IndexError when it overruns the header."""
    (n,) = struct.unpack_from(">I", data, pos)
    end = pos + 4 + n
    if end > len(data):
        raise IndexError(end)
    return data[pos + 4 : end], end


def read_meta(data: bytes) -> dict[str, Any] | None:
    """Parse the plain `meta` block of a .bwpreset header; None for encrypted or unrecognized files.

    A header that ends or overruns early keeps the fields parsed before the break.
    """
    if not data.startswith(b"BtWg"):
        return None
    at = data.find(b"meta", 0, PROBE_BYTES)
    if at < 0:
        return None
    pos = at + 4
    meta: dict[str, Any] = {}
    try:
        while pos + 8 <= len(data):
            marker, klen = struct.unpack_from(">II", data, pos)
            key = data[pos + 8 : pos + 8 + klen]
            if marker != 1 or not _KEY_RE.fullmatch(key):
                break
            kind = data[pos + 8 + klen]
            pos += 9 + klen
            if kind == _INT:
                pos += 4
            elif kind == _STRING:
                value, pos = _take(data, pos)
                meta[key.decode()] = value.decode("utf-8", "replace")
            elif kind == _BLOB:
                _, pos = _take(data, pos)
            elif kind == _STRING_LIST:
                (count,) = struct.unpack_from(">I", data, pos)
                pos += 4
                items = []
                for _ in range(count):
                    item, pos = _take(data, pos)
                    items.append(item.decode("utf-8", "replace"))
                meta[key.decode()] = items
            else:
                break
    except (struct.error, IndexError):
        pass
    return meta or None


def _entry(source: str, path: Path, parts: tuple[str, ...]) -> dict[str, Any]:
    name = path.stem
    entry: dict[str, Any] = {"name": name, "path": str(path), "source": source}
    if source == "package":
        entry["creator"] = parts[0] if len(parts) > 1 else None
        entry["package"] = parts[1] if len(parts) > CREATOR_AND_PACKAGE_PARTS else None
        entry["folders"] = list(parts[2:-1])
    else:
        entry["folders"] = list(parts[:-1])
    entry["metadataReadable"] = False
    try:
        with open(path, "rb") as handle:
            head = handle.read(PROBE_BYTES)
            meta = read_meta(head + handle.read(HEADER_BYTES - len(head))) if b"meta" in head else None
    except OSError:
        meta = None
    if meta:
        entry["metadataReadable"] = True
        text = {k: v for k, v in meta.items() if isinstance(v, str) and v}
        if "device_name" in text:
            entry["device"] = text["device_name"]
        if "device_type" in text:
            entry["deviceType"] = DEVICE_TYPES.get(text["device_type"], text["device_type"])
        if "preset_category" in text:
            entry["category"] = text["preset_category"]
        if "device_category" in text:
            entry["deviceCategory"] = text["device_category"]
        if "creator" in text:
            entry["creator"] = text["creator"]
        if "comment" in text:
            entry["comment"] = text["comment"][:COMMENT_CHARS]
        tags = meta.get("tags")
        tags = tags.split() if isinstance(tags, str) else [t for t in tags or [] if t] if isinstance(tags, list) else []
        if tags:
            entry["tags"] = tags
    entry["insert"] = {"kind": "file", "path": str(path)}
    return entry


def scan(roots: list[tuple[str, Path]]) -> tuple[list[dict[str, Any]], list[str]]:
    entries, searched = [], []
    for source, candidate in roots:
        if not candidate.is_dir():
            continue
        root = candidate.resolve()
        searched.append(str(root))
        # installed-packages holds one folder per Bitwig version, then creator/package/...
        bases = (
            [d for d in sorted(root.iterdir()) if d.is_dir() and not d.name.startswith(".")]
            if source == "package" and root.name == "installed-packages"
            else [root]
        )
        for base in bases:
            for folder, dirs, files in os.walk(base):
                dirs.sort()
                for file in sorted(files):
                    if file.lower().endswith(".bwpreset"):
                        path = Path(folder, file)
                        entries.append(_entry(source, path, path.relative_to(base).parts))
    return entries, searched


def _fold(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _norm(text: str) -> str:
    return _NON_ALNUM.sub("", _fold(text))


def _haystack(entry: dict[str, Any]) -> tuple[str, str]:
    near = " ".join([entry["name"], *entry.get("folders", [])])
    far = " ".join(
        [
            *(
                str(entry.get(k) or "")
                for k in ("package", "creator", "device", "category", "deviceCategory", "comment")
            ),
            *entry.get("tags", []),
        ]
    )
    return _norm(near), _norm(far)


def _device_norm(text: str) -> str:
    return " ".join(_fold(text).split())


def _matches_device(entry: dict[str, Any], device: str) -> bool:
    if entry.get("device"):
        return _device_norm(str(entry["device"])) == device
    return any(_device_norm(folder) == device for folder in entry.get("folders", ()))


def _contains(value: Any, needle: str) -> bool:
    return needle in _norm(" ".join(value) if isinstance(value, list) else str(value or ""))


def _parse_tags(raw: Any) -> list[str]:
    if not raw:
        return []
    parts = [raw] if isinstance(raw, str) else raw
    return [_fold(word) for part in parts for word in str(part).split() if word]


def _matches_tags(entry: dict[str, Any], wanted: list[str]) -> bool:
    present = {_fold(tag) for tag in entry.get("tags", ())}
    return all(tag in present for tag in wanted)


@dataclass(frozen=True)
class _Query:
    words: list[str]
    device: str | None
    category: str | None
    tags: list[str]
    kind: str | None


def _score_entry(entry: dict[str, Any], q: _Query) -> tuple[int, bool, str, str, dict[str, Any]] | None:
    if q.kind and entry.get("deviceType") != q.kind:
        return None
    if q.device and not _matches_device(entry, q.device):
        return None
    if q.category and not any(
        _contains(entry.get(k), q.category) for k in ("category", "deviceCategory", "folders", "package")
    ):
        return None
    if q.tags and not _matches_tags(entry, q.tags):
        return None
    near, far = _haystack(entry)
    if any(w not in near and w not in far for w in q.words):
        return None
    name = _norm(entry["name"])
    score = sum(2 if w in near else 1 for w in q.words) + (5 if q.words and name == "".join(q.words) else 0)
    return (-score, entry["source"] != "user", _fold(entry["name"]), entry["path"], entry)


def search(args: dict[str, Any], roots: list[tuple[str, Path]] | None = None) -> dict[str, Any]:
    entries, searched = scan(roots if roots is not None else default_roots())
    raw_query = args.get("query")
    raw_device = args.get("deviceName")
    raw_category = args.get("category")
    q = _Query(
        words=[norm for w in (raw_query or "").split() if (norm := _norm(w))],
        device=_device_norm(raw_device) if raw_device else None,
        category=_norm(raw_category) if raw_category else None,
        tags=_parse_tags(args.get("tags")),
        kind=args.get("deviceType"),
    )
    unmatchable = bool(
        (raw_query and not q.words) or (raw_device and not q.device) or (raw_category and not q.category)
    )
    hits = [] if unmatchable else [hit for entry in entries if (hit := _score_entry(entry, q)) is not None]
    hits.sort(key=lambda h: h[:4])
    offset, limit = args.get("offset", 0), args.get("limit", 25)
    page = [h[4] for h in hits[offset : offset + limit]]
    complete = offset + len(page) >= len(hits)
    window: dict[str, Any] = {"offset": offset, "limit": limit, "total": len(hits), "complete": complete}
    if not complete:
        window["nextOffset"] = offset + len(page)
    return {
        "scope": "offline_preset_files",
        "verification": Verification.FILE_READBACK,
        "roots": searched,
        "scanned": {
            "presets": len(entries),
            "metadataReadable": sum(e["metadataReadable"] for e in entries),
            "note": "Package presets are encrypted: only path, package, creator and folders are known for them.",
        },
        "window": window,
        "presets": page,
    }
