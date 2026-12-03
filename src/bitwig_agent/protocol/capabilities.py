"""What a producer can do in Bitwig (the capability taxonomy) and which exposed methods do it (the tag table)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from bitwig_agent.protocol.base import ToolSpec

CHAPTERS = {
    "concepts": "Concepts and the window",
    "arrange": "Arrange view and tracks",
    "browser": "Browser",
    "arranger-clips": "Arranger clips",
    "launcher": "Clip launcher",
    "mix": "Mix view",
    "devices": "Devices, containers, modulators and plug-ins",
    "automation": "Automation",
    "audio": "Audio events",
    "notes": "Notes",
    "operators": "Note operators",
    "notes-audio": "Notes and audio",
    "project": "Projects and export",
    "grid": "The Grid",
}
"""Capability id prefix to its Bitwig User Guide chapter, in guide order."""


@dataclass(frozen=True)
class Capability:
    id: str
    """`<chapter>.<object>[.<action>]`; published ids are never renamed."""
    title: str
    """In the User Guide's terms, as a producer would ask for it."""
    tier: Literal["high", "medium", "low"] = "high"
    """How often producers use it; only high-tier capabilities count in the headline."""
    weight: int = 1
    """Its weight in the weighted task list: how many common tasks it merges (148 in all)."""


@dataclass(frozen=True)
class Partial:
    reason: Literal["scope", "fields"]
    """scope: only some targets; fields: only some options."""
    missing: str
    """What is missing, in a producer's words."""


