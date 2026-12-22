"""
Terminal modes: switch a terminal between line-at-a-time (cooked), cbreak, and raw input.
Useful for single-keypress prompts ("press y/n"), arrow-key menus, and tiny TUI loops
without pulling in `curses`.

Unix-only. `tty` is a thin convenience layer over `termios` (tcgetattr/tcsetattr);
`module_pty.py` covers creating terminals, this file covers changing their mode.

Modes (local flags, LFLAG, unless noted):
  cooked  : ICANON (line editing, Enter delivers a line) + ECHO + ISIG (Ctrl-C -> SIGINT)
  cbreak  : ICANON and ECHO off -> keys arrive one at a time, unechoed; Ctrl-C still raises
  raw     : everything off, incl. ISIG, IEXTEN, ICRNL/IXON (input) and OPOST (output):
            Ctrl-C arrives as b"\\x03", Enter as b"\\r", and "\\n" no longer returns the cursor

Gotcha: a mode change outlives your program. Crash without restoring and the user's shell is
left raw (no echo, no line editing; recover with `stty sane`). Always save + restore in `finally`.

Gotcha 2: setraw/setcbreak default to TCSAFLUSH, which first waits for pending OUTPUT to drain.
On a real terminal that's instant; on a pty whose master nobody reads, it blocks forever.
"""

import contextlib
import os
import select
import signal
import sys
import time
from typing import Dict, Iterator, List, Optional

try:
    import termios
    import tty
except ImportError:  # Windows: no termios
    _MSG = "module_tty requires a Unix-like OS (Linux, macOS); tty/termios are unavailable on this platform."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)

# (attrs index, flag name) pairs worth watching; names missing on a platform are skipped.
WATCHED = [
    (tty.LFLAG, "ICANON"), (tty.LFLAG, "ECHO"), (tty.LFLAG, "ISIG"), (tty.LFLAG, "IEXTEN"),
    (tty.IFLAG, "ICRNL"), (tty.IFLAG, "IXON"), (tty.IFLAG, "BRKINT"), (tty.OFLAG, "OPOST"),
]


def describe_mode(attrs: List) -> Dict[str, object]:
    """
    Summarize a termios attribute list as {flag: on/off} plus VMIN/VTIME.
    Useful for seeing exactly what setraw/setcbreak changed, or debugging a "stuck" terminal.

    Args:
        attrs: Result of termios.tcgetattr(fd).

    Returns:
        Flag name -> bool, plus 'VMIN'/'VTIME' read settings.
    """
    out: Dict[str, object] = {name: bool(attrs[idx] & getattr(termios, name)) for idx, name in WATCHED if hasattr(termios, name)}
    cc = attrs[tty.CC]
    for name in ("VMIN", "VTIME"):
        v = cc[getattr(termios, name)]
        out[name] = v[0] if isinstance(v, bytes) else v
    return out


def mode_diff(before: List, after: List) -> Dict[str, str]:
    """
    Show only the settings that changed between two attribute lists.
    Useful for learning (cbreak vs raw) and for asserting a mode switch took effect.

    Args:
        before: tcgetattr result before the change.
        after: tcgetattr result after the change.

    Returns:
        Setting name -> "old -> new".
    """
    a, b = describe_mode(before), describe_mode(after)
    return {k: f"{a[k]} -> {b[k]}" for k in a if a[k] != b[k]}


