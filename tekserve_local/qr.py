"""QR codes for the server address, built on the pure-Python `segno` package."""

from __future__ import annotations

from typing import List

QUIET_ZONE = 4  # modules of white margin the QR standard asks for; scanners need it


class QrError(RuntimeError):
    """The QR code could not be produced. The message is safe to show to the user."""


def matrix(text: str, border: int = QUIET_ZONE) -> List[List[bool]]:
    """Square grid of modules (True = dark), including the white margin."""
    try:
        import segno
    except ImportError as exc:
        raise QrError("QR codes need the 'segno' package (pip install segno)") from exc
    code = segno.make(text, error="m", micro=False)
    return [[bool(cell) for cell in row] for row in code.matrix_iter(border=border)]


def terminal_text(text: str) -> str:
    """Render for a terminal using half-block characters on an explicit white background.

    The colours are fixed (black on white), so the code scans on dark and light terminal themes alike.
    """
    grid = matrix(text)
    if len(grid) % 2:
        grid.append([False] * len(grid[0]))  # pad to an even number of rows for half-block pairs
    glyph = {(True, True): "█", (True, False): "▀", (False, True): "▄", (False, False): " "}
    lines = []
    for top, bottom in zip(grid[::2], grid[1::2]):
        lines.append("\x1b[107;30m" + "".join(glyph[(t, b)] for t, b in zip(top, bottom)) + "\x1b[0m")
    return "\n".join(lines)
