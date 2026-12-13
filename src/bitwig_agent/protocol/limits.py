"""Bounds and sizes shared by the Python protocol, the client and the extension; the bundle carries them to Java."""

TRACK_WINDOW = 1024
# Launcher slot proxies are tracks x scenes, so the scene window stays small while the track window is large.
SCENE_WINDOW = 16
DEVICE_WINDOW = 16
SEND_WINDOW = 32
MARKER_WINDOW = 1024
GRID_MODULES = 4096
BATCH_ITEMS = 1024
# Java String.length counts UTF-16 units; every host string bound is in them.
MAX_STRING_UNITS = 1024
MAX_SLICES = 128
# The Steps modulator sliders are bipolar -MODULATOR_STEP_LIMIT..MODULATOR_STEP_LIMIT.
MODULATOR_STEP_LIMIT = 1.0
LANE_POINTS = 65536
PRESET_PAGE = 1000
CAPTURE_MAX_SECONDS = 1800
REMOTE_PAGE_SLOTS = 8
# MIDI automation lanes: channels 1..MIDI_CHANNELS, Control Change numbers 0..MIDI_CC_MAX (120..127 are channel modes).
MIDI_CHANNELS = 16
MIDI_CC_MAX = 119
PARAMETER_RESOLUTION = 16384
# One host step of a normalized value; the 1e-9 absorbs float rounding of the step.
NORMALIZED_TOLERANCE = 1 / (PARAMETER_RESOLUTION - 1) + 1e-9

MIN_TIMEOUT_MS = 100
DEFAULT_TIMEOUT_MS = 5000
MAX_TIMEOUT_MS = 10000
# Ceiling for calls that verify against a full graph read per entry or wait for a native job.
LONG_TIMEOUT_MS = 60000
LONG_DEFAULT_TIMEOUT_MS = 30000
# Renders (export.audio, tracks.bounce): a full song renders offline in 55-73 s (native runs 6.1.10), and a real-time
# pass takes the song's own length. MCP hides timeoutMs, so the default has to cover a full song.
RENDER_DEFAULT_TIMEOUT_MS = 180000
RENDER_TIMEOUT_MS = 600000
# How long the client waits past a request's deadline for the host's own answer.
RESPONSE_GRACE_MS = 1000

# One cap for requests and responses, so whatever notes.get can return, notes.set can send back.
MAX_MESSAGE_BYTES = 16 << 20

DEFAULT_PORT = 61172

BEAT_GRID_DIVISOR = 128
BEAT_GRID = 1 / BEAT_GRID_DIVISOR
BEAT_GRID_LABEL = f"1/{BEAT_GRID_DIVISOR}"
MAX_CLIP_BEATS = 4096
# Bitwig 6.1.4 stores a note duration to this step (native readback: 0.225 reads back as 0.22500038146972656).
DURATION_RESOLUTION_DIVISOR = 1 << 20
DURATION_RESOLUTION = 1 / DURATION_RESOLUTION_DIVISOR
# Bitwig clamps an automation point's curve to this magnitude (inspected 6.1.4/6.1.7 JAR).
MAX_CURVE = 1.0
# Automation point beats snap to 1/POINT_BEAT_DIVISOR of a beat, so a point read back and written again is equal.
POINT_BEAT_DIVISOR = 1 << 20


def mebibytes(size: int) -> str:
    return f"{size >> 20} MiB"


def bundle_limits() -> dict[str, int | float]:
    return {
        "trackWindow": TRACK_WINDOW,
        "sceneWindow": SCENE_WINDOW,
        "deviceWindow": DEVICE_WINDOW,
        "sendWindow": SEND_WINDOW,
        "markerWindow": MARKER_WINDOW,
        "gridModules": GRID_MODULES,
        "lanePoints": LANE_POINTS,
        "remotePageSlots": REMOTE_PAGE_SLOTS,
        "parameterResolution": PARAMETER_RESOLUTION,
        "normalizedTolerance": NORMALIZED_TOLERANCE,
        "minTimeoutMs": MIN_TIMEOUT_MS,
        "maxMessageBytes": MAX_MESSAGE_BYTES,
        "defaultPort": DEFAULT_PORT,
        "beatGrid": BEAT_GRID,
        "durationResolution": DURATION_RESOLUTION,
        "maxClipLength": MAX_CLIP_BEATS,
        "responseGraceMs": RESPONSE_GRACE_MS,
        "maxCurve": MAX_CURVE,
        "pointBeatDivisor": POINT_BEAT_DIVISOR,
        "maxStringUnits": MAX_STRING_UNITS,
        "maxSlices": MAX_SLICES,
        "modulatorStepLimit": MODULATOR_STEP_LIMIT,
    }
