import re
import sys
from pathlib import Path

import pytest

from bitwig_agent.protocol.registry import TOOLS

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import capabilities as generator

TEXT = generator.PROTOCOL.read_text(encoding="utf-8")
HEADING = re.compile(r"^### `([\w.]+)`$", re.MULTILINE)


def test_the_method_reference_in_protocol_md_is_current():
    assert generator.splice(TEXT, generator.render_reference()) == TEXT, "run `pixi run capabilities`"


def test_every_exposed_method_has_one_entry_and_no_internal_method_has_any():
    headings = HEADING.findall(TEXT)
    assert sorted(headings) == sorted(name for name, spec in TOOLS.items() if spec.expose)
    assert not [name for name in headings if not TOOLS[name].expose]
    assert len(headings) == len(set(headings))


def test_an_entry_states_the_range_the_schema_enforces():
    entry = TEXT.split("### `clips.consolidate`")[1].split("### `")[0]
    assert re.search(r"\| `targets` \| .* \| yes \|  \| items ≥ 2, items ≤ 1024 \|", entry)
    assert "2\u201316" not in TEXT


def test_the_hand_written_text_no_longer_states_the_replaced_long_job_rule():
    assert "outlives its timeout is `unknown` with a job" not in TEXT
    assert "Only the current job of its kind is known (else `target_not_found`)" not in TEXT


def test_limits_read_bounds_consts_short_patterns_and_union_branches():
    prop = {"anyOf": [{"type": "integer", "minimum": 1, "maximum": 9}, {"type": "null"}]}
    assert generator.limits(prop) == ["≥ 1", "≤ 9"]
    assert generator.limits({"const": "clip"}) == ['= "clip"']
    assert generator.limits({"pattern": "^a+$"}) == ["pattern `^a+$`"]
    assert generator.limits({"pattern": "x" * 41}) == []
    assert generator.limits({"type": "array", "items": {"minimum": 0}, "maxItems": 4}) == ["items ≤ 4", "each ≥ 0"]


def test_a_table_cell_cannot_break_the_table():
    assert generator.cell("a|b\nc") == "a\\|b c"


def test_field_table_lists_required_first_defaults_and_links_shared_types():
    schema = {
        "properties": {
            "timeoutMs": {"type": "integer", "default": 5000, "minimum": 100},
            "targets": {"type": "array", "items": {"$ref": "#/$defs/TrackRef"}, "description": "Tracks."},
        },
        "required": ["targets"],
    }
    rows = generator.field_table(schema, {"TrackRef": {}})
    assert rows[2].startswith("| `targets` | [TrackRef](#trackref)[] | yes |")
    assert rows[3] == "| `timeoutMs` | integer |  | `5000` | ≥ 100 |  |"


def test_a_type_both_models_define_differently_is_refused():
    one = {"$defs": {"Ref": {"type": "string"}}}
    assert generator.shared_types([one, one]) == {"Ref": {"type": "string"}}
    with pytest.raises(ValueError, match="Ref"):
        generator.shared_types([one, {"$defs": {"Ref": {"type": "integer"}}}])


def test_a_shared_type_that_is_not_an_object_renders_its_alternatives():
    types = {"Mode": {"enum": ["a", "b"]}}
    assert generator.type_section("Mode", types["Mode"], types) == ["#### `Mode`", "", "a\\|b", ""]


def test_splice_replaces_only_the_marked_region_and_needs_exactly_one_pair():
    text = f"head\n{generator.BEGIN}\nold\n{generator.END}\ntail\n"
    out = generator.splice(text, f"{generator.BEGIN}\nnew\n{generator.END}\n")
    assert out == f"head\n{generator.BEGIN}\nnew\n{generator.END}\ntail\n"
    for bad in ("no markers", generator.BEGIN + generator.BEGIN + generator.END, generator.END + generator.BEGIN):
        with pytest.raises(ValueError, match="marker"):
            generator.splice(bad, "x")
