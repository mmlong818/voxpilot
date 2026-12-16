"""Read a terminal confirmation without accepting keys typed before the prompt opened.

Keys buffered before a confirmation prompt appears (from user typing ahead or
agent output into a focused terminal) could otherwise silently confirm a
high-risk action. `ask_line` flushes pending terminal input before reading.
"""
from __future__ import annotations

import sys

_MAX_DRAIN = 65536


def discard_typeahead(stream=None) -> None:
    """Discard buffered keys waiting in `stream` (stdin by default) when it is a TTY."""
    stream = sys.stdin if stream is None else stream
    if stream is None or not getattr(stream, "isatty", lambda: False)():
        return
    if sys.platform == "win32":
        import msvcrt

        for _ in range(_MAX_DRAIN):
            if not msvcrt.kbhit():
                return
            msvcrt.getwch()
        raise OSError("console input kept arriving while discarding typeahead")
    import termios

    termios.tcflush(stream.fileno(), termios.TCIFLUSH)


def ask_line(prompt: str) -> str:
    """Prompt on the terminal after discarding any pre-typed buffered keys."""
    discard_typeahead()
    return input(prompt)
