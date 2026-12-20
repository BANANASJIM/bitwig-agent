"""Build the public documentation from an explicit list of Git blobs."""

from __future__ import annotations

import json
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPO = "https://github.com/BANANASJIM/bitwig-agent"
SOURCE = REPO + "/blob/main/"
RAW = "https://raw.githubusercontent.com/BANANASJIM/bitwig-agent/main/"
HOME = "https://bananasjim.github.io/bitwig-agent/"
LOGO = ".github/assets/bitwig-agent-mark.png"
MEDIA = (
    LOGO,
    ".github/assets/signal-path.jpg",
    ".github/assets/signal-path-poster.jpg",
    ".github/assets/signal-path.mp4",
)
SITE_URLS = {HOME: "index.md", **{RAW + asset: Path(asset).name for asset in MEDIA}}
PAGES = {
    "README.md": "start.md",
    "INSTALL.md": "install.md",
    "USAGE.md": "usage.md",
    "PROTOCOL.md": "protocol.md",
    "VERIFICATION.md": "verification.md",
    "CONTRIBUTING.md": "contributing.md",
    "CHANGELOG.md": "changelog.md",
    "SUPPORT.md": "support.md",
    "SECURITY.md": "security.md",
    "docs/README.md": "guides.md",
    "docs/architecture.md": "architecture.md",
    "docs/capabilities.md": "capabilities.md",
    "docs/name-tables.md": "name-tables.md",
    "docs/packaging.md": "packaging.md",
    "docs/recipes.md": "recipes.md",
}
METHOD = re.compile(r"^### `([A-Za-z0-9.]+)`$", re.MULTILINE)
MARKDOWN = re.compile(
    r"^[ \t]*(?P<fence>`{3,}|~{3,})[^\n]*\n.*?^[ \t]*(?P=fence)[ \t]*$"
    r"|(?P<ticks>`+)(?!`).*?(?<!`)(?P=ticks)(?!`)"
    r"|(?P<label>\\?\[(?:[^\[\]\n]|!\[[^\[\]\n]*\]\([^\s)]*\))*\])"
    r"\((?P<path>[^\s)#]*)(?P<fragment>#[^\s)]+)?\)",
    flags=re.MULTILINE | re.DOTALL,
)


def public_blob(name: str) -> bytes:
    return subprocess.check_output(["git", "show", f":{name}"], cwd=ROOT)


def public_file(name: str) -> str:
    return public_blob(name).decode("utf-8")


def split_reference(text: str) -> tuple[dict[str, str], dict[str, str]]:
    overview, reference = text.split("<!-- BEGIN METHOD REFERENCE")
    _, reference = reference.split("## Method reference\n", 1)
    reference, types = reference.split("### Shared types\n")
    types, _ = types.split("<!-- END METHOD REFERENCE -->")
    index, *parts = METHOD.split(reference)
    methods = dict(zip(parts[::2], parts[1::2], strict=True))
    pages = {
        "protocol.md": overview + "## Method reference\n\n[Browse methods](#method-reference)\n",
        "reference/index.md": "# Method reference\n" + index,
        "reference/types.md": "# Shared types\n" + types.replace("\n#### ", "\n## "),
    }
    anchors = {"shared-types": "reference/types.md", "method-reference": "reference/index.md"}
    for name, block in methods.items():
        slug = name.lower().replace(".", "")
        anchors[slug] = f"reference/{slug}.md"
        cli = name.replace(".", " ")
        mcp = name.replace(".", "_")
        facts, description = block.strip().split("\n\n", 1)
        pages[anchors[slug]] = (
            f"# `{name}`\n\n{facts}\n\n"
            f"**CLI** `bitwig-agent {cli}` · **MCP** `{mcp}`\n\n"
            "[All methods](#method-reference) · [Results and recovery](#results-errors-and-recovery)\n\n"
            f"```sh\nbitwig-agent help {name}\n```\n\n{description}\n"
        )
    type_names = re.findall(r"^#### `([^\n]+)`$", types, re.MULTILINE)
    for ref in type_names:
        anchors[ref.lower()] = f"reference/types.md#{ref.lower()}"
    if not methods or len(pages) != len(parts) // 2 + 3 or len(anchors) != len(methods) + len(type_names) + 2:
        raise ValueError("Missing or ambiguous method or shared type anchor")
    return pages, anchors


