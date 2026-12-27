"""Raw scales: every recorded scale fits its evidence and the bundled schema; display writes convert client-side."""

import math

import pytest
from fakes import DEVICE, FakeGrid, apply_grid, assert_display_rejected

from bitwig_agent.errors import BridgeError
from bitwig_agent.grid import bundled, problems, quantity, raw_scales
from bitwig_agent.grid import display as grid_display
from bitwig_agent.grid import docs as grid_docs

SCHEMA = bundled.bundled_schema()["modules"]


def param(type_name, pid):
    return next(p for p in SCHEMA[type_name]["parameters"] if p["parameterId"] == pid)


def fits(scale, raw, display):
    parsed = raw_scales.parse(scale, display)
    assert parsed is not None, display
    natural = scale.from_raw(raw)
    return parsed[1] - 1e-9 <= natural <= parsed[2] + 1e-9


def entry_scales(entry):
    names = [entry.scale] if isinstance(entry.scale, str) else list(entry.scale["options"].values())
    return [raw_scales.SCALES[n] for n in names]


def test_every_entry_exists_in_the_schema_and_fits_its_evidence():
    for (type_name, pid), entry in raw_scales.RAW_SCALES.items():
        p = param(type_name, pid)
        assert p["kind"] == "float", (type_name, pid)
        for scale in entry_scales(entry):
            for raw, display in entry.evidence:
                assert fits(scale, raw, display), (type_name, pid, raw, display)
        if isinstance(entry.scale, str):
            scale = raw_scales.SCALES[entry.scale]
            shown = raw_scales.parse(scale, p["defaultDisplay"])
            if shown:  # the schema default pair must agree; verified entries must be discriminating (non-zero)
                assert fits(scale, p["default"], p["defaultDisplay"]), (type_name, pid)
            if entry.status == "verified":
                assert shown, (type_name, pid)
                assert abs(shown[0]) > 0, (type_name, pid)


def test_alternative_scales_do_not_fit():
    assert not fits(raw_scales.SCALES["linear_fraction"], 0.7937, "50 %")
    assert fits(raw_scales.SCALES["cbrt_gain"], 0.7937, "50 %")
    assert not fits(raw_scales.SCALES["cbrt_gain"], 0.5, "50.0 %")  # Chance PROBABILITY is linear
    assert not fits(raw_scales.SCALES["linear_seconds"], 0.033**3 * 0 + 0.5, "125 ms")  # Delay is cbrt, not linear


@pytest.mark.parametrize(
    ("module", "pid", "text", "raw"),
    [
        ("Transpose", "VALUE", "\u221212 st", -12.0),
        ("Sine", "PITCH", "7 st", 7.0),
        ("Sine", "PITCH_MOD", "120 st", 1.0),
        ("Sine", "PITCH_MOD", "15 st", 0.5),  # oscillator PITCH_MOD is cube-root
        ("Comb", "CUTOFF_MOD", "60 st", 0.5),  # filter CUTOFF_MOD is linear
        ("SVF", "CUTOFF_MOD", "70.18 st", 0.584833),
        ("Amplify", "VALUE", "50 %", 0.5 ** (1 / 3)),
        ("Amplify", "VALUE", "-6 dB", (10 ** (-6 / 20)) ** (1 / 3)),
        ("Mixer", "LEVEL_2", "-10.3 dB", (10 ** (-10.3 / 20)) ** (1 / 3)),
        ("All-pass Delay", "TIME", "10 ms", 0.01),
        ("Clock", "RATE", "4 Hz", 4.0),
        ("Chance", "PROBABILITY", "25 %", 0.25),
        ("Mod Delay", "FEEDBACK", "30 %", 0.3),  # zero default: no live pair needed
        ("SVF", "RESONANCE", "80 %", 0.8),
        ("Distortion", "DRIVE", "+6 dB", 6.0),
        ("Heat", "DRIVE", "40 dB", 40.0),
        ("Attenuate", "VALUE", "25 %", 0.25),
        ("Value", "VALUE", "50 %", 0.5),
        ("Long Delay", "TIME", "125 ms", 0.5),
        ("Long Delay", "TIME", "8 s", 2.0),
        ("Comb", "DECAY", "1 ms", 0.1),
        ("Audio Out", "HOLD_TIME", "100 ms", 0.1),
        ("Gate Repeat", "RATE", "31.6 ms", math.log10(0.0316)),
        ("Gate Repeat", "RATE", "1 s", 0.0),
        ("Pitch Shift", "PITCH", "-7 st", -7.0),
    ],
)
def test_display_writes_convert_to_raw_and_are_idempotent(module, pid, text, raw):
    host = FakeGrid()
    spec = {
        "target": DEVICE,
        "modules": [{"name": "X", "type": module, "x": 0, "y": 0, "params": {pid: {"display": text}}}],
    }
    result = apply_grid(host, spec)
    assert result["applied"]["paramsWritten"] == 1
    writes = [w for m, c in host.calls if m == "grid.parameters.set" for w in c["writes"]]
    assert all("display" not in w and "shown" not in w for w in writes)
    assert host.param("X", pid) == pytest.approx(raw)
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []


