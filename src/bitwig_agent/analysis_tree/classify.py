"""Roles of the tracks in the tree: group-first, with a fallback for tracks outside a role group.

A group is a real project group and a bus: its role comes from the override, else a role token in its name
(`role_tokens.json`), and its tracks inherit it (nearest classified group wins). Tracks outside a role group use
evidence of lower confidence, at most medium: routed into a role group's input, a Drum Machine, a name token, then
the register and polyphony of their notes. Sidechain feeds are not routing: only the track's output counts. Nothing
here reads the host; `members` shapes a `Song` into the inputs.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from bitwig_agent.analysis_tree import taxonomy
from bitwig_agent.analysis_tree.taxonomy import Classified, Confidence, Rank
from bitwig_agent.project_analysis.acquire import DRUM_DEVICE
from bitwig_agent.project_analysis.metrics.roles import register
from bitwig_agent.project_analysis.model import Song

Source = Literal["override", "group", "routing", "device", "name", "notes"]

BASS_BELOW = 48  # median pitch (MIDI) below which a monophonic track is bass
LEAD_FROM = 60  # median pitch from which a monophonic track is a lead
MONOPHONIC = 1.5  # polyphony up to this counts as one voice
CHORDAL = 2.5  # polyphony from this counts as harmony
GROUP = "Group"  # tracks.list type of a group
TREE_TYPES = frozenset({"Instrument", "Audio", "Hybrid", GROUP})  # effect tracks and the master carry no role


@dataclass(frozen=True)
class Member:
    """One track or group of the tree, as the classification reads it."""

    id: str
    name: str
    group: bool = False
    parent: str | None = None  # id of the containing group
    feeds: str | None = None  # id of the track its output goes to
    drums: bool = False  # a Drum Machine on the track, or drum notes
    devices: tuple[str, ...] = ()  # root device names
    median_pitch: int | None = None
    polyphony: float | None = None


@dataclass(frozen=True)
class Role:
    role: str | None  # None: unclassified
    confidence: Confidence | None
    source: Source | None
    group: str | None = None  # the group that decided (source group or routing)


UNCLASSIFIED = Role(None, None, None)


def role_from_name(text: str) -> str | None:
    """The one role a name points at; a drum word counts as drums. None when it names none or several."""
    found = taxonomy.match_tokens(text, taxonomy.data("role_tokens.json"))
    if taxonomy.from_name(text) is not None:
        found.add("drums")
    return next(iter(found)) if len(found) == 1 else None


def role_from_notes(member: Member) -> str | None:
    pitch, poly = member.median_pitch, member.polyphony
    if pitch is None or poly is None:
        return None
    if poly >= CHORDAL:
        return "harmony"
    if poly <= MONOPHONIC:
        return "bass" if pitch < BASS_BELOW else "lead" if pitch >= LEAD_FROM else None
    return None


def _group_roles(members: Mapping[str, Member], overrides: Mapping[str, str]) -> dict[str, Role]:
    """The role each group decides for its tracks: its own, else the nearest ancestor group's."""
    own = {}
    for m in members.values():
        if m.group:
            role = overrides.get(m.id) or role_from_name(m.name)
            if role:
                own[m.id] = Role(role, "high", "override" if m.id in overrides else "name", m.id)
    decided: dict[str, Role] = {}
    for m in members.values():
        if not m.group:
            continue
        at: str | None = m.id
        while at is not None and at not in own:
            at = members[at].parent
        if at is not None:
            decided[m.id] = own[at]
    return decided


def _fallback(m: Member, groups: Mapping[str, Role]) -> Role:
    fed = groups.get(m.feeds) if m.feeds else None
    if fed is not None:
        return Role(fed.role, "medium", "routing", m.feeds)
    if m.drums:
        return Role("drums", "medium", "device")
    named = role_from_name(m.name)
    if named:
        return Role(named, "medium", "name")
    noted = role_from_notes(m)
    return Role(noted, "low", "notes") if noted else UNCLASSIFIED


def classify(members: Iterable[Member], overrides: Mapping[str, str] | None = None) -> dict[str, Role]:
    """The role of every member by id. An override (member id -> role) wins over everything."""
    overrides = overrides or {}
    by_id = {m.id: m for m in members}
    groups = _group_roles(by_id, overrides)
    out: dict[str, Role] = {}
    for m in by_id.values():
        if m.group:
            out[m.id] = groups.get(m.id, UNCLASSIFIED)
        elif m.id in overrides:
            out[m.id] = Role(overrides[m.id], "high", "override")
        elif m.parent in groups:
            inherited = groups[m.parent]
            out[m.id] = Role(inherited.role, inherited.confidence, "group", inherited.group)
        else:
            out[m.id] = _fallback(m, groups)
    return out


def drum_category(m: Member, override: str | None = None) -> Classified:
    """The category of a drum track (one sound per track): the override, then its name and its devices' names."""
    evidence: list[tuple[Rank, str]] = [("override", override)] if override else []
    for text in (m.name, *m.devices):
        found = taxonomy.from_name(text)
        if found:
            evidence.append(("name", found))
    return taxonomy.combine(evidence)


def members(song: Song) -> list[Member]:
    """The tree's members of a song read with devices (and notes): one per track and group, effects and master left out."""
    notes = {t.id: t for t in song.tracks}
    out = []
    for chain in song.chains or ():
        if chain.type not in TREE_TYPES:
            continue
        track = notes.get(chain.ref["id"])
        entry = (chain.output or {}).get("entry") or {}
        names = tuple(d.name for d in chain.devices)
        seen = register(list(track.notes)) if track is not None and track.pitched else None
        out.append(
            Member(
                chain.ref["id"],
                chain.ref.get("name", ""),
                chain.type == GROUP,
                (chain.parent or {}).get("id"),
                (entry.get("track") or {}).get("id"),
                (track is not None and track.drums) or DRUM_DEVICE in names,
                names,
                seen["medianPitch"] if seen else None,
                seen["polyphony"] if seen else None,
            )
        )
    return out


def drum_categories(
    found: Iterable[Member], roles: Mapping[str, Role], overrides: Mapping[str, str] | None = None
) -> dict[str, Classified]:
    """The category of every drum track (a group has none), by member id."""
    overrides = overrides or {}
    return {m.id: drum_category(m, overrides.get(m.id)) for m in found if not m.group and roles[m.id].role == "drums"}
