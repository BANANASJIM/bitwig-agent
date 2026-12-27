"""analysis_tree: reference ranges (schema, importer, emitter), comparison against ranges and a previous run, and
audio.compare. The acceptance test rebuilds kawaii-bass-v5's cmp_final table from data."""

import errno
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from audio_support import BPM, RATE, tone, write
from audio_support import run as run_analysis
from pydantic import ValidationError

from bitwig_agent.analysis_tree import audio_compare, compare, reference
from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.errors import BridgeError
from bitwig_agent.protocol import validate_call
from bitwig_agent.protocol.annotations import resolve
from bitwig_agent.protocol.base import leaf_rule_holds
from bitwig_agent.protocol.registry import TOOLS

FIXTURES = Path(__file__).parent / "fixtures" / "kawaii_v5_compare"
GENRES = ("future_pop", "house", "lofi_hiphop", "kawaii_cc", "jpop_vocal_pop", "ambient")
RHYTHM = ("onsets_per_bar", "sync_index", "offbeat16_share", "offbeat8_share", "micro_ms_sd", "swing_ratio")
BANDS = ("low_120_500", "mid_500_2k", "himid_2k_6k", "high_6k_16k")
ROWS = {  # table label -> (field of the reference, where the value sits in a cmp_final.json entry)
    "integrated LUFS": ("integrated_lufs", ("audio", "loudness", "integrated_lufs")),
    "LRA LU": ("lra_lu", ("audio", "loudness", "lra_lu")),
    "PLR dB": ("plr_db", ("audio", "loudness", "plr_db")),
    "PSR dB": ("psr_db", ("audio", "loudness", "psr_db")),
    "max short-term LUFS": ("max_short_term_lufs", ("audio", "loudness", "max_short_term_lufs")),
    "spectral tilt dB/oct": ("spectral_tilt_db_per_oct", ("audio", "spectrum", "tilt_db_per_oct_100_10k")),
    "first drop fraction": ("first_drop_fraction", ("audio", "structure", "first_drop_fraction")),
    "high-energy 4-bar share": ("high_energy_4bar_fraction", ("audio", "structure", "high_energy_4bar_fraction")),
    "duration s": ("duration_s", ("audio", "duration_s")),
    **{
        f"side frac {b}": (f"stereo_side_fraction_by_band.{b}", ("audio", "stereo_by_band", b, "side_fraction"))
        for b in BANDS
    },
    **{f"rhythm {k}": (k, ("rhythm", k)) for k in RHYTHM},
}
MARKS = {"in": "in", "low": "LOW", "high": "HIGH"}


def table():
    """cmp_final.txt as {label: (values, {genre label: (range text, marks)})}."""
    lines = (FIXTURES / "cmp_final.txt").read_text(encoding="utf-8").splitlines()
    header = [c.strip() for c in lines[0].strip("|").split("|")]
    out = {}
    for line in lines[2:]:
        cells = [c.strip() for c in line.strip("|").split("|")]
        genres = {}
        for name, cell in zip(header[3:], cells[3:], strict=True):
            parsed = re.fullmatch(r"(\S+) \((\S+)\)", cell)
            genres[name.removesuffix(" min..max")] = parsed.groups() if parsed else None
        out[cells[0]] = (cells[1:3], genres)
    return out


def is_stat(node: Any) -> bool:
    return (
        isinstance(node, Mapping)
        and all(
            isinstance(node.get(k), int | float) and not isinstance(node.get(k), bool) for k in ("min", "max", "median")
        )
        and isinstance(node.get("n"), int)
    )


def stats_in(node: Mapping[str, Any], prefix: str, aliases: Mapping[str, str]) -> dict[str, reference.Stat]:
    found: dict[str, reference.Stat] = {}
    for key, child in node.items():
        path = f"{prefix}.{key}" if prefix else key
        if is_stat(child):
            found[aliases.get(path, path)] = reference.Stat(**{k: child[k] for k in ("min", "max", "median", "n")})
        elif isinstance(child, Mapping):
            found.update(stats_in(child, path, aliases))
    return found


def import_summary(
    summary: Mapping[str, Any], *, label: str, level: str = "mix", aliases: Mapping[str, str] | None = None
) -> reference.Reference:
    """One external summary as a reference level. Every {min, max, median, n} object at any depth is a range,
    named by its dotted path, or by `aliases[path]` where the summary's name differs from the metric field's."""
    stats = stats_in(summary, "", aliases or {})
    if not stats:
        raise ValueError("the summary holds no {min, max, median, n} range")
    return reference.Reference(source=reference.Source(kind="external", label=label), levels={level: stats})


def genre_reference(genre):
    """The summary's ranges, with the rhythm ranges emitted from the reference tracks' own measurements."""
    summary = json.loads((FIXTURES / "summary.json").read_text(encoding="utf-8"))[genre]
    imported = import_summary(summary, label=f"summary {genre}")
    runs = json.loads((FIXTURES / "rhythm_runs.json").read_text(encoding="utf-8"))[genre]
    emitted = reference.emit([{"mix": run} for run in runs], label=genre)
    return {**imported.level("mix"), **emitted.level("mix")}


def test_cmp_final_is_reproduced_cell_by_cell_from_reference_data():
    measured = json.loads((FIXTURES / "cmp_values.json").read_text(encoding="utf-8"))
    expected = table()
    assert set(expected) == set(ROWS)
    checked = 0
    for genre in GENRES:
        ranges = genre_reference(genre)
        for label, (field, path) in ROWS.items():
            texts, cells = expected[label][0], expected[label][1][genre]
            marks = []
            for name in ("v4", "v5"):
                value = measured[name]
                for step in path:
                    value = value[step]
                marks.append(value)
            assert [str(v) for v in marks] == texts  # the measured values are the table's
            rows = compare.against(
                dict(zip(("v4", "v5"), marks, strict=True)), {"v4": ranges[field], "v5": ranges[field]}
            )
            if cells is None:
                assert field not in ranges
                continue
            stat = ranges[field]
            assert f"{stat.min:.2f}..{stat.max:.2f}" == cells[0]
            assert "/".join(MARKS[row.verdict] for row in rows) == cells[1]
            checked += 1
    assert checked >= 100


