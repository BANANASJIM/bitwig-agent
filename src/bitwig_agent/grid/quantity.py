"""The display-text number grammar of the shared definition (shared/display.json), as the host reads it."""

from __future__ import annotations

import re
from typing import NamedTuple

from bitwig_agent.protocol.shared import shared

_DATA = shared("display")["quantity"]
_TEXT = re.compile(_DATA["pattern"], re.ASCII)
_BARE = re.compile(_DATA["bare"], re.ASCII)
_JAVA_TRIM = "".join(map(chr, range(33)))
TOLERANCE_RELATIVE: float = _DATA["toleranceRelative"]
TOLERANCE_ABSOLUTE: float = _DATA["toleranceAbsolute"]


class Quantity(NamedTuple):
    number: float
    suffix: str  # lower case
    half_step: float  # half of the last displayed decimal


def parse(text: str | None, *, bare: bool = False) -> Quantity | None:
    """The number, lower-case unit suffix and half display step of `text`, or None when it is not a quantity."""
    if not isinstance(text, str):
        return None
    m = (_BARE if bare else _TEXT).fullmatch(text.replace("\u2212", "-").strip(_JAVA_TRIM))
    if m is None:
        return None
    fraction = m.group(2) if m.group(2) is not None else m.group(3) if m.group(3) is not None else ""
    return Quantity(float(m.group(1)), "" if bare else m.group(4).lower(), 0.5 * 10 ** -len(fraction))
