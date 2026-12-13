import pytest

from bitwig_agent.grid.problems import SpecError
from bitwig_agent.grid.values import _check_string
from bitwig_agent.protocol import export_bundle
from bitwig_agent.protocol.base import utf16_units
from bitwig_agent.protocol.limits import MAX_SLICES, MAX_STRING_UNITS, MODULATOR_STEP_LIMIT

ASTRAL = "\U0001f600"


def test_utf16_units_counts_astral_characters_as_two() -> None:
    assert [utf16_units(text) for text in ("", "a", "é", "￿", ASTRAL, "a" + ASTRAL)] == [0, 1, 1, 1, 2, 3]


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ("a" * MAX_STRING_UNITS, True),
        ("a" * (MAX_STRING_UNITS + 1), False),
        (ASTRAL * (MAX_STRING_UNITS // 2), True),
        (ASTRAL * (MAX_STRING_UNITS // 2) + "a", False),
        ("a" + ASTRAL * (MAX_STRING_UNITS // 2 - 1) + "a", True),
    ],
)
def test_grid_string_value_boundary_is_in_utf16_units(text: str, accepted: bool) -> None:
    if accepted:
        _check_string("P", text)
    else:
        with pytest.raises(SpecError, match=f"longer than {MAX_STRING_UNITS} UTF-16 units"):
            _check_string("P", text)


def test_the_bundle_carries_the_shared_limits() -> None:
    limits = export_bundle()["limits"]
    assert (limits["maxStringUnits"], limits["maxSlices"], limits["modulatorStepLimit"]) == (
        MAX_STRING_UNITS,
        MAX_SLICES,
        MODULATOR_STEP_LIMIT,
    )
