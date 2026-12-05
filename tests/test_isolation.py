import os
from pathlib import Path

import pytest


def test_each_test_sees_an_empty_home_and_no_bitwig_install(tmp_path_factory):
    home = Path(os.environ["HOME"])
    assert home.is_relative_to(tmp_path_factory.getbasetemp())
    assert not any(home.iterdir())
    assert Path(os.environ["XDG_CACHE_HOME"]).is_relative_to(home)
    assert not Path(os.environ["BITWIG_INSTALLATION_ROOT"]).exists()
    assert {n for n in os.environ if n.startswith(("BITWIG_", "BWA_"))} == {"BITWIG_INSTALLATION_ROOT"}


@pytest.mark.local_resource
def test_a_local_resource_test_keeps_the_real_environment(tmp_path_factory):
    assert not Path(os.environ["HOME"]).is_relative_to(tmp_path_factory.getbasetemp())
