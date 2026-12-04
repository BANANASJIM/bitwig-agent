# Recipes: other paths to a goal

When the direct method for a goal is partial or refuses a call, another path may still get there. This page lists the ones that work today. Each path is its own call with its own outcome: the toolkit never takes one for you. A refusal that changed nothing names the same paths in its `alternatives` field ([protocol](../PROTOCOL.md#results-errors-and-recovery)). After an `unknown` outcome, inspect first and never take another path to repeat the write.

What each method does and refuses is in its `bitwig-agent help <method>`; what is verified on a real Bitwig is in the [capability map](capabilities.md).

| Goal | Direct path | Other path | What it costs | Verify |
|---|---|---|---|---|
| [Set a parameter to a value it shows](#set-a-parameter-to-a-value-it-shows) | `parameters.set` `{display: "-3 dB"}` | `parameters.list`, then `parameters.set` with a normalized value, adjusted until the display matches | You search the value; works while playing | The display Bitwig shows after each write |
| [Export in real time](#export-in-real-time) | none | `export.audio` (offline) | Hardware audio paths are not rendered | The files exist and measure as expected (`audio.analyze`) |
| [Move a timeline clip's start](#move-a-timeline-clips-start) | none (`clips.set` `length` moves the end) | `clips.split` at the new start, then `clips.delete` the first part (transport stopped) | Later only; the part before the cut is deleted | The timeline shows the clip starting at the cut, ending where it did |
| [Wrap automation as a clip](#wrap-automation-as-a-clip) | none | `automation.clips.insert` `{automationClip: {start, length}}` per lane | One parameter per call | The new clip's points, and the lane playing as before around it |
| [Add zones to a multisample](#add-zones-to-a-multisample) | none (`devices.sampler.zones.set` edits existing zones) | `clips.slice` `to:"multisample"`, then `devices.sampler.zones.set` | A new track and Sampler; zones cannot be removed; not yet natively verified | The new Sampler lists one zone per slice |

## Set a parameter to a value it shows

`parameters.set` with `{display}` solves the value by bisection on the parameter's own text. It refuses a text display (`"LP 24"`: `unsupported_unit`), needs a stopped transport (`unsafe_state`), and ends `not_applied` when the text never settles on the target. Then read the parameter with `parameters.list` and write a normalized value 0..1; each result's `fields.value.observed` is `{value, display}` after the write, so step the value until the display matches. A stepped parameter takes its numbered step as a display (`"2 oct"`); a text step (`"LP 24"`) takes the value it is read at, or one option value where the read carries `options`.

## Export in real time

`export.audio` renders offline, which is the same audio for Bitwig's devices and plug-ins. Bitwig's real-time export, needed for external audio paths (hardware through Hardware Instrument or HW FX), is not offered: use Bitwig's Export Audio dialog with Real-time on, with the user's permission.

## Move a timeline clip's start

Only the end edge moves through `clips.set` `length`. To start a clip later, with the transport stopped, `clips.split` it at the new start (`at: [beat]`) and `clips.delete` the first part, which keeps the original ref; the second part is `created[0]` and plays its content at the same time as before. Nothing moves a start earlier: Bitwig does that only as a GUI drag. To move the whole clip, use `clips.move`.

## Wrap automation as a clip

Bitwig's Wrap as Automation Clip is not offered. `automation.clips.insert` with scope `{automationClip: {start, length}}` creates an arranger automation clip on one parameter's lane (Bitwig's Insert Clip), and `automation.points.set` with that scope writes into it. Observed on 6.1.7 and 6.1.4, Insert Clip copies the lane's automation over the range into the clip and keeps the lane outside playing as before ([protocol: arranger automation clips](../PROTOCOL.md#arranger-automation-points-version-gated)). Find the lanes with `automation.points.get`; a range that overlaps another automation clip is refused as `overlap`.

## Add zones to a multisample

Zones cannot be added to or removed from an existing Sampler. `clips.slice` with `to: "multisample"` turns one audio clip into a new track with a Sampler holding one zone per slice and a note clip that plays them. Edit each zone with `devices.sampler.zones.set`; its zones do not key-track until `keyTracking: true`. `devices.sampler.get` lists the zones. This path has been used on a real Bitwig 6.1.10 but is not yet in a verification record.