TAXONOMY = (
    Capability("concepts.transport", "Set tempo, time signature, position, metronome, pre-roll and record buttons"),
    Capability("concepts.undo", "Undo and redo"),
    Capability("concepts.actions", "Run any Bitwig command", tier="medium"),
    Capability("arrange.tracks.list", "List tracks and the track tree, read track state"),
    Capability("arrange.tracks.insert", "Add an instrument, audio or effect track at a position"),
    Capability("arrange.tracks.group", "Group tracks"),
    Capability("arrange.tracks.duplicate", "Duplicate a track"),
    Capability("arrange.tracks.delete", "Delete a track, including groups"),
    Capability("arrange.tracks.rename", "Rename a track"),
    Capability("arrange.tracks.header", "Track mute, solo, arm, volume and pan", weight=3),
    Capability("arrange.tracks.routing", "Route a track's input or output to another track"),
    Capability("arrange.time-selection", "Make a time selection or clip selection", weight=2),
    Capability("arrange.loop-punch", "Arranger loop and punch in/out", weight=2),
    Capability("arrange.markers", "Add, rename, delete and list cue markers"),
    Capability("arrange.transport-lanes", "Tempo, time signature, key and scale automation lanes", weight=2),
    Capability("arrange.time-menu", "Insert silence, remove or duplicate time across tracks", tier="medium"),
    Capability("arrange.tracks.convert", "Convert a track to another type", tier="low"),
    Capability("arrange.tracks.ungroup", "Ungroup tracks", tier="medium"),
    Capability("arrange.tracks.select", "Select a track", tier="medium"),
    Capability("arrange.tracks.meter", "Read track level meters", tier="medium"),
    Capability("browser.preset-search", "Search preset files by name, folder, creator and category"),
    Capability("browser.device-catalog", "Browse the device catalog"),
    Capability("browser.insert-device", "Insert a device or preset", weight=3),
    Capability("browser.sample-to-sampler", "Drop a sample on a track to get a Sampler", weight=3),
    Capability("arranger-clips.list", "Read the clips on a track's timeline"),
    Capability("arranger-clips.create-midi", "Create a MIDI clip with notes on the timeline", weight=2),
    Capability("arranger-clips.place-file", "Place an audio or MIDI file on the timeline", weight=2),
    Capability("arranger-clips.move", "Move a clip on the timeline"),
    Capability("arranger-clips.copy", "Copy a timeline clip, also to another track"),
    Capability("arranger-clips.resize", "Resize a timeline clip", weight=2),
    Capability("arranger-clips.delete-rename", "Delete or rename a timeline clip"),
    Capability("arranger-clips.split", "Split a timeline clip"),
    Capability("arranger-clips.consolidate", "Consolidate timeline clips into one"),
    Capability("arranger-clips.loop", "Set a timeline clip's loop on/off, start and length"),
    Capability("arranger-clips.edit-notes", "Edit the notes of an existing timeline clip", weight=2),
    Capability("arranger-clips.quantize", "Quantize a timeline clip"),
    Capability("arranger-clips.quantize-audio", "Quantize audio to beat markers"),
    Capability("arranger-clips.transpose", "Transpose a timeline clip"),
    Capability("arranger-clips.record", "Record into the arranger, also a launcher performance"),
    Capability("arranger-clips.alias", "Make alias clips, make a clip unique"),
    Capability("launcher.read", "Read launcher slots and clip properties"),
    Capability("launcher.launch-clip", "Launch a clip"),
    Capability("launcher.launch-scene", "Launch a scene"),
    Capability("launcher.stop-track", "Stop the clips on a track"),
    Capability("launcher.stop-all", "Stop all clips"),
    Capability("launcher.return-to-arranger", "Switch playback back to the arranger"),
    Capability("launcher.scenes", "Add, rename, duplicate and delete scenes"),
    Capability("launcher.clip-name-color", "Set a launcher clip's name and color"),
    Capability("launcher.create-import", "Create an empty clip or import a file into a launcher slot", weight=2),
    Capability("launcher.record-slot", "Record into a launcher slot", weight=2),
    Capability("launcher.to-arranger", "Copy a launcher clip to the arranger"),
    Capability("launcher.arranger-copy", "Copy between arranger and launcher both ways, whole scenes too"),
    Capability("launcher.double-content", "Double a launcher clip's content", tier="medium"),
    Capability("launcher.clip-timing", "Set a launcher clip's loop timing and Next Action", tier="medium"),
    Capability("launcher.duplicate", "Duplicate a launcher clip, also as an alias", tier="medium"),
    Capability(
        "launcher.clip-commands", "Reverse, legato, normalize, auto-fade or gain a launcher clip", tier="medium"
    ),
    Capability("mix.sends", "Set send levels and turn sends on or off", weight=2),
    Capability("mix.send-mode", "Choose pre-fader, post-fader or auto sends"),
    Capability("mix.track-io-hardware", "Route track inputs and outputs to hardware and host buses", weight=2),
    Capability("mix.layer-strips", "Mix the layers of a container", weight=2),
    Capability("devices.enable", "Enable or bypass a device"),
    Capability("devices.list-select", "List a device chain, read device state, select a device"),
    Capability("devices.delete", "Delete a device"),
    Capability("devices.duplicate", "Duplicate or copy a device", weight=2),
    Capability("devices.parameters", "Read and set device parameters, including mix knobs"),
    Capability("devices.preset-load", "Load a preset onto a new or existing device"),
    Capability("devices.preset-save", "Save a device as a preset", tier="medium"),
    Capability("devices.synths", "Use the synths: Polysynth, FM-4, Phase-4, Polymer, Sampler"),
    Capability("devices.drum-machine", "Use Drum Machine pads mapped to notes", weight=2),
    Capability("devices.effects", "Use the effect devices: dynamics, EQ, filters and more"),
    Capability("devices.grid-device", "Insert and edit Grid devices", weight=2),
    Capability("devices.layers-read", "Read Layer and Selector chains"),
    Capability("devices.layers-insert-device", "Insert a device into an existing layer"),
    Capability("devices.layers-new", "Create a layer or chain"),
    Capability("devices.selector-switch", "Switch a Selector's active chain"),
    Capability("devices.drum-pad-content", "Put a device or sample on a drum pad"),
    Capability("devices.drum-chain-mix", "Mute, solo and mix a drum pad's chain"),
    Capability("devices.modulators-read", "Read a device's modulators"),
    Capability("devices.modulators-insert-delete", "Add and delete modulators, on Grid devices too", weight=3),
    Capability("devices.modulator-params", "Set modulator parameters"),
    Capability("devices.modulator-map-internal", "Map a modulator to a Grid control or another modulator"),
    Capability("devices.modulator-map-native", "Map a modulator to a device parameter"),
    Capability("devices.remote-pages", "Read and set Remote Controls pages"),
    Capability("devices.remote-define", "Create a Remote Controls page and assign its controls"),
    Capability("devices.track-modulators", "Add track and project modulators and map them", tier="medium"),
    Capability("devices.track-remote-pages", "Track and project Remote Controls pages", tier="medium"),
    Capability("devices.sidechain", "Choose a device's sidechain source", weight=2),
    Capability("devices.plugin-insert", "Insert VST2, VST3 and CLAP plug-ins"),
    Capability("devices.plugin-params", "Read and set plug-in parameters"),
    Capability("devices.sampler-sliced", "Configure a sliced Sampler"),
    Capability("devices.move", "Move a device in its chain", tier="medium"),
    Capability("automation.read", "Read arranger automation"),
    Capability("automation.write", "Draw and replace arranger automation, linear and hold"),
    Capability("automation.any-parameter", "Automate any device or Remote Controls parameter"),
    Capability("automation.write-mode", "Arm automation writing in write, latch or touch mode", weight=3),
    Capability("automation.overdub", "Overdub automation"),
    Capability("automation.clips", "Create, wrap and flatten automation clips"),
    Capability("automation.midi-lanes", "MIDI CC, pitch bend and channel pressure automation lanes", tier="medium"),
    Capability(
        "automation.in-clips",
        "Automation inside note and audio clips, which moves and copies with the clip",
    ),
    Capability("audio.event-tempo", "Detect an audio event's tempo, set it as the project tempo"),
    Capability("audio.slice-in-place", "Slice audio in place"),
    Capability("audio.fades", "Set fades and fade curves"),
    Capability("audio.reverse-pitch", "Reverse an audio event or change its pitch"),
    Capability("notes.draw", "Draw notes in a launcher clip"),
    Capability("notes.read", "Read a launcher clip's notes"),
    Capability("notes.velocity", "Set note velocity in a launcher clip"),
    Capability("notes.chance", "Set note chance in a launcher clip", weight=2),
    Capability("notes.expression", "Edit note expressions in a launcher clip, by MIDI channel too"),
    Capability("notes.transpose", "Transpose a launcher clip"),
    Capability("notes.quantize", "Quantize a launcher clip"),
    Capability("notes.quantize-to-key", "Quantize notes to the key"),
    Capability("operators.repeats", "Set note repeats in a launcher clip"),
    Capability("operators.readback", "Read note operator values in a launcher clip"),
    Capability("notes-audio.bounce-in-place", "Bounce in place", weight=2),
    Capability("notes-audio.bounce-new-track", "Bounce to a new track, keeping the source", tier="medium"),
    Capability("notes-audio.slice-to-drum", "Slice audio to a Drum Machine"),
    Capability("notes-audio.slice-to-sampler", "Slice audio to a sliced Sampler"),
    Capability("project.status", "Read the project state and whether it has unsaved changes"),
    Capability("project.save", "Save the project"),
    Capability("project.save-as", "Save the project as a new file"),
    Capability(
        "project.collect-and-save", "Collect and Save: copy the samples a project uses into its folder", tier="medium"
    ),
    Capability("project.key-signature", "Read and set the project key signature"),
    Capability("project.export-audio", "Export audio: formats, sources, range, sample rate, real time", weight=2),
    Capability("project.export-midi", "Export the arrangement as a MIDI file", tier="medium"),
    Capability("project.engine", "Activate the audio engine", tier="medium"),
    Capability("grid.palette", "Browse and search the module palette"),
    Capability("grid.modules-insert", "Add Grid modules"),
    Capability("grid.modules-delete", "Delete Grid modules"),
    Capability("grid.connections", "Patch Grid cords"),
    Capability("grid.declarative", "Edit a whole Grid patch in one step"),
    Capability("grid.export-render", "Read a Grid patch and see its layout as an image"),
    Capability("grid.parameters", "Set module parameters"),
    Capability("grid.steps", "Edit step sequences"),
    Capability("grid.voicing", "Set voicing and voice stacking"),
    Capability("grid.voice-lifetime", "Control voice lifetime"),
    Capability("grid.pre-cords", "Use module pre-cords"),
    Capability("grid.modulator-out", "Send Grid signals to modulator outputs"),
    Capability("grid.remote-pages", "Map Grid controls to Remote Controls pages"),
    Capability("grid.replace-module", "Replace a Grid module and keep its cords", tier="medium"),
    Capability(
        "grid.module-files", "Load a sample into a Grid Sampler or a wavetable into a Grid Wavetable", tier="medium"
    ),
    Capability("grid.device-thru", "Set a Grid device's Note Thru and Control Thru", tier="medium"),
)
"""The capabilities a coverage map counts, in User Guide order: tags name these ids."""

