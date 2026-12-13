"""Test-only reference libraries (pyloudnorm, music21): Pixi must have them, a clean Arch build may not."""

import importlib
import os
from types import ModuleType

import pytest


def reference(name: str) -> ModuleType:
    """The library, failing in Pixi when it is missing and skipping the calling test elsewhere."""
    if os.environ.get("PIXI_ENVIRONMENT_NAME"):
        return importlib.import_module(name)
    return pytest.importorskip(name)
