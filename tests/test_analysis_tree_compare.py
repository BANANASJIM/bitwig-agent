"""analysis_tree: reference ranges (schema, importer, emitter), comparison against ranges and a previous run, and
audio.compare. The acceptance test rebuilds kawaii-bass-v5's cmp_final table from data."""

import json
import re
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_audio_sections import tone, write

from bitwig_agent.analysis_tree import compare, reference
from bitwig_agent.core.invoke import Error, Result, invoke
from bitwig_agent.protocol import validate_call

FIXTURES = Path(__file__).parent / "fixtures" / "kawaii_v5_compare"
GENRES = {
    "Aiobahn": "future_pop",
    "house": "house",
    "lo-fi": "lofi_hiphop",
    "CC kawaii": "future_pop_kawaii",
    "J-pop": "jpop_vocal_pop",
    "ambient": "ambient",
}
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


def genre_reference(genre):
    """The summary's ranges, with the rhythm ranges emitted from the reference tracks' own measurements."""
    summary = json.loads((FIXTURES / "summary.json").read_text(encoding="utf-8"))[genre]
    imported = reference.import_summary({k: v for k, v in summary.items() if k != "tracks"}, label=f"summary {genre}")
    runs = json.loads((FIXTURES / "rhythm_runs.json").read_text(encoding="utf-8"))[genre]
    emitted = reference.emit([{"mix": run} for run in runs], label=genre)
    return {**imported.level("mix"), **emitted.level("mix")}


def test_cmp_final_is_reproduced_cell_by_cell_from_reference_data():
    measured = json.loads((FIXTURES / "cmp_values.json").read_text(encoding="utf-8"))
    expected = table()
    assert set(expected) == set(ROWS)
    checked = 0
    for genre_label, genre in GENRES.items():
        ranges = genre_reference(genre)
        for label, (field, path) in ROWS.items():
            texts, cells = expected[label][0], expected[label][1][genre_label]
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


def test_the_importer_names_ranges_by_path_and_by_alias_and_refuses_an_empty_summary():
    summary = {
        "plr_db": {"min": 7, "max": 11, "median": 9, "n": 4},
        "stereo": {"low": {"min": 0, "max": 0.3, "median": 0.1, "n": 4}},
        "tracks": ["a", "b"],
        "curve": [1, 2],
        "partial": {"min": 1, "max": 2},
        "flag": {"min": True, "max": 1, "median": 1, "n": 1},
    }
    ref = reference.import_summary(summary, label="ext", level="group:drums", aliases={"plr_db": "dynamics.plrLu"})
    assert (ref.source.kind, ref.source.label) == ("external", "ext")
    assert sorted(ref.levels["group:drums"]) == ["dynamics.plrLu", "stereo.low"]
    with pytest.raises(ValueError, match=r"no \{min, max, median, n\} range"):
        reference.import_summary({"tracks": []}, label="x")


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


def test_flatten_keeps_the_finite_numbers_of_an_envelope_by_path():
    envelope = {
        "sampleRate": 48000,
        "integratedLufs": -9.5,
        "limits": {"note": "text", "channels": 2, "x": {"y": 1}},
        "flag": True,
        "bad": float("inf"),
        "windows": [{"rms": 1}],
        "startSeconds": 0.0,
    }
    assert compare.flatten(envelope, "loudness") == {"loudness.integratedLufs": -9.5, "loudness.limits.x.y": 1.0}


def stat(lo, hi):
    return reference.Stat(min=lo, max=hi, median=(lo + hi) / 2, n=2)


def test_a_value_is_in_low_high_or_unknown_with_the_range_ends_included():
    ranges = {"a": stat(2, 4), "b": stat(2, 4), "c": stat(2, 4), "d": stat(2, 4), "e": stat(2, 2), "f": stat(0, 1)}
    rows = compare.against({"a": 2.0, "b": 4.0, "c": 1.0, "d": None, "e": 3.0, "g": 9.0}, ranges)
    assert [(r.field, r.verdict) for r in rows] == [
        ("a", "in"),
        ("b", "in"),
        ("c", "low"),
        ("d", "unknown"),
        ("e", "high"),
    ]
    assert [(r.distance, r.range_widths) for r in rows] == [(0, 0), (0, 0), (1, 0.5), (0, 0), (1, None)]
    assert compare.summarize(rows) == {"in": 2, "low": 1, "high": 1, "unknown": 1}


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