@pytest.mark.parametrize(
    ("module", "pid", "text"),
    [
        ("Transpose", "VALUE", "40 st"),  # raw outside -36..36
        ("Amplify", "VALUE", "900 %"),  # raw 2.08 > 2
        ("Clock", "RATE", "40 Hz"),
        ("Sine", "PITCH", "12 hz"),  # wrong unit
        ("Long Delay", "TIME", "10 s"),  # cbrt 2.15 > 2
        ("Distortion", "DRIVE", "50 dB"),
        ("Amplify", "VALUE", "10000 dB"),
        ("Mixer", "LEVEL_1", "10000 dB"),
    ],
)
def test_unwritable_display_is_rejected(module, pid, text):
    assert_display_rejected(module, pid, text)


def test_overflowing_db_and_invalid_basis_raw_raise_clean_errors():
    assert raw_scales.parse(raw_scales.SCALES["cbrt_gain"], "10000 dB") == (math.inf, math.inf, math.inf)
    with pytest.raises(ValueError, match="outside"):
        raw_scales.convert("Amplify", "VALUE", "10000 dB", (0.0, 2.0))
    for bad_raw in (None, True, "69", 20000.0):
        basis = grid_display.DisplayBasis("hertz", bad_raw, "440 Hz", 0.0, 127.0)
        with pytest.raises(problems.SpecError):
            grid_display.check_display("FREQ", "880 Hz", basis)


def test_lfo_rate_follows_timebase():
    def spec(timebase, text):
        params = {"RATE": {"display": text}}
        if timebase is not None:
            params["TIMEBASE"] = timebase
        return {"target": DEVICE, "modules": [{"name": "L", "type": "LFO", "x": 0, "y": 0, "params": params}]}

    host = FakeGrid()
    apply_grid(host, spec({"label": "Hertz"}, "2 Hz"))
    assert host.param("L", "RATE") == 2.0
    host = FakeGrid()
    apply_grid(host, spec(1, "1500 Hz"))
    assert host.param("L", "RATE") == pytest.approx(1.5)
    for timebase in (4, {"label": "Bar"}, None):  # None: the default timebase is quarter notes
        with pytest.raises(BridgeError):
            apply_grid(FakeGrid(), spec(timebase, "2 Hz"))


def test_lfo_rate_writes_raw_when_timebase_changes_despite_matching_pre_change_display():
    host = FakeGrid()
    host.add("LFO", "L", 0, 0)
    host.named("L")["params"]["TIMEBASE"]["value"] = 1  # Kilohertz
    host.named("L")["params"]["RATE"].update(value=0.01, display="10.0 Hz")
    spec = {
        "target": DEVICE,
        "modules": [
            {
                "name": "L",
                "type": "LFO",
                "x": 0,
                "y": 0,
                "params": {"TIMEBASE": {"label": "Hertz"}, "RATE": {"display": "10.0 Hz"}},
            }
        ],
    }
    result = apply_grid(host, spec)
    assert result["outcome"] == "applied"
    assert result["applied"]["paramsWritten"] == 2
    assert result["alreadyMatched"]["params"] == 0
    assert host.param("L", "TIMEBASE") == 0
    assert host.param("L", "RATE") == pytest.approx(10.0)
    host.calls.clear()
    assert apply_grid(host, spec)["outcome"] == "already_matched"
    assert host.writes() == []


