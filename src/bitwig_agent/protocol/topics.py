"""Help topics: guidance that spans methods; each method's own long text is its doc."""

from bitwig_agent.protocol.recipes import RECIPES
from bitwig_agent.protocol.song import INTENT_HELP

LOOP = (
    "Orient with context.get (selection, scenes, transport safety); read the whole song with project.read "
    "(tracks, clips, notes, devices, automation in one job) or song.view (bar-anchored map); check results with "
    "song.diff (intent vs project), project.analyzeTree (render and measure every stem) and audio.compare "
    "(render vs reference or previous render), not call-by-call reads. Indices are zero-based; use exact discovered targets. "
    "Every write returns outcome: applied, already_matched, sent (dispatched, nothing to observe), "
    "not_applied, or unknown. Every error but internal means nothing changed; after internal inspect the state and never replay an uncertain write (see outcomes). On unknown stop: inspect the state, "
    "then ack the hold that status.holds or the next refusal names; never retry an unknown write, by API or "
    "GUI. A long job that outlives its wait returns {job:{id, state:running, progress}, next}: that is still running, not unknown; follow it with jobs.get. No automatic retries."
)

OUTCOMES = (
    "A write's outcome is the worst of what it did, best to worst: already_matched (nothing needed writing), "
    "applied (written and read back), sent (dispatched; there is nothing to observe), not_applied (a single "
    "write that was refused: nothing changed; reason says why), unknown (it may or may not have happened). "
    "A batch or composed call (batch, devices.insert with params, ...) reports the worst of its entries, so its "
    "not_applied may follow entries that were applied: read entries and next before repeating any of it. A long "
    "job still running when its wait ends is not an outcome: it returns {job:{id, state:running, progress}, next} "
    "(CLI exit 4, MCP isError false), a batch stops at it, and jobs.get returns the job's own result with its "
    "outcome once it ends. Reads carry no outcome. An error means the call was refused before anything changed; its code says what you "
    "can do: invalid_params (fix the call), stale (re-read the target), conflict, pending (wait or ack), "
    "unsafe_state (change the state it names, see next), unavailable, refused, incompatible, unknown_method. "
    "internal is the exception: the call was valid but the toolkit failed, so do not rewrite the call, and a "
    "write may have partly applied. Inspect it and never repeat an unknown write. An error or a "
    "not_applied result may carry alternatives [{methods, steps, cost, verify}]: other paths to the same goal, what "
    "each loses and how its result is confirmed. Taking one is your choice and a new call; unknown carries none."
)

RECOVERY = (
    "After outcome unknown the write may have happened, so never repeat it. Read the state it touched "
    "(for a Grid device, grid.export; for a clip, notes.get; for a job, jobs.get). status.holds "
    "lists every unresolved hold and the next of a refusal names the one in the way. Once you have looked, "
    "ack the hold by its id: ack changes nothing, it only lets writes in that domain proceed. A long job "
    "(export.audio, tracks.bounce, project.saveAs) that outlives its wait returns "
    "{job:{id, state:running, progress}, next}: still running, not unknown and nothing to inspect; follow it with "
    "jobs.get, which returns the call's own result. An insert that also configures (devices.insert "
    "params, modulators.insert params/map) keeps the new ref even when a later step fails: finish with the calls "
    "its next names on that ref, never insert again."
)

REFS = (
    "A ref is a JSON object with a kind that names one host object: track, scene, slot, clip, device, chain, "
    "parameter, remotePage, send, sidechain, modulator, gridModule or marker. Take refs from read (or write) results "
    "and pass them back unchanged: that is the safe way, since a ref is checked against what the host finds. A ref "
    "you build by hand (from a help example, or a slot or parameter ref assembled from known ids) works exactly when "
    "its identity fields are correct, and is refused as stale otherwise; a Grid parameter is {kind: parameter, "
    "owner: <a gridModule ref as read>, id: <the parameter key in its exported spec>}. A ref carries the fields that find the object "
    "(locate) and the ones the host re-checks against what it finds there (compared). A ref nests its ancestors "
    "(a device holds its track or chain, a parameter its owner) and each ancestor is compared on identity: "
    "a scene, device, remotePage, send or marker by its position and name (a marker also by beat), a clip by where "
    "it sits (slot, or lane and start) and its name, a slot by its track and scene, tracks, chains, modulators "
    "and Grid modules by id. The name of a track, chain, modulator, Grid module or parameter is compared only when "
    "that object is itself the target, so renaming a track does not invalidate the refs of its devices. Errors: stale with target_not_found when nothing "
    "is at the location (next names the read to repeat); stale with target_changed when another object now sits "
    "there, with current = the ref found there (decide whether your intent still holds; nothing is retried); "
    "unavailable with not_ready while the host has not observed it yet. Keep refs within one working session and "
    "read again after reopening a project: a chain or modulator ref from an earlier session is target_not_found "
    "(next: chains.list or modulators.list), because Bitwig assigns new layer and modulator ids per session. An unnamed scene has no rename "
    "protection: name scenes you address repeatedly. What refs cannot detect: a Remote Control remapped to another "
    "parameter of the same name; a device replaced by one of the same type and name; a preset loaded onto a layer "
    "device, which keeps its chains and their ids, so a chain ref read before the load resolves to the new content. "
    "Read again after you or the user changed such things."
)

VALUES = (
    "Write the bare value a read returned as value: a host parameter (volume, pan, send, device or Remote Control "
    "parameter) is normalized 0..1, so pan 0.5 is centre and pan 0 is hard left; Bitwig displays centre as "
    '"0.00 %". Where the read carries display you may write {display: "-6 dB"} instead (pan: "C", "25% L" and "-25 %" all parse). '
    "For a built-in option parameter whose read carries options, you may also write an option label as {display} "
    '(e.g. {display: "Low-cut 4P"}, matching case-insensitively and across Unicode forms); other text displays are '
    "unsupported_unit, so write the value you read. For a modulator or Grid enum, write one option value or "
    '{label: "Bipolar"} when the label differs from the value. Beats, tempo, '
    "booleans, names and colours are bare scalars. expect is optional: pass it, with the bare current values you "
    "last read keyed like the write, when someone else may have changed them since: the user turning a knob while "
    "you work, a lane or a mapping edited by hand. A mismatch is stale with target_changed and observed, and nothing "
    "is written, so a manual change is not overwritten; skip it when you just read the value and nothing else moves "
    "it. A batch checks every entry first and refuses all of them, entry by entry in entries, if any fails; then it "
    "writes in order and stops at the first entry that is neither applied, already_matched nor sent."
)

TOPICS: dict[str, str] = {
    "loop": LOOP,
    "outcomes": OUTCOMES,
    "recovery": RECOVERY,
    "refs": REFS,
    "values": VALUES,
    "recipes": RECIPES,
    "song.intent": INTENT_HELP,
}
