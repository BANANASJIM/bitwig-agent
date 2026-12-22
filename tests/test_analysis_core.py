"""The shared analysis core: sections, tempo, registry, envelope and the span arguments every analysis tool takes."""

from typing import Any, cast

import pytest
from pydantic import ValidationError

from bitwig_agent.analysis.metrics import Metric, MissingExtra, Registry, envelope, evaluate
from bitwig_agent.analysis.sections import (
    Bar,
    Bound,
    ConstantMeter,
    ConstantTempo,
    PiecewiseTempo,
    Section,
    bars,
    sections_from_args,
    tempo_to_args,
)
from bitwig_agent.protocol.sections import SpanArgs


def test_constant_tempo_maps_beats_and_seconds_both_ways():
    tempo = ConstantTempo(120, offset_beats=-4)  # one bar of lead-in
    assert tempo.seconds(0) == 2.0
    assert tempo.beat(2.0) == 0
    assert tempo.beat(tempo.seconds(13.5)) == pytest.approx(13.5)


def test_bounds_convert_through_the_tempo_and_need_one_for_the_other_unit():
    assert Bound(8, "Beat").seconds(ConstantTempo(120)) == 4.0
    assert Bound(4.0, "Seconds").beat(ConstantTempo(120)) == 8.0
    assert Bound(4.0, "Seconds").seconds(None) == 4.0
    assert Bound(8, "Beat").beat(None) == 8
    with pytest.raises(ValueError, match="needs a tempo"):
        Bound(8, "Beat").seconds(None)
    with pytest.raises(ValueError, match="needs a tempo"):
        Bound(1, "Seconds").beat(None)


def test_sections_come_from_sections_or_one_top_level_span():
    assert sections_from_args({"mode": "level"}) == []
    (span,) = sections_from_args({"startBeat": 4, "endSeconds": 9})
    assert (span.label, span.fields()) == ("the span", {"startBeat": 4.0, "endSeconds": 9.0})
    named = sections_from_args({"sections": [{"name": "drop", "startBeat": 0, "endBeat": 32}]})
    assert named == [Section("drop", Bound(0, "Beat"), Bound(32, "Beat"))]
    assert named[0].label == "section 'drop'"
    assert Section().fields() == {}
    with pytest.raises(ValueError, match="startBeat or startSeconds, not both"):
        sections_from_args({"sections": [{"name": "a", "startBeat": 0, "startSeconds": 1, "endBeat": 4}]})
    with pytest.raises(ValueError, match="endBeat or endSeconds, not both"):
        sections_from_args({"endBeat": 4, "endSeconds": 2})


def test_the_registry_holds_each_metric_once():
    registry = Registry()
    metric = registry.register(Metric("x.size", ("x",), "len", lambda data, _: {"size": len(data)}))
    assert registry["x.size"] is metric
    assert list(registry) == ["x.size"]
    with pytest.raises(ValueError, match="already registered"):
        registry.register(metric)


def test_the_envelope_states_provenance_units_and_shared_fields_once():
    metric = Metric("x.size", ("x",), "len", lambda data, _: {}, {"size": "items"}, ("note",))
    one = envelope({"path": "p"}, metric, {"size": 3, "note": "n"})
    assert one == {
        "path": "p",
        "provenance": {"metric": "x.size", "inputs": ["x"], "method": "len"},
        "units": {"size": "items"},
        "size": 3,
        "note": "n",
    }
    rows = [{"name": "a", "size": 1, "note": "n"}, {"name": "b", "size": 2, "note": "n"}]
    many = envelope({}, metric, {"sections": rows})
    assert many["note"] == "n"
    assert many["sections"] == [{"name": "a", "size": 1}, {"name": "b", "size": 2}]
    assert rows[0]["note"] == "n"  # the caller's rows are left alone
    assert "units" not in envelope({}, Metric("x.none", (), "-", lambda data, _: {}), {})


def _cut(section):
    """A list of numbers as the input; a section in beats picks items by index."""
    data = list(range(10))
    if section is None:
        return data, {}
    return data[int(section.start.value) : int(section.end.value)], section.fields()


SIZE = Metric("x.size", ("x",), "len", lambda data, _: {"size": len(data)})


