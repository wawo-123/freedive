"""Painter-level layered brushstroke engine for Windows Paint (Route A)."""

# First draft, five observations, optional canvas review, then time for native drawing.
PAINT_TIMEOUT_S = 7 * 180 + 540

# A single reviewed plan can wait for the user to handle Paint's save prompt.
PAINT_RESUME_S = 15 * 60
