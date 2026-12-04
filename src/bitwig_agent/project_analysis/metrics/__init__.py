"""The project metrics, registered in the shared analysis registry as project.<name>. Adding a metric: a module with
METRIC, and its name in MODULES."""

from __future__ import annotations

from bitwig_agent.analysis.metrics import REGISTRY, Metric
from bitwig_agent.project_analysis.metrics import (
    automation,
    density,
    devices,
    harmony,
    melody,
    mixer,
    peak,
    phrases,
    roles,
    velocity,
)

MODULES = (density, phrases, peak, harmony, melody, velocity, mixer, devices, roles, automation)
PROJECT: tuple[Metric, ...] = tuple(REGISTRY.register(module.METRIC) for module in MODULES)
PREFIX = "project."
NAMES = tuple(metric.name.removeprefix(PREFIX) for metric in PROJECT)
