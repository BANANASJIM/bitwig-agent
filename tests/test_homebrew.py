"""The downstream tap recipe stays pinned and installs without contacting Bitwig."""

import json
import re
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import homebrew


def pins():
    return json.loads((homebrew.HERE / "wheels.json").read_text(encoding="utf-8"))


def test_only_locked_resources_are_installed_and_the_extension_stays_in_the_keg():
    lock = pins()
    ruby = homebrew.render(lock)
    assert ruby == homebrew.render({**lock, "dependencies": dict(reversed(lock["dependencies"].items()))})
    urls = re.findall('url "([^"]+)"', ruby)
    assert set(urls[2:]) == set(lock["dependencies"])
    assert len(urls) == ruby.count("sha256 ") == len(lock["dependencies"]) + 2
    wheel, _, controller = homebrew.artifacts.names(lock["version"])
    for url, filename in zip(urls[:2], [wheel, controller], strict=True):
        assert url == f"{homebrew.RELEASES}/v{lock['version']}/{filename}"
    install = ruby.split("  def install\n")[1].split("  def caveats\n")[0]
    assert '"--no-index", "--no-deps"' in install
    assert 'resource.name == "controller" ? pkgshare' in install
    assert "--extension" not in install
    assert "Documents" not in install


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("wrong-host", "PyPI wheel"),
        ("bad-digest", "SHA-256"),
        ("duplicate", "one PyPI wheel"),
        ("missing-audio", "Missing CLI"),
        ("unreleased", "published"),
        ("newer-os", "macOS 14"),
        ("intel", "Apple Silicon"),
    ],
)
def test_render_rejects_invalid_pins(bad, message):
    lock = pins()
    deps = lock["dependencies"]
    url = next(url for url in deps if "/soundfile-" in url)
    if bad == "wrong-host":
        deps[url.replace("files.pythonhosted.org", "example.org")] = deps.pop(url)
    elif bad in ("newer-os", "intel"):
        replacement = "macosx_15_0_arm64" if bad == "newer-os" else "macosx_12_0_x86_64"
        deps[re.sub(r"macosx_\d+_\d+_arm64", replacement, url)] = deps.pop(url)
    elif bad == "bad-digest":
        deps[url] = "abc"
    elif bad == "duplicate":
        deps[url.replace("soundfile-", "SoundFile-")] = deps[url]
    elif bad == "missing-audio":
        del deps[url]
    else:
        lock["version"] = "0.1.0+local"
    with pytest.raises(ValueError, match=message):
        homebrew.render(lock)


@pytest.fixture
def release(tmp_path):
    version = "1.2.3"
    wheel, _, extension = homebrew.artifacts.names(version)
    with zipfile.ZipFile(tmp_path / wheel, "w") as archive:
        archive.writestr("test.dist-info/METADATA", f"Name: bitwig-agent\nVersion: {version}\n")
    with zipfile.ZipFile(tmp_path / extension, "w") as archive:
        archive.writestr(homebrew.artifacts.PROPERTIES, f"version={version}\n")
    sums = homebrew.artifacts.write_sums(tmp_path, [wheel, extension])
    download = {"archive_info": {"hashes": {"sha256": sums[wheel]}}, "url": (tmp_path / wheel).as_uri()}
    report = {
        "environment": {"sys_platform": "darwin", "platform_machine": "arm64", "python_version": "3.13"},
        "install": [
            {"requested": True, "download_info": download, "requested_extras": ["audio", "analysis"]},
            *[
                {"requested": False, "download_info": {"url": url, "archive_info": {"hashes": {"sha256": sha}}}}
                for url, sha in pins()["dependencies"].items()
            ],
        ],
    }
    (tmp_path / "report.json").write_text(json.dumps(report), encoding="utf-8")
    return tmp_path


def test_refresh_checks_the_release_and_drops_private_report_fields(release):
    lock = homebrew.lock(release)
    assert lock["version"] == "1.2.3"
    assert lock["dependencies"] == pins()["dependencies"]
    assert "file:" not in json.dumps(lock)


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        ("platform", "Apple Silicon"),
        ("extras", "extras"),
        ("wheel", "release wheel"),
        ("sums", "Checksum mismatch"),
        ("extension", "one release"),
    ],
)
def test_refresh_rejects_a_wrong_target_or_mismatched_release(release, bad, message):
    report = release / "report.json"
    data = json.loads(report.read_text(encoding="utf-8"))
    if bad == "platform":
        data["environment"]["platform_machine"] = "x86_64"
    elif bad == "extras":
        data["install"][0]["requested_extras"] = ["audio"]
    elif bad == "wheel":
        data["install"][0]["download_info"]["archive_info"]["hashes"]["sha256"] = "0" * 64
    elif bad == "sums":
        (release / homebrew.artifacts.SUMS).write_text("", encoding="utf-8")
    else:
        with zipfile.ZipFile(release / homebrew.artifacts.EXTENSION, "w") as archive:
            archive.writestr(homebrew.artifacts.PROPERTIES, "version=1.2.4\n")
    report.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        homebrew.lock(release)