def test_a_stat_needs_ordered_values_and_a_reference_a_known_version_and_source():
    with pytest.raises(ValidationError, match="min <= median <= max"):
        reference.Stat(min=1, max=2, median=3, n=1)
    with pytest.raises(ValidationError, match="p10 must not exceed p90"):
        reference.Stat(min=0, max=9, median=5, n=3, p10=6, p90=4)
    with pytest.raises(ValidationError, match="inside"):
        reference.Stat(min=0, max=9, median=5, n=3, p10=-1)
    with pytest.raises(ValueError, match="not a version 1 reference"):
        reference.parse('{"version": 2, "source": {"kind": "runs", "label": "x"}, "levels": {}}')
    ref = reference.from_targets({"loudness.plrLu": {"min": 6, "max": 10}}, level="mix")
    assert reference.parse(reference.dump(ref)) == ref
    with pytest.raises(ValueError, match="no level 'bus'"):
        ref.level("bus")


def test_a_percentile_of_equal_values_stays_inside_min_and_max():
    stat = reference.stat_of([0.01, 0.01])
    assert (stat.p10, stat.p90) == (0.01, 0.01)


def test_emit_builds_ranges_over_the_runs_that_measured_each_field():
    runs: list[dict[str, dict[str, float | None]]] = [
        {"mix": {"a": 1.0, "b": 5.0}, "cat:kick": {"a": 9.0}},
        {"mix": {"a": 3.0, "b": None, "c": float("nan")}},
        {"mix": {"a": 2.0, "b": True}},
    ]
    ref = reference.emit(runs, label="three runs")
    a = ref.levels["mix"]["a"]
    assert (a.min, a.median, a.max, a.n, a.p10, a.p90) == (1, 2, 3, 3, 1.2, 2.8)
    b = ref.levels["mix"]["b"]
    assert (b.n, b.p10, b.p90) == (1, None, None)
    assert "c" not in ref.levels["mix"]
    assert ref.levels["cat:kick"]["a"].n == 1
    with pytest.raises(ValueError, match="no measured value"):
        reference.emit([{"mix": {"a": None}}], label="empty")


def test_flatten_keeps_the_finite_numbers_the_resolution_table_declares_by_path():
    envelope = {
        "sampleRate": 48000,
        "integratedLufs": -9.5,
        "durationSeconds": 5.0,
        "gating": {"blocks": 12, "x": {"y": 1}},
        "flag": True,
        "bad": float("inf"),
        "windows": [{"rms": 1}],
        "startSeconds": 0.0,
    }
    declared = {"resolution": {"integratedLufs": 0.01, "bad": 0.01, "flag": 1, "x": 1}}
    # the nearest enclosing declared name counts (gating.x.y takes x); echoes and counts have no entry
    assert compare.flatten(envelope, "loudness", declared) == {
        "loudness.integratedLufs": -9.5,
        "loudness.gating.x.y": 1.0,
    }
    assert compare.flatten(envelope, "loudness") == {}


def test_flatten_addresses_the_items_of_a_band_list_by_name_and_skips_edges_and_configuration():
    envelope = {
        "stepBeats": 1.0,
        "bands": [
            {"band": "0-120", "loHz": 0, "hiHz": 120, "medianDipDb": -11.5, "envelopeDb": [1, 2], "recovery": None},
            {"band": "120-500", "loHz": 120, "hiHz": 500, "medianDipDb": -8.0},
        ],
        "other": [{"band": "x", "v": 1}],
    }
    assert compare.flatten(envelope, "pump", {"resolution": {"medianDipDb": 0.01, "v": 1}}) == {
        "pump.bands[0-120].medianDipDb": -11.5,
        "pump.bands[120-500].medianDipDb": -8.0,
    }


def stat(lo, hi):
    return reference.Stat(min=lo, max=hi, median=(lo + hi) / 2, n=2)


def test_every_range_gets_a_row_and_a_field_that_was_not_measured_is_unknown():
    ranges = {"a": stat(2, 4), "b": stat(2, 4), "c": stat(2, 4), "d": stat(2, 4), "e": stat(2, 2), "f": stat(0, 1)}
    rows = compare.against({"a": 2.0, "b": 4.0, "c": 1.0, "e": 3.0, "g": 9.0}, ranges)
    assert [(r.field, r.verdict) for r in rows] == [
        ("a", "in"),
        ("b", "in"),
        ("c", "low"),
        ("d", "unknown"),
        ("e", "high"),
        ("f", "unknown"),
    ]
    assert [(r.distance, r.range_widths) for r in rows] == [(0, 0), (0, 0), (1, 0.5), (0, 0), (1, None), (0, 0)]
    assert compare.summarize(rows) == {"in": 2, "low": 1, "high": 1, "unknown": 2}


def test_the_noise_is_twice_the_repeat_difference_but_at_least_the_resolution():
    assert compare.noise_threshold(4.0, 3.9) == pytest.approx(0.2)
    assert compare.noise_threshold(4.0, 4.0, 0.3) == 0.3


@pytest.mark.parametrize(
    ("before", "after", "noise", "stat_", "verdict"),
    [
        (6.4, 6.4, None, None, "unchanged"),
        (6.4, 6.5, None, None, "unknown_noise"),
        (4.1, 1.2, 4.0, None, "within_noise"),
        (18.1, 14.0, 0.3, None, "moved"),
        (18.1, 14.0, 0.3, stat(2, 10), "improved"),
        (14.0, 8.0, 0.3, stat(2, 10), "closed"),
        (8.0, 12.0, 0.3, stat(2, 10), "worsened"),
        (3.0, 6.0, 0.3, stat(2, 10), "moved"),
    ],
)
def test_a_delta_is_judged_against_the_noise_and_the_range(before, after, noise, stat_, verdict):
    assert compare.delta(before, after, stat=stat_, noise=noise) == {
        "before": before,
        "after": after,
        "noise": noise,
        "verdict": verdict,
    }
    assert compare.delta(1.0, 1.04, noise=0.5, resolution=0.05)["verdict"] == "unchanged"


