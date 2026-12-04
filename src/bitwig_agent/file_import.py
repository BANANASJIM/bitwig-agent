"""clips.import: a local audio or MIDI file into an empty launcher slot, or onto the arranger at a beat.

A MIDI file is read here (midi_file) and written as one track's notes: clips.insert makes the clip in an empty slot or
on the arranger, or notes.set replaces the notes of a given clip; with tempo, transport.set then sets the file's first
tempo and time signature. Bitwig's own MIDI import is not used: it adds a track per MIDI track, asks about tempo in a
modal dialog and clears scene names.

The public API has no arranger insertion point, so an arranger import goes through a launcher slot: clips.import into
the track's first empty slot, clips.copy of that clip onto the timeline at start, then clips.delete of the slot clip.
Each runs as the standalone call would, with its own verification and holds, one entry each (three Undo steps). An
arranger clip already covering start is refused before anything is written; the clip's length is known only after the
import, so a copy refused for another reason still deletes the slot clip, leaving nothing behind. Otherwise the first
step that does not succeed stops the rest. Once the copy applied the result keeps the arranger clip's ref; a slot clip
left behind is named in next.
"""

from __future__ import annotations

from pathlib import PurePath
from typing import Any

from bitwig_agent import midi_file
from bitwig_agent.configured_insert import Call, run
from bitwig_agent.core.serialize import dumps
from bitwig_agent.errors import NOT_REACHED, bridge_error
from bitwig_agent.protocol import TOOLS
from bitwig_agent.protocol.base import SUCCEEDED, Outcome, shared_verification, worst
from bitwig_agent.protocol.clips import MAX_CLIP_NAME, is_midi


def within(method: str, timeout_ms: int) -> int:
    """The call's timeout cut to the step method's own ceiling: only the import itself waits for Bitwig to read a file."""
    return min(timeout_ms, TOOLS[method].max_timeout_ms)


def describe(path: str) -> dict[str, Any]:
    """What a clip made from the file is called, and the audio's length in seconds (None for MIDI or unreadable)."""
    return {"name": PurePath(path).stem, "seconds": seconds(path)}


def seconds(path: str) -> float | None:
    try:
        import soundfile  # noqa: PLC0415 - the optional [audio] extra loads on first use
    except ImportError:
        return None
    try:
        return float(soundfile.info(path).duration)
    except (OSError, RuntimeError, ValueError):  # not an audio file soundfile reads, or not readable
        return None


