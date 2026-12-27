import math
import re
import tomllib
from pathlib import Path

import pytest

from bitwig_agent.grid import display, docs, raw_scales
from bitwig_agent.grid.bundled import bundled_schema, host_version, measured_notes
from bitwig_agent.grid.names import resolve
from bitwig_agent.grid.spec import TypeCatalog, parse_spec
from bitwig_agent.protocol.shared import shared

ROOT = Path(__file__).resolve().parents[1]
VECTORS = shared("display")["vectors"]


@pytest.mark.parametrize("row", VECTORS["quantity"], ids=lambda r: f"{r['unit']}:{r['text']}")
def test_quantity_vectors(row):
    got = display.parse_quantity(row["unit"], row["text"])
    if row["natural"] is None:
        assert got is None
    else:
        assert got is not None
        assert got[0] == pytest.approx(row["natural"])
        assert got[1] == pytest.approx(row["halfStep"])


@pytest.mark.parametrize("row", VECTORS["convert"], ids=lambda r: f"{r['formula']}:{r['raw']}")
def test_formula_vectors(row):
    to_raw, to_natural = display.FORMULAS[row["formula"]](row.get("factor", 1.0))
    assert to_natural(row["raw"]) == pytest.approx(row["natural"])
    assert to_raw(row["natural"]) == pytest.approx(row["raw"])


@pytest.mark.parametrize("row", VECTORS["near"], ids=lambda r: f"{r['wanted']}~{r['live']}")
def test_near_vectors(row):
    assert display.display_matches(row["wanted"], row["live"], row["unit"]) is row["near"]


@pytest.mark.parametrize("row", VECTORS["toRaw"], ids=lambda r: f"{r['unit']}:{r['requested']}")
def test_to_raw_vectors(row):
    basis = display.DisplayBasis(row["unit"], row["value"], row["display"], None, None)
    if row["raw"] is None:
        with pytest.raises(display.SpecError):
            display.check_display("X", row["requested"], basis)
    else:
        assert display.check_display("X", row["requested"], basis) == pytest.approx(row["raw"])


@pytest.mark.parametrize("row", VECTORS["names"], ids=lambda r: repr(r["query"]))
def test_name_vectors(row):
    assert resolve(VECTORS["nameCatalog"], str, row["query"]) == row["hits"]


UNIT_DOMAIN_ROWS = [
    r
    for r in VECTORS["domain"]
    if r["unit"] in {"seconds", "hertz"} and r["domain"] in display.DOMAINS and r["raw"] is not None
]
ALL_DOMAIN_CHECK_ROWS = VECTORS["domain"]
BARE_DOMAIN_ROWS = [r for r in VECTORS["domain"] if r["unit"] == "none" and r["raw"] is not None]


@pytest.mark.parametrize("row", UNIT_DOMAIN_ROWS, ids=lambda r: f"{r['unit']}-{r['domain']}:{r['requested']}")
def test_unit_domain_vectors_follow_the_domain_formulas(row):
    to_raw, to_natural = display.FORMULAS[display.DOMAINS[row["domain"]]](1.0)
    shown = display.parse_quantity(row["unit"], row["display"])
    wanted = display.parse_quantity(row["unit"], row["requested"])
    assert shown is not None
    assert wanted is not None
    assert abs(to_natural(row["value"]) - shown[0]) <= shown[1] * 1.000001
    assert to_raw(wanted[0]) == pytest.approx(row["raw"])


@pytest.mark.parametrize(
    "row", ALL_DOMAIN_CHECK_ROWS, ids=lambda r: f"check-{r['unit']}-{r['domain']}:{r['requested']}"
)
def test_check_display_honors_all_numeric_domain_vectors(row):
    live_row = {
        "numericUnit": row["unit"],
        "numericDomain": row["domain"],
        "value": row["value"],
        "display": row["display"],
    }
    schema_row = {
        "numericUnit": row["unit"],
        "numericDomain": row["domain"],
        "default": row["value"],
        "defaultDisplay": row["display"],
    }
    for basis in (display.DisplayBasis.live(live_row), display.DisplayBasis.schema(schema_row)):
        if row["raw"] is None:
            with pytest.raises(display.SpecError):
                display.check_display("RATE", row["requested"], basis)
        else:
            assert display.check_display("RATE", row["requested"], basis) == pytest.approx(row["raw"])


