"""The tree of one analysis: which sources are rendered and how they nest. Pure: from a `Song` read with devices and
the classification of `classify`, no host access.

Nodes: `mix` (the project master), `group:<name>` and `track:<name>` (a repeated name gets `#2`, `#3`, ... in
track-window order). A node's reference level names the ranges it is compared against: `mix`, `group:<role>`,
`cat:<category>` for a drum track with a known category, else `track:<role>`; none when it has no role. Tracks that
are muted or play nothing in the span are skipped with the reason, and a group plays when any track inside it does.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from bitwig_agent.analysis_tree import classify
from bitwig_agent.analysis_tree.classify import Role
from bitwig_agent.analysis_tree.taxonomy import Classified
from bitwig_agent.project_analysis.model import Song

MIX = "mix"
Kind = Literal["mix", "group", "track"]


@dataclass(frozen=True)
class Node:
    id: str
    kind: Kind
    label: str
    ref: dict[str, Any] | None  # the track ref; None for the master
    parent: str | None
    role: Role | None = None
    category: Classified | None = None
    level: str | None = None

    @property
    def identity(self) -> str:
        """What names this node across runs: the track id (a display id changes with the track order)."""
        return "master" if self.ref is None else str(self.ref["id"])

    @property
    def source(self) -> Any:
        """What export.audio takes for this node."""
        return "master" if self.ref is None else self.ref


@dataclass(frozen=True)
class Plan:
    nodes: tuple[Node, ...]
    skipped: tuple[dict[str, Any], ...]


def level_of(kind: Kind, role: Role, category: Classified | None) -> str | None:
    if kind == "group":
        return f"group:{role.role}" if role.role else None
    if category is not None and category.category != "unclassified":
        return f"cat:{category.category}"
    return f"track:{role.role}" if role.role else None


def unique(names: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Node id by track id: `<kind>:<name>`; a taken id (a repeated name, or a track literally named `Lead#2`) gets
    `#2`, `#3`, ... until it is free, so ids are unique by construction."""
    used: set[str] = set()
    out = {}
    for track_id, base in names:
        candidate, n = base, 1
        while candidate in used:
            n += 1
            candidate = f"{base}#{n}"
        used.add(candidate)
        out[track_id] = candidate
    return out


def plan(
    song: Song,
    roles: Mapping[str, Role],
    categories: Mapping[str, Classified],
    span: tuple[float, float],
    only: frozenset[str] | None = None,
) -> Plan:
    """The nodes in track-window order after the mix, for what plays in span (start, end in beats). only limits the
    track stems to those track ids (groups and the mix are always planned when they play)."""
    members = {m.id: m for m in classify.members(song)}
    refs = {c.ref["id"]: c.ref for c in song.chains or ()}
    ids = unique((i, f"{'group' if m.group else 'track'}:{m.name}") for i, m in members.items())
    muted = {r["ref"]["id"] for r in song.track_rows if r.get("mute")}

    def home(i: str) -> str | None:
        """The group a member belongs to: the group its output feeds (a routed track is a member of that bus whatever
        its role evidence or physical folder), else its physical parent."""
        fed = members[i].feeds
        return fed if fed in members and members[fed].group else members[i].parent

    sounds = {t.id for t in song.tracks if t.sounding(*span)}
    for i in list(sounds):  # a group plays when a track inside it (or routed into it) does
        at = home(i) if i in members else None
        while at is not None and at not in sounds:
            sounds.add(at)
            at = home(at)
    skipped = [
        {"node": ids[i], "reason": "muted" if i in muted else "plays nothing in the span"}
        for i in members
        if i in muted or i not in sounds
    ]
    kept = [i for i, m in members.items() if i in sounds and i not in muted and (m.group or only is None or i in only)]

    def parent(i: str) -> str:
        at = home(i)
        while at is not None and at not in kept:
            at = home(at)
        return MIX if at is None else ids[at]

    nodes = [Node(MIX, "mix", "mix", None, None, level=MIX)]
    for i in kept:
        m = members[i]
        kind: Kind = "group" if m.group else "track"
        nodes.append(
            Node(
                ids[i],
                kind,
                m.name,
                refs[i],
                parent(i),
                roles[i],
                categories.get(i),
                level_of(kind, roles[i], categories.get(i)),
            )
        )
    return Plan(tuple(nodes), tuple(skipped))


def crossing_tracks(song: Song, planned: Plan, start: float) -> tuple[str, ...]:
    by_id = {t.id: t for t in song.tracks}
    found = []
    for node in planned.nodes:
        if node.kind != "track" or node.ref is None:
            continue
        track = by_id.get(node.ref["id"])
        if track is None:
            continue
        crosses = (
            any(n.start < start < n.end for n in track.notes)
            if track.kind == "instrument"
            else any(r.start < start < r.end for r in track.regions)
        )
        if crosses:
            found.append(node.id)
    return tuple(found)
