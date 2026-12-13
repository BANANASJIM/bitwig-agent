"""The song views' levels and the note velocity the view leaves out."""

SONG_LEVEL, GRID_LEVEL, NOTES_LEVEL, MIX_LEVEL = LEVELS = (0, 1, 2, 3)
DEFAULT_VELOCITY = 100  # Bitwig's default note velocity: the view omits it as `!vel`, a new note takes it
