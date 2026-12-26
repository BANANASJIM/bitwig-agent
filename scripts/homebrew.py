"""Render a self-contained formula or refresh its wheel pins from a published release."""

import argparse
import json
import re
from pathlib import Path
from string import Template

from release import artifacts
from tooling import sha256_of

HERE = Path(__file__).resolve().parents[1] / "packaging/homebrew"
RELEASES = "https://github.com/BANANASJIM/bitwig-agent/releases/download"
WHEEL_URL = re.compile(
    r"https://files\.pythonhosted\.org/packages/[a-f0-9]{2}/[a-f0-9]{2}/[a-f0-9]{60}/([\w.]+)-[\w.+-]+\.whl"
)


def release_pins(directory: Path) -> dict:
    (wheel,) = directory.glob("bitwig_agent-*.whl")
    version = artifacts.wheel_version(wheel)
    filename, _, extension = artifacts.names(version)
    properties = artifacts.extension_properties(directory / extension)
    if wheel.name != filename or properties["version"] != version:
        raise ValueError("The wheel and extension must be from one release")
    lines = (directory / artifacts.SUMS).read_text(encoding="utf-8").splitlines()
    pins = {name: sha256_of(directory / name) for name in (filename, extension)}
    for name, digest in pins.items():
        if [line for line in lines if line.endswith(f"  {name}")] != [f"{digest}  {name}"]:
            raise ValueError(f"Checksum mismatch for {name}")
    return {"version": version, "wheel_sha": pins[filename], "extension_sha": pins[extension]}


def lock(directory: Path) -> dict:
    pins = release_pins(directory)
    report = json.loads((directory / "report.json").read_text(encoding="utf-8"))
    env = report["environment"]
    if (env["sys_platform"], env["platform_machine"], env["python_version"]) != ("darwin", "arm64", "3.13"):
        raise ValueError("Resolve wheels on Apple Silicon with Python 3.13")
    (requested,) = [item for item in report["install"] if item["requested"]]
    if requested["download_info"]["archive_info"]["hashes"]["sha256"] != pins["wheel_sha"] or set(
        requested.get("requested_extras", ())
    ) != {"analysis", "audio"}:
        raise ValueError("Resolve the release wheel with the audio and analysis extras")
    pins["dependencies"] = {
        item["download_info"]["url"]: item["download_info"]["archive_info"]["hashes"]["sha256"]
        for item in report["install"]
        if not item["requested"]
    }
    return pins


def supported_platform(url: str) -> bool:
    platforms = url.removesuffix(".whl").rsplit("-", 1)[1].split(".")
    for tag in platforms:
        if tag == "any":
            return True
        mac = re.fullmatch(r"macosx_(\d+)_(\d+)_(?:arm64|universal2)", tag)
        if mac and (int(mac[1]), int(mac[2])) <= (14, 0):
            return True
    return False


def render(pins: dict) -> str:
    version = pins["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Use a published X.Y.Z release")
    wheel, _, extension = artifacts.names(version)
    base = f"{RELEASES}/v{version}"
    dependencies = pins["dependencies"]
    for digest in (pins["wheel_sha"], pins["extension_sha"], *dependencies.values()):
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("Expected a full SHA-256 digest")
    resources = {}
    for url, digest in dependencies.items():
        match = WHEEL_URL.fullmatch(url)
        if not match or not supported_platform(url):
            raise ValueError("Expected a PyPI wheel compatible with Apple Silicon and macOS 14")
        name = match[1].lower().replace(".", "_")
        if name in resources or name in {"controller", "bitwig_agent"}:
            raise ValueError("Expected one PyPI wheel per dependency")
        resources[name] = f'  resource "{name}" do\n    url "{url}", using: :nounzip\n    sha256 "{digest}"\n  end'
    if not {"mcp", "music21", "numpy", "scipy", "soundfile"} <= resources.keys():
        raise ValueError("Missing CLI, audio or analysis resources")
    return Template((HERE / "bitwig-agent.rb.in").read_text(encoding="utf-8")).substitute(
        **pins,
        wheel_url=f"{base}/{wheel}",
        extension_url=f"{base}/{extension}",
        resources="\n\n".join(sorted(resources.values())),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--lock-from", type=Path, help="Print refreshed pins from release assets and a pip report")
    mode.add_argument(
        "--render-from",
        type=Path,
        help="Render the formula from a wheels.json file instead of packaging/homebrew/wheels.json",
    )
    args = parser.parse_args()
    if args.lock_from:
        pins = lock(args.lock_from)
        render(pins)
        print(json.dumps(pins, indent=2, sort_keys=True))
    else:
        source = args.render_from or (HERE / "wheels.json")
        print(render(json.loads(source.read_text(encoding="utf-8"))), end="")


if __name__ == "__main__":
    main()