def test_one_rounding_step_is_noise_not_a_move():
    assert compare.delta(-16.0, -16.01, noise=0.01, resolution=0.01)["verdict"] == "unchanged"
    assert compare.delta(-16.0, -16.02, noise=0.02, resolution=0.01)["verdict"] == "within_noise"
    assert compare.delta(-16.0, -16.03, noise=0.02, resolution=0.01)["verdict"] == "moved"
    assert compare.delta(-16.0, -16.01, noise=0.01)["verdict"] == "within_noise"
    assert compare.noise_threshold(-16.0, -16.01, 0.0) == 0.02


def test_findings_take_song_diffs_shape_and_rank_by_range_widths_and_share():
    where = compare.Where("mix", "ext", {"a": "dB"}, {"file": "/x.wav"})
    rows = {r.field: r for r in compare.against({"a": 10.0, "b": 0.0, "d": 5.0}, {k: stat(2, 4) for k in "abcd"})}
    found = [compare.finding(rows[k], where, section=s) for k, s in (("a", "drop"), ("b", None), ("c", None))]
    first = found[0]
    assert first == {
        "id": "mix.drop.a",
        "node": "mix",
        "section": "drop",
        "field": "a",
        "kind": "different",
        "value": 10.0,
        "range": {"lo": 2, "hi": 4, "median": 3.0, "source": "ext"},
        "verdict": "high",
        "refs": {"file": "/x.wav"},
        "suggestion": None,
        "deviation": {"units": "dB", "amount": 6.0, "rangeWidths": 3.0},
    }
    assert found[2]["kind"] == "unknown"
    assert "deviation" not in found[2]
    assert "delta" in compare.finding(rows["a"], where, change={"verdict": "moved"})
    shared = compare.finding(rows["b"], where)
    shared["attribution"] = {"parent": "mix", "share": 0.25}
    assert [f["id"] for f in compare.rank([found[2], shared, first, found[1]])] == [
        "mix.drop.a",
        "mix.-.b",
        "mix.-.b",
        "mix.-.c",
    ]


def test_audio_compare_arguments_need_something_to_compare_with():
    ok = {"a": "/tmp/a.wav", "reference": "/tmp/ref.json"}
    assert validate_call("audio.compare", ok)[0] == ok
    for bad in (
        {"a": "/tmp/a.wav"},
        {"a": "/tmp/a.wav", "repeat": "/tmp/r.wav", "reference": "/tmp/ref.json"},
        {"a": "/tmp/a.wav", "targets": {"loudness.x": {"min": 3, "max": 1}}},
        {"a": "/tmp/a.wav", "targets": {"dynamics.crestFactorDb": {"min": 1, "max": 3}}},  # dynamics is not measured
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.txt"},
        {"a": "/tmp/a.txt", "reference": "/tmp/ref.json"},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "overwrite": True},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "emitReference": "/tmp/out.json"},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "startBeat": 1},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "modes": ["pump"]},
        {"reference": "/tmp/ref.json"},
    ):
        with pytest.raises(ValueError):  # noqa: PT011 - pydantic's ValidationError is one
            validate_call("audio.compare", bad)
    named = {"a": "/tmp/a.wav", "targets": {"pump.x": {"min": 1, "max": 3}}, "modes": ["pump"], "bpm": 120}
    assert validate_call("audio.compare", named)[0] == named


