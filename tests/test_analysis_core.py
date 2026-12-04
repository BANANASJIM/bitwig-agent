"""The shared analysis core: sections, tempo, registry, envelope and the span arguments every analysis tool takes."""

import pytest
from pydantic import ValidationError

from bitwig_agent.analysis.metrics import Metric, Registry, envelope
from bitwig_agent.analysis.sections import Bound, ConstantTempo, Section, sections_from_args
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


def test_the_registry_holds_each_metric_once():
    registry = Registry()
    metric = registry.register(Metric("x.size", ("x",), "len", lambda data, _: {"size": len(data)}))
    assert registry["x.size"] is metric
    assert list(registry) == ["x.size"]
    with pytest.raises(ValueError, match="already registered"):
        registry.register(metric)


def test_the_envelope_states_provenance_units_and_shared_fields_once():
    metric = Metric("x.size", ("x",), "len", lambda data, _: {}, {"size": "items"}, ("note",))
    one = envelope({"path": "p"}, metric, [{"size": 3, "note": "n"}], False)
    assert one == {
        "path": "p",
        "provenance": {"metric": "x.size", "inputs": ["x"], "method": "len"},
        "units": {"size": "items"},
        "size": 3,
        "note": "n",
    }
    rows = [{"name": "a", "size": 1, "note": "n"}, {"name": "b", "size": 2, "note": "n"}]
    many = envelope({}, metric, rows, True)
    assert many["note"] == "n"
    assert many["sections"] == [{"name": "a", "size": 1}, {"name": "b", "size": 2}]
    assert rows[0]["note"] == "n"  # the caller's rows are left alone
    bare = envelope({}, Metric("x.none", (), "-", lambda data, _: {}), [{}], False)
    assert "units" not in bare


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
    assert SpanArgs(sections=[{"name": "a", "startSeconds": 0, "endBeat": 2}]).uses_beats() is True
