from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import ADD, EDIT, SET, STEER
from bitwig_agent.protocol.base import (
    NOT_RECORDING,
    STOPPED,
    UTF16_BYTES_PER_UNIT,
    Nonempty,
    StatusArgs,
    StrictModel,
    ToolSpec,
    long_timeout,
    omitted,
    validate_local_path,
)
from bitwig_agent.protocol.limits import LONG_DEFAULT_TIMEOUT_MS, SCENE_WINDOW, TRACK_WINDOW

MAX_PROJECT_NAME_UNITS = 128
MIN_PROJECT_PATH_PARTS = 3


PROJECT_EXTENSION = ".bwproject"

PROJECT_READ_TRACKS = 50
"""How many tracks one project.read page covers by default."""


class ProjectReadArgs(StrictModel):
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    include: list[Literal["mixer", "devices", "automation"]] = Field(
        default_factory=list,
        description="Reads beyond the arrangement: mixer (tracks.get), devices (tracks.routing.get, devices.list, "
        "modulators.list, devices.sidechain.get), automation (automation.lanes.list, automation.points.get).",
    )
    includeMuted: bool = omitted(description="Also read the notes of muted tracks (they are left out by default).")
    offset: int = Field(default=0, ge=0, le=TRACK_WINDOW - 1, description="First track row of this page.")
    limit: int = Field(
        default=PROJECT_READ_TRACKS, ge=1, le=TRACK_WINDOW, description="Track rows one page covers (the paging unit)."
    )


class CollectArgs(StrictModel):
    external: bool = omitted(description="Copy samples from outside any project folder or installed package.")
    packaged: bool = omitted(description="Copy samples that belong to an installed package (Bitwig's sound content).")

    @model_validator(mode="after")
    def require_one(self) -> Self:
        if not (self.external or self.packaged):
            raise ValueError("collect needs external or packaged true")
        return self


class ProjectSaveArgs(StrictModel):
    # Long by default: whether the Save Project pipeline runs (collect, or nothing marked modified) is known only
    # to the host.
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    collect: CollectArgs = omitted(
        description="Collect and Save: copy these samples into the project folder while saving in place; Bitwig points the project at the copies. The project must have a file."
    )


class ProjectSaveAsArgs(StrictModel):
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    path: str = Field(
        max_length=4096,
        description="Final project file: <dir>/<Name>/<Name>.bwproject for a new project folder (Bitwig names a new project's folder after it, so a plain folder of another name cannot hold it), or any .bwproject inside an existing project folder (one holding .bitwig-project). Absolute; no ~ expansion.",
    )
    overwrite: bool = omitted(
        description="Allow replacing an existing file at path (Bitwig keeps the old one in the project's auto-backups folder)."
    )
    allowAnyPath: bool = omitted(description="Allow a path outside Bitwig's configured projects folder.")

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        path = validate_local_path(self.path)
        if len(path.parts) < MIN_PROJECT_PATH_PARTS or not path.name.endswith(PROJECT_EXTENSION):
            raise ValueError(f"path must name a {PROJECT_EXTENSION} file inside a folder")
        name = path.name[: -len(PROJECT_EXTENSION)]
        if (
            not name
            or len(name.encode("utf-16-le", errors="surrogatepass")) // UTF16_BYTES_PER_UNIT > MAX_PROJECT_NAME_UNITS
            or name != name.strip()
            or name.startswith(".")
            or name.lower() == "template"
        ):
            raise ValueError(
                f"project name must be 1..{MAX_PROJECT_NAME_UNITS} characters without leading/trailing whitespace or a leading dot, and not 'template'"
            )
        if "auto-backups" in path.parts:
            raise ValueError("Bitwig refuses to save inside an auto-backups folder")
        return self


class ProjectOpenArgs(StatusArgs):
    timeoutMs: int = long_timeout(LONG_DEFAULT_TIMEOUT_MS)
    path: str = Field(max_length=4096, description="An existing .bwproject file. Absolute; no ~ expansion.")

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        path = validate_local_path(self.path)
        if not path.name.endswith(PROJECT_EXTENSION) or path.name == PROJECT_EXTENSION:
            raise ValueError(f"path must name a {PROJECT_EXTENSION} file")
        return self