NO_CAPABILITY: tuple[str, ...] = ()
"""The tag of an exposed method that does no producer task on its own (holds, jobs, batches, diagnostics, audio)."""

CAPABILITIES: dict[str, tuple[str, ...]] = {
    "status": ("project.status",),
    "context.get": ("project.status",),
    "project.save": ("project.save", "project.collect-and-save"),
    "project.saveAs": ("project.save-as",),
    "project.activateEngine": ("project.engine",),
    "project.key.get": ("project.key-signature",),
    "project.key.set": ("project.key-signature",),
    "diagnostics.get": NO_CAPABILITY,
    "ack": NO_CAPABILITY,
    "jobs.get": NO_CAPABILITY,
    "tracks.list": ("arrange.tracks.list",),
    "tracks.get": ("arrange.tracks.list", "automation.midi-lanes"),
    "tracks.set": ("arrange.tracks.rename", "arrange.tracks.header"),
    "tracks.sends.set": ("mix.sends", "mix.send-mode"),
    "meters.get": ("arrange.tracks.meter",),
    "tracks.select": ("arrange.tracks.select",),
    "tracks.insert": ("arrange.tracks.insert", "browser.sample-to-sampler"),
    "tracks.group": ("arrange.tracks.group",),
    "tracks.delete": ("arrange.tracks.delete",),
    "tracks.duplicate": ("arrange.tracks.duplicate",),
    "tracks.convert": ("arrange.tracks.convert",),
    "tracks.ungroup": ("arrange.tracks.ungroup",),
    "markers.list": ("arrange.markers",),
    "markers.insert": ("arrange.markers",),
    "markers.set": ("arrange.markers",),
    "markers.delete": ("arrange.markers",),
    "tracks.routing.get": ("arrange.tracks.routing", "mix.track-io-hardware"),
    "tracks.routing.set": ("arrange.tracks.routing", "mix.track-io-hardware"),
    "devices.sidechain.get": ("devices.sidechain",),
    "devices.sidechain.set": ("devices.sidechain",),
    "transport.get": ("concepts.transport",),
    "transport.set": (
        "concepts.transport",
        "arrange.loop-punch",
        "arranger-clips.record",
        "automation.write-mode",
        "automation.overdub",
    ),
    "devices.list": ("devices.list-select",),
    "devices.get": ("devices.list-select",),
    "chains.list": ("mix.layer-strips", "devices.drum-machine", "devices.layers-read"),
    "chains.set": ("mix.layer-strips", "devices.selector-switch", "devices.drum-chain-mix"),
    "chains.insert": ("devices.drum-machine", "devices.layers-new", "devices.drum-pad-content"),
    "devices.set": ("devices.enable",),
    "devices.select": ("devices.list-select",),
    "devices.catalog": ("browser.device-catalog", "devices.plugin-insert"),
    "devices.insert": (
        "browser.insert-device",
        "browser.sample-to-sampler",
        "devices.preset-load",
        "devices.synths",
        "devices.effects",
        "devices.grid-device",
        "devices.layers-insert-device",
        "devices.drum-pad-content",
        "devices.plugin-insert",
    ),
    "devices.delete": ("devices.delete",),
    "devices.move": ("devices.move",),
    "devices.duplicate": ("devices.duplicate",),
    "devices.replace": ("devices.preset-load",),
    "devices.remote.get": ("devices.remote-pages", "grid.remote-pages", "devices.track-remote-pages"),
    "parameters.list": ("devices.parameters", "devices.plugin-params"),
    "parameters.set": (
        "devices.parameters",
        "devices.synths",
        "devices.effects",
        "devices.modulator-params",
        "devices.remote-pages",
        "devices.plugin-params",
        "devices.sampler-sliced",
        "grid.device-thru",
    ),
    "presets.search": ("browser.preset-search",),
    "presets.save": ("devices.preset-save",),
    "devices.sampler.get": ("devices.synths", "devices.sampler-sliced"),
    "devices.sampler.slices.insert": ("devices.sampler-sliced",),
    "devices.sampler.slices.move": ("devices.sampler-sliced",),
    "devices.sampler.slices.delete": ("devices.sampler-sliced",),
    "devices.remote.define": ("devices.remote-define", "grid.remote-pages", "devices.track-remote-pages"),
    "devices.remote.delete": ("devices.remote-define", "devices.track-remote-pages"),
    "grid.describe": ("grid.palette",),
    "grid.apply": (
        "devices.grid-device",
        "grid.modules-insert",
        "grid.modules-delete",
        "grid.connections",
        "grid.declarative",
        "grid.parameters",
        "grid.steps",
        "grid.voicing",
        "grid.voice-lifetime",
        "grid.pre-cords",
        "grid.modulator-out",
        "grid.replace-module",
        "grid.module-files",
    ),
    "grid.probe": NO_CAPABILITY,
    "grid.export": ("grid.export-render",),
    "grid.render": ("grid.export-render",),
    "modulators.list": ("devices.modulators-read", "devices.track-modulators"),
    "modulators.describe": ("devices.modulators-read",),
    "modulators.get": ("devices.modulators-read",),
    "modulators.insert": ("devices.modulators-insert-delete", "devices.track-modulators"),
    "modulators.delete": ("devices.modulators-insert-delete",),
    "modulators.map": (
        "devices.modulator-map-internal",
        "devices.modulator-map-native",
        "grid.modulator-out",
        "devices.track-modulators",
    ),
    "modulators.unmap": ("devices.modulator-map-internal", "devices.modulator-map-native", "devices.track-modulators"),
    "launcher.list": ("launcher.read",),
    "launcher.stop": ("launcher.stop-track", "launcher.stop-all", "arranger-clips.record"),
    "launcher.returnToArrangement": ("launcher.return-to-arranger",),
    "clips.get": ("launcher.clip-timing",),
    "clips.insert": ("arranger-clips.create-midi", "launcher.create-import"),
    "clips.import": ("arranger-clips.place-file", "launcher.create-import"),
    "clips.set": (
        "arranger-clips.resize",
        "arranger-clips.delete-rename",
        "arranger-clips.loop",
        "launcher.clip-name-color",
        "launcher.clip-timing",
    ),
    "clips.delete": ("arranger-clips.delete-rename",),
    "clips.copy": ("launcher.to-arranger", "launcher.arranger-copy", "arranger-clips.copy", "arranger-clips.alias"),
    "clips.move": ("arranger-clips.move",),
    "clips.launch": ("launcher.launch-clip", "arranger-clips.record"),
    "clips.record": ("launcher.record-slot",),
    "clips.transpose": ("notes.transpose", "arranger-clips.transpose"),
    "clips.quantize": ("notes.quantize", "arranger-clips.quantize", "arranger-clips.quantize-audio"),
    "clips.transform": (
        "launcher.double-content",
        "launcher.clip-commands",
        "notes.quantize-to-key",
        "audio.fades",
        "audio.reverse-pitch",
        "arranger-clips.alias",
        "audio.event-tempo",
    ),
    "clips.duplicate": ("launcher.duplicate",),
    "clips.slice": ("notes-audio.slice-to-drum", "notes-audio.slice-to-sampler", "audio.slice-in-place"),
    "clips.stretch": ("audio.event-tempo",),
    "clips.fades.set": ("audio.fades",),
    "clips.gain": ("launcher.clip-commands",),
    "clips.pitch": ("audio.reverse-pitch",),
    "clips.split": ("arranger-clips.split",),
    "clips.consolidate": ("arranger-clips.consolidate",),
    "arranger.selection.get": ("arrange.time-selection",),
    "arranger.selection.set": ("arrange.time-selection",),
    "notes.get": ("notes.read", "notes.expression", "operators.readback", "arranger-clips.edit-notes"),
    "notes.set": (
        "notes.draw",
        "notes.velocity",
        "notes.chance",
        "notes.expression",
        "operators.repeats",
        "arranger-clips.edit-notes",
    ),
    "scenes.list": ("launcher.scenes",),
    "scenes.insert": ("launcher.scenes",),
    "scenes.set": ("launcher.scenes",),
    "scenes.launch": ("launcher.launch-scene", "arranger-clips.record"),
    "scenes.duplicate": ("launcher.scenes",),
    "scenes.delete": ("launcher.scenes",),
    "arranger.list": ("arranger-clips.list",),
    "arranger.time": ("arrange.time-menu",),
    "automation.points.get": (
        "automation.read",
        "automation.midi-lanes",
        "arrange.transport-lanes",
        "automation.in-clips",
    ),
    "automation.points.set": (
        "automation.write",
        "automation.any-parameter",
        "automation.midi-lanes",
        "arrange.transport-lanes",
        "automation.in-clips",
    ),
    "automation.clips.insert": ("automation.clips", "automation.in-clips"),
    "export.audio": ("project.export-audio",),
    "export.midi": ("project.export-midi",),
    "tracks.bounce": ("notes-audio.bounce-in-place", "notes-audio.bounce-new-track"),
    "audio.route": NO_CAPABILITY,
    "audio.capture": NO_CAPABILITY,
    "audio.analyze": NO_CAPABILITY,
    "actions.list": ("concepts.actions",),
    "actions.invoke": ("concepts.undo", "concepts.actions"),
    "dialog.answer": NO_CAPABILITY,
    "batch": NO_CAPABILITY,
}
"""By exposed method, the capabilities it does (a composer like grid.apply carries its inner methods' tags)."""

