"""
Low-level terminal attributes: the API that `tty`, `getpass`, `curses`, and every TUI sit on.
Useful for suppressing echo (password prompts), reading single keys, discarding stale
typed-ahead input before a confirmation, and controlling exactly when a read returns.

Unix-only. Related katas: `module_tty.py` (cbreak/raw presets built from these calls),
`module_pty.py` (creating terminals), `module_getpass.py`, `module_curses.py`.

tcgetattr(fd) returns a 7-element list:
  [iflag, oflag, cflag, lflag, ispeed, ospeed, cc]
  iflag  input processing   (ICRNL: CR -> NL, IXON: Ctrl-S/Ctrl-Q flow control)
  oflag  output processing  (OPOST, ONLCR: NL -> CR NL)
  cflag  hardware/control   (CSIZE, PARENB; mostly matters for serial ports)
  lflag  "local" behavior   (ECHO, ICANON line editing, ISIG signal keys)
  cc     control characters (VINTR = Ctrl-C, VEOF = Ctrl-D, ...) plus VMIN/VTIME read timing

Gotchas:
  - Changes outlive your process. Always save with tcgetattr and restore in `finally`
    (a crashed program leaves the shell without echo; recover with `stty sane`).
  - tcsetattr's `when`: TCSANOW applies immediately; TCSADRAIN waits for pending OUTPUT to be
    transmitted; TCSAFLUSH waits likewise AND discards unread INPUT. On a pty, "transmitted"
    means read by the master side: with output (including ECHO of typed input) sitting unread
    there, DRAIN/FLUSH wait forever.
  - On macOS, returning to ICANON sets PENDIN itself; compare restored flags, not whole lists.
"""

import contextlib
import os
import select
import signal
import sys
import threading
import time
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Tuple

try:
    import pty
    import termios
except ImportError:  # Windows: no termios
    _MSG = "module_termios requires a Unix-like OS (Linux, macOS); termios is unavailable on this platform."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)


# Flag tables per field; names missing on a platform are skipped.
FLAG_TABLES: Dict[str, List[str]] = {
    "iflag": ["BRKINT", "ICRNL", "IGNCR", "INLCR", "ISTRIP", "IXON", "IXOFF", "IXANY", "IMAXBEL"],
    "oflag": ["OPOST", "ONLCR", "OCRNL"],
    "cflag": ["CREAD", "PARENB", "HUPCL", "CLOCAL"],
    "lflag": ["ECHO", "ECHOE", "ECHOK", "ECHONL", "ICANON", "ISIG", "IEXTEN", "NOFLSH", "TOSTOP", "PENDIN"],
}
CC_NAMES = ["VINTR", "VQUIT", "VERASE", "VKILL", "VEOF", "VSTART", "VSTOP", "VSUSP", "VMIN", "VTIME"]


@dataclass
class TermAttrs:
    """Named view of tcgetattr's 7-element list."""

    iflag: int
    oflag: int
    cflag: int
    lflag: int
    ispeed: int
    ospeed: int
    cc: List

    @classmethod
    def read(cls, fd: int) -> "TermAttrs":
        return cls(*termios.tcgetattr(fd))

    def to_list(self) -> List:
        return [self.iflag, self.oflag, self.cflag, self.lflag, self.ispeed, self.ospeed, list(self.cc)]


def set_flags(attrs: List[int]) -> Dict[str, List[str]]:
    """
    Decode which named flags are set in each field.
    Useful for inspecting a terminal's state, e.g. why a script's keystrokes aren't echoed.

    Args:
        attrs: A tcgetattr result.

    Returns:
        Field name -> list of set flag names.
    """
    fields = dict(zip(("iflag", "oflag", "cflag", "lflag"), attrs[:4]))
    return {f: [n for n in names if hasattr(termios, n) and fields[f] & getattr(termios, n)] for f, names in FLAG_TABLES.items()}


def control_chars(attrs: List) -> Dict[str, str]:
    """
    Show the control-character table (which key sends SIGINT, EOF, ...) and VMIN/VTIME.
    Useful for explaining "why does Ctrl-D end input" or remapping keys.

    Args:
        attrs: A tcgetattr result.

    Returns:
        Name -> readable value (^C style for keys, a number for VMIN/VTIME).
    """
    cc, out = attrs[6], {}
    for name in CC_NAMES:
        if not hasattr(termios, name):
            continue
        v = cc[getattr(termios, name)]
        n = v[0] if isinstance(v, bytes) else v
        if name in ("VMIN", "VTIME"):
            out[name] = str(n)
        elif n < 32 or n == 127:
            out[name] = f"^{chr(n ^ 64)}"  # caret notation: 3 -> ^C, 127 (DEL) -> ^?
        else:
            out[name] = chr(n)
    return out


