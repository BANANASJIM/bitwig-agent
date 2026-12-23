from __future__ import annotations

from collections.abc import Container
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from bitwig_agent.protocol.annotations import EDIT, READ, SET
from bitwig_agent.protocol.audio import wav_path
from bitwig_agent.protocol.base import (
    Nonempty,
    StatusArgs,
    StrictModel,
    ToolSpec,
    Uuid,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.grid import (
    DEVICE,
    TARGET,
    TYPE_ID_DESCRIPTION,
    UNK,
    GridDeviceArgs,
    GridVoicingFields,
    module_file,
)
from bitwig_agent.protocol.limits import CAPTURE_MAX_SECONDS, GRID_MODULES, MAX_STRING_UNITS
from bitwig_agent.protocol.recipes import BASS_SPEC
from bitwig_agent.protocol.refs import DeviceRef

MAX_APPLY_CONNECTIONS = 4096  # a full 1024-module Grid typically needs more cables than modules


class GridApplyDisplay(StrictModel):
    display: str = Field(
        min_length=1, max_length=64, description="Text with explicit unit, e.g. '1.2 kHz'; float parameters only."
    )


class GridApplySteps(StrictModel):
    steps: list[float] | Annotated[str, Field(pattern=r"^\$\{[A-Za-z0-9_]+\}$")] = Field(
        description="Step-array parameter (Steps/Pitches/Gates/Probabilities/Accents): entries from step 0, 1..256 finite numbers within -128..128, at most the live arrayLength; or a whole-value '${name}' block placeholder for such a list."
    )


class GridApplyLabel(StrictModel):
    label: str = Field(min_length=1, max_length=MAX_STRING_UNITS, description="Enum option label, e.g. '16th'.")


class GridApplyFile(StrictModel):
    file: str = Field(min_length=1, max_length=4096, description="Absolute path of the file to load.")

    @field_validator("file")
    @classmethod
    def validate_file(cls, value: str) -> str:
        return module_file(value)


CONTENT_KEYS = {"sample": "Sampler", "wavetable": "Wavetable"}
"""Module content loaded from a file, by entry key: the module type that holds it."""


def is_partial(fields: Container[str]) -> bool:
    """A module entry without type or typeId only sets params on the live module of that name."""
    return "type" not in fields and "typeId" not in fields


class GridApplyModule(StrictModel):
    name: str = Field(
        min_length=1,
        max_length=MAX_STRING_UNITS,
        description="Identity: the module's customName, unique and non-empty within the device.",
    )
    type: str = omitted(
        min_length=1,
        max_length=128,
        description="Catalog module name (e.g. 'Multiply'); exactly one of type or typeId.",
    )
    typeId: Uuid = omitted(description=TYPE_ID_DESCRIPTION)
    x: int = omitted(ge=-(2**31), le=2**31 - 1, description="Required with type or typeId; a partial entry has none.")
    y: int = omitted(ge=-(2**31), le=2**31 - 1, description="Required with type or typeId; a partial entry has none.")
    params: dict[str, bool | int | float | str | GridApplyDisplay | GridApplyLabel | GridApplySteps] = omitted(
        description=f"parameterId -> raw value, {{display:'1.2 kHz'}}, {{label:'16th'}}, {{steps:[1,0,0.5]}} (step arrays: first entries written, rest unchanged) or a string (string panels, e.g. Comment TEXT; at most {MAX_STRING_UNITS} UTF-16 units, multi-line ok)."
    )
    replace: bool = omitted(
        description="If a module with this name exists with another type, replace it in place with this type (Bitwig's Replace Module: position and the cords of shared port keys are kept); with sample or wavetable, also reload a module of the same type from the file (default: refuse another type, keep the content of the same type)."
    )
    sample: GridApplyFile = omitted(
        description="type Sampler only: {file} of a .multisample or .sfz file the Sampler is loaded from when it is inserted, or replaced (replace:true); plain audio files are refused, the Grid loader does not take them. A .sfz's sample= paths resolve relative to the .sfz's folder (an absolute one is appended to it), as in Bitwig. Not read back: grid.export does not show it and a re-apply keeps an existing module's sample unless replace is true."
    )
    wavetable: GridApplyFile = omitted(
        description="type Wavetable only: {file} of a .wt wavetable, loaded like sample."
    )

    @property
    def partial(self) -> bool:
        return is_partial(self.model_fields_set)

    @model_validator(mode="after")
    def validate_form(self) -> Self:
        given = self.model_fields_set
        if self.partial:
            if given & {"x", "y", "replace", *CONTENT_KEYS}:
                raise ValueError(
                    "a module entry without type or typeId is partial and takes name and params only (no x, y, replace, sample or wavetable)"
                )
            if "params" not in given:
                raise ValueError("a partial entry needs params")
        elif len({"type", "typeId"} & given) != 1:
            raise ValueError("supply exactly one of type or typeId")
        elif not {"x", "y"} <= given:
            raise ValueError("x and y are required with type or typeId")
        elif len(given & CONTENT_KEYS.keys()) > 1:
            raise ValueError("supply at most one of sample or wavetable")
        return self


class GridApplyConnection(StrictModel):
    from_: str = Field(
        alias="from",
        min_length=3,
        max_length=2048,
        description="Source output 'module name.PORT_KEY' (split on the last '.').",
    )
    to: str = Field(min_length=3, max_length=2048, description="Target input 'module name.PORT_KEY'.")


class GridApplyBlock(StrictModel):
    params: dict[str, bool | int | float | str | list[float]] = omitted(
        description="Parameter name -> default (a list for step arrays); params values of the form '${name}' (whole value) take it, or the instance's args value."
    )
    modules: Annotated[
        list[GridApplyModule],
        Field(
            min_length=1,
            max_length=MAX_STRING_UNITS,
            description="Modules with local names and positions relative to the instance (no nesting).",
        ),
    ]
    connections: Annotated[list[GridApplyConnection], Field(max_length=MAX_APPLY_CONNECTIONS)] = omitted(
        description="Cables between the block's own modules, by local names."
    )

    @model_validator(mode="after")
    def validate_whole_modules(self) -> Self:
        if any(m.partial for m in self.modules):
            raise ValueError("block modules need type or typeId, x and y; partial entries are not part of a block")
        return self


class GridApplyInstance(StrictModel):
    block: str = Field(min_length=1, max_length=MAX_STRING_UNITS, description="Key of a block in blocks.")
    prefix: str = omitted(
        max_length=MAX_STRING_UNITS,
        description="Prepended to every local module name (e.g. 'D1: '); instances need distinct prefixes.",
    )
    dx: int = omitted(ge=-(2**31), le=2**31 - 1, description="Offset added to every module x (default 0).")
    dy: int = omitted(ge=-(2**31), le=2**31 - 1, description="Offset added to every module y (default 0).")
    args: dict[str, bool | int | float | str | list[float]] = omitted(description="Values for the block's params.")


class GridRenderArgs(GridDeviceArgs):
    outPath: Nonempty = Field(
        description="Absolute normalized path of the image to write; refused if it exists unless overwrite=true."
    )
    fileType: Literal["svg", "png"] = omitted(
        description="svg (default) or png (needs rsvg-convert or magick on PATH)."
    )
    overwrite: bool = omitted(description="Replace an existing file at outPath.")
    namespace: str = omitted(
        min_length=1,
        max_length=MAX_STRING_UNITS,
        description="customName prefix to highlight; other modules are dimmed.",
    )
    showConnections: bool = omitted(description="Draw cables (default true).")
    scale: float = omitted(ge=0.25, le=4, description="Image scale factor (default 1).")

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        validate_local_path(self.outPath)
        return self


class GridExportArgs(GridDeviceArgs):
    namespace: str = omitted(
        min_length=1,
        max_length=MAX_STRING_UNITS,
        description="Export only modules whose customName starts with this; cables to/from other modules become `external` names.",
    )
    includeParams: Literal["changed", "all", "none"] = omitted(
        description="changed (default): params differing from the bundled schema's defaults; all; none."
    )


class GridProbeArgs(GridDeviceArgs):
    timeoutMs: int = long_timeout()
    port: Annotated[str, Field(min_length=3, max_length=MAX_STRING_UNITS)] = Field(
        description="'<module name>.<OUT port key>' of a module in this device, e.g. 'H: lead.OUT'; the name is the customName (or generated name) from grid.export."
    )
    seconds: float = Field(ge=0.2, le=CAPTURE_MAX_SECONDS, description="Recording length.")
    mode: Literal["probe", "mono_pitch", "onsets", "level", "bands"] = Field(
        description="audio.analyze mode run on the recording. bands = band balance plus spectral peaks (Hz, note name, cents) for steady or noisy sources that mono_pitch cannot pitch."
    )
    allowAudible: bool = omitted(
        description="Allow recording without a silent route. An existing silent route stays in effect."
    )
    outPath: Nonempty = omitted(
        description="Keep the recorded WAV here (absolute .wav path); otherwise it is deleted after analysis."
    )
    overwrite: bool = omitted(description="With outPath: replace an existing file; refused by default.")
    key: str = omitted(
        pattern=r"^[A-Ga-g][#b]?:(ionian|dorian|phrygian|lydian|mixolydian|aeolian|locrian|harmonic_minor)$",
        description="bands: e.g. 'F:aeolian', adds in-key chroma share.",
    )
    bpm: Annotated[float, Field(ge=20, le=666)] = omitted(description="mono_pitch: adds 16th-grid positions.")
    skipSeconds: Annotated[float, Field(ge=0, le=3600)] = omitted(description="Ignore audio before this time.")
    method: Literal["flux", "envelope"] = omitted(description="onsets/mono_pitch onset detector (default flux).")
    threshold: Annotated[float, Field(ge=0.01, le=0.9)] = omitted(description="onsets/mono_pitch sensitivity.")
    windowSeconds: Annotated[float, Field(ge=0.01, le=60)] = omitted(
        description="level: window length; bands: window length (default 8)."
    )

    @field_validator("outPath")
    @classmethod
    def validate_out_path(cls, value: str) -> str:
        return wav_path(value)

    @model_validator(mode="after")
    def validate_options(self) -> Self:
        if self.overwrite and not self.outPath:
            raise ValueError("overwrite applies with outPath only")
        if self.key and self.mode != "bands":
            raise ValueError("key applies to mode=bands only")
        return self


class GridApplyArgs(StatusArgs):
    target: DeviceRef = Field(description="The Grid device: a device ref from devices.list.")
    modules: Annotated[
        list[GridApplyModule],
        Field(
            max_length=MAX_STRING_UNITS,
            description="Declared modules; [] only with prune=true and a namespace (empties the namespace), with pruneAll=true (deletes every module not in external) or with instances.",
        ),
    ] = omitted()
    blocks: dict[str, GridApplyBlock] = omitted(
        description="Reusable sub-patches: {name: {params?, modules, connections?}}; expanded by instances before validation."
    )
    instances: Annotated[list[GridApplyInstance], Field(max_length=1024)] = omitted(
        description="Copies of blocks: {block, prefix?, dx?, dy?, args?}. Module names become prefix+local name, positions shift by dx/dy; cables from/to an instance use the expanded names."
    )
    connections: Annotated[list[GridApplyConnection], Field(max_length=MAX_APPLY_CONNECTIONS)] = omitted(
        description="Cables between declared modules; one source per target input."
    )
    namespace: str = omitted(
        min_length=1,
        max_length=MAX_STRING_UNITS,
        description="customName prefix (e.g. 'H: ') that prune may delete from.",
    )
    prune: bool = omitted(
        description="Also disconnect unlisted inputs of declared modules inside the namespace and delete namespace modules absent from the spec. Inputs of declared modules outside the namespace are kept (warning names both ends) unless allowOutsideDisconnect."
    )
    pruneAll: bool = omitted(
        description="Opt in to managing the WHOLE device (mutually exclusive with namespace): delete every module the spec does not declare (unnamed ones too; `external` excepted), replace same-named modules of another type (as replace:true), and disconnect every undeclared input. Deletes run first; all of it is listed in the dryRun plan and warnings. Use dryRun first."
    )
    allowOutsideDisconnect: bool = omitted(
        description="With prune and a namespace: also disconnect unlisted inputs of declared modules outside the namespace (listed by name in warnings and the dryRun plan)."
    )
    external: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=MAX_STRING_UNITS)]], Field(max_length=1024)
    ] = omitted(
        description="Names of live modules this spec only wires to or from (e.g. 'X: sum'); they must exist, are used in connections like declared modules, and their type, position and params are never touched; never pruned."
    )
    dryRun: bool = omitted(description="Return the plan without writing anything.")
    replace: bool = omitted(
        description="Default for every module: replace an existing same-named module of another type instead of refusing."
    )
    voicing: GridVoicingFields = omitted(
        description="Poly Grid device voicing to converge to (voices, voiceStacking, monoMode, ...); only differing fields are written; refused before any write on Note/FX Grid."
    )

    @model_validator(mode="after")
    def validate_spec(self) -> Self:
        if any(m.partial for m in self.modules or []) and (self.prune or self.pruneAll or self.replace):
            raise ValueError(
                "partial entries (name and params only) cannot be combined with prune, pruneAll or replace"
            )
        if "voicing" in self.model_fields_set and not self.voicing.model_fields_set:
            raise ValueError("voicing must name at least one field")
        if self.pruneAll and (self.namespace or self.allowOutsideDisconnect):
            raise ValueError(
                "pruneAll manages the whole device: do not combine it with namespace or allowOutsideDisconnect"
            )
        if not self.modules and not self.instances and not (self.prune and self.namespace) and not self.pruneAll:
            raise ValueError(
                "modules may be empty only with prune=true and a non-empty namespace, pruneAll=true, or with instances"
            )
        if self.instances and not self.blocks:
            raise ValueError("instances need blocks")
        names = [m.name for m in self.modules or []]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"module names must be unique: {dupes}")
        ext = self.external or []
        dupes = sorted({n for n in ext if ext.count(n) > 1})
        if dupes:
            raise ValueError(f"external names must be unique: {dupes}")
        targets = [c.to for c in self.connections or []]
        dupes = sorted({t for t in targets if targets.count(t) > 1})
        if dupes:
            raise ValueError(f"an input takes one source; repeated targets: {dupes}")
        return self