@pytest.mark.parametrize("module", ["LFO", "S/H LFO"])
def test_lfo_rate_live_schema_overlays_spec_timebase(module):
    host = FakeGrid(version="9.9.9")
    host.add(module, "L", 0, 0)
    host.named("L")["params"]["TIMEBASE"]["value"] = 4  # Quarter note
    to_hz = {
        "target": DEVICE,
        "modules": [
            {
                "name": "L",
                "type": module,
                "x": 0,
                "y": 0,
                "params": {"TIMEBASE": {"label": "Hertz"}, "RATE": {"display": "4 Hz"}},
            }
        ],
    }
    res = apply_grid(host, to_hz)
    assert res["outcome"] == "applied"
    assert host.param("L", "TIMEBASE") == 0
    assert host.param("L", "RATE") == pytest.approx(4.0)

    # Kilohertz -> Hertz with same display text must convert under Hertz (10.0) and not skip via display match.
    host.named("L")["params"]["TIMEBASE"]["value"] = 1
    host.named("L")["params"]["RATE"].update(value=0.01, display="10.0 Hz")
    switch = {
        "target": DEVICE,
        "modules": [
            {
                "name": "L",
                "type": module,
                "x": 0,
                "y": 0,
                "params": {"TIMEBASE": {"label": "Hertz"}, "RATE": {"display": "10.0 Hz"}},
            }
        ],
    }
    res2 = apply_grid(host, switch)
    assert res2["outcome"] == "applied"
    assert host.param("L", "TIMEBASE") == 0
    assert host.param("L", "RATE") == pytest.approx(10.0)

    # Switching Hertz -> Quarter note with matching display text must reject rather than falsely match.
    host.named("L")["params"]["RATE"]["display"] = "10.0 Hz"
    bad_tb = {
        "target": DEVICE,
        "modules": [
            {
                "name": "L",
                "type": module,
                "x": 0,
                "y": 0,
                "params": {"TIMEBASE": 4, "RATE": {"display": "10.0 Hz"}},
            }
        ],
    }
    with pytest.raises(BridgeError) as err_tb:
        apply_grid(host, bad_tb)
    assert err_tb.value.error["reason"] == "invalid_params"

    # Bad enum label in live schema falls through to clean error.
    bad_label = {
        "target": DEVICE,
        "modules": [
            {
                "name": "L",
                "type": module,
                "x": 0,
                "y": 0,
                "params": {"TIMEBASE": {"label": "Bogus"}, "RATE": {"display": "4 Hz"}},
            }
        ],
    }
    with pytest.raises(BridgeError) as err_lbl:
        apply_grid(host, bad_label)
    assert err_lbl.value.error["reason"] == "invalid_params"


def test_midi_pitch_cutoff_display_is_converted_client_side():
    host = FakeGrid()
    apply_grid(
        host,
        {
            "target": DEVICE,
            "modules": [{"name": "F", "type": "SVF", "x": 0, "y": 0, "params": {"CUTOFF": {"display": "800 Hz"}}}],
        },
    )
    writes = [w for m, c in host.calls if m == "grid.parameters.set" for w in c["writes"]]
    assert writes[0]["value"] == pytest.approx(69 + 12 * math.log2(800 / 440))
    assert "display" not in writes[0]


@pytest.fixture
def docs_root(tmp_path, monkeypatch):
    directory = tmp_path / "resources" / "localization"
    directory.mkdir(parents=True)
    (directory / "Module-descriptions-resources.properties").write_text(
        "module-category.Filter.desc=Filters\n"
        "module.svf.desc=State variable filter\n"
        "module.low-pass.desc=Low-pass filter\n"
        "module-category.Math.desc=Math\n"
        "module.amplify.desc=Amplifier\n"
        "module.lag.desc=Lag\n"
        "module.attenuate.desc=Attenuator\n",
        encoding="utf-8",
    )
    (directory / "Modules-resources.properties").write_text("", encoding="utf-8")
    monkeypatch.setattr(grid_docs, "_cache", {})
    monkeypatch.setenv("BITWIG_INSTALLATION_ROOT", str(tmp_path))