def change_lflag(fd: int, on: int = 0, off: int = 0, when: int = termios.TCSANOW) -> List:
    """
    Turn local-mode flags on/off; returns the previous attributes for restoring.
    Useful building block: echo off, line editing off, signal keys off.

    Args:
        fd: Terminal fd.
        on: Bitmask of flags to set (e.g. termios.ECHONL).
        off: Bitmask of flags to clear (e.g. termios.ECHO | termios.ICANON).
        when: TCSANOW, TCSADRAIN, or TCSAFLUSH.

    Returns:
        The attributes as they were before the change.
    """
    old = termios.tcgetattr(fd)
    new = list(old)
    new[3] = (new[3] | on) & ~off
    termios.tcsetattr(fd, when, new)
    return old


@contextlib.contextmanager
def saved_attributes(fd: int) -> Iterator[List]:
    """
    Save terminal attributes and restore them on EVERY exit path.
    Exceptions and Ctrl-C unwind through `finally`; SIGTERM/SIGHUP are converted to SystemExit
    so they do too. Useful as the outer wrapper for any code that changes terminal modes.

    Args:
        fd: Terminal fd.

    Yields:
        The saved attribute list.
    """
    saved = termios.tcgetattr(fd)

    def to_exit(signum, frame):
        raise SystemExit(128 + signum)

    handled = [s for s in (signal.SIGTERM, signal.SIGHUP)]
    previous = {s: signal.signal(s, to_exit) for s in handled}
    try:
        yield saved
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, saved)
        for s, h in previous.items():
            signal.signal(s, h)


def read_secret(fd: int, prompt: str, timeout: float = 15.0) -> Optional[str]:
    """
    getpass in miniature: ECHO off, ICANON on, ECHONL on (so Enter still moves the cursor).
    Useful for showing why getpass exists: it is exactly this plus /dev/tty handling.

    Args:
        fd: Terminal fd (stdin).
        prompt: Prompt text.
        timeout: Seconds to wait for Enter.

    Returns:
        The typed line without the newline, or None on timeout.
    """
    print(prompt, end="", flush=True)
    with saved_attributes(fd):
        change_lflag(fd, on=termios.ECHONL, off=termios.ECHO)
        # In canonical mode, select reports readable only once a full line is available.
        if not select.select([fd], [], [], timeout)[0]:
            print("\n(timeout)")
            return None
        return os.read(fd, 1024).decode(errors="replace").rstrip("\r\n")


def read_with_vmin_vtime(fd: int, vmin: int, vtime_tenths: int, size: int = 64) -> Tuple[bytes, float]:
    """
    Non-canonical read where the terminal driver, not select, decides when read() returns.
      VMIN=0, VTIME>0 : return what's there, or b"" after VTIME tenths of a second (read timeout)
      VMIN>0, VTIME=0 : block until VMIN bytes (classic raw read; can wait forever)
      VMIN>0, VTIME>0 : inter-byte timer: after the first byte, return on VMIN bytes or a VTIME gap
      VMIN=0, VTIME=0 : poll, never block
    Useful for serial-port protocols and timed key reads without select.

    Args:
        fd: Terminal fd.
        vmin: Minimum bytes (0-255).
        vtime_tenths: Timer in deciseconds (0-255).
        size: Max bytes to read.

    Returns:
        (data, seconds taken).
    """
    with saved_attributes(fd):
        new = termios.tcgetattr(fd)
        new[3] &= ~(termios.ICANON | termios.ECHO)
        new[6] = list(new[6])
        new[6][termios.VMIN], new[6][termios.VTIME] = vmin, vtime_tenths
        termios.tcsetattr(fd, termios.TCSANOW, new)
        t0 = time.monotonic()
        data = os.read(fd, size)
        return data, time.monotonic() - t0


def discard_typeahead(fd: int) -> None:
    """
    Throw away keys typed before a prompt appeared (tcflush TCIFLUSH).
    Useful before destructive confirmations: a stray 'y' typed earlier must not answer them.

    Args:
        fd: Terminal fd.
    """
    termios.tcflush(fd, termios.TCIFLUSH)


def timed_drain(fd: int) -> float:
    """
    tcdrain: block until all output written to fd has been transmitted; returns seconds waited.
    Useful before closing a serial port or changing its speed, so the last bytes aren't cut off.

    Args:
        fd: Terminal fd with output pending.

    Returns:
        Seconds tcdrain blocked.
    """
    t0 = time.monotonic()
    termios.tcdrain(fd)
    return time.monotonic() - t0


def _drain_master_later(master: int, delay: float, limit: float = 2.0) -> threading.Thread:
    """Background reader so a pty's output can drain (prevents tcdrain/TCSADRAIN hangs in the demo)."""

    def run():
        time.sleep(delay)
        end = time.monotonic() + limit
        while time.monotonic() < end and select.select([master], [], [], 0.05)[0]:
            try:
                if not os.read(master, 4096):
                    break
            except OSError:
                break

    t = threading.Thread(target=run, daemon=True)
    t.start()
    return t