MIDI_EXTENSIONS = (".mid", ".midi")


class ExportMidiArgs(StatusArgs):
    path: str = Field(
        max_length=4096,
        description="The new .mid or .midi file, in an existing folder. Absolute; no ~ expansion; refused if it exists.",
    )

    @model_validator(mode="after")
    def validate_path(self) -> Self:
        if validate_local_path(self.path).suffix.lower() not in MIDI_EXTENSIONS:
            raise ValueError("path must name a .mid or .midi file")
        return self


KEY_CHOICE = "an option label of project.key.get (case-insensitive) or its integer value; Bitwig's own list"


class ProjectKeySetArgs(StatusArgs):
    root: int | Nonempty = omitted(description=f"Root Key: {KEY_CHOICE} (e.g. 'D' or 2).")
    scale: int | Nonempty = omitted(description=f"Scale: {KEY_CHOICE} (e.g. 'Minor' or its pitch-class mask 1453).")

    @model_validator(mode="after")
    def require_change(self) -> Self:
        if not self.model_fields_set - {"timeoutMs"}:
            raise ValueError("project.key.set requires root or scale")
        return self


class StatusDetailArgs(StatusArgs):
    detail: Literal["full"] = omitted(
        description="full adds each domain's binding and coverage section; omitted, status is the brief project state."
    )