class GridDescribeArgs(StatusArgs):
    type: str = omitted(
        min_length=1,
        max_length=128,
        description="Module display name (e.g. 'Select In') or typeId; exactly one of type or query.",
    )
    query: str = omitted(
        min_length=1, max_length=256, description="Keywords ranked against module names, descriptions and keywords."
    )
    lang: Literal["en", "de", "es", "fr", "ja", "ko", "zh"] = omitted(
        description="Documentation language (default en)."
    )
    limit: int = omitted(ge=1, le=50, description="Maximum query matches (default 10).")
    installationRoot: str = omitted(
        min_length=1,
        max_length=4096,
        description="Bitwig install directory containing resources/localization; default $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio.",
    )

    @model_validator(mode="after")
    def validate_one_selector(self) -> Self:
        if len({"type", "query"} & self.model_fields_set) != 1:
            raise ValueError("supply exactly one of type or query")
        if "limit" in self.model_fields_set and "query" not in self.model_fields_set:
            raise ValueError("limit applies only to query")
        return self


GRID_DESCRIBE_DESCRIPTION = "Bitwig's own built-in documentation for Grid modules, read offline from the local Bitwig install (client-side; no host call, nothing bundled). Read it before using an unfamiliar module: description, keywords, category, per-port and per-parameter notes (best-effort match to the module catalog ports/parameters) and rawEntries (every resource entry for the module id). type=<display name or typeId> returns one module; query=<keywords> returns ranked matches (limit 1..50, default 10). lang en|de|es|fr|ja|ko|zh. installationRoot overrides $BITWIG_INSTALLATION_ROOT, the install of $BITWIG_API_JAR, then /opt/bitwig-studio. Also merges the bundled schema: footprint {width,height}, per-parameter kind/unit/minimum/maximum/default/options and rawScale (how raw maps to the display; status verified|measured). Query matches carry category and match category names (query=filter lists the Filter modules). Covers the module set of the bundled schema for the connected host (offline: the newest supported); unmapped modules say so. type returns {name, typeId, resourceId, description?, keywords?, category?, categoryDescription?, ports[{key, name, direction, description?}], parameters[{id, name, description?}], rawEntries, revisions?}. Module names map to resource ids by normalized name; port and parameter notes are matched best-effort by key or name, so a missing description does not mean the item is undocumented: check rawEntries. A module with no resource entry has resourceId null; a missing resources folder fails invalid_params naming installationRoot. Keys missing in lang fall back to English."
APPLY_SAFE = (
    "Transport: recording and automation write must be off for every apply. A spec that inserts, deletes, renames, moves or rewires "
    "needs a stopped transport; one that only changes parameter values, step arrays, voicing or partial entries runs while playing. "
    "Needs a complete bounded graph of at most "
    f"{GRID_MODULES} modules to read, a final device within the host's module limit (at most 1024), and a device ref target from devices.list. "
)
GRID_APPLY_DESCRIPTION = (
    "Declarative, re-appliable patch for ONE Grid device, composed client-side from the grid.* methods (not a host method). Spec: target (a device ref from devices.list), modules=[{name, type|typeId, x, y, params?}], connections=[{from:'module name.OUT', to:'module name.IN'}] (split on the last '.'), optional namespace, prune, dryRun. Identity is the unique non-empty customName: existing modules are reused (type must match), missing ones inserted by typeId (batches of 16), renamed, then moved to x/y after all inserts. params: raw value, {display:'1.2 kHz'} or {label:'16th'} (enum); equal values are skipped. Wrong cables are set (one source per input); unlisted inputs are left alone. prune=true disconnects them and deletes modules whose customName starts with namespace but are absent from the spec; unnamed and out-of-namespace modules are never deleted. Prune never cuts inputs of declared modules outside the namespace unless allowOutsideDisconnect=true (warnings name both ends). external=['X: sum',...] lists live modules the cables may reference without declaring them (must exist; never moved, retyped or pruned); grid.export produces a spec of an existing patch (the same refs replay after an extension restart), unnamed modules match by their generated name '_<type>_<x>_<y>'. modules:[] is accepted with prune+namespace (empties the namespace), with pruneAll (deletes every module not in external, unnamed ones included) or with instances. pruneAll=true (no namespace) manages the whole device instead: deletes every undeclared module (unnamed too; external excepted), replaces retyped names and disconnects undeclared inputs, deletes first, all listed in the dryRun plan and warnings; use dryRun first (mutually exclusive with namespace and allowOutsideDisconnect; implies prune and replace). Use ONE spec per Grid device, sections as namespaces inside it: two specs sharing a namespace with prune delete each other's modules. String params (Comment TEXT) are written too. replace=true (spec or per module) swaps an existing same-name module of another type in place (Bitwig's Replace Module: cords on port keys both types have stay; others are dryRun plan.droppedConnections). A Sampler entry may carry sample:{file} (.multisample/.sfz; plain audio is refused), a Wavetable wavetable:{file} (.wt): loaded on insert, or reloaded with replace:true (the same module, parameters back to the loaded defaults, then the spec's params and cords written again); the file is not read back, so grid.export does not show it and a re-apply leaves existing content alone (a warning says so) unless replace:true. Replace steps report connectionsKept, connectionsDropped and sameModule, a file with fileContentReadBack:false; a replace and the rename after it are two Undo steps; dropped cords on ports the new type lacks are also a warning. Use a delimited namespace like 'H: ' (prefix match). Reusable blocks: blocks={name:{params?:{p:default}, modules, connections?}} + instances=[{block, prefix?, dx?, dy?, args?}] expand before validation (names prefix+local, positions +dx/dy, whole-value '${p}' in params filled from args/defaults, numbers stay numbers; no nesting; cables to/from instances use expanded names; result maps instances to module names). {display:'3 ms'}/'0.5 s' also works for the listed time parameters (AD/ADSR/AR/Pluck envelopes, Logic Delay, Gate Length, Lag, ...; converted to raw client-side), others need raw. Also converted client-side per grid.describe parameters[].rawScale: '-12 st' (Transpose, oscillator PITCH/PITCH_MOD), '-6 dB'/'50 %' (Amplify, Mixer LEVEL), Hz/kHz (filter CUTOFF; Clock; LFO/S&H LFO RATE with TIMEBASE Hertz/Kilohertz set in the same module), % (Chance, SVF RESONANCE, Mod Delay FEEDBACK), ms (All-pass Delay); works for zero defaults and range-checks. Result notes carry measured behaviour for the types used, and warnings also flag a raw oscillator DETUNE write below 0.5 in magnitude (raw = cbrt(Hz), so raw 0.25 is about 0.02 Hz; {display:'1.5 Hz'} converts and does not warn). Order: validate, voicing, prune deletes, names of existing modules, moves (collision-free), replacements, inserts by typeId (each batch renamed immediately; after an unknown insert outcome the inserted modules are not renamed and are listed in unnamedModules), re-read and move what reflow displaced, parameters (batches of 64, compare-and-set from a fresh read), connections (batches of 32). The whole spec is validated first (types, ports, parameter ids, did-you-mean) and a failure writes nothing; offline against the bundled schema of the connected host, else against the live module catalog. Stops at the first error or non-success outcome, never retries; returns outcome (worst of what it did; already_matched when nothing needed writing), applied {inserted, replaced, renamed, moved, paramsWritten, connections, disconnected, deleted}, alreadyMatched, steps, moduleIds, params ({'module name.PARAMETER': the display the host read back after the write}, so a display write such as '800 Hz' is checked in the same call), plus reason, failure {phase, method, response} (method is an agent-callable method, or the step name when an internal building block failed) and notReached when stopped (an unknown outcome is inspected with grid.export, a held topology change released with ack <id>). dryRun carries no outcome: dryRun:true, planned counts and plan (moves of inserted modules are decided after insertion); it also reads the target and fails closed on a null customName. Partial mode: a module entry without type or typeId is {name, params} only and sets those params on the live module of that name (the same value forms; x, y and replace are refused, and so are prune, pruneAll and replace anywhere in the spec); it never inserts, moves or retypes: use it for one change such as {name:'F: lp', params:{CUTOFF:{display:'800 Hz'}}}. Params may be step arrays {steps:[...]} (Steps/Pitches/Gates/Probabilities/Accents; Pitches in Grid pitch units: 0 = MIDI 60, 1 semitone = 1/120, 1 octave = 0.1) and top-level voicing:{voices,voiceStacking,monoMode,...} converges a Poly Grid's voicing (only differing fields written; a Note/FX Grid is invalid_params before any write). Step arrays hold 1..256 entries within -128..128 (checked offline); arrayLength is checked against the live row, equal prefixes are skipped and entries beyond the list stay unchanged. String params hold at most 1024 UTF-16 units. Warnings flag known traps (ignored phase cable with DEVICE_PHASE on, filter KEYTRACK on a voiced Grid, unconnected or dead-end modules, PITCH_MOD 0); a real build returns diagnosticsMarker: pass it as diagnostics.get sinceMarker to see rejections after the build (grid_rejected bursts DURING the build are expected). dryRun returns the plan only (read-only, dryRun:true) plus wouldFail: what a real apply would certainly be refused for ({reason, message}: transport state (unsafe_state: recording, automation write, or playing when the spec inserts, deletes, renames, moves or rewires), unreachable target (then plan is empty)); display writes the host converts itself are warnings. A dry run is optional for an ordinary apply (a bad spec writes nothing) and worth it before prune, pruneAll or replace. Correct a validation refusal. On unknown stop and inspect with grid.export. Never repeat an unknown write. "
    + APPLY_SAFE
    + UNK
)
GRID_PROBE_DESCRIPTION = "Listen to one Grid output port (client-side, Linux/PipeWire or macOS 14.2+ with Core Audio, composed from the Grid reads, audio.capture and audio.analyze, with temporary cable edits). Snapshots the cables into every Audio Out of the device, rewires the probe port '<module name>.<OUT port>' to one existing Audio Out (the one already wired, else the first; the others are disconnected; no module is created), records seconds (0.2..1800) from the start of the arrangement, restores every cable by compare-and-set (an input someone else changed meanwhile is left alone) and returns audio.analyze of mode probe|mono_pitch|onsets|level|bands (bands = band balance + spectral peaks with note names: use it for steady/noisy sources mono_pitch cannot pitch). outPath (+overwrite) keeps the recorded WAV, otherwise it is deleted. Needs audio.route silent unless allowAudible, recording and automation write off (a playing transport is stopped; it stays stopped). A restore that cannot finish returns outcome unknown (reason job_failed) with left (inputs still changed, with their original source) or, when the graph could not be read, originally plus restoreError: reconnect them first (grid.apply). On macOS the recorder checks the process tap before the first cable edit and capture.allZero reports whether both recorded channels contain only zeros. A capture or analysis error is returned after the restore. Never retried. Returns outcome applied with port, audioOut, cablesChanged, restored:true, capture, analysis and transportStopped. Read the Grid first (grid.export) for names."
GRID_EXPORT_DESCRIPTION = "Read ONE Grid device (all pages) as a grid.apply spec plus what a spec cannot carry (client-side, read-only; it writes no file: pipe the result or keep structuredContent). Use it to work on an existing patch: edit the spec, apply it back; the spec holds only names, so a saved export replays after an extension restart. Result: spec (modules by customName, type, x, y, params with raw values, enum as {label}, string and step arrays included; cables as 'name.PORT' pairs; voicing on Poly Grid), refs ({module name: gridModule ref}, for parameter refs in automation, modulation and devices.remote.define), sizes ({module name: [width, height]}, measured by the host in Grid cells), unnamed (modules without a unique customName carry the generated name '_<type>_<x>_<y>', which grid.apply matches) and warnings. includeParams: changed (default; differs from the bundled schema's defaults) | all | none. namespace exports only that prefix; cables to/from other modules turn into `external` names. Applying the export to the same device is already_matched. Pages internally (params in pages of 64); fails with not_ready rather than return part of a device. Also returns moduleCount, connectionCount and includeParams; no outcome (nothing is written). Unnamed modules carry their generated name; modules sharing a customName also get generated names, so rename them before applying. With namespace the spec carries only that prefix, namespace, and external (the outside modules the kept cables reference)."
GRID_RENDER_DESCRIPTION = "Draw ONE Grid device's layout to an image file, composed client-side from the Grid reads (not a host method; read-only toward Bitwig, writes only outPath). Use it to see what you built when the Grid editor is not visible. target (device ref) plus outPath (absolute; refused if it exists unless overwrite=true), fileType svg (default) or png (rsvg-convert, else magick, else error), optional namespace (customName prefix to highlight, others dimmed), showConnections (default true), scale 0.25..4. Modules are coloured by category, Label modules are section headers, Comment modules show their text, cables run from output to input side. Returns outcome applied with verification file_readback (the file read back; unknown/readback_mismatch otherwise), outPath, bytes, imageSize and a layout summary: moduleCount, connectionCount, boundingBox (cells), categories, overlaps (pairs of modules sharing cells, capped at 50, with overlapCount), unconnected modules (capped; Label and Comment excluded), sections inferred from 'P: ' name prefixes with bounding boxes, density (occupied cells / bbox cells). Reads all pages (structure only; parameters only for Comment TEXT); fails with not_ready rather than draw part of a device."


