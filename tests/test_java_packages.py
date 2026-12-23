"""Java package rules from the target architecture; javac enforces the rest through package-private visibility."""

import re
from pathlib import Path

JAVA = Path(__file__).resolve().parents[1] / "extension/src/main/java"
BASE = JAVA / "dev/bitwigagent"
COMPOSITION = {"BitwigAgentExtension", "BitwigAgentExtensionDefinition", "HostBridge"}
HOST = JAVA.parents[1] / "host"
NATIVE = re.compile(
    r"^import (static )?(java\.lang\.reflect|com\.bitwig\.(flt|base))\.|Class\.forName|\.getDeclared\w*\(|\.getMethod\(|setAccessible|MethodHandles",
    re.M,
)
INTERNAL_IMPORT = re.compile(r"^import (?:static )?dev\.bitwigagent\.((?:[a-z]\w*\.)*)[A-Z]", re.M)


def package(path: Path) -> str:
    return ".".join(path.parent.relative_to(BASE).parts)


def sources() -> list[Path]:
    return sorted(BASE.rglob("*.java"))


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def name(path: Path) -> str:
    return path.relative_to(BASE).as_posix()


def test_package_declaration_matches_directory():
    wrong = []
    for path in sources():
        declared = re.search(r"^package ([\w.]+);", text(path), re.M)
        if not declared or declared.group(1) != ".".join(("dev", "bitwigagent", *path.parent.relative_to(BASE).parts)):
            wrong.append(name(path))
    assert not wrong


def test_root_package_is_composition_and_each_host_has_only_its_loader_class():
    assert {path.stem for path in BASE.glob("*.java")} == COMPOSITION
    assert not list(JAVA.glob("*.java"))
    for version in HOST.iterdir():
        loader = "BitwigAgentGridInsertion_" + version.name.replace(".", "_")
        assert [path.name for path in version.iterdir()] == [loader + ".java"]


def test_the_extension_needs_no_java_desktop():
    """Bitwig 6.2 bundles a Java runtime without java.desktop; one class from it keeps the whole extension from loading."""
    desktop = re.compile(r"\b(?:java\.(?:awt|beans|applet)|javax\.(?:sound|swing|imageio|print|accessibility))\.")
    assert not [
        name(path) for path in sources() if re.search(rf"^import (?:static )?{desktop.pattern}", text(path), re.M)
    ]


def test_only_nativehost_reflects_into_the_host():
    binding = [name(path) for path in sources() if package(path) != "nativehost" and NATIVE.search(text(path))]
    assert not binding


def test_rpc_imports_only_core():
    wrong = [
        f"{name(path)} imports dev.bitwigagent.{match.group(1)}"
        for path in sorted((BASE / "rpc").glob("*.java"))
        for match in INTERNAL_IMPORT.finditer(text(path))
        if match.group(1) != "core."
    ]
    assert not wrong


def test_only_composition_names_native_adapters():
    wrong = [
        name(path)
        for path in sources()
        if package(path) != "nativehost"
        and path.stem not in COMPOSITION
        and "dev.bitwigagent.nativehost." in text(path)
    ]
    assert not wrong
