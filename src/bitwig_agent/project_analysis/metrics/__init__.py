"""The project metrics, registered in the shared analysis registry as project.<name>. Adding a metric: a module with
METRIC, and its name in MODULES."""

from __future__ import annotations

from bitwig_agent.analysis.metrics import REGISTRY, Metric
from bitwig_agent.project_analysis.metrics import density, harmony, melody, peak, phrases, velocity

MODULES = (density, phrases, peak, harmony, melody, velocity)
PROJECT: tuple[Metric, ...] = tuple(REGISTRY.register(module.METRIC) for module in MODULES)
NAMES = tuple(metric.name.removeprefix("project.") for metric in PROJECT)

REQUIRES = {"harmony": ("music21", "analysis")}
"""The optional module each metric imports and the package extra that provides it."""