SPECS: dict[str, ToolSpec] = {
    "grid.describe": ToolSpec(
        GridDescribeArgs,
        GRID_DESCRIBE_DESCRIPTION,
        True,
        examples=(
            {"type": "Select In"},
            {"query": "random trigger", "lang": "en"},
        ),
        host=False,
    ),
    "grid.apply": ToolSpec(
        GridApplyArgs,
        GRID_APPLY_DESCRIPTION,
        False,
        examples=({"target": DEVICE, **BASS_SPEC},),
        host=False,
        annotations=SET,
    ),
    "grid.probe": ToolSpec(
        GridProbeArgs,
        GRID_PROBE_DESCRIPTION,
        False,
        examples=({**TARGET, "port": "H: osc.OUT", "seconds": 4, "mode": "mono_pitch"},),
        host=False,
        annotations=EDIT,
    ),
    "grid.export": ToolSpec(
        GridExportArgs,
        GRID_EXPORT_DESCRIPTION,
        True,
        examples=({**TARGET, "includeParams": "changed"},),
        host=False,
        annotations=READ,
    ),
    "grid.render": ToolSpec(
        GridRenderArgs,
        GRID_RENDER_DESCRIPTION,
        True,
        examples=({**TARGET, "outPath": "/tmp/grid.svg"},),
        host=False,
        annotations=SET,
    ),
}
