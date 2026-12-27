# Arrangement, launcher ownership, audio and automation

Fields and limits: `<path> --help`. These are production recommendations and Bitwig UI behaviors (manual 5.3, superseded by the 6.0 and 6.1 release notes, see [version-and-sources](version-and-sources.md)), not a list of supported methods. Shortcuts are defaults: check platform, keymap and the focused panel first.

## Contents

- Orient before editing
- Launcher and Arranger
- Arrange and capture
- Arrange from a section table
- Record and edit audio
- Automation: three questions

## Orient before editing

Find the actual project, selected track, clip and device, group level, focused panel, transport, record-arm and automation state; the Inspector says what is selected better than screen position. Hidden FX, deactivated tracks and collapsed groups are not empty space.

In 6.0 the Detail Editor holds the note, audio and automation editors. Its Clip context uses clip time and can show events outside the playable bounds; its Track context uses Arranger time and is unavailable for launcher clips. With several layers selected the bright target header decides where new notes go, so select only the layer you mean. The tool keys are Pointer 1, Time Selection 2, Pencil 3, Spray Can 4, Knife 5, Eraser 6, Audition 7, Step Input 8; older advice that 4 is Eraser is obsolete. Auditioning can start the transport and computer-keyboard MIDI mode can swallow shortcuts.

## Launcher and Arranger

The Launcher is for trying combinations and the Arranger for fixed placement. Each track has one controlling sequencer at a time: launching or stopping a clip takes that track away from the Arranger, and stopping launcher clips does not give it back. `launcher returnToArrangement` (one track ref, or `--target=all`) gives it back; `launcher stop --target=all` stops every track. If an Arranger edit is inaudible, check this first.

- Before launching, check project and clip quantization, launch mode, release and Next Actions. A scene touches many tracks, and an empty slot can stop clips or record on armed tracks.
- A launch or stop may queue to a quantization boundary, so `clips launch` and `scenes launch` return `sent`, which is not "playing". Observe the transition before dependent edits. A stopped playhead is not silence while tails ring.
- The project key (Root Key and Scale) is `project key get` / `project key set`; write a label or value from the read's own options. It needs the native gate, and a device follows it only with Use Global Key on (note FX such as Arpeggiator, Sampler's Spectral mode).
- Quantization defaults live on the project (`transport set`) and can be overridden per clip (`clips set`); `<path> --help` lists the fields.
- To turn a launcher matrix into an arrangement, record a performance (with permission, as for any recording): one `batch` that sets the start position, starts `transport set --playing=true --arrangerRecordEnabled=true`, then launches scenes, clips and stops each with `--at` (the beat on the default launch quantization grid, with a `timeoutMs` that covers the wait), and ends with `transport set --playing=false --arrangerRecordEnabled=false --arrangerAutomationWriteEnabled=false`. No track needs arming, and an armed track records an empty clip wherever it plays nothing: disarm every track first (`transport get` lists the armed ones in `armedTracks`; `tracks set --arm=false` disarms one); the `transport set` that starts recording lists any still armed. Clips land exactly on their beats and launcher automation clips come along; check with `arranger list --format=timeline` and `automation points get`. If the batch stops early, stop the transport before anything else. One Undo removes the pass. `clips copy` of a scene onto the arranger is the non-real-time alternative and also brings its automation clips.

## Arrange and capture