def test_bare_none_display_matches_and_negative_cbrt_and_unlisted_seconds_domain():
    assert display.display_matches("2", "2.00", "none")
    assert not display.display_matches("2", "2.05", "none")
    assert display.parse_quantity("none", "2.00 Hz") is None
    bipolar = display.DisplayBasis("hertz", 1.0, "1.00 Hz", -3.0, 3.0, "CUBE_ROOT")
    assert display.check_display("DETUNE", "-8.00 Hz", bipolar, "Freq → Pitch") == pytest.approx(-2.0)
    unlisted_sec = display.DisplayBasis("seconds", 0.05, "50.0 ms", 0.0, 1.0, "LINEAR")
    assert display.check_display("HOLD", "200 ms", unlisted_sec, "UnlistedModule") == pytest.approx(0.2)
    with pytest.raises(display.SpecError, match="bare number"):
        display.check_display("RATE", "2.00 Hz", display.DisplayBasis("none", 0.0, "1.00", -2.0, 2.0, "LOG10"))


@pytest.mark.parametrize(
    ("module", "param", "text"),
    [
        ("Flanger+", "RATE", "1.00 Hz"),
        ("Phaser+", "RATE", "2.00 Hz"),
        ("Pitch Shift", "GRAIN_RATE", "10.0 Hz"),
        ("Sampler", "GRAIN_RATE", "8.00 Hz"),
        ("Tuner", "SMOOTHING_FREQUENCY", "1.00 Hz"),
        ("Tuner", "REFERENCE_FREQUENCY", "442 Hz"),
        ("Tuner", "HIGH_CUT_FREQUENCY", "4.00 kHz"),
        ("Sampler", "GRAIN_DENSITY", "4.00"),
        ("Swarm", "SPREAD", "0.50"),
        ("Segments", "RATE", "2.00"),
    ],
)
def test_bundled_schema_domain_scaled_params_parse_offline(module, param, text):
    for version in ("6.1.4", "6.1.7", "6.1.10"):
        catalog = TypeCatalog.bundled(bundled_schema(version))
        spec = parse_spec(
            {
                "target": {"track": {"index": 0}, "device": {"index": 0}},
                "modules": [{"name": "M", "type": module, "x": 0, "y": 0, "params": {param: {"display": text}}}],
            },
            catalog,
        )
        assert spec.resolved["M"].params[param].checked is not None


@pytest.mark.parametrize("row", BARE_DOMAIN_ROWS, ids=lambda r: f"{r['domain']}:{r['requested']}")
def test_bare_domain_vectors_follow_the_domain_formulas(row):
    to_raw, to_natural = display.FORMULAS[display.DOMAINS[row["domain"]]](1.0)
    assert math.isclose(to_natural(row["value"]), float(row["display"]), abs_tol=0.005)
    assert to_raw(float(row["requested"])) == pytest.approx(row["raw"])


@pytest.mark.parametrize("name", ["cbrt_seconds", "log10_seconds"])
def test_domain_formulas_replace_the_hand_built_seconds_scales(name):
    domain = {"cbrt_seconds": "CUBE_ROOT", "log10_seconds": "LOG10"}[name]
    to_raw, to_natural = display.FORMULAS[display.DOMAINS[domain]](1.0)
    scale = raw_scales.SCALES[name]
    for raw in (-2.0, -1.0, -0.3, 0.0, 0.1, 0.5, 1.0, 2.0):
        assert to_natural(raw) == pytest.approx(scale.from_raw(raw))
    for seconds in (0.001, 0.01, 0.125, 1.0, 8.0):
        assert to_raw(seconds) == pytest.approx(scale.to_raw(seconds))
    measured = {pair for entry in raw_scales.RAW_SCALES.values() if entry.scale == name for pair in entry.evidence}
    assert measured
    for raw, shown in measured:
        parsed = display.parse_quantity("seconds", shown)
        assert parsed is not None
        assert abs(to_natural(raw) - parsed[0]) <= parsed[1] * 1.000001