def test_evaluate_runs_a_span_metric_per_section_or_once():
    assert evaluate(SIZE, {}, [], _cut, {})["size"] == 10
    span = [Section(None, Bound(2, "Beat"), Bound(5, "Beat"))]
    assert evaluate(SIZE, {}, span, _cut, {}) | {"provenance": None} == {
        "provenance": None,
        "startBeat": 2,
        "endBeat": 5,
        "size": 3,
    }
    named = [Section("a", Bound(0, "Beat"), Bound(4, "Beat")), Section("b", Bound(4, "Beat"), Bound(10, "Beat"))]
    assert [row["size"] for row in evaluate(SIZE, {}, named, _cut, {})["sections"]] == [4, 6]


def test_evaluate_runs_a_whole_metric_once_with_every_section():
    def growth(whole, _):
        sizes = [int(s.end.value - s.start.value) for s in whole.sections]
        rows = [
            {"name": s.name, "change": b - a}
            for s, a, b in zip(whole.sections, [sizes[0], *sizes], sizes, strict=False)
        ]
        return {"total": len(whole.data), "sections": rows}

    metric = Metric("x.growth", ("x",), "difference to the previous section", growth, scope="whole")
    named = [Section("a", Bound(0, "Beat"), Bound(4, "Beat")), Section("b", Bound(4, "Beat"), Bound(10, "Beat"))]
    out = evaluate(metric, {}, named, _cut, {})
    assert out["total"] == 10
    assert out["sections"] == [{"name": "a", "change": 0}, {"name": "b", "change": 2}]


def test_bars_are_the_full_bars_on_the_grid_of_bar_one_at_beat_zero():
    assert bars(0, 12) == [Bar(1, 0, 4), Bar(2, 4, 8), Bar(3, 8, 12)]
    assert [b.number for b in bars(2, 12)] == [2, 3]  # bar 1 is only half inside
    assert [b.number for b in bars(3.9995, 7.9995)] == [2]  # a sample off the bar line counts as on it
    assert [b.number for b in bars(-4, 4)] == [0, 1]  # a lead-in bar before beat 0
    assert bars(0, 9, 3)[-1] == Bar(3, 6, 9)
    assert Bar(3, 8, 12).fields() == {"bar": 3, "startBeat": 8, "endBeat": 12}


def test_select_skips_metrics_whose_extra_is_missing_unless_they_are_named():
    registry = Registry()
    ready = registry.register(Metric("x.ready", ("x",), "-", lambda data, _: {}, requires="json"))
    absent = registry.register(Metric("x.absent", ("x",), "-", lambda data, _: {}, requires="no_such_module_xyz"))
    registry.register(Metric("y.other", ("y",), "-", lambda data, _: {}))
    run, skipped = registry.select(None, prefix="x.")
    assert run == [ready]
    assert skipped == [{"metric": "x.absent", "reason": str(MissingExtra(absent, ["no_such_module_xyz"]))}]
    assert "pip install 'bitwig-agent[no_such_module_xyz]'" in skipped[0]["reason"]
    assert registry.select(["x.ready"]) == ([ready], [])
    with pytest.raises(MissingExtra, match=r"x\.absent needs the optional no_such_module_xyz extra"):
        registry.select(["x.absent"])
    assert Metric("x.audio", ("x",), "-", lambda data, _: {}, requires="audio").missing() == []  # pixi env has it


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"startBeat": 0, "startSeconds": 1}, "not both"),
        ({"endBeat": 1, "endSeconds": 1}, "not both"),
        ({"startBeat": 4, "endBeat": 4}, "endBeat must be after"),
        ({"sections": [{"name": "a", "startBeat": 0, "endBeat": 4}], "endBeat": 8}, "sections replaces"),
        ({"sections": [{"name": "a", "endBeat": 4}]}, "needs a start"),
        ({"sections": [{"name": "a", "startSeconds": 0, "endSeconds": 1, "endBeat": 2}]}, "not both"),
        ({"sections": []}, "at least 1"),
    ],
)
def test_span_arguments_refuse_ambiguous_or_empty_spans(args, message):
    with pytest.raises(ValidationError, match=message):
        SpanArgs(**args)


