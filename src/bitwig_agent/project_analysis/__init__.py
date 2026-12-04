"""project.analyze: objective metrics computed from project data (notes, clips, sections), not from audio.

Three layers, each replaceable on its own:

- `acquire` reads a song into the neutral `model` (from the host through the bridge's own read methods, or from a
  Standard MIDI File offline);
- `metrics` holds one module per metric behind one registry; each is a pure function of the model;
- `analyze` runs the requested metrics and shapes the result.

Every metric is deterministic and names its method; none carries a target or a genre default.
"""