1. Stop the transport. `clips copy`, `clips insert` and `clips import` take `to` as a slot or a track and start beat; `--help` shows both forms. An audio file goes straight onto the timeline with `clips import` `to {track, start}` (it passes through an empty slot of the track, three Undo steps); compare the result's `file.seconds` with the clip's length. Read the whole arrangement with `arranger list` (no target: every track's clips in track order, by start within a track, with `bar`, markers, tempo and time signature) before placing sections.
2. Overlaps are refused, not overwritten: lay sections end to end and read the lane back.
3. Before capturing a launcher performance check the recording start, existing material, record arms, automation writing and the alias-capture option.
4. Afterwards read the arranger clips and return tracks to Arranger control before judging the linear arrangement. `markers insert` makes form and export range explicit.

## Arrange from a section table

Write the section table in your own notes first; it is a draft, not a tool input:

```
intro  bars 1-8    Pad
verse  bars 9-24   Drums A, Bass A, Pad
drop   bars 25-32  Drums B, Bass B, Pad
```

Then send it as one `batch`, one call per line, positions in beats (4/4: bar 9 is beat 32). Clip refs come from `launcher list`, track refs from `tracks list`. `clips.copy` of a launcher clip only copies onto the clip's own track (another track is `unsupported_scope`; an arranger clip can go to any track, see below), so each `to.track` must be the track that holds its `from` clip; a section on another track needs a clip made there (`clips.insert`):

```sh
bitwig-agent batch <<'EOF'
{"method":"markers.insert","params":{"beat":0,"name":"intro"}}
{"method":"markers.insert","params":{"beat":32,"name":"verse"}}
{"method":"markers.insert","params":{"beat":96,"name":"drop"}}
{"method":"clips.copy","params":{"from":<pad clip ref>,"to":{"track":<Pad track ref>,"start":0}}}
{"method":"clips.copy","params":{"from":<drums A clip ref>,"to":{"track":<Drums track ref>,"start":32}}}
{"method":"clips.copy","params":{"from":<bass A clip ref>,"to":{"track":<Bass track ref>,"start":32}}}
EOF
```

With MCP it is the same method: one `batch` tool call whose `calls` holds those objects in that order, e.g. `{"calls":[{"method":"markers.insert","params":{"beat":0,"name":"intro"}}, ...]}`.

- To act on what the user selected, read it with `arranger selection get` (clip refs and the time range), then pass the refs to the edits below. `arranger selection set` sets the arranger's model selection only: Bitwig's own selection-based commands and `actions invoke` act on the focused panel's selection, not this one, so never pair them; the edits below take refs and never need a selection.
- Edit placed clips where they are: `notes get`/`notes set`, `clips transpose`, `clips quantize`, `clips transform` (legato, quantizeToKey on note clips; reverse on note and audio clips, a native call), `clips pitch` (audio clips) and `clips set` (loop fields) take the arranger clip ref from `arranger list`, `clips consolidate --targets='[refs]'` joins clips of one track into one clip over their span (Bitwig's Consolidate, Ctrl+J), and `clips split --at='[beats]'` cuts a clip on its track and returns the new refs. On an arranger audio clip `clips quantize` runs Quantize Audio (`--grid`, `--sensitivity`) and checks the clip's beat markers; render and `audio analyze --mode=onsets` to hear how tight it got. The selection-based ones need the arranger timeline shown and put your selection back.
- Copy or move a placed clip to another track with `clips copy` (from: the arranger clip ref, to: {track, start}; `alias` true for an alias that edits with it, on the clip's own track only) or `clips move` with to.track. Open a gap or repeat a section across tracks with `arranger time` (op insertSilence, remove or duplicate over a range of tracks, start and end); split clips that cross the range edges first.
- To fill a section with one clip, copy it once and lengthen that copy with `clips set` `length`, not N copies. `clips.set` needs the new arranger clip ref the copy returned, so send the lengths as a second batch: `{"method":"clips.set","params":{"target":<new arranger clip ref>,"length":64}}`.
- The same material in several places is one `clips.copy` per place.
- The batch continues past `sent` and stops at the first error or at the first outcome that is neither `applied`, `already_matched` nor `sent`. There is one result per call, in order (CLI: one line each; MCP: `entries`), and every call after the stop is `{"outcome":"not_applied","reason":"not_reached"}`. Follow the result's `next`: fix the stopping call (inspect it if `unknown`, never resend that one) and send only the calls not done.
- Verify against the table by reading, not by writing again: one `arranger list --format=timeline` (no target; MCP `format:"timeline"`) draws every track's clips as bars with a legend in beats, the markers, tempo and time signature, so you can compare it with the section table line by line. A clip that starts or ends inside a bar is listed under `off-grid`. The timeline is read-only and is never a write format: refs and exact positions come from the JSON rows (`arranger list` without `format`), writes go through `clips` and `markers` methods.

## Record and edit audio

Before recording, identify the exact input, channel choice, monitoring mode and destination, and never feed a monitored output back into its input. Check every armed track and the existing content. Decide overdub, loop or punch range and comping before capture. To record through the API, only with permission: arm the track (`tracks set --arm=true`), choose its input (`tracks routing get --includeChoices`, then `tracks routing set` with the copied entry, hardware inputs included), then start as an explicit step: `clips record` on a launcher slot (applied: observed recording; sent: queued), or `transport set --arrangerRecordEnabled=true --playing=true`. End with `launcher stop` or `transport set --playing=false`, then turn the modes off with `transport set --arrangerRecordEnabled=false --arrangerAutomationWriteEnabled=false` and confirm with `transport get`. Arranger recording uses track arm, Global Record and the transport (cycle recording uses the Arranger loop); a launcher recording can start the transport or wait for quantization, and launcher comping uses Record as Comping Takes and Take Length. Recording over looping Arranger audio differs from adding takes to non-looping material, so keep the original.

When editing, tell apart a clip's playback window, its audio event and the source file: moving an event is not sliding its content or moving the clip. In 6.0 the Waveform Editor has fade handles at the top corners, gain near the top and content sliding near the bottom, so check the hover action before dragging. Never replace a media file to fix a local edit. If a pitch or stretch edit seems ineffective, check the playback or stretch mode, since not every mode uses every expression. A visible waveform is not a listening result; listen at cuts and loop joins for clicks and truncated tails when you can.

## Automation: three questions

1. **Which lane?** In 6.0 the flying lane can follow the last touched parameter. Read the device and parameter label before drawing; another visible lane does not mean the first curve vanished.
2. **What follows a structural edit?** Global Automation Behavior (`0`) switches Follow and Lock. A lane overrides it with Use editor setting, Always follow, Never follow or Arranger lock. Check which lanes a move, duplicate or resize will carry. Free Time lets an automation clip's timing diverge from its parent. These settings govern editing relationships only, not whether automation plays or records.
3. **Who controls the parameter now?** Moving an automated parameter by hand overrides playback until Restore Automation Control (`R` in 6.0, or via the API: check `automationOverrideActive` in `transport get` / `context get` and clear with `transport set --resetAutomationOverrides=true`). That is not Undo, and the global reset restores every overridden parameter.

6.0 has one Automation Write control for both sequencers, and recording note or audio clips can capture automation (a preference on by default for both), so check it before a performance or tweak. Launcher automation clips launch with their parent but can also be triggered on their own, and a track stop applies to automation lanes too: the audible note loop does not describe every automation loop.

`automation points get` reads a lane. `automation points set` without `--range` adds or updates only the points you list and removes nothing; with `--range='{"start":32,"end":64}'` that region becomes exactly your points (points outside it are untouched), and `--range=all` does that for the whole lane. With a range each listed point is the whole point: an omitted `interpolation` is `linear` and an omitted `curve` or `spread` is 0 (read the points first and write them back with their `interpolation`, `curve` and `spread` to keep a hold, a bend or a spread); without a range an omitted field keeps the value of the point at the same beat and order. To reshape part of a curve, read that range, edit the points, and write them back with the same range. Pass `expect.pointsHash` from the read when the user may have edited the lane, so their change is refused-over rather than overwritten (`bitwig-agent help values`). Target any continuous or list parameter by the ref a read gave you (a device parameter from `parameters list`, a track's volume or pan, a Grid control), or a MIDI lane of the track: `tracks get` lists the existing ones in `midiLanes`, and a new one is `{"kind":"parameter","owner":<track ref>,"id":"midi/1/cc/74"}` (also `midi/<channel>/pitchBend`, `midi/<channel>/pressure`); its first write takes normalized values (CC n/127, pitch bend 0.5 is centre). Bitwig's own instruments ignore pitch bend from a lane; plug-ins and MIDI modulators follow it. For a track or project modulator (an LFO on the track header, the master track's for the whole project), pass `{"kind":"device","track":<track ref>,"role":"controls"}` to `modulators insert` and map it to a track's volume or any device parameter it reaches. Write values as you think of them, `{"display":"420 Hz"}` or `{"display":"-6 dB"}`, in the form the parameter displays (the read shows it); `unsupported_unit` means another form, and the message shows the parameter's range. For movement that varies each pass, give a point a `spread` (0..1, normalized like the value) instead of drawing variations. A riser or fade is two points and a `curve` on the first (-1..1, the bend of the segment to the next point), not many sampled points. A jump is a step: points at the same beat, in order (the last sets the shape that follows); write them all back together, or use a range. Tempo, time signature, root key and scale changes are points on the transport lanes: target `{"kind":"parameter","owner":{"kind":"transport"},"id":"tempo"}` (or the id timeSignature, rootKey or scale) and write `{"display":"128 bpm"}`, `{"display":"7/8"}`, `{"display":"D"}` or `{"display":"Minor"}`; time signature, root key and scale points always hold, and tempo points are always linear with no curve or spread (a tempo jump is a step: two points at one beat). Clip automation (automation that plays and moves with a note or audio clip) lives in the clip's own automation clip: pass `--scope='{"clip":<the clip ref>}'`. For a ref from `launcher list` it is the automation clip under it, beats from the clip start, and it follows the clip's loop; for a ref from `arranger list` it is the arranger automation clip at exactly that clip's place, in content beats as below. Create it first with `automation clips insert` (same `--target` and `--scope`). Any target works, MIDI CC and pitch bend lanes included. Copying a clip between launcher and arranger (`clips copy`) brings its automation along; moving or copying a clip on the arranger does not, so read its automation and write it at the new place (insert, then set with `--range=all`). On the arranger, an automation clip plays instead of the lane over its range: an arranger read lists them in `automationClips`, and a lane write reaching behind one is refused (`overlap`). Create one with `automation clips insert --scope='{"automationClip":{"start":32,"length":16}}'` (the lane's automation over that range moves into it) and write inside it with the same `--scope`; its beats are content beats, a point at beat b plays at start + b - playStart. To lower or raise an existing lane over a section, `automation points set` with `--shift='{"range":{"start":32,"end":48},"offset":-3}'` (display units, e.g. dB; `scale` multiplies first) moves the points inside and leaves the lane outside as it was, with a step at each edge; give `--expect` from a fresh get because a shift is relative.

If a knob will not stay where you set it, look at automation and modulation instead of resending. If a curve exists but seems inactive, check the override state and the controlling sequencer before deleting it.