@contextlib.contextmanager
def terminal_mode(fd: int, mode: str = "cbreak") -> Iterator[List]:
    """
    Temporarily put a terminal in 'cbreak' or 'raw' mode; ALWAYS restores on exit.
    Useful wrapper for any keypress-driven code: exceptions, Ctrl-C, and SIGTERM all restore.

    Args:
        fd: Terminal file descriptor (usually sys.stdin.fileno()).
        mode: 'cbreak' (Ctrl-C still works) or 'raw' (every byte delivered as-is).

    Yields:
        The saved original attributes.

    Raises:
        ValueError: Unknown mode.
        termios.error: fd is not a terminal.
    """
    setter = {"cbreak": tty.setcbreak, "raw": tty.setraw}.get(mode)
    if setter is None:
        raise ValueError(f"mode must be 'cbreak' or 'raw', not {mode!r}")
    saved = termios.tcgetattr(fd)

    def on_term(signum, frame):  # turn SIGTERM into SystemExit so `finally` runs
        raise SystemExit(128 + signum)

    old_term = signal.signal(signal.SIGTERM, on_term)
    try:
        setter(fd, termios.TCSANOW)
        yield saved
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)  # DRAIN: let pending output finish first
        signal.signal(signal.SIGTERM, old_term)


def read_key(fd: int, timeout: Optional[float] = None) -> Optional[bytes]:
    """
    Read one keypress, or one escape sequence (arrow keys are 3 bytes: ESC [ A).
    Useful for menus and "press any key" prompts. Call inside terminal_mode().

    Args:
        fd: Terminal in cbreak or raw mode.
        timeout: Seconds to wait; None waits forever.

    Returns:
        The key's bytes, or None on timeout.
    """
    if not select.select([fd], [], [], timeout)[0]:
        return None
    data = os.read(fd, 1)
    if data == b"\x1b":  # gather the rest of an escape sequence, if it arrives promptly
        while select.select([fd], [], [], 0.02)[0]:
            data += os.read(fd, 1)
            if data[-1:].isalpha() or data[-1:] == b"~":
                break
    return data


KEY_NAMES = {b"\x1b[A": "Up", b"\x1b[B": "Down", b"\x1b[C": "Right", b"\x1b[D": "Left",
             b"\r": "Enter(\\r)", b"\n": "Enter(\\n)", b"\x7f": "Backspace", b"\x1b": "Esc",
             b"\x03": "Ctrl-C(\\x03)", b"\x04": "Ctrl-D", b" ": "Space"}


def key_name(key: bytes) -> str:
    """
    Human-readable name for a key's bytes.
    Useful for logging input in TUIs and for learning what terminals actually send.

    Args:
        key: Bytes from read_key.

    Returns:
        A name like 'Up' or the decoded character.
    """
    if key in KEY_NAMES:
        return KEY_NAMES[key]
    text = key.decode(errors="replace")
    return text if text.isprintable() else repr(key)


def ask_yes_no(fd: int, prompt: str, timeout: float = 10.0, default: bool = False) -> bool:
    """
    Single-keypress y/n prompt: no Enter needed.
    Useful for confirmations in CLI scripts. Falls back to `default` on timeout.

    Args:
        fd: Terminal fd.
        prompt: Text to show.
        timeout: Seconds before taking the default.
        default: Answer on timeout or any other key.

    Returns:
        True for y/Y, False for n/N, else default.
    """
    print(f"{prompt} [{'Y/n' if default else 'y/N'}] ", end="", flush=True)
    with terminal_mode(fd, "cbreak"):
        key = read_key(fd, timeout)
    answer = {b"y": True, b"Y": True, b"n": False, b"N": False}.get(key or b"", default)
    print("yes" if answer else "no", "(timeout)" if key is None else "")
    return answer


def menu_loop(fd: int, options: List[str], idle_timeout: float = 15.0) -> Optional[str]:
    """
    Minimal arrow-key menu, curses-free: redraws one line in place with \\r.
    Useful for picking an environment, file, or report in an interactive script.

    Args:
        fd: Terminal fd.
        options: Choices to cycle through.
        idle_timeout: Quit (None) after this many idle seconds, so it never blocks forever.

    Returns:
        The chosen option, or None on q/Esc/timeout.
    """
    i = 0
    with terminal_mode(fd, "cbreak"):
        while True:
            line = "  ".join(f"[{o}]" if n == i else f" {o} " for n, o in enumerate(options))
            print(f"\r\x1b[2K{line}   (Left/Right, Enter, q)", end="", flush=True)  # \x1b[2K clears line
            key = read_key(fd, idle_timeout)
            if key in (None, b"q", b"\x1b"):
                print("\n(no choice)" if key else "\n(idle timeout)")
                return None
            if key in (b"\x1b[C", b"\x1b[B"):
                i = (i + 1) % len(options)
            elif key in (b"\x1b[D", b"\x1b[A"):
                i = (i - 1) % len(options)
            elif key in (b"\n", b"\r"):
                print()
                return options[i]


