import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from doc import build

PROTOCOL = """# Protocol
<!-- BEGIN METHOD REFERENCE -->
## Method reference

[Read a track](#tracksget)

### `tracks.get`

*read-only · host call*

Uses [TrackRef](#trackref).

### Shared types

#### `TrackRef`

A track.

<!-- END METHOD REFERENCE -->"""


def test_public_site_reads_only_explicit_pages_and_preserves_protocol_links(tmp_path, monkeypatch):
    logo = ".github/assets/bitwig-agent-mark.png"
    poster = ".github/assets/signal-path.jpg"
    media = {
        logo: b"\x89PNG\r\n\x1a\n",
        poster: b"\xff\xd8\xff\xe0",
        ".github/assets/signal-path-poster.jpg": b"\xff\xd8\xff\xe1",
        ".github/assets/signal-path.mp4": b"\x00\x00\x00\x18ftypmp42",
    }
    public = {
        "PROTOCOL.md": PROTOCOL,
        "docs/capabilities.md": "[Track](../PROTOCOL.md#tracksget)",
        "README.md": (
            f'<p align="center">\n  <img src="https://example.org/{logo}" alt="Project logo">\n</p>\n\n'
            f"[![Watch]({build.RAW}{poster})]({build.HOME}#watch)\n"
            f"[Watch demo]({build.HOME}#watch)\n"
            "[Guide](https://github.com/BANANASJIM/bitwig-agent/blob/main/docs/README.md#usage)"
        ),
    }
    seen = set()

    def source(name):
        seen.add(name)
        return media[name] if name in media else public.get(name, "Example").encode()

    monkeypatch.setattr(build, "public_blob", source)
    build.stage(tmp_path)
    assert seen == {*build.PAGES, *media, "doc/home.md", "doc/zensical.toml", "doc/style.css"}
    pages = tmp_path / "docs"
    for asset, content in media.items():
        assert (pages / Path(asset).name).read_bytes() == content
    assert (pages / "start.md").read_text(encoding="utf-8") == (
        "[![Watch](signal-path.jpg)](index.md#watch)\n[Watch demo](index.md#watch)\n[Guide](guides.md#usage)"
    )
    assert (pages / "capabilities.md").read_text(encoding="utf-8") == "[Track](reference/tracksget.md)"
    method = (pages / "reference/tracksget.md").read_text(encoding="utf-8")
    assert "`bitwig-agent tracks get`" in method
    assert "`tracks_get`" in method
    assert "bitwig-agent help tracks.get" in method
    assert "[TrackRef](types.md#trackref)" in method


def test_nested_page_rewrites_linked_image_and_caption_relative_to_page():
    poster = f"{build.RAW}.github/assets/signal-path.jpg"
    text = f"[![Watch]({poster}) caption]({build.HOME}#watch)"
    assert build.rewrite(text, "PROTOCOL.md", "reference/tracksget.md", {}) == (
        "[![Watch](../signal-path.jpg) caption](../index.md#watch)"
    )


def test_site_keeps_examples_intact_and_links_to_repository_files():
    code = "```sh\necho '[example](../PROTOCOL.md)'\n```\n"
    page = code + "[Source](../src/tool.py)"
    assert build.rewrite(page, "docs/recipes.md", "recipes.md", {}) == code + f"[Source]({build.SOURCE}src/tool.py)"


@pytest.mark.parametrize(
    "literal",
    [
        r"pattern `^[A-G](#\|b)?-?\d$`",
        r"pattern `^[A-G](#\|b)?:[a-z_]+$`",
        "``example `[guide](README.md)` link``",
        "  ~~~md\n  [guide](README.md)\n  ~~~",
        "````md\n```sh\n[guide](README.md)\n```\n````",
        r"\[guide](README.md)",
        "plain text ](README.md)",
        "plain text (foo)](README.md)",
        r"\[![img](a.png)](README.md)",
        f"![Other]({build.RAW}.github/assets/unlisted.jpg)",
    ],
)
def test_only_markdown_links_are_rewritten(literal):
    source = literal + "\n[`status`](#status)"
    result = build.rewrite(source, "PROTOCOL.md", "protocol.md", {"status": "reference/status.md"})
    assert result == literal + "\n[`status`](reference/status.md)"


def test_site_rejects_ambiguous_generated_anchors():
    duplicate = PROTOCOL.replace("### Shared types", "### `tracksGet`\n\n*read*\n\nText.\n\n### Shared types")
    with pytest.raises(ValueError, match="ambiguous"):
        build.split_reference(duplicate)


def test_site_rejects_search_results_outside_the_page_list(tmp_path):
    (tmp_path / "index.html").write_text("OK", encoding="utf-8")
    data = {"items": [{"location": ""}, {"location": "other/"}]}
    (tmp_path / "search.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected pages"):
        build.check_site(tmp_path, {"index.md"})


def test_site_requires_all_public_media(tmp_path):
    (tmp_path / "index.html").write_text("OK", encoding="utf-8")
    (tmp_path / "search.json").write_text(json.dumps({"items": [{"location": ""}]}), encoding="utf-8")
    with pytest.raises(ValueError, match="Missing media asset"):
        build.check_site(tmp_path, {"index.md"})
    for asset in build.MEDIA:
        (tmp_path / Path(asset).name).write_bytes(b"fake")
    build.check_site(tmp_path, {"index.md"})