PARTIAL = {
    "arrange.time-selection": Partial(
        "scope",
        "Arranger clip and time selections are read and set; in the launcher Bitwig's API selects only a single slot "
        "and the launcher selection is not read.",
    ),
    "notes.quantize-to-key": Partial("scope", "The whole clip only, not a note selection."),
    "arranger-clips.quantize-audio": Partial("scope", "Arranger audio clips only; the other Quantize Audio settings stay at their defaults."),
    "arranger-clips.edit-notes": Partial("scope", "Needs the version-gated private note binding (the Bitwig versions status lists in supportedBitwig); without it the notes of timeline clips are not available."),
    "notes-audio.slice-to-sampler": Partial("fields", "Launcher and timeline audio clips become a sliced Sampler track with a clip that plays the slices, but always in Bitwig's default slicing (8 equal slices); the slicing mode and count cannot be chosen, and clips with several audio events or warped audio are not taken."),
    "audio.event-tempo": Partial("fields", "Sets an audio clip's tempo to a BPM and the project tempo from a clip's tempo, on launcher and timeline clips; tempo detection only stretches a launcher clip to its detected tempo, which is not reported."),
    "browser.preset-search": Partial("fields", "Searches preset files by name, folder, creator, category and tags; no tag filter, collections or favorites."),
    "browser.sample-to-sampler": Partial("fields", "Makes a plain Sampler; the drop modifiers for other Sampler setups are not available."),
    "arranger-clips.list": Partial("scope", "The main clip lane only; automation clips and take or comp lanes are not read."),
    "arranger-clips.resize": Partial("fields", "Only the end edge moves."),
    "arranger-clips.copy": Partial("scope", "The main clip lane only; automation clips and take or comp lanes are not copied."),
    "arranger-clips.alias": Partial("fields", "Alias copies (same track only) and make unique on timeline clips; launcher aliases only by duplicating in place; which clips share a pattern is not listed."),
    "arrange.time-menu": Partial("fields", "Insert silence, remove time and duplicate time on clip lanes; not cut or paste time (they use the clipboard), not wrap as automation clip, and clips crossing the range edges are refused."),
    "launcher.arranger-copy": Partial("scope", "On the clips' own tracks only, into empty slots or onto free timeline: one clip either way, a scene onto the arranger, a beat range into one scene (a track's clips in range become one clip); scenes are never added. Arranger to slot, scene and range copies are not yet verified."),
    "mix.track-io-hardware": Partial("scope", "Hardware audio inputs (named input buses) and controller note inputs only; outputs to hardware and host buses cannot be chosen."),
    "devices.duplicate": Partial("scope", "A device inside a chain is copied into a chain, not yet onto a track's own chain."),
    "devices.synths": Partial("fields", "Insert and parameters; a Sampler's sample, multisample zones (key and velocity ranges, sample region) and slices are read, but zones cannot be edited, and a sample loads only into a new Sampler."),
    "devices.plugin-insert": Partial("fields", "The plug-in list is what Bitwig found in its last scan; it cannot start a rescan. On Apple Silicon only CLAP plug-ins are listed; macOS and Windows are untested."),
    "devices.plugin-params": Partial("fields", "Normalized values only (a display cannot be written), and only where the host has a name table (Linux Bitwig versions in status supportedBitwig): plug-in values are read and written natively, elsewhere native_unavailable."),
    "devices.effects": Partial("fields", "Insert and parameters only; graphic editors outside the parameter list are not available."),
    "devices.remote-define": Partial("scope", "A Grid device inside a chain takes only its own parameters, not its modules' parameters."),
    "devices.track-modulators": Partial("scope", "Map to device parameters (also inside chains), track volume and pan and the track's own modulators; not to Grid module controls or other devices' modulators."),
    "devices.modulator-map-native": Partial("scope", "The device's own parameters and those of devices inside its chains, or what one of its Remote Controls drives; Bitwig refuses other top-level devices."),
    "audio.fades": Partial("fields", "Audio clips on the timeline: a clip's fade in and fade out length, curve (linear or S-curve) and level are set and read back. Audio clips in the Clip Launcher: only auto-fade and reset fades, which are sent and not read back. Fades on the audio events inside a clip and crossfades are not available."),
    "devices.track-remote-pages": Partial("scope", "Slots take device parameters and track volume or pan; Grid module controls and modulator controls cannot be slots."),
    "automation.clips": Partial("scope", "Create launcher and arranger automation clips and write inside them; not wrap or flatten."),
    "automation.midi-lanes": Partial("scope", "CC, pitch bend and channel pressure, on the arranger and inside clips; not NRPN."),
    "automation.in-clips": Partial("scope", "Bitwig 6 keeps a clip's automation in an automation clip paired with it: under a launcher clip, at a timeline clip's place. Copies between launcher and arranger and inside the launcher carry it, moving, copying or deleting a clip on its own track's timeline takes it along, and deleting a launcher clip deletes it; a timeline clip moved or copied onto another track leaves it behind, and resizing a timeline clip does not adjust it."),
    "launcher.clip-commands": Partial("fields", "Reverse, legato, gain and make unique are read back; normalize is read back when it changes the gain and sent when it does not (an already normalized clip and one Bitwig did not normalize read back the same); auto-fade, reset fades and merge duplicate patterns are sent and not read back."),
    "devices.list-select": Partial("scope", "Selecting a device is read back only where the host has a name table (Linux Bitwig 6.1.4, 6.1.7 and 6.1.10); elsewhere a top-level device is selected and the selection is not read back."),
    "grid.modulator-out": Partial("fields", "The Modulator Out module can be placed and cabled; its output used as a modulation source elsewhere is not readable."),
    "devices.sampler-sliced": Partial("fields", "Parameters, and slices: read with the slicing mode, divisions, onset sensitivity and sliced range, and inserted, moved and deleted by hand; the slicing mode and settings and per-slice settings cannot be changed."),
    "automation.any-parameter": Partial("scope", "Track volume, pan and send levels, device and Grid parameters; not Remote Controls or modulator parameters."),
    "project.export-audio": Partial("fields", "No real-time export."),
    "grid.module-files": Partial("fields", "Only .multisample/.sfz and .wt files; plain audio files (.wav/.aif/.flac) are not supported. The loaded file is not read back: grid.export does not show it, and a re-apply keeps an existing module's file unless replace is set."),
}  # fmt: skip
"""The capabilities the tagged methods do only in part, and what is missing."""