def test_findings_take_song_diffs_shape_and_rank_by_range_widths_and_share():
    where = compare.Where("mix", "ext", {"a": "dB"}, {"file": "/x.wav"})
    rows = {
        r.field: r for r in compare.against({"a": 10.0, "b": 0.0, "c": None, "d": 5.0}, {k: stat(2, 4) for k in "abcd"})
    }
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
        {"a": "/tmp/a.wav", "targets": {"x": {"min": 3, "max": 1}}},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.txt"},
        {"a": "/tmp/a.txt", "reference": "/tmp/ref.json"},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "overwrite": True},
        {"a": "/tmp/a.wav", "reference": "/tmp/ref.json", "startBeat": 1},
        {"reference": "/tmp/ref.json"},
    ):
        with pytest.raises(ValueError):  # noqa: PT011 - pydantic's ValidationError is one
            validate_call("audio.compare", bad)


async def run(args):
    envelope = await invoke("audio.compare", args)
    assert isinstance(envelope, Result), envelope
    return envelope.result


async def refusal(args):
    envelope = await invoke("audio.compare", args)
    assert isinstance(envelope, Error), envelope
    return envelope.error["message"]


@pytest.fixture
def renders(tmp_path):
    def make(name, db):
        x = tone(5, db)
        return str(write(tmp_path / name, x, x))

    return {"quiet": make("quiet.wav", -20), "loud": make("loud.wav", -6), "loud2": make("loud2.wav", -6.1)}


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
    ref = reference.import_summary(
        {"loudness": {"integratedLufs": {"min": -23, "max": -14, "median": -18, "n": 3}}}, label="ext"
    )
    path = tmp_path / "ref.json"
    path.write_text(reference.dump(ref), encoding="utf-8")
    args = {"a": renders["loud"], "reference": str(path)}
    out = await run(args)
    assert (out["findings"][0]["range"]["source"], out["pass"]) == ("ext", False)
    merged = await run({**args, "targets": {"loudness.integratedLufs": {"min": -8, "max": -4}}})
    assert (merged["pass"], merged["findings"]) == (True, [])
    assert (await refusal({**args, "level": "bus"})).startswith("the reference has no level 'bus'")
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    assert "reference: not a version 1 reference" in await refusal({**args, "reference": str(bad)})
    assert "reference:" in await refusal({**args, "reference": str(tmp_path / "none.json")})


@pytest.mark.anyio
async def test_audio_compare_judges_a_change_against_the_repeat_render_noise(renders):
    targets = {"loudness.integratedLufs": {"min": -23, "max": -14}}
    unknown = await run({"a": renders["quiet"], "b": renders["loud"], "targets": targets})
    assert unknown["findings"][0]["delta"]["verdict"] == "unknown_noise"
    out = await run({"a": renders["quiet"], "b": renders["loud"], "repeat": renders["quiet"], "targets": targets})
    assert out["findings"][0]["delta"]["verdict"] == "worsened"
    assert out["pass"] is False
    moved = {d["field"]: d for d in out["deltas"]}
    assert moved["loudness.shortTermMaxLufs"]["verdict"] == "moved"
    assert out["b"] == renders["loud"]
    assert out["findings"][0]["refs"] == {"file": renders["loud"]}
    same = await run({"a": renders["loud"], "b": renders["loud2"], "repeat": renders["loud2"]})
    assert (same["pass"], same["findings"], same["deltas"]) == (True, [], [])  # a 0.1 dB move is within the noise
    closer = await run({"a": renders["loud"], "b": renders["quiet"], "targets": targets})
    assert (closer["pass"], closer["findings"], closer["deltas"]) == (True, [], [])  # unknown_noise is not reported


@pytest.mark.anyio
async def test_audio_compare_sections_and_limit_and_emit(renders, tmp_path):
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
    path = tmp_path / "emitted.json"
    emitting = {"a": renders["loud"], "b": renders["loud2"], "emitReference": str(path), "level": "bus"}
    assert (await run(emitting))["emitted"] == str(path)
    built = reference.load(str(path))
    assert built.source.kind == "runs"
    assert built.levels["bus"]["loudness.integratedLufs"].n == 2
    assert "exists" in await refusal(emitting)
    assert (await run({**emitting, "overwrite": True}))["emitted"] == str(path)
