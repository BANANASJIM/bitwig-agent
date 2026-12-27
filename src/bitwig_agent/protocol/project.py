from __future__ import annotations

from typing import Literal, Self

from pydantic import Field, model_validator

from bitwig_agent.protocol.annotations import ADD, EDIT, SET, STEER
from bitwig_agent.protocol.base import (
    NOT_RECORDING,
    STOPPED,
    Nonempty,
    StatusArgs,
    StrictModel,
    ToolSpec,
    long_timeout,
    omitted,
    utf16_units,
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
    include: list[Literal["mixer", "devices", "parameters", "automation"]] = Field(
        default_factory=list,
        description="Reads beyond the arrangement: mixer (tracks.get), devices (tracks.routing.get, devices.list, "
        "modulators.list, devices.sidechain.get), parameters (devices.list and parameters.list of every device, so one page holds every device's parameters; with automation each row also carries automated, true when its track's lane list names the parameter, false when its track's lanes are all mapped and none names it, absent when that is not known: the track's lanes could not be read, or one of them has no target the read can map), automation (automation.lanes.list, automation.points.get).",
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
            or utf16_units(name) > MAX_PROJECT_NAME_UNITS
            or name != name.strip()
            or name.startswith(".")
            or name.lower() == "template"
        ):
            raise ValueError(
                f"project name must be 1..{MAX_PROJECT_NAME_UNITS} characters without leading/trailing whitespace or a leading dot, and not 'template'"
            )
        if any(part.lower() == "auto-backups" for part in path.parts):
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


STATUS_DESCRIPTION = (
    "Observe project/transport state, not proof of audio or persistence. projectModified: true = unsaved changes, null = unobserved (treat as unsaved). dialogOpen: true when Bitwig shows a modal dialog, then dialog {title, message, buttons} and projectReady=false (projectReadyReason modal_dialog): project writes are refused dialog_open until it is answered (dialog.answer, or the user); null = this host cannot tell (no native binding). The Dashboard can be open when dialogOpen is false. detail=full adds the implemented methods by domain, windows, units and binding availability. "
    "Also returns hostVersion, apiVersion, projectName, projectFile (absolute .bwproject path or null), projectBinding (file, untitled, or unknown when native access is unavailable or the project is not yet bound), engineActive, playing, the two window capacities, instance {pid, parentPid, display, waylandDisplay} (which Bitwig process answered), "
    "extension {version, build}, holds [{id, ackable, description}]; a gate-open host adds nativeVersion and nativeJarSha256. "
    "The client adds extensionMismatch when extension and client versions differ (the call still succeeds), supportedBitwig and bitwigSupport {version, tier: maintained|best-effort|untested|none, note, next?}. "
    "projectReady (true/false/null) with projectReadyReason and projectChangedMsAgo is a heuristic, there is no project-loaded event: null = project name not yet observed (blocks nothing); false = project changed within the last 3 s "
    "(project_changed_settling: extension start, project switch/recovery, Save As), track bank unsized (track_bank_unobserved) or modal_dialog; true = settled. While false, the writes that require projectReady (tracks.insert/group/delete/duplicate/convert/ungroup, tracks.routing.set, devices.insert/delete/move/duplicate/replace, devices.sidechain.set, chains.insert, clips.insert/import/slice, scenes.insert/duplicate/delete, Grid writes) fail not_ready, and also fail dialog_open while a dialog is open; clips.move, clips.set, clips.delete and clips.copy do not require projectReady; project.saveAs and project.activateEngine are never gated. "
    "Dialog message is null for a dialog without one; buttons are among yes, no, ok, cancel. A write whose result is unknown carries dialog when one is open then (for example a save a dialog blocks). "
    "detail=full also lists parameterIdentityScope, writeSemantics, projectSaveAs {method, available, reason?, binding, verification} and render {methods, available, reason?, binding} (bindings bind on first query, never dispatch). "
    "A snapshot, not a project identity or host-test certificate."
)
CONTEXT_GET_DESCRIPTION = f"One read-only orientation call (does not select or move the cursor): projectName, playing, tempo, automationOverrideActive, the two recording/automation safety flags, sceneCount, tracks [{{ref (a track ref), index, name, type, selected, launcherSlots [{{ref (clip), playing}}] occupied slots of scenes 0-{SCENE_WINDOW - 1} only}}], launcherSlotsComplete (false when more scenes exist: read them with launcher.list), selectedTrack (track ref) and cursorClip (clip ref): the clip the user has selected in the launcher/editor, at any scene. Unobserved values are null, never guessed; cursorClip is null when no clip is selected or it lies outside the observed {TRACK_WINDOW} tracks. Your own notes.get/notes.set/clips.insert calls move cursorClip. Also projectModified (observed Project.isModified()), instance, projectReady/projectReadyReason (as in status, but an open dialog does not turn it false) and engineActive. It enters scene window 0 itself and waits for an operation holding another window; pending/busy only when the deadline passes first, and a cursor clip it cannot reach by then reads null. launcherSlots is null for a track when any of its slots is unobserved. notes.* without the native note binding also move cursorClip."
PROJECT_SAVE_DESCRIPTION = (
    "Save the open project in place through Bitwig's Save Project pipeline without a dialog whenever the native pipeline is available (whether Project.isModified is true, null, or false, since Bitwig leaves isModified false after some edits such as a track's arm): outcome applied {file, projectFolder, createdProjectFolder, overwrote, fileWritten, fileBytes, expectedProjectName, projectName, projectModified:false, nativeVersion, nativeJarSha256, verificationScope} with verification file_readback once Bitwig's completion callback fires, the file is rewritten, projectModified is false, and projectName matches (no collect or copied fields without collect). With projectModified true or null, an untitled project, an auto-backups copy, or a file outside a project folder is refused before dispatch (invalid_target, next: project.saveAs). With projectModified already false, an untitled project stays already_matched with nothing written, and an unavailable pipeline or a file that cannot be saved in place (auto-backups copy, file outside a project folder) stays already_matched with a warning. Where the Save Project pipeline is unavailable (ungated host), projectModified true or null falls back to the public Save action (applied with api_readback when Project.isModified is observed false afterwards; otherwise outcome unknown, reason not_observed, never re-invoked: inspect dialogOpen, projectModified, the Dashboard, and the intended .bwproject file's modification time). Completed results carry projectModified; a long save that outlived its wait returns {job, next} instead. With collect (Collect and Save, version-gated): Bitwig's own Save Project pipeline saves the project's file in place without a dialog and copies the chosen samples into the project's samples folder; Bitwig's Collect and Save points the project at the copies (not read back; verificationScope not_reopen). The original files stay where they are, and no setting changes. Bitwig copies into the folder's samples/ (a name already taken gets a number). Copies are full duplicates and packaged can pull in whole sound libraries (gigabytes): ask the user before collecting, packaged especially. external = samples outside any project folder or package, packaged = samples from installed packages. Refused before dispatch (invalid_target, nothing changed): an untitled project or one opened from auto-backups (also under versions/; Bitwig would open its Save dialog; next: project.saveAs), a file outside a project folder (the save job would move it into a new folder). outcome applied {file, projectFolder, fileWritten, projectName, projectModified:false, collect, copied} with Bitwig's completion callback and the file rewritten (a save without collect has no collect or copied); copied (relative paths, auto-backups left out; only once the save completed without failure) lists the files new in the project folder since dispatch; anything else written there during the save is included, and null means the folder could not be listed. timeoutMs defaults to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + ". Results, busy, ack and jobs.get as for project.saveAs (a long save returns job saveAs:<session>:<n> with method project.save)."
)
PROJECT_SAVE_AS_DESCRIPTION = (
    "Save the current project to an explicit path without a dialog (also an untitled one), through Bitwig's own Save Project pipeline; the open project then lives there (name = file name). path is the final file: <projects>/<Name>/<Name>.bwproject creates the project folder <Name>, or name a .bwproject inside an existing project folder. Bitwig creates <Name>/ with its .bitwig-project marker (dispatched as <dir>/<Name>.bwproject); the refusal names the path that works. Refused before dispatch (an error, nothing changed): a path outside Bitwig's projects folder unless allowAnyPath (path_not_allowed), an existing file unless overwrite (target_exists; Bitwig moves the old file into the project's auto-backups), an existing non-empty folder without the marker (target_exists), other layouts (invalid_target), auto-backups paths or the name template (invalid_params), a save already running (busy). outcome applied {file, projectFolder, createdProjectFolder, overwrote, fileWritten, fileBytes, expectedProjectName, projectName, projectModified:false, nativeVersion, nativeJarSha256, verificationScope} only with Bitwig's completion callback, the file written (nonempty, new or changed), projectModified=false and projectName = Name. host_refused (an error, nothing written) when Bitwig refused (recording, already saving); job_failed (a failed write; Bitwig restores the previous file but the open project may already carry the new name/path, or a native call throwing after dispatch) is outcome unknown; no confirmation before the wait ends is still running, not unknown: {job:{id, method, state:running, progress}, next}; follow it with jobs.get, which returns this call's own result (project saves are busy until Bitwig's callback, or until you ack the job hold after inspecting). Until the callback arrives project.save and project.saveAs return busy and status.holds lists the job; once the request has returned, ack on it gives the save up (for example when a modal dialog blocks the callback). Never resend it; inspect the file and status when a result is unknown. Files in the old or another project folder are copied in (the dialog default); other external samples stay referenced. status detail=full projectSaveAs says whether the binding is available. The call waits up to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + " ms."
)
PROJECT_OPEN_DESCRIPTION = (
    "Open a project file without a dialog, through Bitwig's own open of a document by path: Bitwig opens it in a new "
    "project tab and selects it, and the controller follows the selected project; the project open before stays open "
    "in its tab, unsaved edits kept. A file already open in another tab selects that tab. The selected project's own "
    "file is already_matched, nothing sent. Refused before dispatch: a path that is not an existing .bwproject file "
    "(invalid_target), a path that is not a .bwproject (invalid_params), a playing transport or recording (unsafe_state). outcome applied only with Bitwig's completion "
    "callback, the controller's projectName equal to the file name and the selected project's file equal to path "
    "(the result has file, expectedProjectName, projectName, selectedFile, nativeVersion, nativeJarSha256; verification native_readback); a same-name project still selected is "
    "unknown, reason readback_mismatch; host_refused (an error) when Bitwig refused (for example while quitting); a failed open is outcome unknown, reason job_failed; "
    "no confirmation before the deadline is outcome unknown, reason not_observed (a dialog, for missing files or a "
    "newer version, may be waiting). Inspect status, never retry. A newly opened project's audio engine may be "
    "inactive: check status.engineActive and use project.activateEngine. The call waits up to "
    + str(LONG_DEFAULT_TIMEOUT_MS)
    + " ms."
)
PROJECT_ACTIVATE_ENGINE_DESCRIPTION = 'Activate the audio engine for the current project (native "Activate Engine For Project" action, dispatched once, never retried). After a Bitwig restart the recovered project can have engineActive=false: clip launches then return not_observed and captures are silent. outcome applied only when hasActiveEngine is observed true within the request deadline (already_matched if it already was); otherwise outcome unknown, reason not_observed. clips.launch, audio.capture and grid.probe refuse with engine_inactive until this succeeds. Dispatched only when hasActiveEngine is false; every result carries engineActive.'

PROJECT_KEY_GET_DESCRIPTION = "Read the project Key Signature (the transport bar's Root Key and Scale) from Bitwig's native model: root and scale are {value, label, options:[{value, label}]} with Bitwig's own option lists (root 0..11; scale value is a pitch-class bit mask, e.g. Major 2741, Minor 1453; label null for a mask outside the list), scaleName is Bitwig's own name of the current scale ('minor', or 'custom [...]'). verification native_readback. Result also carries nativeVersion and nativeJarSha256. Needs the native gate (exact supported Bitwig and JAR hash): native_unavailable otherwise (also for a key the running version's name table lacks), the public API has no key signature."
PROJECT_KEY_SET_DESCRIPTION = "Set the project Key Signature: root and/or scale, each an option label from project.key.get (case-insensitive, e.g. root 'D', scale 'Minor') or its integer value. A choice outside Bitwig's own list is invalid_params before anything is written. Changed fields are written in one native transaction, one Undo step ('Set Key Signature'), then read back from the model: per-field outcome applied/already_matched with verification native_readback, or unknown with readback_mismatch (inspect project.key.get, never retry; further key writes are refused as unresolved until ack project.key after project.key.get). Fields that already match are not written; the result is the read's fields plus fields {root?, scale?} with requested, observed (in the form requested) when it differs, nativeUndo (true when a field was written) and, only after a write, undoLabel. Native readback is the model value, not proof that a device follows the key, nor save/reopen. Recording or automation write blocks it (unsafe_state); playback may run. native_unavailable without the native gate."
EXPORT_MIDI_DESCRIPTION = "Write the notes of the Arranger timeline to a standard MIDI file through Bitwig's own Export MIDI job (the call its dialog makes; version-gated), changing no setting: type 1, 960 ticks per beat, one MIDI track per track that has content (arranger clips, launcher clips or automation), named after it, notes from arranger clips only, the project tempo and time signature in the first. Launcher clips are not exported (Bitwig's rule): put them on the arranger with clips.copy first. Refused right before the job starts (an error, nothing written): an existing path (target_exists), a missing or read-only folder (invalid_target); Bitwig's writer overwrites, so a file created at that path in the milliseconds before it writes is replaced. outcome applied when Bitwig reported completion and the file reads back as MIDI (the JDK parser): {file, bytes, midiType, ticksPerBeat, tempo, notes, tracks [{name, notes}], nativeVersion, nativeJarSha256}, verification file_readback; an arranger without notes still writes a file and adds a warning. Completed without a file: outcome unknown, reason job_failed (Bitwig shows an error dialog: ask the user to press OK, then inspect the folder). Not completed in time (deadline), or a file that does not read as MIDI (readback_mismatch): outcome unknown; inspect the file, never retry."

PROJECT_READ_DESCRIPTION = (
    "The reads a project acquisition makes, in one host job: tracks.list, arranger.list, notes.get of each arranger "
    "instrument clip (one native job), devices.list of each track with notes, and the transport tempo and "
    "timeSignature lanes (automation.points.get); with include also tracks.get, tracks.routing.get, devices.list, "
    "modulators.list, devices.sidechain.get, parameters.list, automation.lanes.list and automation.points.get. Returns reads "
    "[{method, target?, result | error}] where result is what that method returns for target and error is the "
    "error it would answer ({code, reason, message, next?}), a read not started before the deadline an error with reason deadline; a failing tracks.list or arranger.list ends the job with that entry; an unreadable element is an error entry, never "
    "omitted or empty. The per-track reads cover the page of limit track rows from offset; truncated {shown, total, "
    "nextOffset} is present when more rows follow (call again with offset = nextOffset); tracks.list and arranger.list repeat on every page, the transport tempo/timeSignature lanes are read on the first page, muted tracks' notes only with includeMuted. Reads of one native domain (arranger, routing, automation) run one after another, the others side by side, results in the order issued. coverage {complete, next?, domains} says whether the read is whole: complete is true only when nothing was skipped or failed and no page follows; domains has, for tracks, clips, notes, mixer, routing, devices, parameters and automation as far as read, {total, read, skipped?, failed?} with skipped by reason (muted: notes and devices of muted tracks, paged_out: only what lies after this page, reachable through next; earlier pages are the caller's, so the last page is complete when nothing else was skipped or failed) and failed by error code; totals count tracks as track rows, clips as arranger clips, notes as instrument clips, devices as tracks whose devices.list was or would have been read, mixer as tracks.get reads, routing as tracks.routing.get plus devices.sidechain.get reads, parameters as devices, automation as lane lists plus lane point reads; next {offset} is the next call's offset when paged. Up to 60 s; the acquisition behind project.analyze, song.view and project.analyzeTree. Read-only; no selection."
)


SPECS: dict[str, ToolSpec] = {
    "status": ToolSpec(StatusDetailArgs, STATUS_DESCRIPTION, True, examples=({}, {"detail": "full"})),
    "context.get": ToolSpec(StatusArgs, CONTEXT_GET_DESCRIPTION, True),
    "project.read": ToolSpec(
        ProjectReadArgs,
        PROJECT_READ_DESCRIPTION,
        True,
        examples=({}, {"include": ["mixer", "devices", "parameters", "automation"], "offset": 50}),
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
