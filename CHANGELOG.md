# Changelog

All notable user-visible changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/spec/v2.0.0.html). While the version is `0.y.z`, a minor release may break compatibility; breaking changes are listed in their own subsection.

The Python package and the Java extension are released as a matched pair: update both together. Each version links to its GitHub release, which carries the assets and `SHA256SUMS`.

## [Unreleased]

### Breaking changes

- `audio.analyze` modes other than loudness (level, onsets, mono_pitch, probe, bands) now analyze the mid signal (L+R)/2 by default instead of channel 0 (left), so results for files whose channels differ change, and `analyzedChannel` reads `"mid"` instead of `0`. To keep the old reading, pass `channel: "left"`. Loudness still reads every channel with the BS.1770 weights; `audio.capture` still reports the left channel's peak and RMS.

### Added

- Refusals name other paths to the goal: an error or a `not_applied` result may carry `alternatives`, each with its methods, what it costs and how to verify it, for setting a parameter to a shown value, real-time export, moving a timeline clip's start, wrapping automation as a clip and adding multisample zones. Nothing is taken for you; `unknown` carries none. [Recipes](docs/recipes.md) maps the same paths by goal.
- `project.open {path}` opens a saved `.bwproject` without a dialog, through Bitwig's own open of a document by path: Bitwig opens it in a new project tab and selects it, and the controller follows. The project open before stays open in its tab with its unsaved edits, and a file already open in another tab selects that tab. It is `applied` only with Bitwig's completion callback, the controller's `projectName` equal to the file name and the selected project's file equal to the path (a same-name project in another folder is `unknown`); the selected project's own file is `already_matched`. A newly opened project's audio engine is inactive until `project.activateEngine`. Version-gated (native run 6.1.10).
- `parameters.set` takes an option parameter's label as `{display}` on a built-in device: `{"display":"Low-cut 4ᴾ"}` on an EQ+ band Type writes the option Bitwig lists with that label, or the one option it matches ignoring case, spacing and Unicode compatibility forms (`"low-cut 4P"`). The label `parameters.list` reads back can be written back. It is one write read back natively, nothing probed, so it also works while playing; text no option matches is `unsupported_unit` listing the options.
- `transport.get` reads `armedTracks`, the armed tracks of the track window (track refs, read only), so arming can be checked before recording without `tracks.list`. A new instrument track can come in armed.
- `transport.set` lists the armed tracks in `armedTracks`, with a warning, when the call leaves the transport playing with Global Record on: an armed track records an empty clip wherever it plays nothing, also during a recorded launcher performance (native run 6.1.10). Nothing is disarmed. The help, USAGE.md and the Skill's performance recipe say to disarm first.
- `clips.consolidate` reports `baked`, the note operators Bitwig's Consolidate printed into fixed notes (operators some replaced note carried and no note of the new clip does), with a warning when it is not empty. Consolidate is Bitwig's own: a clip with a fixed Seed, such as a recorded one, has its Chance and Spread printed, Recurrence and Occurrence results are flattened and Repeats are kept (User Guide, Operator Functions; native run 6.1.10). Help and PROTOCOL.md say so.
- Sampler key tracking: `devices.sampler.set {target, keyTracking?, rootKey?, sliceTrigger?}` sets the root key and the Keytrack toggle of the single or sliced sample a Sampler plays, and a sliced sample's slice trigger (key, Select or velocity picks the slice); `devices.sampler.zones.set` takes `keyTracking` for a multisample zone (`expect.keyTracking` is compared when given). `devices.sampler.get` reads `keyTracking` in every sample, and `rootKey`, `keyTracking` and `sliceTrigger` on a sliced sample. One Undo step each, read back natively. A note's `transpose` expression is heard only with key tracking on: the zones `clips.slice to:multisample` makes start with it off, and a slice picked by key (the default) plays at its own pitch, so a sliced Sampler plays transpose only with `sliceTrigger` `velocity` or `select` and key tracking on. The `transpose` field help says so.
- `clips.import` takes `stretch` for an audio file: `sync` (Sync to Project), `neutral` (Original speed [neutral]) or `raw` (Original speed [Raw]), the Stretch behaviors a drop with a modifier key picks in Bitwig. Without it Bitwig's Dashboard setting applies, Sync to Project by default, which stretches the file from the tempo Bitwig detects in it (a 13.3 s crash came in as 14 beats). Where the native readback binds, the result adds `audio {events: [{stretchMode, beats, seconds, tempo}]}`, what the new clip's audio events became; the arranger form passes `stretch` to its slot import and reports the same `audio`. A readback that fails leaves `audio` out of an applied import; with `stretch` it is `unknown`, the stretch unconfirmed.
- An arranger `clips.insert` takes notes with operators and expressions (`chance`, `velocitySpread`, `repeat`, `timbre`, ...), as a launcher insert does; they were refused as `unsupported_scope`. They are written in the clip's one Undo step and read back natively with the notes.
- `clips.gain` takes an arranger audio clip: each audio event's gain curve gets the change Bitwig's Gain commands make, by the whole `deltaDb` in one Undo step, with no selection or focus, and is read back natively (`gainDb {before, after}`). It was refused for arranger clips.
- `audio.analyze` takes a span and sections in every mode: `startBeat`/`endBeat` (with `bpm`, and `offsetBeats` for the beat at the file's first sample, such as a lead-in) or `startSeconds`/`endSeconds` analyze one stretch; `sections: [{name, startBeat, endBeat}]` returns one result per section in `sections[]`, with the bounds analyzed in seconds and the fields every section shares stated once. Loudness takes `bars: true` (with `bpm`, `beatsPerBar` default 4) for the integrated LUFS of every full bar, keyed by bar number (bar 1 at beat 0). Every result names its `provenance` (metric, inputs, method) and the `units` of its main fields.
- `audio.analyze` takes `channel`: `mid` (L+R)/2, `left`, `right` or `side` (L-R)/2. Loudness still reads every channel with the BS.1770 weights unless a channel is named.
- Maintainers cut a release with one command: `pixi run release X.Y.Z` dates the changelog, bumps the versions, builds the assets, writes `SHA256SUMS` and the AUR recipe's hashes from those bytes, tags, and prints the push and draft-release commands (`--dry-run` changes nothing). A new release-tag workflow rejects a pushed tag whose recipe does not match a fresh sdist build, carries the previous release's hashes, or whose `.SRCINFO` differs from `makepkg --printsrcinfo` ([release procedure](docs/packaging.md#release-procedure)).

### Changed

- `audio.analyze` `level`/`bands` windows start at the nearest sample to each exact multiple of the window length, so beat-length windows no longer drift off the grid over a long file.
- The capability map (`docs/capabilities.md`) states the shared words once in a legend and shows only what differs per row: `● 6.1.10 · 6.1.7 · 6.1.4` instead of "Verified on 6.1.10 Linux (also verified on ...)". Partial rows read `◑ versions — what is missing`. Several limitation texts lost internal names (`supportedBitwig`, `native_unavailable`, method names) for plain wording. Which tasks are verified, partial or missing does not change.
- `clips.import` takes a `timeoutMs` up to 60000 ms, like the other calls that wait on Bitwig: Bitwig reads the whole file before the slot changes, and the 10000 ms ceiling was the generic one, too short for a long file. The steps an arranger or MIDI import runs (`launcher.list`, `clips.copy`, `clips.delete`, `clips.insert`, `notes.set`, `transport.set`) keep their own ceilings.

### Fixed

- The Arch package workflow installs the recipe's own `depends`, `makedepends` and `checkdepends` from `packaging/aur/.SRCINFO` instead of a hard-coded list, which had missed the `python-mido` and `python-wcwidth` runtime dependencies added in 0.6.0 (the v0.6.0 release run failed at `makepkg`). A manual dispatch takes an optional `tag` to build an existing release's recipe with the current workflow.
- `export.audio` no longer warns that a group track renders silent when only the tracks inside it hold arranger clips in the range: a group's own lane holds no clip, so the clips of the tracks inside it now count (the stem rendered as expected).
- `project.saveAs` into a plain folder whose name is not the project's states Bitwig's rule and the path that works: Bitwig names a new project's folder after the project, so `<dir>/<Name>/<Name>.bwproject` (or a file inside an existing project folder) is the target. The `path` help and PROTOCOL.md say so.
- `automation.points.get`, `automation.points.set` and `automation.clips.insert` take a group track's volume, pan and send lanes and the parameters of devices on the group, like any track's; they were refused as `unsupported_scope` (only MIDI lanes were taken). The lanes are on the group's own channel, and the playing group follows them (native run 6.1.10).
- `modulators.list` and `modulators.get` reported a Note Sidechain or Audio Sidechain modulator's source as an unsupported control (`complete:false`). The row now lists the chooser in `sidechains` (Note Sidechain `["SOURCE"]`, Audio Sidechain `["SIDECHAIN"]`), and the help says that `devices.sidechain.get` gives its sidechain ref and `devices.sidechain.set` sets it, a Note Sidechain to another track's notes (`track_notes`, native run 6.1.10).
- `clips.consolidate`: the help and the warning say `baked` is a lower bound. An operator that some notes of the new clip keep while others lost it is not listed, so the warning now reads "printed at least these note operators".
- `devices.sampler.load` help said the root key is always C3 (60). With key tracking Bitwig takes the note the file name ends in (`chop_Bb4.wav` → 82, C3 = 60), else C3; without key tracking it is C3. The help now says so.

## [0.6.0] - 2026-12-03

### Breaking changes

- `clips.slice` `to:"slicedSampler"` no longer runs Bitwig's Slice to sliced Sampler command: it takes launcher and arranger audio clips and, without a bounce, selection or focus, makes the new instrument track with a Sampler holding the clip's audio in Bitwig's default slicing (Divisions 8, keys from C1) and a note clip with one note per slice in the clip's scene or at its start, in two Undo steps (the track with its Sampler, then the note clip, planned once the Sampler's slices stand still); slices that do not settle by the deadline leave the track without a note clip and answer `unknown`/`not_observed`. The result adds `device` and is read back natively (`native_readback`: the Sampler's slices and the note clip's notes); without `by` or `divisions` it has no `slicing`. A clip with more than one audio event is refused (`unsupported_scope`).
- `clips.transform` `reverse` on arranger clips is a native call on the clip instead of Bitwig's command under arranger focus: nothing is selected or focused, so its entries no longer carry `focusSideEffect`, `positionSideEffect` or `actions`, `selectionSideEffect` is always `none`, and they add `nativeUndo` and `undoGroupingVerified`; `compared` is `{notesBefore, notesAfter}` for a note clip and the new `{events}` for an audio clip, beside `ref` and `op`. A note clip is now verified against its notes mirrored in the clip's loop (or play range), so a clip that mirrors onto itself reads back applied. Arranger audio clips are now taken (they were refused): each audio event's sample range is read back swapped. Arranger automation and automation clips over the clip are not mirrored.
- The arranger forms of `clips.move`, `clips.copy` and `clips.delete` now take a clip's automation clips along on its own track, as Bitwig's own editing does: the automation clips inside the clip's span on every lane that follows on the arranger (Global Automation Behavior Follow and each lane's When parent is edited) are moved, copied or deleted with it in the same Undo step, and the result lists them in `automationClips`, read back. Before, they stayed where they were. A move or copy whose automation clip would land on another automation clip is refused (`overlap`). A clip that has automation clips is no longer moved onto another track (`unsupported_scope`); a copy onto another track reports them `{from, copied: false}`.
- `clips.launch` and `scenes.launch` are no longer refused while Global Record or automation write is on (their `requires` is now `engine` only, was `engine, notRecording`): with Global Record on, a launch is recorded into the arranger, which is how a launcher performance is recorded.
- Writes that answered `sent` now read their effect back natively, so clients matching on `sent` see `applied`/`already_matched` instead (hosts with a name table): `devices.select` (root and chain devices) and `tracks.select` read the editor selection (elsewhere a root device and a track are still selected through the API, `sent`) (`applied`, or `already_matched` with nothing sent when it already held the target); `clips.gain` reads every audio event's gain curve (`gainDb {before, after}`); `clips.transform` `reverse` on audio clips reads the events' sample ranges swapped, `normalize` the gain changed (still `sent` when it reads back unchanged), launcher `makeUnique` the clip's pattern as its own (`already_matched` with nothing selected when it is not shared); `clips.duplicate` reads the copy's pattern: an alias shares the source's (`aliasOf`), a plain copy has its own (`pattern {clips}`). `autoFade`, `resetFades`, `mergeDuplicatePatterns` and `clips.stretch` with `detected`/`project` stay `sent`. `clips.duplicate` now verifies with `native_readback` (was `api_readback`). A gain the clamp or silence leaves unchanged is `already_matched` with nothing sent; `reverse`, `normalize` and `clips.gain` on a clip without audio events are `not_applied`/`unsupported_scope`.
- `devices.catalog`: `scope` is now `installed_bitwig_devices_and_plugins` (was `installed_bitwig_factory_devices`), and `completePluginCatalog` is removed; the result now also lists installed plug-ins.
- `notes.set {target, notes, range?}` replaces the window fields, `edits`, `op` and `detail`; notes are one record `{beat, pitch, velocity, duration, channel?}`. Without `range` the listed notes are inserted or updated and nothing is removed; with `range` (`"all"` or `{start, end, pitches?}`) that region becomes exactly the listed notes. `clips.insert` notes use the same record, and its top-level `channel` and `detail` are gone. The old fields are refused (#140).
- `automation.points.set` follows the same range rule; its `removed` and `inserted` result fields are replaced by `summary {inserted, updated, removed, unchanged}`. Under `range`, an omitted `interpolation` is `linear` and an omitted `curve` is 0 (#138, #154).
- `audio.analyze`, and the level report of `audio.capture`, need the optional `audio` extra (`pipx install 'bitwig-agent[audio]'`); without it they answer `unsupported_platform` (#141).
- CLI `batch` refuses read and `ack` lines at validation (exit 2) instead of running them (#144).
- The CLI `--slot` shorthand for `clips.import` is removed; use `--to` (#161).
- `parameters.set` on a root built-in device's parameter now writes and reads back natively where the host has a name table, as inside a chain: `verification` is `native_readback` (was `api_readback`). A host without a name table keeps the public API path (`api_readback`). A bare value that a stepped parameter snaps to one of its steps reads back as `unknown`/`readback_mismatch` at once, with the step in `observed`.
- `clips.import` of a `.mid`/`.midi` file writes one track's notes into one clip instead of running Bitwig's own MIDI import, which added a track per MIDI track, opened the "Import Tempo Automation" dialog and cleared scene names. A file with several note tracks needs `track`; controllers, pitch bend and program changes are no longer imported. The extension's own `clips.import` refuses MIDI files.
- The `unsafe_state` safety gate no longer checks `clipLauncherAutomationWriteEnabled`: it always reads false on Bitwig 6.1 and nothing can set it, so only Global Record and `arrangerAutomationWriteEnabled` block writes. `context.get` drops that flag; `transport.get` still reports it read only.

### Added

- The global groove: `transport.get` reports `groove {enabled, shuffleAmount, shuffleRate, accentAmount, accentRate, accentPhase}` (the Play menu's Groove) and `transport.set` writes it, each field read back. `clips.set` sets a launcher clip's own `shuffle` and `accent` (selects the clip). The global groove is a high-tier row of the capability map, so its headline counts 120 common tasks (weight 149).
- `clips.set` `nextAction` takes all 21 of Bitwig's Next Action functions (previous, first, last, random, other, round-robin, return to arrangement, return to last clip and the clip block actions), not only `play_next` and `stop`. Release actions and the ALT launch settings are not in the public API and stay unavailable.
- `arranger.selection.get` reads the arranger clip selection and time selection (also what the user selected in the GUI), and `arranger.selection.set {clips | time}` sets one of them, read back natively. It is the model selection: Bitwig's own selection-based commands follow the focused panel and do not use it, so edit with the selection-free clip methods. The launcher is not covered (its API selects one slot at a time).
- `clips.consolidate {targets}` is Bitwig's Consolidate (Ctrl+J) on arranger clips of one track, without a selection: one new clip spans the first target's start to the last target's end and holds their notes or audio, in one Undo step, read back from the lane (`clip`, `replaced`); the user's arranger selection and play position are put back. The capability map gains two high-tier rows, consolidate and reverse/pitch of audio events.
- `clips.pitch {target, semitones?, cents?}` shifts the pitch of a launcher or arranger audio clip: every point of every audio event's Pitch expression moves by the shift, as Bitwig's Transpose functions move it, also by cents, in one Undo step without a selection, read back natively per event with its stretch mode and `audible` (`events`). A shift that would leave Bitwig's −96..96 semitones is refused before anything is sent; the result notes events in `raw` or `repitch`, which store the pitch without playing it. With `clips.transform reverse` on arranger audio clips this covers the bounce, reverse, pitch −12 recipe.
- Send levels as automation targets: `automation.points.get/set` and `automation.clips.insert` take `{kind: "parameter", owner: <send ref from tracks.get>, id: "level"}`, on the arranger lane and in a clip's own automation clip (`scope.clip`), like track volume.
- Clip automation on arranger clips: `automation.points.get/set` and `automation.clips.insert` take an arranger clip ref (`arranger.list`) as `scope.clip`, naming the clip's own automation clip, the arranger automation clip at exactly its place (as a launcher clip ref names the automation clip under it). Every automation target works inside clips, MIDI CC, pitch bend and channel pressure lanes included. Bitwig 6 has no automation inside note and audio clips: it keeps a clip's automation in an automation clip paired with it. Copies between launcher and arranger and inside the launcher carry it along; moving, copying or deleting a clip on its own track's timeline takes it along (see Breaking changes).
- Writing parameters the way they read: `parameters.set` `{display}` takes a plain number where the parameter shows one (`"-4.00"` on Polymer's Pitch), a numbered step of a stepped parameter (`"2 oct"`, solved on the step Bitwig snaps to), and a plug-in parameter's display (`"-3 dB"`, solved on its native value against the text Bitwig reports; was `unsupported_scope`). Every device-parameter result now carries `observed {value, display}` after the write. `modulators.map` (and `modulators.insert`'s `map`) take `depth` (-1..1) or `amount`: `depth` is the modulation depth as a fraction of the target's `modulationRange`, and mapping rows carry `depth`. `devices.insert` and `modulators.insert` `params` take the parameter's ref id (`ATTACK`) as well as its name.
- Scheduled launches and stops: `clips.launch`, `scenes.launch` and `launcher.stop` take `at`, a beat. The extension sends the call half a step of the default launch quantization before that beat, with that quantization, so Bitwig starts or stops it exactly there, and returns `applied` only when it is observed in effect within half a step after that beat (else `unknown`: it may have landed a step late, the transport stopped, or the position jumped back); `timeoutMs` goes up to 60000 for the wait. A `batch` of these calls between `transport.set playing=true arrangerRecordEnabled=true` and `playing=false` records a launcher performance into the arranger, every clip on its beat, launcher automation clips as arranger automation clips, undone in one step. A schedule that cannot land (transport stopped, quantization none, a beat off the grid, outside the arranger loop or too close, a wait longer than `timeoutMs`) sends nothing.
- Bitwig 6.1.10 support: the exact 6.1.10 host jar gets its own name table and Grid insertion adapter, so the private features work on it as on 6.1.4 and 6.1.7. The table was remapped from 6.1.7 and binds every native port offline; native verification on 6.1.10 is tracked in the [capability map](docs/capabilities.md), whose headline host is now 6.1.10. The Grid schema was re-measured natively on 6.1.10 and is unchanged from 6.1.7.
- `clips.fades.set {target, in?, out?}` sets an arranger audio clip's fade in and fade out (the Inspector's Fade section): `length` in beats, `shape` (`slope` or `sCurve`) and `level` (the midpoint gain), in one Undo step without a selection, read back natively (`fades` before and after). Fades longer together than the clip are refused before anything is sent. Launcher clips are not taken: Bitwig does not play clip fades on them.
- Sampler editing: `devices.sampler.slicing.set {target, mode, divisions?, beat?, sensitivity?}` sets a Sampler's slicing mode (Divisions, Beats, Onsets, Pitch, Manual) and its setting, turning a single-sample Sampler into a sliced one first as Bitwig's Insert sliced Sampler does; `devices.sampler.load {target, file, keyTracking?}` loads an audio file into an existing Sampler (Bitwig's Load Sample); `devices.sampler.zones.set {target, index, expect, ...}` edits a multisample zone's key and velocity ranges, root key and sample region. Each is one Undo step, read back natively. `devices.sampler.get` also reads the Beats length and the pitch sensitivity.
- `clips.slice` `to:"slicedSampler"` takes `by` (onset: the Sampler's Onsets mode with `sensitivity`; bar and 1/2 .. 1/32: its Beats mode) and `divisions` (its Divisions mode), returns the Sampler's `slicing`, and takes a warped audio event, placing each slice's note through its beat markers.
- Sampler slices and zones: `devices.sampler.get {target}` reads what a Sampler plays (a sliced sample's slicing mode, settings and slices, a multisample's zones with key and velocity ranges and sample region, or a single sample; times in seconds), and `devices.sampler.slices.insert/move/delete` edit a sliced Sampler's slices by hand in any slicing mode through Bitwig's own slice operations, compare-and-set against the slices read, one Undo step each, read back natively (Bitwig 6.1.4 and 6.1.7).
- Devices inside chains (Instrument and FX Layer, Selector chains, Drum Machine pads, nested at any depth): `devices.duplicate` copies a device inside a chain, and takes optional `to` (a track or chain ref) and `position`, so any device can be copied into another chain, under another track too, and a root device onto another track's chain; `devices.replace` replaces a device inside a chain (a preset, device, plug-in or sample), verified by its new device object; `devices.remote.define`, `devices.remote.delete` and `devices.remote.get` work on a device inside a chain; `modulators.map` (and `modulators.insert`'s `map`) maps a device's modulator to a parameter of another device, a root device or one inside a chain, as far as Bitwig lets it reach (its own device and the devices inside it), and onto one of the device's Remote Controls, which maps the parameter the control drives (for example Polymer's filter cutoff, a module of its Grid). `chains.list` rows of a Drum Machine carry `pad`, the MIDI pitch of the chain's pad.
- Modal dialogs: `status` reports `dialogOpen` and `dialog {title, message, buttons}` and says `projectReady:false` (`modal_dialog`) while Bitwig shows one; project writes are refused `dialog_open` instead of waiting behind it, and an `unknown` result names the open dialog. `dialog.answer {button, expect?}` presses yes, no, ok or cancel through Bitwig's dialog actions and is applied once the dialog is observed closed.
- `clips.import` of a MIDI file: `track` picks the file's track, `tempo:true` also sets the file's tempo and time signature, and `to` may be a clip ref whose notes the file's replace (the inverse of `export.midi` for one clip).
- `clips.quantize` on an arranger audio clip is Bitwig's Quantize Audio without its dialog: beat markers on the clip's transients move toward `grid` (default 1/16) by `amount`, detected with `sensitivity`, in one Undo step, verified by the clip's beat markers read back natively. The other Quantize Audio settings are Bitwig's defaults; the project's Quantize Audio settings are used for the call and put back right after it (`settingsSideEffect`) (X12g).
- `clips.slice` `to:"inPlace"`: Bitwig's Slice in Place on an arranger audio clip, without the dialog: the clip is cut into clips on its own lane, by onset or on a grid (`by`, `sensitivity`), in one Undo step; the result lists the new clips' refs in time order and puts the user's arranger selection and play position back (X12f).
- `presets.save {target, path, creator?, category?, tags?, description?}` saves a device's current state (Grid, built-in or plug-in, at the root or inside a chain) as a new `.bwpreset` file through the calls Bitwig's Save Preset dialog makes, without the dialog and without changing settings or the project; a path that exists is refused, and `presets.search` finds the preset (it now also reads `tags`) when it is saved under the user library's `Presets/<device>/` (X12e).
- Arranger clip into the launcher: `clips.copy` from an arranger clip to an empty slot of its own track (`to`: a slot ref), in one Undo step, without the clipboard and selecting nothing, read back natively (C1).
- Scene copies: `clips.copy {from: <scene ref>, to: {start}}` puts a scene's clips onto their own tracks' timelines, and `clips.copy {from: {range: {tracks, start, end}}, to: <scene ref>}` copies that part of the arranger into one scene (one clip per track); each is one Undo step, refuses taken slots, overlaps and missing scenes before writing, and is read back natively (C2).
- Automation point `spread` (Bitwig's per-point Spread, normalized 0..1 like `value`): `automation.points.get` reads it and `automation.points.set` writes it on continuous lanes. A point updated without `spread` keeps its spread: before, a value update silently cleared a spread set in Bitwig. `pointsHash` covers spread only when it is not 0, so hashes of lanes without spread are unchanged.
- Arranger automation clips: an arranger `automation.points.get` lists them in `automationClips`; `automation.clips.insert {target, scope:{automationClip:{start, length}}}` creates one (Bitwig moves the lane's automation over that range into it and keeps the lane outside unchanged); `scope:{automationClip}` reads and writes inside one. An arranger lane write that would reach behind an automation clip, where Bitwig plays the clip instead of the lane, is now refused as `overlap` instead of writing points that never play.
- `automation.clips.insert {target, scope:{clip}}` creates the launcher automation clip of a parameter under a launcher clip (and the parameter's lane when missing), so scoped `automation.points.set` can write into it; a scoped write without one now names it as `next`.
- `tracks.bounce {inPlace:false}` bounces each track onto a new audio track right after it and leaves the track unchanged (the Bounce dialog with In-Place off, on fresh options, so the dialog's remembered settings are untouched); the result names the new track in `tracks[].newTrack`.
- `project.save {collect:{external?, packaged?}}` is Collect and Save: Bitwig saves the project in place without a dialog and copies the samples it uses from outside the project (and, with `packaged`, from installed packages) into its `samples/` folder, leaving the originals untouched and changing no setting; the result lists the copies. An untitled project is refused with `project.saveAs` as the next step (X12h).
- `export.midi {path}` writes the arranger's notes to a new standard MIDI file through Bitwig's own Export MIDI job, without the dialog and without changing settings; a path that exists when the job starts is refused (a file created in the milliseconds before Bitwig writes would be replaced), and the result reports each track's note count as read back from the file.
- `clips.stretch {tempo:<BPM>}`: Bitwig's Set Event Tempo on a launcher or arranger audio clip, without the dialog, a selection or keyboard focus; `keepEnd` (default true, as in Bitwig) keeps each event's audio end, false keeps its length in beats. Each audio event's tempo is read back natively (`eventTempo` before and after). It takes warped audio events (beat markers, as an imported or bounced clip has): Set Event Tempo gives each event a fixed tempo, and `eventTempo.before` is null for a warped event. `clips.transform {op:"setProjectTempo"}` sets the project tempo to one audio clip's tempo (Bitwig's Set Project Tempo, launcher or arranger, no selection), read back from the transport; like Bitwig, it temporarily overrides tempo automation, and the result says so.
- `clips.slice` `to:"drumMachine"` and `to:"multisample"`: Bitwig's Slice to Drum Machine / Slice to Multisample on a launcher or arranger audio clip, without the dialog, a selection or keyboard focus; `by` (`onset` or a grid from `bar` to `1/32`), `sensitivity` and `maxSlices`. Returns the new track, its note clip that replays the clip and that clip's note count (one per slice).
- Arranger clips copy and move to any track: `clips.copy` from an arranger clip onto a track's timeline (`alias:true` for an alias, on the source clip's own track only; another track is refused `unsupported_scope` before anything changes), `clips.move` with `to.track`, `clips.transform makeUnique` on arranger clips, all read back natively (copies also by pattern identity; a moved clip keeps its content; `previous` is the clip's record before a move); new `arranger.time {range:{tracks, start, end}, op}` for Insert Silence, Remove Time and Duplicate Time, which puts the user's selection and the play position back (`selectionSideEffect`, `positionSideEffect`) (X9b).
- Arranger clip editing: `notes.get`/`notes.set` on arranger clips (same record and range rule, native path); `clips.transpose`, `clips.quantize`, `clips.set` `loopEnabled`/`loop` and `clips.transform` (`reverse`, `legato`, `quantizeToKey`, note clips) on arranger clips; new `clips.split {target, at}` returning the new refs. These selection edits put the play position back afterwards and report it as `positionSideEffect` `restored` or `moved`.
- `automation.points.get/set` on the transport lanes: `{kind:"parameter", owner:{kind:"transport"}, id:"tempo"|"timeSignature"|"rootKey"|"scale"}`, with values such as `{display:"128 bpm"}`, `{display:"7/8"}` and `{display:"D"}`; and with `scope:{clip}` on the launcher automation clip under a launcher clip. `arranger.list` `bar` follows the time signature lane's changes. Bitwig stores only linear points on the tempo lane, so `automation.points.set` there refuses `interpolation:"hold"`, a non-zero `curve` or a non-zero `spread` as `unsupported_scope` before writing.
- `arranger.list` results carry `barSource`: `timeSignatureLane`, `currentTimeSignature`, or `currentTimeSignatureLaneUnread` when the time signature lane could not be read and bars use the current time signature.
- Plug-in search: `devices.catalog` also lists the VST2, VST3 and CLAP plug-ins of Bitwig's last scan, read from its plug-in caches, as `{name, vendor, category, format, insert}` rows that `devices.insert` takes unchanged; `query` matches the vendor too. A plug-in whose scan failed is shown with `scanError` and no `insert`.
- Grid: `grid.apply` loads a Sampler from a `.multisample` or `.sfz` file (`sample:{file}`) and a Wavetable from a `.wt` file (`wavetable:{file}`); `replace:true` swaps a module of another type in place with Bitwig's Replace Module, keeping its position and the cords of shared port keys, or reloads a module from its file (X10).
- [What Bitwig Agent can do](docs/capabilities.md): a capability map generated from the code, by Bitwig User Guide task, showing what is natively verified, available but not yet verified, partial or not supported, and which methods do each task (#169). It now carries the verdicts of the native runs on Bitwig 6.1.4 and 6.1.7 made while 0.5.0 was developed.
- Recording: `transport.set` writes Global Record, overdub, automation write and `automationWriteMode`; new `clips.record` for a launcher slot (from a stopped transport the recording stays queued, `sent`, until `transport.set playing:true`; it never starts the transport, and `launcher.stop` cancels a queued recording); track inputs can be hardware audio buses and controller note inputs; each host write declares its transport requirement, shown by `help` as `Requires:` (#156).
- MIDI automation lanes: `automation.points.get/set` on a track's CC, pitch bend and channel pressure lanes (`id: "midi/<channel>/cc/<n>"`, `midi/<channel>/pitchBend`, `midi/<channel>/pressure`); `tracks.get` lists them in `midiLanes`.
- Track and project modulators and track Remote Controls pages: the Track Controls ref `{kind: "device", track, role: "controls"}` (the master track's are the project's) in `modulators.list/insert/map/unmap` and `devices.remote.get/define/delete`; Bitwig decides what a track modulator reaches.
- File placement: `tracks.insert {file}` makes a Sampler track from an audio file, `chains.insert` can fill a new chain with `insert`, and `clips.import` places a file on the arranger at `{track, start}` (#161).
- Note operators (`chance`, `repeat`, `recurrence`, `occurrence`, `muted` and more) and note expressions on the note record (#153).
- `automation.points.get/set` on any direct device parameter, with `{display}` values, readable `display` and writable `curve` (#148); several points at one beat (steps) (#150).
- Tracks and devices: `tracks.duplicate`, `tracks.convert`, `tracks.ungroup`, group deletion with its children, `devices.duplicate`, `devices.replace` (#151).
- Chains: mixer strips in `chains.list`, `chains.set`, Selector choice, and `chains.insert` for layers and Drum Machine pads (#145).
- `devices.insert {params}` and `modulators.insert {params, map}` configure in one call (#139). A composed call (these, `chains.insert {insert}`, `clips.import {to}`) never names an `unknown` step among the calls to finish or resend: `next` says to inspect it first. The `chains.insert` fill entry is `fill`, and once filled the `chain` entry's `ref` is the renamed chain, like the top-level `ref`.
- `project.key.get` and `project.key.set` for the project key signature (#142).
- `export.audio` writes mp3, ogg and opus, or several types in one pass; `launcher.stop {target:"all"}`; `launcher.returnToArrangement`; send Pre/Post `mode` (#149).
- `batch` is one core method for the CLI and MCP (#144).
- Record-list reads take `format` (`json`, `jsonl`, `csv`, `tsv` or a view) and `fields`; `notes get --format=grid` and `arranger list --format=timeline` (#152).
- `audio.analyze` takes `windowBeats` and a `.wav` `reference` file for A/B level comparison (#133), and accepts `.flac` (#141).
- `arranger.list` without `target` covers the whole arrangement with bars, markers, tempo and time signature; `tracks.list` rows carry mix columns (#132).
- Name tables carry each member's JVM descriptor, and `pixi run remap --from-table` maps an existing table to a new Bitwig release or platform (#158). The remap tool itself moved to `scripts/remap` (#134).

### Changed

- `tracks.bounce` accepts group tracks, which it refused before (`unsupported_scope`): in place the group's output becomes an audio clip on its own lane (Bitwig 6's group Bounce in Place, the group's tracks unchanged); `inPlace:false` adds the new track after the group's tracks.
- `clips.slice`, `to:"slicedSampler"` included, is refused while the project is not ready or recording/automation write is on, when the track window is full, and while a track creation is unattributed; it now holds the track factories (`tracks.insert`, `tracks.group`, `tracks.duplicate`) until its track is attributed. `slicedSampler` finds its new track by id wherever Bitwig appends it, so a clip on any track reads back (it was `unknown` unless the clip's track was the last main track).
- While recording, structural inserts (`tracks.insert`, `clips.insert`, `clips.copy`, `devices.insert`, `chains.insert`, `scenes.insert`, `scenes.duplicate`) are refused; while recording or automation write is on, `transport.set playing:true` is `unsafe_state` (#156).
- When CLI `batch` stops, it prints a `not_reached` line for each input line it never sent (#133).
- `arranger.list` rows are sorted by `start` within a track instead of creation order (#132).
- `markers.insert` moves the playhead to the marker's beat for the add and puts it back (#143).
- One 16 MiB message cap for requests and responses (`maxMessageBytes`; requests were 1 MiB) (#140).
- `audio.analyze` runs on numpy, scipy and soundfile, about 10 to 30 times faster; true peak uses 4x oversampling (#141).
- New runtime dependency `wcwidth` (#152).
- A native binding failure for the loaded jar is kept instead of retried on every request, and its error message has one form (#158).
- A name-table key missing for the running Bitwig version fails only the feature that uses it, with `native_unavailable` (#142).

### Fixed

- `parameters.list` and `parameters.set` no longer time out (`deadline`) on a root device after a track inserted or moved above its track: when the device that had been observed in that place had the same parameters (two Poly Grids), Bitwig reported nothing new and the request waited for parameter ids that never came.
- `clips.import` of a longer audio file (a 10 s wav) is no longer `unknown`/`not_observed` while Bitwig is still reading it: the slot is watched until the request deadline instead of 750 ms, so the arranger form `{track, start}` also goes on to copy and delete the slot clip.
- `modulators.map` on an existing mapping now writes a changed `transfer` or `enabled`: Bitwig's map changes only an existing mapping's amount, so it ended `unknown`/`readback_mismatch` with the mapping unchanged. The mapping's own setters now run with it in one Undo step (6.1.4 and 6.1.7).
- `parameters.set` on a plug-in parameter (VST2, VST3, CLAP) is now `applied` with `native_readback`: the API never reports a plug-in parameter's new value (only its display), so the write ended `unknown`/`not_observed` although it landed. `parameters.list` now reads a root plug-in's values natively, so they follow writes (before, they stayed at the old number). A `{display}` write to a plug-in parameter is now `unsupported_scope` before anything is written; it used to write a probe and end `not_applied`. Listing and writing a plug-in's parameters now need the host's name table (Linux Bitwig 6.1.4 and 6.1.7); on any other host they are `native_unavailable`.
- `devices.insert` and `devices.replace` with a `kind: file` path that does not exist are `invalid_target` before anything is sent, instead of `unknown`.
- `clips.set` `color` on a launcher clip: a color Bitwig stores one 8-bit step off per channel (natively `#ff8800` is stored as `#fe8800`) is `applied` with the stored color as `observed`, as on `tracks.set`; before, it was `unknown`/`readback_mismatch`. A larger snap stays `unknown`.
- `clips.transpose`, `clips.quantize` and `clips.transform doubleContent` on a launcher clip verify the notes of every channel, which Bitwig moves, instead of channel 0 only; a clip with notes on other channels only is no longer refused `no_notes`, and a note of any channel that would leave MIDI 0..127 refuses a transpose.
- `tracks.set arm:true` on an audio or instrument track whose input is none (hybrid tracks take the same check, not yet seen natively) is refused with the new reason `no_input` before anything is written; before, Bitwig ignored the arm and the result was `unknown`/`not_observed`.
- `modulators.map`, `modulators.insert` `map` and `modulators.list`: a mapping amount is Bitwig's own, in the target's value units (semitones on Polysynth Pitch and Filter Frequency), not a normalized −1..1 share as documented; so 0.5 on Pitch was half a semitone, about 1/72 of its range. The documentation now says so, every mapping row carries the target's `modulationRange` (its whole span in those units), and an amount up to that range is accepted instead of only −1..1.
- `audio.capture` without `soloTrack` reported `otherTracksPlaying: []` while exactly one track had a playing launcher clip, although that clip was in the recording. It now lists every track with a playing launcher clip, with a warning.
- Key chroma in `audio.analyze` no longer folds energy from above 2 kHz (#141).
- `markers.insert` works when the playhead sits on an occupied beat (#143).
- Equal `tracks.set` writes after a group or insert, and equal display-form volume, pan and send writes, are `already_matched` (#143, #146).
- `tracks.sends.set` with a level plus `enabled:true` is `applied` (#143).
- A batch stop whose entry has no top-level `next` uses the kept `error.next`, and the MCP batch `timeoutMs` refusal carries `entries`, one per call (#146).
- The `unsafe_state` recovery text names only fields `transport.set` takes; `clipLauncherAutomationWriteEnabled` is read only, and `transport.set` refuses it as an unknown field (`invalid_params`).

## [0.5.0] - 2026-11-27

Protocol 0.5. No compatibility with 0.4 clients, extensions or field names. Supported hosts: Bitwig Studio 6.1.4 and 6.1.7 (API 25), each with the exact loaded-JAR gate for private access. The public API works on all platforms; the private API is supported on Linux.

### Breaking changes

- `bitwig-agent` is the Unix CLI and `bitwig-agent-mcp` the MCP server; `bitwig-agent-rpc` is removed. Regenerate MCP configs with `bitwig-agent-install --mcp-config` (#103, #104).
- Every request carries `"protocol":"0.5"`; every result has one top-level `outcome`; an error means nothing changed (#102).
- Closed error codes and reasons: `stale_*` is replaced by `target_not_found`, `target_changed` and `unsafe_state`; `extension.restart` and `grid.topology.reconcile` are replaced by `ack` (#102, #115, #118).
- Refs replace `trackId`, `deviceIndex` and `expected*` guards; many methods are renamed, merged or split (#108, #109, #111-#114).
- List methods take `target`; presets take `deviceName` (#124).
- Writes accept what reads return: `devices.insert` takes `to`, optional `position` and the `insert` object from `presets.search` or `devices.catalog`; `devices.move` takes `position` (#130).
- `verification` is a closed enum: `native_readback`, `api_readback`, `file_readback`, `system_readback` (#130, #136).
- `notes.read/edit` are `notes.get/set`; time fields drop `Beats`/`Beat`; `tempoBpm` is `tempo` (#131).
- `grid.apply` steps no longer carry a per-step `outcome` (#136).
- Grid's low-level methods are no longer agent-callable; the last 0.4 field names are removed (#111, #128).

### Added

- Bitwig 6.1.7 support through per-version native name tables and a multi-version build (#129).
- Unix CLI and MCP surface generated from one method table; Agent Skill rewritten for 0.5 (#103, #104, #117).
- Devices inside layer chains (#116), one-call partial Grid change (#111), scrolling launcher scene window (#112), track window of 1024 (#83).
- Every `applied` result, field and batch entry carries `verification` (#136).
- `audio.route` reads its PipeWire links back before reporting `applied` (`system_readback`) (#136).
- `status` reports `supportedBitwig`.

### Fixed

- Ratio displays in `{display}` writes (#122).
- Poly Grid bass path, sidechain hints and export source semantics (#123).
- CLI kind alias, method index and filterable `devices.catalog` (#124).
- Note grid rules applied in `clips.insert` and `notes.set` (#125).
- `export.audio` warns by what each track renders (#126).
- Launcher notes and clip inserts are one Undo step (#127).
- `grid.render` reads its image back (`file_readback`) (#136).

## [0.4.0] - 2026-11-25

Same host boundary as 0.3.0: Bitwig 6.1.4 (API 25) with the exact loaded-JAR gate. 98 MCP tools.

### Added

- Mixer, arranger and project: `tracks.set` volume and pan in dB and percent, `tracks.sends.set`, `tracks.meters`, cue `markers.*`, time signature; arranger timeline clips (`arranger.clips.*`); group tracks (`tracks.group`) and `tracks.delete`; arranger automation points for volume, pan and Grid parameters (`automation.points.get/set`); `export.audio` and `bounce.inPlace` through Bitwig's render jobs, with `render.status`; `project.saveAs` without a dialog, `project.activateEngine` and the `projectReady` write gate.
- Grid and devices: device modulators (`modulators.*`); device chain insert position, delete, move and layer insert; offline `presets.search`; `devices.catalog`; `grid.apply pruneAll` with up to 4096 cables; `grid.export`, `grid.graph`, `grid.probe`; measured raw scales with warnings; user Remote Controls pages (`devices.remote.define`).
- Audio: `audio.capture` records Bitwig's own outputs and solos `soloTrack`; `audio.analyze` modes `loudness` (BS.1770) and `bands`.

## [0.3.0] - 2026-11-25

Same host boundary as 0.2.0: Bitwig 6.1.4 (API 25) with the exact loaded-JAR gate.

### Added

- Grid: exact-first `typeName` lookup and `status.instance` (#16); `grid.apply`, a declarative re-appliable Grid patch with `replace`, string params, pruning, reusable `blocks` and time-unit display writes (#17, #23, #26); string panels such as Comment text (#18); `grid.render` layout images (#20); `grid.describe` module docs from the local install (#22); step arrays and Poly Grid voicing (#24).
- Audio and diagnostics: `audio.route`, `audio.capture` and `audio.analyze` for output verification (#21); `host.diagnostics` classifies the Bitwig log (#25).
- Project saved state and `project.save`, `clips.edit`, `context.get`, scene append, a shared selection lease and a shared root-device target (#8-#15).

### Changed

- The per-device Grid module cap is raised from 128 to 1024 (#19).

## [0.2.0] - 2026-10-27

### Changed

- Private Grid and modulator bindings target Bitwig 6.1.4 (API 25) and its exact host-JAR SHA-256, replacing the 6.1.3 bindings; this is not dual-version support.
- The adapter uses MCP SDK 2.3+ (`mcp>=2.3.0,<3`, `pydantic>=2.12,<3`); there is no SDK 1 compatibility path. Python stays 3.11+.
- Unexpected adapter exceptions surface as MCP JSON-RPC errors; do not treat them as permission to retry.
- `tracks.select` reports `dispatched` or `not_observed` instead of completion.

### Fixed

- Asynchronous combined stop and seek.

## [0.1.2] - 2026-10-26

### Added

- Installation from PyPI (`uv tool install bitwig-agent`), with persistent and version-pinned one-off usage documented.

### Changed

- Python package, MCP server, Java extension, portable skill and AUR recipe aligned at 0.1.2. No runtime control or native safety-gate changes.

### Fixed

- README links use absolute public URLs so they work on PyPI.

Earlier releases (0.1.0, 0.1.1) are described on the [GitHub releases page](https://github.com/BANANASJIM/bitwig-agent/releases).

[Unreleased]: https://github.com/BANANASJIM/bitwig-agent/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.6.0
[0.5.0]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.5.0
[0.4.0]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.4.0
[0.3.0]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.3.0
[0.2.0]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.2.0
[0.1.2]: https://github.com/BANANASJIM/bitwig-agent/releases/tag/v0.1.2
