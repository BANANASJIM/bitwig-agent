# Recipes: other paths to a goal

When the direct method for a goal is partial or refuses a call, another path may still get there. This page lists the ones that work today. Each path is its own call with its own outcome: the toolkit never takes one for you. A refusal that changed nothing names the same paths in its `alternatives` field ([protocol](../PROTOCOL.md#results-errors-and-recovery)). After an `unknown` outcome, inspect first and never take another path to repeat the write.

What each method does and refuses is in its `bitwig-agent help <method>`; what is verified on a real Bitwig is in the [capability map](capabilities.md).

| Goal | Direct path | Other path | What it costs | Verify |
|---|---|---|---|---|
| [Set a parameter to a value it shows](#set-a-parameter-to-a-value-it-shows) | `parameters.set` `{display: "-3 dB"}` | `parameters.list`, then `parameters.set` with a normalized value, adjusted until the display matches | You search the value; works while playing | The display Bitwig shows after each write |
| [Duck a section by N dB](#duck-a-section-by-n-db) | `automation.points.set` `shift: {range, offset: -3}` | `automation.points.set` with `points` over the range | Steps at the range edges; a lane with no points is drawn, not shifted | `automation.points.get` before and after, and the lane's `pointsHash` |
| [Export in real time](#export-in-real-time) | none | `export.audio` (offline) | Hardware audio paths are not rendered | The files exist and measure as expected (`audio.analyze`) |
| [Move a timeline clip's start](#move-a-timeline-clips-start) | none (`clips.set` `length` moves the end) | `clips.split` at the new start, then `clips.delete` the first part (transport stopped) | Later only; the part before the cut is deleted | The timeline shows the clip starting at the cut, ending where it did |
| [Wrap automation as a clip](#wrap-automation-as-a-clip) | none | `automation.clips.insert` `{automationClip: {start, length}}` per lane | One parameter per call | The new clip's points, and the lane playing as before around it |
| [Add zones to a multisample](#add-zones-to-a-multisample) | none (`devices.sampler.zones.set` edits existing zones) | `clips.slice` `to:"multisample"`, then `devices.sampler.zones.set` | A new track and Sampler; zones cannot be removed; `clips.slice` `to:"multisample"` is not yet in a verification record (`devices.sampler.zones.set` is verified on 6.1.10) | The new Sampler lists one zone per slice |
| [Read a dynamics device's gain reduction](#read-a-dynamics-devices-gain-reduction) | none (no device meter is readable) | `export.audio` of the track with the device on, `devices.set` `enabled:false`, the same export again, `devices.set` `enabled:true`, then `audio.analyze` `mode:"level"` with `reference` | Two renders; an estimate of the gain change, not the device's own meter; random note operators add noise | `deltaDb` per window, negative where the device reduces |
| [Group tracks while the tree is incomplete](#group-tracks-while-the-tree-is-incomplete) | `tracks.group` | `tracks.routing.get`, then `tracks.routing.set` each layer's output to an existing bus track | Layers share a bus, not a folder; transport stopped | `fields.output` read back, and `tracks.routing.get` showing the bus |

Most goals start with a read. Before chaining `tracks.list`, `tracks.get`, `notes.get`, `devices.list` and `parameters.list`, read the whole project in one call: `project.read` (tracks, arranger clips, notes, tempo lanes; `include` adds mixer, devices, automation, and `parameters`: every device's parameters, so a snapshot of the project's sound is one call per page of tracks) or `song.view` (a bar-anchored map with sections, layers and chords). To check a change, `song.diff` compares an intent document with the project, `project.analyzeTree` renders and measures every stem in one job (`--format=tsv --fields=label,values.loudness.integratedLufs` lists every node's values), and `audio.compare` compares a render with reference ranges or a previous one. To choose a sound, `presets.audition` plays preset rows from `presets.search` or copies of your own tracks on the same phrase (notes, or a note clip of the song) and key sweep, renders them in one job on temporary tracks it deletes afterwards and returns one file and its measurements per item, optionally blind, where doing it by hand takes an insert, a render and a delete per candidate. `automation.lanes.list` finds the lanes that carry automation.

## Set a parameter to a value it shows

`parameters.set` with `{display}` solves the value by bisection on the parameter's own text. It refuses a text display (`"LP 24"`: `unsupported_unit`), needs a stopped transport (`unsafe_state`), and ends `not_applied` when the text never settles on the target. Then read the parameter with `parameters.list` and write a normalized value 0..1; each result's `fields.value.observed` is `{value, display}` after the write, so step the value until the display matches. A stepped parameter takes its numbered step as a display (`"2 oct"`); a text step (`"LP 24"`) takes the value it is read at, or one option value where the read carries `options`.

## Duck a section by N dB

On a lane that already has automation, read it (`automation.points.get`, take `lane.pointsHash`), then `automation.points.set` with `shift: {range: {start, end}, offset: -3}` and `expect: {pointsHash}`: the points inside move 3 dB down and the lane outside keeps its curve, with a step at each edge (pick edges where a step is inaudible, or ramp afterwards with `points` and a `range`). `scale` multiplies the displayed number first. A lane with no points is drawn with `points`, not shifted.

## Export in real time

`export.audio` renders offline, which is the same audio for Bitwig's devices and plug-ins. Bitwig's real-time export, needed for external audio paths (hardware through Hardware Instrument or HW FX), is not offered: use Bitwig's Export Audio dialog with Real-time on, with the user's permission.

## Move a timeline clip's start

Only the end edge moves through `clips.set` `length`. To start a clip later, with the transport stopped, `clips.split` it at the new start (`at: [beat]`) and `clips.delete` the first part, which keeps the original ref; the second part is `created[0]` and plays its content at the same time as before. Nothing moves a start earlier: Bitwig does that only as a GUI drag. To move the whole clip, use `clips.move`.

## Wrap automation as a clip

Bitwig's Wrap as Automation Clip is not offered. `automation.clips.insert` with scope `{automationClip: {start, length}}` creates an arranger automation clip on one parameter's lane (Bitwig's Insert Clip), and `automation.points.set` with that scope writes into it. Observed on 6.1.7 and 6.1.4, Insert Clip copies the lane's automation over the range into the clip and keeps the lane outside playing as before ([protocol: arranger automation clips](../PROTOCOL.md#automationpointsset)). Find the lanes with `automation.lanes.list` (then `automation.points.get`); a range that overlaps another automation clip is refused as `overlap`.

## Add zones to a multisample

Zones cannot be added to or removed from an existing Sampler. `clips.slice` with `to: "multisample"` turns one audio clip into a new track with a Sampler holding one zone per slice and a note clip that plays them. Edit each zone with `devices.sampler.zones.set`; its zones do not key-track until `keyTracking: true`. `devices.sampler.get` lists the zones. `devices.sampler.zones.set` is verified on 6.1.10 (`docs/capabilities.md`), while `clips.slice` `to: "multisample"` has been used on a real Bitwig 6.1.10 and is not yet in a verification record.

## Read a dynamics device's gain reduction

Bitwig shows Compressor+, Peak Limiter and Over gain reduction only in their own displays. The controller API reads no device meter, and `meters.get` reads track channels. To measure what a device does, render the same range twice with `export.audio`, with the same `start`/`end`, `tap`, sources and tempo (do not change the tempo or the arrangement in between): once as it is, once with the device bypassed (`devices.set` `{target, enabled:false}`). Afterwards set `enabled:true` again and confirm it with `devices.get` (`enabled: true`). Then run `audio.analyze` `mode:"level"` on the first file with the second as `reference`, with `bpm` and `windowBeats` (for example 1/16 of a beat for a pump, 1 for a section). Each window's `deltaDb` is the level with the device minus the level without it, so a compressor or limiter shows negative values where it reduces. Make-up gain shifts every window by the same amount. To verify the comparison, run `audio.analyze` `mode:"loudness"` on both files: the integrated loudness difference should agree with the average `deltaDb`, and outside the passages the device acts on (below a compressor's threshold, with no make-up) `deltaDb` should be near 0. The result estimates the device's gain change at its position in the chain; downstream devices are included when the tap is after them. Note operators such as `chance` and `velocitySpread` re-roll on each render, so the two renders can differ for that reason alone: compare sections without random operators, or average several windows.

## Group tracks while the tree is incomplete

`tracks.group`, `tracks.ungroup` and `tracks.insert` need `tracks.list` `tree.complete` (every track's parent observed). A group's own parent is not reported by Bitwig's public proxies, so it is read from the native model before each such request, and the tree stays incomplete only on a host without that binding (`tree.reason` `group_parent_ambiguous`). Until then, route the layers to a bus: pick an existing audio or group track, then `tracks.routing.get` each layer and `tracks.routing.set` its `output` to that bus. The layers keep their place and are not folded under a group.
