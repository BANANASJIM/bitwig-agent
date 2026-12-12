from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import ADD
from bitwig_agent.protocol.base import NOT_RECORDING, Nonempty, StatusArgs, ToolSpec, omitted, validate_local_path
from bitwig_agent.protocol.devices import DEVICE_REF_EXAMPLE
from bitwig_agent.protocol.limits import PRESET_PAGE
from bitwig_agent.protocol.refs import DeviceRef


class PresetSearchArgs(StatusArgs):
    query: str = omitted(
        min_length=1,
        max_length=4096,
        description="Words that must all occur in the preset name, folders, package, creator or readable metadata; case, spaces and punctuation ignored.",
    )
    deviceName: str = omitted(
        min_length=1,
        max_length=4096,
        description="Device name (readable metadata) or a folder named for it, e.g. Polymer, Poly Grid, Convolution.",
    )
    deviceType: Literal["instrument", "audio-effect", "note-effect"] = omitted(
        description="Only presets whose readable metadata gives this type; encrypted package presets have none."
    )
    category: str = omitted(
        min_length=1,
        max_length=4096,
        description="Preset/device category from readable metadata, or a folder name (e.g. Synth Bass, Drums).",
    )
    limit: int = Field(default=25, ge=1, le=PRESET_PAGE)
    offset: int = Field(default=0, ge=0, le=1000000)


PRESET_EXTENSION = ".bwpreset"
TAG_SPACE = " \t\n\x0b\f\r"  # the whitespace Bitwig splits tags on (Java regex \s)


class PresetSaveArgs(StatusArgs):
    target: DeviceRef
    path: str = Field(
        max_length=4096,
        description="The new .bwpreset file; its name is the preset's name. Absolute; no ~ expansion; refused if it exists; missing folders are created. To make it a library preset, put it in <a presets.search user root>/Presets/<device name>/, where Bitwig's own Save Preset puts it.",
    )
    creator: Nonempty = omitted(
        description="Creator; by default the one the device's preset already names, else Bitwig's own user name, as the Save Preset dialog fills in."
    )
    category: Nonempty = omitted(
        description="Preset category, e.g. Pad or Bass; by default the one the device's preset already names."
    )
    tags: Nonempty = omitted(
        description="Tags as words separated by spaces, e.g. 'dark warm'; saved as the dialog saves them: lower case, sorted, each once. By default the device's preset's tags."
    )
    description: Nonempty = omitted(description="Free text; by default the device's preset's description.")

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        path = validate_local_path(self.path)
        if path.suffix.lower() != PRESET_EXTENSION:
            raise ValueError("path must name a .bwpreset file")
        if self.tags is not None and not self.tags.strip(TAG_SPACE):
            raise ValueError("tags must contain a word")
        return self


PRESETS_SEARCH_DESCRIPTION = "Search the user's preset library and installed packages offline by file name and folders (no host call): query words, deviceName (name or folder, e.g. Polymer, Convolution), deviceType, category, limit/offset. User-library presets expose device, deviceType, category, creator, comment and tags from their plain header; package presets are encrypted, so they carry only path, creator, package and folders. Each hit has insert {kind: file, path}: pass it to devices.insert. Insertion and the resulting sound are verified separately: a hit is a file, not proof it loads. It walks the user library (~/Bitwig Studio/Library) and installed packages (~/.BitwigStudio/installed-packages plus the macOS and Windows locations; BITWIG_PRESET_ROOTS replaces the roots) for .bwpreset files. Readable headers also give deviceCategory, and tags (a word list also matched by query words); encrypted package presets carry metadataReadable false, and deviceName then matches their folder names and category their folder and package names. Query words found in the name or folders rank above words found only in other fields, and an exact name match ranks first."


PRESETS_SAVE_DESCRIPTION = "Save a device's current state as a new .bwpreset file through the calls Bitwig's own Save Preset dialog makes (version-gated), changing no setting and not the project: Grid, built-in and plug-in devices, at the root or inside a chain. The preset's name is the file's name; creator, category, tags and description are written into its plain header, which presets.search reads. External samples are embedded, as the dialog does by default: the referenced samples are copied into the preset, so it can be as large as they are, and a large save may still be running at the deadline (an unknown result: inspect the file, never retry). Refused right before the job starts (an error, nothing written): an existing path (target_exists), a nearest existing folder that is not writable (invalid_target); missing folders are created. Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. applied {file, bytes, name, ref, verification file_readback} once Bitwig's save job ended and the file's header parses to its end and holds the metadata written; load it with devices.insert {kind: file, path}. Ended without a file: unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not ended in time (deadline), or a header that does not read back (readback_mismatch): unknown; inspect the file, never retry. tags without a word are invalid; an empty creator is invalid (omit it to keep the creator the device's preset names, else Bitwig's own user name). Packaged samples are not embedded. A preset saved outside the user library (<user library>/Presets/<device name>/) is found by presets.search only with BITWIG_PRESET_ROOTS."


SPECS: dict[str, ToolSpec] = {
    "presets.search": ToolSpec(
        PresetSearchArgs,
        PRESETS_SEARCH_DESCRIPTION,
        True,
        examples=({"query": "warm pad", "deviceName": "Polymer", "limit": 10},),
        host=False,
        records="presets",
    ),
    "presets.save": ToolSpec(
        PresetSaveArgs,
        PRESETS_SAVE_DESCRIPTION,
        False,
        examples=(
            {
                "target": DEVICE_REF_EXAMPLE,
                "path": "/home/me/Bitwig Studio/Library/Presets/Polymer/Night Pad.bwpreset",
                "category": "Pad",
                "tags": "dark warm",
            },
        ),
        requires=NOT_RECORDING,
        annotations=ADD,
    ),
}