def test_describe_exposes_schema_facts_scales_footprint_and_category(docs_root):
    desc = grid_docs.describe({"type": "Amplify"})
    value = next(p for p in desc["parameters"] if p["id"] == "VALUE")
    assert desc["footprint"] == {"width": 1, "height": 1}
    assert desc["category"] == "Math"
    assert value["rawScale"]["scale"] == "cbrt_gain"
    assert value["minimum"] == 0.0
    assert value["default"] == 1.0
    svf = grid_docs.describe({"type": "SVF"})
    assert next(p for p in svf["parameters"] if p["id"] == "TYPE")["options"][0] == {"value": 0, "label": "Low-pass"}
    lag = grid_docs.describe({"type": "Lag"})
    assert next(p for p in lag["parameters"] if p["id"] == "TIME")["rawScale"]["scale"] == "log10_seconds"
    attenuate = grid_docs.describe({"type": "Attenuate"})
    assert next(p for p in attenuate["parameters"] if p["id"] == "VALUE")["rawScale"]["scale"] == "linear_fraction"


def test_query_returns_category_and_finds_filters_by_category(docs_root):
    matches = grid_docs.describe({"query": "filter", "limit": 10})["matches"]
    assert all("category" in m for m in matches)
    assert {"SVF", "Low-pass"} <= {m["name"] for m in matches}


def test_filter_cutoff_mod_is_linear_and_oscillator_pitch_mod_is_cube_root():
    cutoff = raw_scales.SCALES["linear_st120"]
    assert raw_scales.RAW_SCALES[("Comb", "CUTOFF_MOD")].scale == "linear_st120"
    assert raw_scales.RAW_SCALES[("Sine", "PITCH_MOD")].scale == "cbrt_st120"
    assert fits(cutoff, 0.5, "60.00 st")
    assert fits(cutoff, 0.584804, "70.18 st")
    assert not fits(raw_scales.SCALES["cbrt_st120"], 0.5, "60.00 st")
    assert fits(raw_scales.SCALES["cbrt_st120"], 0.5, "15.00 st")
    for t in ("SVF", "Low-pass LD", "Low-pass MG", "Sallen-Key", "XP", "Rasp", "Ripple", "Comb", "Fizz"):
        assert raw_scales.RAW_SCALES[(t, "CUTOFF_MOD")].scale == "linear_st120", t
    assert raw_scales.convert("Comb", "CUTOFF_MOD", "60 st", (-1.0, 1.0)) == 0.5
    assert raw_scales.effective(cutoff, 0.5) == "60 st"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("\u22121.20 dB", (-1.2, "db", 0.005)),
        (".5 ms", (0.5, "ms", 0.05)),
        ("6 dB", (6.0, "db", 0.5)),
        ("12", None),
    ],
)
def test_the_shared_quantity_grammar(text, expected):
    assert quantity.parse(text) == expected


def test_each_end_point_is_converted_on_its_own_scale():
    db = raw_scales.SCALES["linear_db"]
    assert raw_scales.parse(db, "\u22121.20 dB") == pytest.approx((-1.2, -1.205, -1.195))
    assert raw_scales.parse(db, "5 ms") is None
    assert raw_scales.parse(db, "5") is None
    cbrt = raw_scales.SCALES["cbrt_seconds"]
    parsed = raw_scales.parse(cbrt, ".5 ms")
    assert parsed == pytest.approx((0.0005, 0.00045, 0.00055))
    assert parsed is not None
    base, lo, hi = parsed
    assert raw_scales.parse(cbrt, "250 ms") == pytest.approx((0.25, 0.2495, 0.2505))
    assert cbrt.to_raw(lo) < cbrt.to_raw(base) < cbrt.to_raw(hi)