STATUS_DESCRIPTION = "Observe project/transport state, not proof of audio or persistence. projectModified: true = unsaved changes, null = unobserved (treat as unsaved). dialogOpen: true when Bitwig shows a modal dialog, then dialog {title, message, buttons} and projectReady=false (projectReadyReason modal_dialog): project writes are refused dialog_open until it is answered (dialog.answer, or the user); null = this host cannot tell (no native binding). detail=full adds the implemented methods by domain, windows, units and binding availability."
CONTEXT_GET_DESCRIPTION = f"One read-only orientation call (does not select or move the cursor): projectName, playing, tempo, the two recording/automation safety flags, sceneCount, tracks [{{ref (a track ref), index, name, type, selected, launcherSlots [{{ref (clip), playing}}] occupied slots of scenes 0-{SCENE_WINDOW - 1} only}}], launcherSlotsComplete (false when more scenes exist: read them with launcher.list), selectedTrack (track ref) and cursorClip (clip ref): the clip the user has selected in the launcher/editor, at any scene. Unobserved values are null, never guessed; cursorClip is null when no clip is selected or it lies outside the observed {TRACK_WINDOW} tracks. Your own notes.get/notes.set/clips.insert calls move cursorClip. Waits for a running scene-window operation."
PROJECT_SAVE_DESCRIPTION = (
    "Save the project via the native Save action; outcome applied only when Project.isModified is observed false. Otherwise outcome unknown, reason not_observed, never re-invoked: an untitled project opens a Save As dialog needing GUI/user completion, and an already open modal dialog (e.g. Recover Projects after a crash) blocks the save unseen. Check projectModified before retrying. With projectModified already false (Bitwig does not mark some edits, such as a track's arm), the open project's own file is still written, through Bitwig's Save Project pipeline as with collect but copying nothing: applied with the completion callback and the file rewritten. Still already_matched with nothing written: an untitled project; with a warning, where the pipeline is unavailable or cannot save the file in place (auto-backups copy, file outside a project folder). With collect (Collect and Save, version-gated): Bitwig's own Save Project pipeline saves the project's file in place without a dialog and copies the chosen samples into the project's samples folder; Bitwig's Collect and Save points the project at the copies (not read back; verificationScope not_reopen). The original files stay where they are, and no setting changes. Copies are full duplicates and packaged can pull in whole sound libraries (gigabytes): ask the user before collecting, packaged especially. external = samples outside any project folder or package, packaged = samples from installed packages. Refused before dispatch (invalid_target, nothing changed): an untitled project or one opened from auto-backups (Bitwig would open its Save dialog; next: project.saveAs), a file outside a project folder. outcome applied with Bitwig's completion callback, the file rewritten and projectModified=false; copied (only once the save completed without failure) lists the files new in the project folder since dispatch; anything else written there during the save is included, and null means the folder could not be listed. timeoutMs defaults to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + ". Results, busy, ack and jobs.get as for project.saveAs."
)
PROJECT_SAVE_AS_DESCRIPTION = (
    "Save the current project to an explicit path without a dialog (also an untitled one), through Bitwig's own Save Project pipeline; the open project then lives there (name = file name). path is the final file: <projects>/<Name>/<Name>.bwproject creates the project folder <Name>, or name a .bwproject inside an existing project folder. Refused before dispatch (an error, nothing changed): a path outside Bitwig's projects folder unless allowAnyPath, an existing file unless overwrite, an existing non-project folder, auto-backups. outcome applied only with Bitwig's completion callback, the file written (nonempty, new or changed), projectModified=false and projectName = Name. host_refused (an error, nothing written) when Bitwig refused (recording, already saving); job_failed is outcome unknown; no confirmation before the deadline is outcome unknown, reason deadline and job: follow it with jobs.get (project saves are busy until Bitwig's callback, or until you ack the job hold after inspecting). Inspect the file and status, never retry. Files in the old or another project folder are copied in (the dialog default); other external samples stay referenced. status detail=full projectSaveAs says whether the binding is available. The call waits up to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + " ms."
)
PROJECT_OPEN_DESCRIPTION = (
    "Open a project file without a dialog, through Bitwig's own open of a document by path: Bitwig opens it in a new "
    "project tab and selects it, and the controller follows the selected project; the project open before stays open "
    "in its tab, unsaved edits kept. A file already open in another tab selects that tab. The selected project's own "
    "file is already_matched, nothing sent. Refused before dispatch: a path that is not an existing .bwproject file "
    "(invalid_target), a playing transport or recording (unsafe_state). outcome applied only with Bitwig's completion "
    "callback, the controller's projectName equal to the file name and the selected project's file equal to path "
    "(the result has file, expectedProjectName, projectName, selectedFile); a same-name project still selected is "
    "unknown, reason readback_mismatch; host_refused (an error) when Bitwig refused; a failed open is outcome unknown, reason job_failed; "
    "no confirmation before the deadline is outcome unknown, reason not_observed (a dialog, for missing files or a "
    "newer version, may be waiting). Inspect status, never retry. A newly opened project's audio engine may be "
    "inactive: check status.engineActive and use project.activateEngine. The call waits up to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + " ms."
)
PROJECT_ACTIVATE_ENGINE_DESCRIPTION = 'Activate the audio engine for the current project (native "Activate Engine For Project" action, dispatched once, never retried). After a Bitwig restart the recovered project can have engineActive=false: clip launches then return not_observed and captures are silent. outcome applied only when hasActiveEngine is observed true within the request deadline (already_matched if it already was); otherwise outcome unknown, reason not_observed. clips.launch, audio.capture and grid.probe refuse with engine_inactive until this succeeds.'

PROJECT_KEY_GET_DESCRIPTION = "Read the project Key Signature (the transport bar's Root Key and Scale) from Bitwig's native model: root and scale are {value, label, options:[{value, label}]} with Bitwig's own option lists (root 0..11; scale value is a pitch-class bit mask, e.g. Major 2741, Minor 1453; label null for a mask outside the list), scaleName is Bitwig's own name of the current scale ('minor', or 'custom [...]'). verification native_readback. Needs the native gate (exact supported Bitwig and JAR hash): native_unavailable otherwise, the public API has no key signature."
PROJECT_KEY_SET_DESCRIPTION = "Set the project Key Signature: root and/or scale, each an option label from project.key.get (case-insensitive, e.g. root 'D', scale 'Minor') or its integer value. A choice outside Bitwig's own list is invalid_params before anything is written. Changed fields are written in one native transaction, one Undo step ('Set Key Signature'), then read back from the model: per-field outcome applied/already_matched with verification native_readback, or unknown with readback_mismatch (inspect project.key.get, never retry; further key writes are refused until ack). Recording or automation write blocks it (unsafe_state); playback may run. native_unavailable without the native gate."
EXPORT_MIDI_DESCRIPTION = "Write the notes of the Arranger timeline to a standard MIDI file through Bitwig's own Export MIDI job (the call its dialog makes; version-gated), changing no setting: type 1, 960 ticks per beat, one MIDI track per track that has content, named after it, the project tempo and time signature in the first. Launcher clips are not exported (Bitwig's rule): put them on the arranger with clips.copy first. Refused right before the job starts (an error, nothing written): an existing path (target_exists), a missing or read-only folder (invalid_target); Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. outcome applied when Bitwig reported completion and the file reads back as MIDI: tracks [{name, notes}], notes, tempo, ticksPerBeat, bytes, verification file_readback; an arranger without notes still writes a file and adds a warning. Completed without a file: outcome unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not completed in time (deadline), or a file that does not read as MIDI (readback_mismatch): outcome unknown; inspect the file, never retry."

