"""Each analysis tool's protocol names exactly the metrics registered under its prefix."""

import typing

import bitwig_agent.audio.analysis  # noqa: F401 - registers audio.*
import bitwig_agent.project_analysis.metrics  # noqa: F401 - registers project.*
from bitwig_agent.analysis.metrics import REGISTRY
from bitwig_agent.protocol.analysis import PROJECT_ANALYZE_DESCRIPTION, PROJECT_METRICS
from bitwig_agent.protocol.audio import AudioAnalyzeArgs


def registered(prefix):
    return {name.removeprefix(prefix) for name in REGISTRY if name.startswith(prefix)}


def test_audio_modes_are_the_registered_audio_metrics():
    assert set(typing.get_args(AudioAnalyzeArgs.model_fields["mode"].annotation)) == registered("audio.")


def test_project_metrics_are_the_registered_project_metrics_and_all_described():
    assert set(PROJECT_METRICS) == registered("project.")
    assert all(f"{name} (" in PROJECT_ANALYZE_DESCRIPTION for name in PROJECT_METRICS)
