import importlib
import os

import pytest


@pytest.mark.skipif(not os.environ.get("PIXI_ENVIRONMENT_NAME"), reason="only Pixi is required to carry them")
@pytest.mark.parametrize("name", ["pyloudnorm", "music21"])
def test_pixi_carries_the_reference_libraries(name):
    importlib.import_module(name)