def raw_echo(fd: int, seconds: float = 8.0) -> List[str]:
    """
    Raw mode: print the name of every key, including Ctrl-C, until q or the time runs out.
    Useful for seeing what raw delivers that cbreak doesn't (signals, Enter as \\r, no OPOST).

    Args:
        fd: Terminal fd.
        seconds: Total run time.

    Returns:
        Names of the keys pressed.
    """
    seen: List[str] = []
    deadline = time.monotonic() + seconds
    with terminal_mode(fd, "raw"):
        while (left := deadline - time.monotonic()) > 0:
            key = read_key(fd, left)
            if key is None or key == b"q":
                break
            seen.append(key_name(key))
            sys.stdout.write(f"  got {seen[-1]}\r\n")  # OPOST off: \n alone wouldn't return the cursor
            sys.stdout.flush()
    return seen


def demo_on_pty() -> None:
    """Non-interactive part: apply each mode to a fresh pty and diff the flags (works with no tty stdin)."""
    import pty

    master, slave = pty.openpty()
    try:
        cooked = termios.tcgetattr(slave)
        print("cooked:", describe_mode(cooked))
        for name, setter in (("cbreak", tty.setcbreak), ("raw", tty.setraw)):
            termios.tcsetattr(slave, termios.TCSANOW, cooked)
            setter(slave, termios.TCSANOW)
            print(f"{name:>6} changes:", mode_diff(cooked, termios.tcgetattr(slave)))
        termios.tcsetattr(slave, termios.TCSANOW, cooked)
        with terminal_mode(slave, "raw"):
            pass
        # compare watched flags, not raw lists: on returning to ICANON, macOS sets PENDIN
        # ("reprint pending input") itself, so a byte-exact comparison reports a false mismatch.
        print("restored after terminal_mode():", describe_mode(termios.tcgetattr(slave)) == describe_mode(cooked))

        # same keystrokes, two modes: cooked waits for Enter; cbreak delivers immediately
        os.write(master, b"ab")
        print("cooked, 'ab' typed, no Enter -> readable:", bool(select.select([slave], [], [], 0.1)[0]))
        # TCSANOW, not the default TCSAFLUSH: FLUSH/DRAIN wait for pending output to be read,
        # and the echo of 'ab' sits unread on the master -> would block forever.
        tty.setcbreak(slave, termios.TCSANOW)
        os.write(master, b"c")
        print("cbreak, 'c' typed            -> read:", os.read(slave, 16))
    finally:
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    print("== flag changes, measured on a pty ==")
    demo_on_pty()

    if not sys.stdin.isatty():
        print("\nstdin is not a terminal: skipping the interactive demos. Run this file directly in a terminal to try them.")
        sys.exit(0)

    fd = sys.stdin.fileno()
    print("\n== interactive (each part times out on its own) ==")
    ask_yes_no(fd, "Single keypress, no Enter. Continue?", timeout=10, default=True)
    print("Pick one:")
    print("chose:", menu_loop(fd, ["dev", "staging", "prod"]))
    print("Raw mode for 8s: press keys (try Ctrl-C, Enter, arrows), q to stop")
    print("raw saw:", raw_echo(fd))
    print("terminal restored:", describe_mode(termios.tcgetattr(fd))["ICANON"])