def destination(path: str, fragment: str, source: str, page: str, anchors: dict[str, str]) -> str:
    if path in SITE_URLS:
        dest = SITE_URLS[path] + fragment
    else:
        if path.startswith(SOURCE):
            target = path.removeprefix(SOURCE)
        elif "://" in path or path.startswith("mailto:"):
            return path + fragment
        elif path:
            target = posixpath.normpath(posixpath.join(posixpath.dirname(source), path))
        else:
            target = source
        if target == "PROTOCOL.md" and fragment[1:] in anchors:
            dest = anchors[fragment[1:]]
        elif target in PAGES:
            dest = PAGES[target] + fragment
        else:
            return SOURCE + target + fragment
    return posixpath.relpath(dest, posixpath.dirname(page))


def rewrite(text: str, source: str, page: str, anchors: dict[str, str]) -> str:
    if source == "README.md":
        first, _, rest = text.partition("\n\n")
        if rest and first.startswith("<p ") and LOGO in first and first.endswith("</p>"):
            text = rest

    def resolve(match: re.Match[str]) -> str:
        if not match["label"] or match["label"].startswith("\\"):
            return match[0]
        label, path, fragment = match["label"], match["path"], match["fragment"] or ""
        if "![" in label:
            label = "[" + MARKDOWN.sub(resolve, label[1:-1]) + "]"
        dest = destination(path, fragment, source, page, anchors)
        return f"{label}({dest})"

    return MARKDOWN.sub(resolve, text)


def stage(folder: Path) -> set[str]:
    docs = folder / "docs"
    (docs / "reference").mkdir(parents=True)
    pages, anchors = split_reference(public_file("PROTOCOL.md"))
    pages = {dest: rewrite(body, "PROTOCOL.md", dest, anchors) for dest, body in pages.items()}
    for source, dest in PAGES.items():
        if source != "PROTOCOL.md":
            pages[dest] = rewrite(public_file(source), source, dest, anchors)
    pages["index.md"] = public_file("doc/home.md")
    for dest, content in pages.items():
        (docs / dest).write_text(content, encoding="utf-8")
    for asset in MEDIA:
        (docs / Path(asset).name).write_bytes(public_blob(asset))
    (docs / "style.css").write_text(public_file("doc/style.css"), encoding="utf-8")
    (folder / "zensical.toml").write_text(public_file("doc/zensical.toml"), encoding="utf-8")
    return set(pages)


def check_site(site: Path, pages: set[str]) -> None:
    search = json.loads((site / "search.json").read_text(encoding="utf-8"))
    locations = {item["location"].split("#")[0] for item in search["items"]}
    for name in pages:
        path = name.removesuffix("index.md") if name.endswith("index.md") else name.removesuffix(".md") + "/"
        if path not in locations or not (site / path / "index.html").is_file():
            raise ValueError(f"Missing page or search entry for {name}")
        locations.remove(path)
    if locations:
        raise ValueError(f"Unexpected pages in the public search index: {sorted(locations)}")
    for asset in MEDIA:
        if not (site / Path(asset).name).is_file():
            raise ValueError(f"Missing media asset for {asset}")


def main() -> None:
    build = ROOT / "build"
    build.mkdir(exist_ok=True)
    output = build / "public-site"
    with tempfile.TemporaryDirectory(dir=build) as work:
        folder = Path(work)
        pages = stage(folder)
        subprocess.run([sys.executable, "-m", "zensical", "build", "--strict", "--clean"], cwd=folder, check=True)
        check_site(folder / "site", pages)
        if output.exists():
            shutil.rmtree(output)
        (folder / "site").rename(output)
    print(f"Built and indexed {len(pages)} pages in {output.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