def test_every_formula_the_data_names_is_implemented():
    data = shared("display")
    named = {u["formula"] for u in data["units"].values()} | set(data["domains"].values())
    assert named <= set(display.FORMULAS)
    assert {p["domain"] for p in data["seconds"]["params"]} <= set(data["domains"])


def test_data_is_the_only_table():
    assert set(display.DISPLAY_UNITS) == {*shared("display")["units"], "seconds", "none"}
    assert len(display.SECONDS_PARAMS) == len(shared("display")["seconds"]["params"])


def test_docs_and_spec_resolve_types_by_the_shared_rule():
    modules = {
        "Slope ↗": {"typeId": "a"},
        "Slope ↘": {"typeId": "b"},
        "Lag": {"typeId": "c"},
        "Low-pass": {"typeId": "d"},
    }
    assert docs.resolve_type(modules, "lag") == "Lag"
    assert docs.resolve_type(modules, "B") == "Slope ↘"
    assert docs.resolve_type(modules, "lowpass") == "Low-pass"
    with pytest.raises(ValueError, match="ambiguous"):
        docs.resolve_type(modules, "slope")
    catalog = TypeCatalog(None, {name: [info["typeId"]] for name, info in modules.items()})
    assert catalog.resolve({"name": "m", "type": "lowpass"}) == ("d", "Low-pass")


def test_each_host_target_is_one_fact():
    hosts = shared("host")
    assert host_version() == hosts[-1]["version"]
    assert bundled_schema()["hostVersion"] == host_version()
    assert measured_notes()["hostVersion"] == host_version()
    api = tomllib.loads((ROOT / "extension/deps.toml").read_text(encoding="utf-8"))["extension-api"]
    assert len({host["jarSha256"] for host in hosts}) == len(hosts)
    assert len({host["names"] for host in hosts}) == len(hosts)
    for host in hosts:
        assert set(host) == {"version", "apiVersion", "jarSha256", "names", "tier", "platform"}
        assert host["platform"] in {"linux", "macos", "windows"}
        assert re.fullmatch(r"[0-9a-f]{64}", host["jarSha256"])
        version_prefix = f"names_{host['version'].replace('.', '_')}"
        assert re.fullmatch(rf"{re.escape(version_prefix)}(?:_[a-z]+)?", host["names"])
        names = shared(host["names"])
        assert set(names) == {"classes", "members"}
        assert api["file"] == f"extension-api-{host['apiVersion']}.jar"
        assert f"/{host['apiVersion']}/" in api["url"]


_ADAPTER_CLASSES = (
    "grid.insertion",
    "grid.loadPolicy",
    "project",
    "grid.conversionContext",
    "grid.module",
    "grid.loadResult",
    "async.completion",
)
_ADAPTER_MEMBERS = (
    "grid.insertion.convert",
    "grid.insertion.convertAlternate",
    "grid.insertion.convertAlternateBridge",
    "grid.insertion.convertBridge",
    "grid.insertion.deliver",
    "project.load",
)


def test_shared_adapter_names_agree_within_a_version():
    by_version: dict[str, list[str]] = {}
    for host in shared("host"):
        by_version.setdefault(host["version"], []).append(host["names"])
    for version, tables in by_version.items():
        first = shared(tables[0])
        for table_name in tables[1:]:
            other = shared(table_name)
            for key in _ADAPTER_CLASSES:
                assert other["classes"][key] == first["classes"][key], f"{version} {table_name} class {key}"
            for key in _ADAPTER_MEMBERS:
                assert other["members"][key] == first["members"][key], f"{version} {table_name} member {key}"