PROJECT_READ_DESCRIPTION = (
    "The reads a project acquisition makes, in one host job: tracks.list, arranger.list, notes.get of each arranger "
    "instrument clip (one native job), devices.list of each track with notes, and the transport tempo and "
    "timeSignature lanes (automation.points.get); with include also tracks.get, tracks.routing.get, devices.list, "
    "modulators.list, devices.sidechain.get, automation.lanes.list and automation.points.get. Returns reads "
    "[{method, target?, result | error}] where result is what that method returns for target and error is the "
    "error it would answer ({code, reason, message, next?}); an unreadable element is an error entry, never "
    "omitted or empty. The per-track reads cover the page of limit track rows from offset; truncated {shown, total, "
    "nextOffset} is present when more rows follow (call again with offset = nextOffset). Read-only; no selection."
)


SPECS: dict[str, ToolSpec] = {
    "status": ToolSpec(StatusDetailArgs, STATUS_DESCRIPTION, True, examples=({}, {"detail": "full"})),
    "context.get": ToolSpec(StatusArgs, CONTEXT_GET_DESCRIPTION, True),
    "project.read": ToolSpec(
        ProjectReadArgs,
        PROJECT_READ_DESCRIPTION,
        True,
        examples=({}, {"include": ["mixer", "devices", "automation"], "offset": 50}),
        summary="Read tracks, arranger clips, every instrument clip's notes and the transport lanes in one host job; include adds mixer, devices (routing, modulators, sidechains) and automation. Each entry of reads holds one method's result or its error; page with offset from truncated.nextOffset.",
        records="reads",
    ),
    "project.save": ToolSpec(
        ProjectSaveArgs,
        PROJECT_SAVE_DESCRIPTION,
        False,
        examples=({}, {"collect": {"external": True}}),
        annotations=SET,
    ),
    "project.saveAs": ToolSpec(
        ProjectSaveAsArgs,
        PROJECT_SAVE_AS_DESCRIPTION,
        False,
        examples=({"path": "/home/me/Bitwig Studio/Projects/Agent Sketch/Agent Sketch.bwproject"},),
        annotations=EDIT,
    ),
    "export.midi": ToolSpec(
        ExportMidiArgs,
        EXPORT_MIDI_DESCRIPTION,
        False,
        examples=({"path": "/home/me/Music/Exports/Agent Sketch.mid"},),
        annotations=ADD,
    ),
    "project.open": ToolSpec(
        ProjectOpenArgs,
        PROJECT_OPEN_DESCRIPTION,
        False,
        examples=({"path": "/home/me/Bitwig Studio/Projects/Agent Sketch/Agent Sketch.bwproject"},),
        requires=STOPPED,
        annotations=STEER,
    ),
    "project.activateEngine": ToolSpec(StatusArgs, PROJECT_ACTIVATE_ENGINE_DESCRIPTION, False, annotations=STEER),
    "project.key.get": ToolSpec(StatusArgs, PROJECT_KEY_GET_DESCRIPTION, True),
    "project.key.set": ToolSpec(
        ProjectKeySetArgs,
        PROJECT_KEY_SET_DESCRIPTION,
        False,
        examples=({"root": "D", "scale": "Minor"}, {"scale": 2741}),
        requires=NOT_RECORDING,
    ),
}