def test_exporting_a_reference_is_a_write_and_comparing_stays_a_read():
    assert resolve("audio.compare", TOOLS["audio.compare"].annotations).read_only
    export = resolve("audio.exportReference", TOOLS["audio.exportReference"].annotations)
    assert (export.read_only, export.destructive) == (False, True)
    ok = {"paths": ["/tmp/a.wav", "/tmp/b.flac"], "outPath": "/tmp/ref.json", "overwrite": True}
    assert validate_call("audio.exportReference", ok)[0] == ok
    sections = [{"name": "s", "startSeconds": 0, "endSeconds": 1}]
    for bad in (
        {"paths": [], "outPath": "/tmp/ref.json"},
        {"paths": ["/tmp/a.m4a"], "outPath": "/tmp/ref.json"},
        {"paths": ["/tmp/a.wav"], "outPath": "/tmp/ref.txt"},
        {"paths": ["/tmp/a.wav"], "outPath": "/tmp/ref.json", "sections": sections},
        {"paths": ["/tmp/a.wav"], "outPath": "/tmp/ref.json", "modes": ["pump"]},
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            validate_call("audio.exportReference", bad)


def pumping(depth_db, seconds=6.0):
    """A tone ducked by depth_db for 150 ms after each beat of the 120 bpm grid."""
    x = tone(seconds, -12.0)
    t = np.arange(len(x)) / RATE
    ducked = (t % (60 / BPM)) < 0.15
    return x * np.where(ducked, 10 ** (-depth_db / 20), 1.0)


async def run(args):
    envelope = await invoke("audio.compare", args)
    assert isinstance(envelope, Result), envelope
    return envelope.result


async def refusal(args, method="audio.compare"):
    envelope = await invoke(method, args)
    assert isinstance(envelope, Error), envelope
    return envelope.error["message"]


@pytest.fixture
def renders(tmp_path):
    def make(name, db):
        x = tone(5, db)
        return str(write(tmp_path / name, x, x))

    silent = np.zeros(5 * RATE)
    return {
        "quiet": make("quiet.wav", -20),
        "loud": make("loud.wav", -6),
        "loud2": make("loud2.wav", -6.1),
        "silent": str(write(tmp_path / "silent.wav", silent, silent)),
        "flat": str(write(tmp_path / "flat.wav", tone(6, -12), tone(6, -12))),
        "pumped": str(write(tmp_path / "pumped.wav", pumping(12), pumping(12))),
    }


def test_the_numbers_come_out_of_real_envelopes_with_their_units_and_resolution(renders):
    results = {m: run_analysis(renders["pumped"], mode=m, bpm=BPM) for m in ("loudness", "stereo", "pump", "dynamics")}
    measured = compare.measurements(results)
    values = measured.values[None]
    assert values["loudness.integratedLufs"] == results["loudness"]["integratedLufs"]
    row = next(r for r in results["pump"]["bands"] if "medianDipDb" in r)
    band = f"pump.bands[{row['band']}].medianDipDb"
    assert values[band] == row["medianDipDb"]
    assert any(n.startswith("stereo.bands[") and n.endswith("].sideFraction") for n in values)
    assert "loudness.sampleRate" not in values
    assert not any(n.endswith(("loHz", "hiHz", "stepBeats")) for n in values)
    undeclared = ("durationSeconds", "beatsPerBar", "downbeats", "gating.", "blocks")  # echoes and counts, not audio
    assert not any(u in n for n in values for u in undeclared)
    assert all(measured.resolution.get(n) is not None for n in values)
    assert (measured.units[band], measured.resolution[band]) == ("dB re reference level", 0.01)
    assert measured.units["loudness.integratedLufs"] == "LUFS"
    assert measured.resolution["loudness.integratedLufs"] == 0.01


@pytest.mark.anyio
async def test_a_target_that_could_not_be_measured_is_unknown_and_never_passes(renders):
    targets = {"loudness.integratedLufs": {"min": -12, "max": -8}}
    out = await run({"a": renders["silent"], "targets": targets})  # silence has no integrated loudness
    assert out["pass"] is False
    assert out["summary"] == {"in": 0, "low": 0, "high": 0, "unknown": 1}
    (finding,) = out["findings"]
    assert (finding["kind"], finding["value"], finding["field"]) == ("unknown", None, "loudness.integratedLufs")
    absent = await run({"a": renders["loud"], "targets": {"loudness.nothingLikeThis": {"min": 0, "max": 1}}})
    assert (absent["pass"], absent["summary"]["unknown"]) == (False, 1)
    inside = await run({"a": renders["loud"], "targets": {"loudness.integratedLufs": {"min": -8, "max": -4}}})
    assert (inside["pass"], inside["summary"]["unknown"]) == (True, 0)


@pytest.mark.anyio
async def test_compare_reads_per_band_pump_and_stereo_fields_and_tells_different_pumping_apart(renders, tmp_path):
    base = {
        "a": renders["flat"],
        "b": renders["pumped"],
        "repeat": renders["flat"],
        "modes": ["pump", "stereo"],
        "bpm": BPM,
    }
    out = await run(base)
    moved = {d["field"]: d for d in out["deltas"]}
    dips = [f for f in moved if f.startswith("pump.bands[") and f.endswith(".medianDipDb")]
    assert dips
    assert all(moved[f]["after"] < moved[f]["before"] for f in dips)
    assert {f for f in moved if f.startswith("pump.") and not f.startswith("pump.bands[")} <= {"pump.bands"}
    same = await run({**base, "b": renders["flat"]})
    assert not [d for d in same["deltas"] if d["field"].startswith("pump.bands[")]
    ref = tmp_path / "ref.json"
    export = {"paths": [renders["flat"]], "outPath": str(ref), "modes": ["pump"], "bpm": BPM}
    envelope = await invoke("audio.exportReference", export)
    assert isinstance(envelope, Result), envelope
    flat_pass = await run({"a": renders["flat"], "reference": str(ref), "modes": ["pump"], "bpm": BPM})
    pumped = await run({"a": renders["pumped"], "reference": str(ref), "modes": ["pump"], "bpm": BPM})
    assert flat_pass["pass"] is True
    assert pumped["pass"] is False
    assert all(f["field"].startswith("pump.bands[") for f in pumped["findings"])


@pytest.mark.anyio
async def test_audio_compare_ranks_what_is_outside_the_targets(renders):
    out = await run(
        {
            "a": renders["loud"],
            "targets": {
                "loudness.integratedLufs": {"min": -23, "max": -14},
                "dynamics.crestFactorDb": {"min": 0, "max": 10},
            },
            "modes": ["loudness", "dynamics"],
        }
    )
    assert out["pass"] is False
    (finding,) = [f for f in out["findings"] if f["field"] == "loudness.integratedLufs"]
    assert (finding["verdict"], finding["range"]["source"], finding["deviation"]["units"]) == (
        "high",
        "request",
        "LUFS",
    )
    assert out["summary"]["in"] >= 1
    assert "dynamics.crestFactorDb" not in [f["field"] for f in out["findings"]]
    assert "loudness.truePeakDbtp" in out["unranged"]
    assert "b" not in out
    assert out["truncated"] == 0


@pytest.mark.anyio
async def test_audio_compare_reads_a_reference_file_and_merges_targets_over_it(renders, tmp_path):
    ref = import_summary(
        {
            "loudness": {"integratedLufs": {"min": -23, "max": -14, "median": -18, "n": 3}},
            "dynamics": {"plrLu": {"min": 1, "max": 2, "median": 1, "n": 1}},
            "rhythm": {"swing": {"min": 1, "max": 2, "median": 1, "n": 1}},
        },
        label="ext",
    )
    path = tmp_path / "ref.json"
    path.write_text(reference.dump(ref), encoding="utf-8")
    args = {"a": renders["loud"], "reference": str(path)}
    out = await run(args)
    assert (out["findings"][0]["range"]["source"], out["pass"]) == ("ext", False)
    assert out["unmeasuredRanges"] == ["dynamics.plrLu", "rhythm.swing"]  # their modes were not measured
    merged = await run({**args, "targets": {"loudness.integratedLufs": {"min": -8, "max": -4}}})
    assert (merged["pass"], merged["findings"]) == (True, [])
    assert "the reference has no level 'bus'" in await refusal({**args, "level": "bus"})
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert "reference: not a version 1 reference" in await refusal({**args, "reference": str(bad)})
    assert "reference:" in await refusal({**args, "reference": str(tmp_path / "none.json")})
    other = await run({**args, "level": "bus", "targets": {"loudness.integratedLufs": {"min": -8, "max": -4}}})
    assert other["pass"] is True


@pytest.mark.anyio
async def test_audio_compare_judges_a_change_against_the_repeat_render_noise(renders):
    targets = {"loudness.integratedLufs": {"min": -23, "max": -14}}
    unknown = await run({"a": renders["quiet"], "b": renders["loud"], "targets": targets})
    assert unknown["findings"][0]["delta"]["verdict"] == "unknown_noise"
    assert unknown["quiet"]["unknown_noise"] > 1  # the other fields are counted, not dropped
    out = await run({"a": renders["quiet"], "b": renders["loud"], "repeat": renders["quiet"], "targets": targets})
    assert out["findings"][0]["delta"]["verdict"] == "worsened"
    assert out["pass"] is False
    moved = {d["field"]: d for d in out["deltas"]}
    assert moved["loudness.shortTermMaxLufs"]["verdict"] == "moved"
    assert out["b"] == renders["loud"]
    assert out["findings"][0]["refs"] == {"file": renders["loud"]}
    same = await run({"a": renders["loud"], "b": renders["loud2"], "repeat": renders["loud2"]})
    assert (same["pass"], same["findings"], same["deltas"]) == (True, [], [])  # a 0.1 dB move is within the noise
    assert same["quiet"]["within_noise"] > 0
    assert sum(same["quiet"].values()) > 0
    closer = await run({"a": renders["loud"], "b": renders["quiet"], "targets": targets})
    assert (closer["pass"], closer["findings"], closer["deltas"]) == (True, [], [])
    # durationSeconds is not a measurement, so it is not among the compared fields
    assert (closer["quiet"]["unknown_noise"], closer["quiet"]["within_noise"]) == (5, 0)


@pytest.mark.anyio
async def test_the_noise_floor_is_at_least_the_metric_resolution(renders):
    out = await run({"a": renders["loud"], "b": renders["loud"], "repeat": renders["loud"]})
    assert out["quiet"]["unchanged"] == sum(out["quiet"].values()) > 0
    again = await run({"a": renders["loud"], "b": renders["loud2"], "repeat": renders["loud"]})
    assert {d["field"]: d["noise"] for d in again["deltas"]}["loudness.integratedLufs"] == 0.01


@pytest.mark.anyio
async def test_audio_compare_sections_and_limit(renders):
    sections = [
        {"name": "one", "startSeconds": 0, "endSeconds": 2},
        {"name": "two", "startSeconds": 2, "endSeconds": 4},
    ]
    targets = {"loudness.integratedLufs": {"min": -23, "max": -14}, "loudness.truePeakDbtp": {"min": -30, "max": -20}}
    out = await run({"a": renders["loud"], "sections": sections, "targets": targets, "limit": 1})
    assert (len(out["findings"]), out["truncated"]) == (1, 3)
    assert out["findings"][0]["section"] in {"one", "two"}
    every = await run({"a": renders["loud"], "sections": sections, "targets": targets})
    assert sorted((f["section"], f["field"]) for f in every["findings"]) == [
        ("one", "loudness.integratedLufs"),
        ("one", "loudness.truePeakDbtp"),
        ("two", "loudness.integratedLufs"),
        ("two", "loudness.truePeakDbtp"),
    ]


@pytest.mark.anyio
async def test_audio_compare_writes_nothing_and_export_reference_writes_the_ranges(renders, tmp_path):
    before = sorted(p.name for p in tmp_path.iterdir())
    await run({"a": renders["loud"], "b": renders["loud2"], "targets": {"loudness.x": {"min": 0, "max": 1}}})
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    path = tmp_path / "emitted.json"
    export = {"paths": [renders["loud"], renders["loud2"]], "outPath": str(path), "level": "bus"}
    envelope = await invoke("audio.exportReference", export)
    assert isinstance(envelope, Result), envelope
    assert envelope.result["files"] == 2
    assert leaf_rule_holds(envelope.result)
    built = reference.load(str(path))
    assert built.source.kind == "runs"
    assert built.levels["bus"]["loudness.integratedLufs"].n == 2
    assert envelope.result["fields"] == len(built.levels["bus"])
    assert "exists" in await refusal(export, "audio.exportReference")
    again = await invoke("audio.exportReference", {**export, "overwrite": True})
    assert isinstance(again, Result), again


def drum_stem(path, gain=1.0):
    """Eight 120 bpm beats of decaying hits: keys 36 at 3 kHz, 37 at 200 Hz."""
    x = np.zeros(8 * RATE)
    for i in range(8):
        start, n = i * RATE // 2, RATE // 5
        t = np.arange(n) / RATE
        x[start : start + n] += gain * 0.5 * np.exp(-t * 20) * np.sin(2 * np.pi * (200 if i % 2 else 3000) * t)
    return str(write(path, x, x))


HITS = [{"beat": i, "key": 36 + i % 2} for i in range(8)]


def test_spectrum_bands_are_addressed_by_centre_and_hit_pads_by_key(tmp_path):
    stem = drum_stem(tmp_path / "stem.wav")
    measured = compare.measurements(
        {
            "spectrum": run_analysis(stem, mode="spectrum", bpm=BPM),
            "hits": run_analysis(stem, mode="hits", bpm=BPM, hits=HITS),
        }
    )
    values = measured.values[None]
    assert any(n.startswith("spectrum.ltasDb[1000]") for n in values)
    assert "spectrum.tiltDbPerOctave" in values
    assert "hits.pads[36].features.peakDb" in values
    assert any(n.startswith("hits.pads[37].features.thirdOctaveDb[") for n in values)
    assert values["hits.pads[36].features.bandShares.2000-6000"] == 1.0
    assert not any(n.startswith("hits.params") or n.endswith("spikeDb") for n in values)
    assert (measured.units["spectrum.ltasDb[1000]"], measured.resolution["spectrum.ltasDb[1000]"]) == (
        "dB re total power",
        0.01,
    )
    assert measured.resolution["hits.pads[36].features.peakDb"] == 0.01
    assert measured.resolution["hits.pads[36].features.bandShares.2000-6000"] == 0.0001
    assert measured.units["hits.pads[36].features.centroidHz"] == "Hz"


def test_the_centres_stated_once_serve_every_section(tmp_path):
    stem = drum_stem(tmp_path / "stem.wav")
    sections = [{"name": "one", "startBeat": 0, "endBeat": 4}, {"name": "two", "startBeat": 4, "endBeat": 8}]
    result = run_analysis(stem, mode="spectrum", bpm=BPM, sections=sections)
    assert "ltasCentersHz" not in result["sections"][0]
    measured = compare.measurements({"spectrum": result})
    assert measured.scopes() == ["one", "two"]
    assert any(n.startswith("spectrum.ltasDb[1000]") for n in measured.values["two"])


@pytest.mark.anyio
async def test_a_silent_render_is_unknown_in_the_spectrum_and_hit_ranges_and_never_passes(tmp_path):
    z = np.zeros(8 * RATE)
    silent = str(write(tmp_path / "silent.wav", z, z))
    targets = {
        "spectrum.hfP99Db": {"min": -60, "max": -20},
        "spectrum.hfP99MinusP50Db": {"min": 0, "max": 30},
        "spectrum.hfSpikes": {"min": 0, "max": 5},
        "hits.pads[36].features.peakDb": {"min": -20, "max": 0},
    }
    out = await run({"modes": ["spectrum", "hits"], "bpm": BPM, "hits": HITS, "a": silent, "targets": targets})
    assert out["pass"] is False
    assert out["summary"] == {"in": 0, "low": 0, "high": 0, "unknown": 4}
    assert {f["kind"] for f in out["findings"]} == {"unknown"}


@pytest.mark.anyio
async def test_the_meter_reaches_the_downbeats_the_compare_measures(tmp_path):
    x = tone(8, -30)
    for beat in range(0, 16, 3):  # an accent on the downbeat of every 3/4 bar
        begin = beat * RATE // 2
        x[begin : begin + RATE // 20] += tone(0.05, -6)
    path = str(write(tmp_path / "waltz.wav", x, x))
    target = {"dynamics.downbeatPunchMedianDb": {"min": 100, "max": 200}}
    base = {"modes": ["dynamics", "spectrum", "pump"], "bpm": BPM, "a": path, "targets": target}
    values = {}
    for bar in (4, 3):
        meter = {} if bar == 4 else {"beatsPerBar": bar}
        out = await run({**base, **meter})  # pump is not given the meter: audio.analyze would refuse it there
        values[bar] = next(f["value"] for f in out["findings"] if f["field"] == "dynamics.downbeatPunchMedianDb")
    assert values[3] > values[4] + 10


def test_beats_per_bar_is_a_property_of_the_song_that_needs_a_grid_and_a_mode_that_reads_it():
    base = {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "modes": ["dynamics"], "bpm": 120, "beatsPerBar": 3}
    assert validate_call("audio.compare", base)[0] == base
    export = {"paths": ["/tmp/a.wav"], "outPath": "/tmp/ref.json", "modes": ["spectrum"], "bpm": 120, "beatsPerBar": 7}
    assert validate_call("audio.exportReference", export)[0] == export
    no_grid = {k: v for k, v in base.items() if k != "bpm"}
    for bad in (no_grid, {**base, "modes": ["pump", "stereo"]}):
        with pytest.raises(ValueError, match="beatsPerBar needs bpm or tempoChanges and a mode"):
            validate_call("audio.compare", bad)


@pytest.mark.anyio
async def test_audio_compare_reads_spectrum_and_hit_pad_fields(tmp_path):
    loud, quiet = drum_stem(tmp_path / "loud.wav"), drum_stem(tmp_path / "quiet.wav", gain=0.25)
    base = {"modes": ["spectrum", "hits"], "bpm": BPM, "hits": HITS}
    out = await run({**base, "a": loud, "b": quiet, "repeat": loud})
    moved = {d["field"]: d for d in out["deltas"]}
    peak = moved["hits.pads[36].features.peakDb"]
    assert peak["after"] < peak["before"]
    assert peak["verdict"] == "moved"
    assert moved["spectrum.hfP99Db"]["after"] < moved["spectrum.hfP99Db"]["before"]  # ltasDb is relative to the total
    target = {"hits.pads[36].features.peakDb": {"min": -3, "max": 0}}
    checked = await run({**base, "a": quiet, "targets": target})
    assert [(f["field"], f["verdict"]) for f in checked["findings"]] == [("hits.pads[36].features.peakDb", "low")]
    missing = await run({**base, "a": quiet, "targets": {"hits.pads[99].features.peakDb": {"min": 0, "max": 1}}})
    assert (missing["pass"], missing["summary"]["unknown"]) == (False, 1)  # no pad 99 was measured


def test_the_tempo_is_the_one_given_and_a_beat_grid_without_it_is_refused():
    a = {"a": "/tmp/a.wav", "reference": "/tmp/ref.json"}
    changes = [[0, 120], [8, 90]]
    ok = {**a, "modes": ["pump", "loudness"], "tempoChanges": changes, "startBeat": 1}
    assert validate_call("audio.compare", ok)[0] == ok
    export = {"paths": ["/tmp/a.wav"], "outPath": "/tmp/ref.json", "modes": ["pump"], "tempoChanges": changes}
    assert validate_call("audio.exportReference", export)[0] == export
    hits = {**a, "modes": ["hits"], "hits": HITS}
    for bad, why in (
        ({**a, "modes": ["pump"]}, "pump need a beat grid"),
        ({**a, "startBeat": 1}, "beats need a beat grid"),
        ({**a, "bpm": 120, "tempoChanges": changes}, "bpm or tempoChanges, not both"),
        ({**a, "tempoChanges": [[4, 120], [0, 90]]}, "increasing beat order"),
        (hits, "beats need a beat grid"),
        ({**hits, "hits": [{"seconds": 1}], "modes": ["loudness"]}, "give them with it, and only with it"),
        ({**a, "modes": ["hits"]}, "give them with it, and only with it"),
        (
            {**a, "modes": ["dynamics"], "targets": {"dynamics.downbeatPunchMedianDb": {"min": 4, "max": 9}}},
            "beat grid",
        ),
    ):
        with pytest.raises(ValueError, match=why):
            validate_call("audio.compare", bad)
    for good in (
        {**hits, "bpm": 120},
        {**hits, "hits": [{"seconds": 1}]},
        {**a, "modes": ["dynamics"], "targets": {"dynamics.downbeatPunchMedianDb": {"min": 4, "max": 9}}, "bpm": 120},
    ):
        validate_call("audio.compare", good)
    with pytest.raises(ValueError, match="beat grid"):
        validate_call("audio.exportReference", {k: v for k, v in export.items() if k != "tempoChanges"})


@pytest.mark.anyio
async def test_a_tempo_map_gives_the_same_grid_and_a_range_that_needs_a_grid_is_refused_without_one(renders, tmp_path):
    base = {"a": renders["pumped"], "b": renders["flat"], "repeat": renders["pumped"], "modes": ["pump"]}
    by_bpm = await run({**base, "bpm": BPM})
    by_map = await run({**base, "tempoChanges": [[0, BPM]]})
    assert by_map["deltas"] == by_bpm["deltas"] != []
    ref = reference.from_targets({"dynamics.downbeatPunchMedianDb": {"min": 4, "max": 9}}, level="mix")
    path = tmp_path / "grid.json"
    path.write_text(reference.dump(ref), encoding="utf-8")
    message = await refusal({"a": renders["flat"], "reference": str(path), "modes": ["dynamics"]})
    assert "need a beat grid" in message
    with_tempo = await run({"a": renders["flat"], "reference": str(path), "modes": ["dynamics"], "bpm": BPM})
    assert with_tempo["summary"]["in"] + with_tempo["summary"]["low"] + with_tempo["summary"]["high"] == 1


# Noise floors of an A/A calibration


def measured(**fields):
    return compare.Measured({None: dict(fields)}, {}, {"x": 0.5})


def test_noise_floors_are_twice_the_difference_of_two_renders_or_the_resolution_per_field():
    first, again = measured(x=-10.0, y=1.0, only_first=3.0), measured(x=-10.2, y=1.0, only_again=4.0)
    assert compare.noise_floors([first, again]) == {"x": 0.5, "y": 0.0}  # x: 0.4 is under the resolution 0.5


def test_noise_floors_take_the_largest_difference_over_all_pairs_of_renders():
    renders = [measured(x=-10.0, y=1.0), measured(x=-10.4, y=1.0), measured(x=-11.0, y=1.0)]
    # x: the pairs differ by 0.4, 1.0 and 0.6, so the floor is 2.0 (the last pair does not set it alone)
    assert compare.noise_floors(renders) == {"x": 2.0, "y": 0.0}


def test_a_calibrations_floors_judge_the_change_in_place_of_a_repeat_render():
    before, after = measured(x=-10.0, y=1.0, z=5.0), measured(x=-8.0, y=1.0, z=7.0)
    found = compare.changes(before, after, None, {}, {"x": 3.0, "y": 0.0})
    assert {k: v["verdict"] for k, v in found.items()} == {
        (None, "x"): "within_noise",  # 2.0 moved, floor 3.0
        (None, "y"): "unchanged",
        (None, "z"): "unknown_noise",  # no floor was measured for z
    }
    assert found[(None, "x")]["noise"] == 3.0


def test_from_request_merges_the_file_and_the_inline_targets(tmp_path):
    path = tmp_path / "ref.json"
    path.write_text(reference.dump(reference.emit([{"mix": {"a": 1.0, "b": 2.0}}], label="file")), encoding="utf-8")
    targets = {"a": {"min": 5, "max": 9}}
    assert reference.from_request({}, level="mix") is None
    only = reference.from_request({"targets": targets}, level="mix")
    assert only is not None
    assert (only.source.label, only.level("mix")["a"].median) == ("request", 7)
    merged = reference.from_request({"reference": str(path), "targets": targets}, level="mix")
    assert merged is not None
    assert merged.source.label == "file"
    assert (merged.level("mix")["a"].median, merged.level("mix")["b"].median) == (7, 2.0)
    with pytest.raises(ValueError, match="no level 'cat:kick'"):
        merged.level("cat:kick")
    assert reference.from_request({"reference": str(path)}, level="cat:kick") is not None
    with pytest.raises(OSError, match="nope"):
        reference.from_request({"reference": str(tmp_path / "nope.json")}, level="mix")


def test_is_series_bin_matches_third_octave_arrays_and_keeps_core_metrics():
    assert compare.is_series_bin("spectrum.ltasDb[1000]") is True
    assert compare.is_series_bin("hits.pads[36].features.thirdOctaveDb[250]") is True
    assert compare.is_series_bin("loudness.integratedLufs") is False
    assert compare.is_series_bin("stereo.bands[0-120].sideFraction") is False
    assert compare.is_series_bin("spectrum.tiltDbPerOctave") is False
    assert compare.is_series_bin("hits.pads[36].features.bandShares.2000-6000") is False


@pytest.mark.anyio
async def test_audio_compare_surfaces_raw_deltas_without_noise_model_and_skips_series_bins(renders):
    out = await run({"a": renders["quiet"], "b": renders["loud"], "modes": ["loudness", "spectrum"]})
    assert out["deltas"] == []
    assert out["noiseModel"] is None
    raw = out["rawDeltas"]
    assert raw
    assert all(not compare.is_series_bin(row["field"]) for row in raw)
    assert all(row["verdict"] == "unknown_noise" and row["delta"] != 0 for row in raw)
    assert [abs(row["delta"]) for row in raw] == sorted((abs(row["delta"]) for row in raw), reverse=True)
    lufs = next(row for row in raw if row["field"] == "loudness.integratedLufs")
    assert lufs["units"] == "LUFS"
    assert lufs["delta"] == pytest.approx(14.0, abs=0.2)

    identical = await run({"a": renders["loud"], "b": renders["loud"], "modes": ["loudness"]})
    assert identical["noiseModel"] is None
    assert identical["rawDeltas"] == []

    calibrated = await run({"a": renders["quiet"], "b": renders["loud"], "repeat": renders["quiet"]})
    assert "rawDeltas" not in calibrated
    assert "noiseModel" not in calibrated


def test_evaluate_marks_partial_noise_model_when_floors_omit_a_moved_field():
    before = compare.Measured({None: {"a": 1.0, "b": 2.0}}, {"a": "dB", "b": "dB"}, {"a": 0.01, "b": 0.01})
    after = compare.Measured({None: {"a": 4.0, "b": 7.0}}, {"a": "dB", "b": "dB"}, {"a": 0.01, "b": 0.01})
    where = compare.Where("mix", "request", before.units, {"file": "/x.wav"})
    out = compare.evaluate(compare.Runs(before, after, floors={"a": 0.5}), {}, where)
    assert out["noiseModel"] == "partial"
    assert [row["field"] for row in out["rawDeltas"]] == ["b"]
    assert out["rawDeltas"][0]["delta"] == 5.0


def test_section_contrast_omits_series_bins_and_preserves_core_mix_metrics():
    sections = [{"name": "a"}, {"name": "b"}]
    per_node = {
        "mix": {
            "a": {
                "loudness.integratedLufs": -14.0,
                "stereo.sideFraction": 0.1,
                "stereo.bands[0-120].correlation": 0.95,
                "spectrum.tiltDbPerOctave": -3.0,
                "spectrum.ltasDb[1000]": -12.0,
                "hits.pads[36].features.thirdOctaveDb[250]": -8.0,
                "hits.pads[36].features.bandShares.2000-6000": 0.25,
            },
            "b": {
                "loudness.integratedLufs": -10.0,
                "stereo.sideFraction": 0.3,
                "stereo.bands[0-120].correlation": 0.9,
                "spectrum.tiltDbPerOctave": -2.0,
                "spectrum.ltasDb[1000]": -6.0,
                "hits.pads[36].features.thirdOctaveDb[250]": -4.0,
                "hits.pads[36].features.bandShares.2000-6000": 0.45,
            },
        }
    }
    (contrast,) = compare.section_contrast(sections, per_node)
    assert contrast["mix"] == {
        "loudness.integratedLufs": 4.0,
        "stereo.sideFraction": 0.2,
        "stereo.bands[0-120].correlation": -0.05,
        "spectrum.tiltDbPerOctave": 1.0,
        "hits.pads[36].features.bandShares.2000-6000": 0.2,
    }
    assert contrast["nodes"] == {"mix": contrast["mix"]}


@pytest.mark.anyio
async def test_export_reference_validates_target_translates_errors_and_writes_atomically(
    renders, tmp_path, monkeypatch
):
    missing_parent = tmp_path / "missing" / "ref.json"
    bad_parent = await invoke("audio.exportReference", {"paths": [renders["loud"]], "outPath": str(missing_parent)})
    assert isinstance(bad_parent, Error)
    assert bad_parent.error["reason"] == "invalid_params"

    dir_target = tmp_path / "dir.json"
    dir_target.mkdir()
    as_dir = await invoke(
        "audio.exportReference", {"paths": [renders["loud"]], "outPath": str(dir_target), "overwrite": True}
    )
    assert isinstance(as_dir, Error)
    assert as_dir.error["reason"] == "invalid_params"

    empty_ref = tmp_path / "silent.json"
    no_values = await invoke(
        "audio.exportReference", {"paths": [renders["silent"]], "outPath": str(empty_ref), "modes": ["loudness"]}
    )
    assert isinstance(no_values, Error)
    assert no_values.error["reason"] == "invalid_params"
    assert not empty_ref.exists()

    existing = tmp_path / "keep.json"
    existing.write_text("original", encoding="utf-8")
    before = sorted(p.name for p in tmp_path.iterdir())
    monkeypatch.setattr(Path, "replace", lambda self, _target: (_ for _ in ()).throw(OSError("disk full")))
    failed = await invoke(
        "audio.exportReference", {"paths": [renders["loud"]], "outPath": str(existing), "overwrite": True}
    )
    assert isinstance(failed, Error)
    assert failed.error["reason"] == "job_failed"
    assert existing.read_text(encoding="utf-8") == "original"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


@pytest.mark.anyio
@pytest.mark.parametrize("options", [{}, {"overwrite": False}, {"overwrite": True}])
@pytest.mark.parametrize("fallback", [False, True])
async def test_reference_target_created_during_measurement(renders, tmp_path, monkeypatch, options, fallback):
    target = tmp_path / "race.json"
    dump = reference.dump

    def create_competing_file(built):
        target.write_bytes(b"concurrent writer")
        return dump(built)

    def unsupported_link(*args):
        raise OSError(errno.EPERM, "links are unavailable")

    if fallback:
        monkeypatch.setattr(os, "link", unsupported_link)
    monkeypatch.setattr(reference, "dump", create_competing_file)
    args = {"paths": [renders["loud"]], "outPath": str(target), **options}
    if options.get("overwrite"):
        result = await audio_compare.export_reference(None, args, 5000)
        assert result["outcome"] == "applied"
        assert reference.load(str(target)).levels["mix"]
    else:
        with pytest.raises(BridgeError) as refused:
            await audio_compare.export_reference(None, args, 5000)
        assert refused.value.reason == "target_exists"
        assert target.read_bytes() == b"concurrent writer"
    assert not list(tmp_path.glob(".bwa-ref-*"))
