"""Shared analysis core: sections, metrics, one registry and one result envelope (stdlib only).

Layers, each replaceable without touching the others:

1. Input: a domain sub-package loads what it measures (``bitwig_agent.audio.source`` decodes a file and derives a
   channel; project analysis reads notes and clips).
2. Sections (``sections``): which stretch of the input a metric sees, in beats or seconds. ``Section`` is
   domain-free; a ``TempoMap`` turns beats into seconds (``ConstantTempo`` today, a project tempo map later);
   ``Section.resolve`` is the one clamping rule that puts a section on an input. ``pitch`` holds the pitch names,
   modes and key specs both tools share.
3. Metrics (``metrics``): a ``Metric`` is a name, the inputs it needs, its method (provenance), units and a pure
   ``compute(input, params) -> fields``. Every metric is registered once in ``REGISTRY``; a new measurement is a new
   metric module plus its registration, never a change to loading or sections.
4. Result (``metrics.envelope``): the same shape for every metric: the base fields, ``provenance`` and ``units``,
   then either one span's fields at the top level or ``sections[]``, fields shared by every section stated once.
"""