def demo_on_pty() -> None:
    """Every non-interactive behavior, measured on a fresh pty (works without a tty stdin)."""
    master, slave = pty.openpty()
    try:
        attrs = termios.tcgetattr(slave)
        named = TermAttrs.read(slave)
        print("speeds (ispeed, ospeed):", named.ispeed, named.ospeed, "| list round-trips:", named.to_list()[:6] == attrs[:6])
        for field, names in set_flags(attrs).items():
            print(f"  {field}: {', '.join(names)}")
        print("  cc:", control_chars(attrs))

        print("\n-- echo on vs off (what getpass toggles) --")
        os.write(master, b"visible\n")
        time.sleep(0.05)
        print("  ECHO on : master sees", os.read(master, 1024), "| slave reads", os.read(slave, 1024))
        with saved_attributes(slave):
            change_lflag(slave, off=termios.ECHO)
            os.write(master, b"secret\n")
            time.sleep(0.05)
            echoed = os.read(master, 1024) if select.select([master], [], [], 0.05)[0] else b""
            print("  ECHO off: master sees", echoed, "| slave reads", os.read(slave, 1024))

        print("\n-- VMIN / VTIME read timing --")
        with saved_attributes(slave):
            change_lflag(slave, off=termios.ECHO)  # typed bytes would otherwise echo, unread, onto the master
            data, secs = read_with_vmin_vtime(slave, vmin=0, vtime_tenths=3)
            print(f"  VMIN=0 VTIME=3, no input   -> {data!r} after {secs:.2f}s (a read timeout)")
            os.write(master, b"abc")
            data, secs = read_with_vmin_vtime(slave, vmin=3, vtime_tenths=0)
            print(f"  VMIN=3 VTIME=0, 'abc' sent -> {data!r} after {secs:.2f}s")
            os.write(master, b"x")
            data, secs = read_with_vmin_vtime(slave, vmin=5, vtime_tenths=4)
            print(f"  VMIN=5 VTIME=4, one byte   -> {data!r} after {secs:.2f}s (inter-byte gap ended it)")

        print("\n-- tcflush: discard typeahead --")
        with saved_attributes(slave):
            change_lflag(slave, off=termios.ECHO)  # no echo -> no pending output to block on
            os.write(master, b"y\n")  # a stray answer typed too early
            time.sleep(0.05)
            discard_typeahead(slave)
            print("  after TCIFLUSH, input waiting:", bool(select.select([slave], [], [], 0.1)[0]))

        print("\n-- TCSANOW vs TCSAFLUSH: what happens to unread input --")
        with saved_attributes(slave):
            change_lflag(slave, off=termios.ECHO)
            for when, label in ((termios.TCSANOW, "TCSANOW"), (termios.TCSAFLUSH, "TCSAFLUSH")):
                os.write(master, b"pending\n")
                time.sleep(0.05)
                termios.tcsetattr(slave, when, termios.tcgetattr(slave))
                kept = select.select([slave], [], [], 0.1)[0]
                print(f"  {label:<9} -> unread input {'kept' if kept else 'discarded'}")
                if kept:
                    os.read(slave, 1024)

        print("\n-- tcdrain: wait for output to be consumed --")
        with saved_attributes(slave):
            change_lflag(slave, off=termios.ECHO)
            os.write(slave, b"z" * 100)  # keep it small: pty output buffers are ~1 KB on some platforms
            reader = _drain_master_later(master, delay=0.3)
            print(f"  tcdrain returned after {timed_drain(slave):.2f}s, once the master read the output 0.3s later")
            reader.join()

        restored = set_flags(termios.tcgetattr(slave))
        restored["lflag"] = [f for f in restored["lflag"] if f != "PENDIN"]
        original = set_flags(attrs)
        original["lflag"] = [f for f in original["lflag"] if f != "PENDIN"]
        print("\nall changes restored:", restored == original)
    finally:
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    print("== termios on a pty ==")
    demo_on_pty()

    if not sys.stdin.isatty():
        print("\nstdin is not a terminal: skipping the interactive demos. Run this file directly in a terminal to try them.")
        sys.exit(0)

    fd = sys.stdin.fileno()
    print("\n== interactive (each part times out) ==")
    print("your terminal's lflag:", ", ".join(set_flags(termios.tcgetattr(fd))["lflag"]))
    secret = read_secret(fd, "Type a fake password (not echoed), then Enter: ")
    if secret is not None:
        print(f"read {len(secret)} characters without echoing them")
    print("Press any key within 5 seconds (no Enter needed)...", flush=True)
    discard_typeahead(fd)
    key, secs = read_with_vmin_vtime(fd, vmin=0, vtime_tenths=50)
    print(f"got {key!r} after {secs:.1f}s" if key else "no key: VTIME timed out")
    print("terminal restored:", "ECHO" in set_flags(termios.tcgetattr(fd))["lflag"])