async def empty_slot(client: Any, track: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    """The ref of the track's first empty launcher slot, reading every scene window."""
    args: dict[str, Any] = {"target": track}
    while True:
        listed = await client.call("launcher.list", args, within("launcher.list", timeout_ms))
        for row in listed["slots"]:
            if not row["hasContent"]:
                return dict(row["ref"])
        if listed.get("complete", True) or "next" not in listed:
            raise bridge_error(
                "limit_reached",
                "An arranger import passes through an empty launcher slot of the track, and it has none.",
                next="Add a scene with scenes.insert, then import again.",
            )
        args = {"target": track, **listed["next"]}


async def refuse_covered_start(client: Any, to: dict[str, Any], timeout_ms: int) -> None:
    """An arranger clip on the track that already covers start would refuse the copy: refuse before the import."""
    listed = await client.call("arranger.list", {"target": to["track"]}, within("arranger.list", timeout_ms))
    for row in listed["clips"]:
        if row["start"] <= to["start"] < row["start"] + row["length"]:
            raise bridge_error(
                "overlap",
                f"Arranger clip {row['name']!r} ({row['start']}..{row['start'] + row['length']}) already covers "
                f"start {to['start']}; nothing was imported.",
                next="Move or delete that clip (clips.move, clips.delete), or import at another start.",
            )


def finish(entries: list[dict[str, Any]], clip: dict[str, Any] | None, track: dict[str, Any]) -> str:
    """What is left to do after the first entry that did not succeed; refs are JSON to pass back as they are."""
    failed = next(e for e in entries if Outcome(e["outcome"]) not in SUCCEEDED)
    if failed["step"] == "import":
        return str(failed.get("next", "Inspect the slot with launcher.list before any further write."))
    unknown = failed["outcome"] == Outcome.UNKNOWN
    own = f" The {failed['step']} step said: {failed['next']}" if unknown and "next" in failed else ""
    if failed["step"] == "copy" and unknown:
        return (
            f"The copy is unknown and the clip may already be on the arranger: inspect arranger.list "
            f"{dumps({'target': track})} before any further write, then ack arranger.quarantine. Only if the clip is "
            f"there, delete the launcher clip {dumps(clip)} with clips.delete; otherwise the file stays in that launcher "
            "clip. Never resend clips.copy or clips.import." + own
        )
    if failed["step"] == "copy":
        return refused_copy(failed, entries[2], clip, track)
    if Outcome(entries[1]["outcome"]) is not Outcome.APPLIED:  # copy sent or already_matched: not verified
        return (
            f"The copy was not verified ({entries[1]['outcome']}): inspect arranger.list {dumps({'target': track})} "
            f"before any further write; only if the clip is there, delete the launcher clip {dumps(clip)} with "
            "clips.delete. Never resend clips.copy or clips.import."
        )
    if unknown:
        return (
            f"The arranger clip is in this result; the delete is unknown: inspect launcher.list "
            f"{dumps({'target': track})} for the launcher clip {dumps(clip)} before any further write; never resend "
            "clips.delete." + own
        )
    return f"The arranger clip is in this result; the launcher clip {dumps(clip)} remains: delete it with clips.delete."


def refused_copy(
    copy: dict[str, Any], delete: dict[str, Any], clip: dict[str, Any] | None, track: dict[str, Any]
) -> str:
    """After a refused copy, the slot clip's cleanup decides what is left."""
    if Outcome(delete["outcome"]) is Outcome.APPLIED:
        return (
            f"Nothing is left: the launcher clip the import made was deleted again. The copy said: "
            f"{copy.get('message', copy['reason'])} Then import again."
        )
    if delete["outcome"] == Outcome.UNKNOWN:
        return (
            f"The copy was refused and deleting the launcher clip is unknown: inspect launcher.list "
            f"{dumps({'target': track})} for the launcher clip {dumps(clip)} before any further write; never "
            "resend clips.delete or clips.import."
        )
    return (
        f"The file is in the launcher clip {dumps(clip)}, not on the arranger: copy it with clips.copy and delete "
        "it with clips.delete, or delete it; do not repeat clips.import."
    )


def verdict(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Outcome the worst entry, verification by the leaf rule."""
    outcome = worst(entry["outcome"] for entry in entries)
    result: dict[str, Any] = {"outcome": outcome.value}
    shared = shared_verification(entries) if outcome is Outcome.APPLIED else None
    if shared is not None:
        result["verification"] = shared.value
    return result


def midi_write(song: midi_file.Song, chosen: midi_file.Track, to: dict[str, Any], name: str) -> Call:
    """The call that writes the track's notes: a new clip in a slot or on the arranger, or a given clip's notes."""
    if to.get("kind") == "clip":
        return Call("notes", "notes.set", {"target": to, "notes": chosen.notes, "range": "all"})
    length = song.length(chosen)
    shape = {"loop": {"length": length}} if "kind" in to else {"length": length}
    return Call("clip", "clips.insert", {"to": to, "name": name, **shape, "notes": chosen.notes})


async def midi_import(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    song = midi_file.read(args["path"])
    chosen = song.pick(args.get("track"))
    name = (chosen.name or PurePath(args["path"]).stem)[:MAX_CLIP_NAME]
    write = midi_write(song, chosen, args["to"], name)
    # an error from the write changed nothing: it stays the call's error
    written: dict[str, Any] = {
        "step": write.name,
        **await client.call(write.method, write.params, within(write.method, timeout_ms)),
    }
    entries = [written]
    if args.get("tempo"):
        meter = "/".join(map(str, song.meter))
        tempo = Call(
            "tempo", "transport.set", {"tempo": (song.tempos or [midi_file.DEFAULT_BPM])[0], "timeSignature": meter}
        )
        applied = Outcome(written["outcome"]) in SUCCEEDED
        entries.append(
            await run(client, tempo, within(tempo.method, timeout_ms)) if applied else {"step": "tempo", **NOT_REACHED}
        )
    file = {
        "name": name,
        "track": {**chosen.summary(), "dropped": chosen.dropped, "shortened": chosen.shortened},
        "meter": list(song.meter),
        "tempos": song.tempos,
    }
    return midi_report(entries, file, write.method)


def midi_report(entries: list[dict[str, Any]], file: dict[str, Any], method: str) -> dict[str, Any]:
    result = verdict(entries)
    outcome = Outcome(result["outcome"])
    written = entries[0]
    if "ref" in written:
        result["ref"] = written["ref"]
    if outcome not in SUCCEEDED:
        failed = next(e for e in entries if Outcome(e["outcome"]) not in SUCCEEDED)
        result["reason"] = failed["reason"]
        result["next"] = midi_finish(failed, method)
    return result | {"file": file, "entries": entries}


def midi_finish(failed: dict[str, Any], method: str) -> str:
    """What is left after the first step that did not succeed: the write's own next, or the tempo still to set."""
    if failed["step"] != "tempo":
        own = f"Inspect with {TOOLS[method].inspect} before any further write; never resend {method} or clips.import."
        return str(failed.get("next", own))
    if failed["outcome"] == Outcome.UNKNOWN:
        return (
            "The notes are written; tempo is unknown: inspect transport.get before any further write; never "
            "resend transport.set or clips.import."
        )
    return "The notes are written; the tempo was not set: set it with transport.set; do not repeat clips.import."


async def clips_import(client: Any, args: dict[str, Any], timeout_ms: int) -> dict[str, Any]:
    if is_midi(args["path"]):
        return await midi_import(client, args, timeout_ms)
    to = args["to"]
    if "kind" in to:  # a slot: the host's own import
        return dict(await client.call("clips.import", args, timeout_ms))
    file = describe(args["path"])
    await refuse_covered_start(client, to, timeout_ms)
    slot = await empty_slot(client, to["track"], timeout_ms)
    # an error from the import changed nothing: it stays the call's error
    wire = {"to": slot, "path": args["path"]} | ({"stretch": args["stretch"]} if "stretch" in args else {})
    imported: dict[str, Any] = await client.call("clips.import", wire, timeout_ms)
    entries = [{"step": "import", **imported}]
    if Outcome(imported["outcome"]) is Outcome.APPLIED:
        clip = imported["ref"]
        copied = await run(
            client, Call("copy", "clips.copy", {"from": clip, "to": to}), within("clips.copy", timeout_ms)
        )
        entries.append(copied)
        # Only a verified copy or a refusal that changed nothing frees the source; otherwise keep it.
        if Outcome(copied["outcome"]) in (Outcome.APPLIED, Outcome.NOT_APPLIED):
            delete = Call("delete", "clips.delete", {"target": clip})
            entries.append(await run(client, delete, within(delete.method, timeout_ms)))
        else:
            entries.append({"step": "delete", **NOT_REACHED})
    else:
        entries += [{"step": "copy", **NOT_REACHED}, {"step": "delete", **NOT_REACHED}]
    return report(entries, imported, file, to["track"])


def report(
    entries: list[dict[str, Any]], imported: dict[str, Any], file: dict[str, Any], track: dict[str, Any]
) -> dict[str, Any]:
    """Outcome the worst entry, verification by the leaf rule, the arranger clip's ref and the file."""
    result = verdict(entries)
    outcome = Outcome(result["outcome"])
    copied = entries[1]
    if Outcome(copied["outcome"]) is Outcome.APPLIED:
        result["ref"] = copied["ref"]
        if "clip" in copied:
            result["clip"] = copied["clip"]
    if outcome not in SUCCEEDED:
        failed = [e for e in entries if Outcome(e["outcome"]) not in SUCCEEDED]
        result["reason"] = next((e for e in failed if e["reason"] != "not_reached"), failed[0])["reason"]
        result["next"] = finish(entries, imported.get("ref"), track)
    if "audio" in imported:
        result["audio"] = imported["audio"]
    return result | {"file": file, "entries": entries}