def check_capabilities(
    specs: dict[str, ToolSpec], tags: dict[str, tuple[str, ...]], partial: dict[str, Partial]
) -> None:
    """Fail unless every exposed method is tagged, and only with known capabilities."""
    exposed = {name for name, spec in specs.items() if spec.expose}
    untagged = sorted(exposed - tags.keys())
    if untagged:
        lines = "\n".join(f'    "{name}": ("<capability id>",),' for name in untagged)
        raise ValueError(
            f"Exposed methods without a capability tag: {untagged}. Add to CAPABILITIES in "
            f"src/bitwig_agent/protocol/capabilities.py, with ids from TAXONOMY there (add a Capability if none "
            f"fits), or NO_CAPABILITY for a method that does no producer task on its own:\n{lines}"
        )
    stray = sorted(tags.keys() - exposed)
    if stray:
        raise ValueError(f"CAPABILITIES tags methods that are not exposed (tag their composer instead): {stray}")
    known = {capability.id for capability in TAXONOMY}
    tagged = {id_ for ids in tags.values() for id_ in ids}
    unknown = sorted((tagged | partial.keys()) - known)
    if unknown:
        raise ValueError(f"Capability ids not in TAXONOMY: {unknown}")
    untagged_partial = sorted(partial.keys() - tagged)
    if untagged_partial:
        raise ValueError(f"PARTIAL names capabilities no method does: {untagged_partial}")
