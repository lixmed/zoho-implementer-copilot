"""Ask the human at the real console. Never reads piped stdin, arguments, env vars or files.

`input()` and the stdlib `getpass` both accept redirected stdin (getpass falls back to it with
only a warning), so an agent with a shell can answer them. This module opens the console device
itself (CONIN$ / /dev/tty) and fails closed when standard input is not an interactive console.

This is NOT the security boundary on its own: a program can allocate a pseudo-terminal and type
into it. What it cannot supply is the passphrase (see copilot.auth.keys).
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TextIO

# Control characters (escape sequences, carriage returns) and bidi overrides could make a prompt
# display something other than what it contains. Prompts include names written by other people.
_UNSAFE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]")


class NoConsoleError(RuntimeError):
    def __init__(self, detail: str = ""):
        super().__init__(
            "this command needs a person at an interactive console; piped or redirected input is "
            "not accepted. Run it yourself in a terminal"
            + (" (PowerShell or Windows Terminal, not Git Bash)" if os.name == "nt" else "")
            + (f" [{detail}]" if detail else "")
        )


@contextmanager
def _windows_console() -> Iterator[tuple[TextIO, TextIO, Callable[[bool], None]]]:
    import ctypes
    import msvcrt
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k32.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k32.FlushConsoleInputBuffer.argtypes = [wintypes.HANDLE]
    mode = wintypes.DWORD()
    try:
        # isatty() is not enough on Windows: it is also true for the NUL device.
        if not k32.GetConsoleMode(msvcrt.get_osfhandle(0), ctypes.byref(mode)):
            raise NoConsoleError("standard input is not a console")
        reader = open("CONIN$", encoding="utf-8")  # noqa: SIM115 (closed below)
    except OSError as exc:
        raise NoConsoleError(str(exc)) from None
    with reader, open("CONOUT$", "w", encoding="utf-8") as writer:
        handle = msvcrt.get_osfhandle(reader.fileno())
        k32.GetConsoleMode(handle, ctypes.byref(mode))
        original, echo_input = mode.value, 0x0004
        k32.FlushConsoleInputBuffer(handle)  # ignore anything typed before the question

        def echo(on: bool) -> None:
            wanted = original if on else original & ~echo_input
            if not k32.SetConsoleMode(handle, wanted) and not on:
                raise NoConsoleError("could not hide the input")

        try:
            yield reader, writer, echo
        finally:
            k32.SetConsoleMode(handle, original)


@contextmanager
def _posix_console() -> Iterator[tuple[TextIO, TextIO, Callable[[bool], None]]]:
    import termios

    try:
        if not os.isatty(0):
            raise NoConsoleError("standard input is not a terminal")
        fd = os.open("/dev/tty", os.O_RDWR | os.O_NOCTTY)
    except OSError as exc:
        raise NoConsoleError(str(exc)) from None
    with (
        os.fdopen(fd, "r", encoding="utf-8") as reader,
        os.fdopen(os.dup(fd), "w", encoding="utf-8") as writer,
    ):
        original = termios.tcgetattr(fd)

        def echo(on: bool) -> None:
            attrs = list(original)
            if not on:
                attrs[3] &= ~termios.ECHO
            termios.tcsetattr(fd, termios.TCSAFLUSH, attrs)  # FLUSH drops type-ahead

        try:
            yield reader, writer, echo
        finally:
            termios.tcsetattr(fd, termios.TCSAFLUSH, original)


def _console():
    return _windows_console() if sys.platform == "win32" else _posix_console()


def require() -> None:
    """Fail early, before any network call, when nobody can answer."""
    with _console():
        pass


def _ask(prompt: str, hidden: bool) -> str:
    with _console() as (reader, writer, echo):
        echo(not hidden)
        writer.write(_UNSAFE.sub("?", prompt))
        writer.flush()
        line = reader.readline()
        if hidden:
            writer.write("\n")
    if not line:
        raise NoConsoleError("end of input")
    return line.rstrip("\r\n")


def show(text: str) -> None:
    """Print where the human sees it, even if stdout is redirected."""
    with _console() as (_, writer, _echo):
        writer.write(_UNSAFE.sub("?", text) + "\n")


def read_line(prompt: str) -> str:
    return _ask(prompt, hidden=False).strip()


def read_secret(prompt: str) -> str:
    return _ask(prompt, hidden=True)