def test_span_arguments_report_the_bounds_given_and_whether_beats_are_used():
    assert SpanArgs(startBeat=0, endSeconds=3).given_bounds() == ["startBeat", "endSeconds"]
    assert SpanArgs(startSeconds=1).uses_beats() is False
    assert SpanArgs(offsetBeats=-4).uses_beats() is True
    assert SpanArgs.model_validate({"sections": [{"name": "a", "startSeconds": 0, "endBeat": 2}]}).uses_beats() is True


def test_resolve_is_the_one_clamping_rule_every_tool_uses():
    tempo = ConstantTempo(120)
    inside = Section("a", Bound(2, "Beat"), Bound(2.0, "Seconds")).resolve(0, 16, "Beat", tempo)
    assert (inside.values("Beat"), inside.clamped, inside.fields()) == (
        (2, 4),
        (),
        {"name": "a", "startBeat": 2, "endBeat": 4},
    )
    both = Section("b", Bound(-4, "Beat"), Bound(20, "Beat")).resolve(0, 16, "Beat", None)
    assert both.fields() == {"name": "b", "startBeat": 0, "endBeat": 16, "startClamped": True, "endClamped": True}
    assert Section().resolve(1, 3, "Seconds", None).values("Seconds") == (1, 3)
    with pytest.raises(ValueError, match=r"the span \(16-20\) lies outside the input \(0-16 beats\)"):
        Section(None, Bound(16, "Beat"), Bound(20, "Beat")).resolve(0, 16, "Beat", None)
    with pytest.raises(ValueError, match="is empty"):
        Section(None, Bound(8, "Beat"), Bound(4, "Beat")).resolve(0, 16, "Beat", None)
    with pytest.raises(ValueError, match="needs a tempo"):
        Section(None, Bound(1, "Seconds")).resolve(0, 16, "Beat", None)
    with pytest.raises(ValueError, match="not resolved to seconds"):
        inside.values("Seconds")


def test_a_piecewise_tempo_integrates_its_changes_both_ways():
    tempo = PiecewiseTempo(((0, 120), (8, 60)))
    assert [tempo.seconds(b) for b in (-2, 0, 4, 8, 10)] == [-1, 0, 2, 4, 6]
    assert [tempo.beat(s) for s in (-1, 2, 4, 6)] == [-2, 4, 8, 10]
    late = PiecewiseTempo(((4, 120), (8, 60)), offset_beats=4)  # first change after beat 0 holds before it too
    assert (late.seconds(4), late.seconds(10), late.beat(4.0)) == (0, 4, 10)
    assert late.beat(late.seconds(1)) == pytest.approx(1)


def test_a_constant_meter_is_the_bar_grid_from_its_origin():
    meter = ConstantMeter(3)
    assert (meter.bar_of(6), meter.beat_of(3), [b.number for b in meter.bars(0, 9)]) == (3, 6, [1, 2, 3])
    lead_in = ConstantMeter(4, origin_beat=4)
    assert (lead_in.bar_of(4), lead_in.bar_of(2), lead_in.beat_of(3)) == (1, 0.5, 12)
    assert [b.fields() for b in lead_in.bars(0, 12)] == [
        {"bar": 0, "startBeat": 0, "endBeat": 4},
        {"bar": 1, "startBeat": 4, "endBeat": 8},
        {"bar": 2, "startBeat": 8, "endBeat": 12},
    ]


def test_tempo_to_args_round_trips_constant_and_piecewise_tempo():
    assert tempo_to_args(ConstantTempo(124.0, offset_beats=4.0)) == {"bpm": 124.0}
    assert tempo_to_args(ConstantTempo(124.0, offset_beats=4.0), include_offset=True) == {
        "bpm": 124.0,
        "offsetBeats": 4.0,
    }
    piecewise = PiecewiseTempo(((0.0, 120.0), (16.0, 132.0)), offset_beats=2.0)
    assert tempo_to_args(piecewise) == {"tempoChanges": [[0.0, 120.0], [16.0, 132.0]]}
    assert tempo_to_args(piecewise, include_offset=True) == {
        "tempoChanges": [[0.0, 120.0], [16.0, 132.0]],
        "offsetBeats": 2.0,
    }
    with pytest.raises(TypeError, match="Unsupported tempo map"):
        tempo_to_args(cast(Any, object()))
