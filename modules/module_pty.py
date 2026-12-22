"""
Pseudo-terminals: make a child process believe it is talking to a real terminal.
Useful for automating CLI tools that refuse to run, or behave differently, when piped:
prompts that need a tty, colored or line-buffered output, `getpass` reading /dev/tty.

Unix-only. Related katas: `module_tty.py` (changing a terminal's mode, e.g. raw/cbreak),
`module_subprocess.py` (pipes), `module_select.py` (the readiness loop used below).
`termios` is the low-level API both `pty` and `tty` sit on.

Gotcha: a pty is ONE bidirectional channel. Write input without also draining output and
both sides block on full buffers (deadlock). Always pump reads and writes together.
"""

import os
import select
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Callable, List, Optional, Tuple

try:
    import fcntl
    import pty
    import struct
    import termios
except ImportError:  # Windows: no termios, so no pty
    _MSG = "module_pty requires a Unix-like OS (Linux, macOS); pty is unavailable on this platform."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)


@dataclass
class PtyResult:
    returncode: Optional[int]  # None if killed on timeout before exit status known
    output: bytes
    timed_out: bool


def open_pty_pair(rows: int = 24, cols: int = 80) -> Tuple[int, int]:
    """
    Open a master/slave pseudo-terminal pair and set its window size.
    Useful as the plumbing for any terminal emulation: the child gets the slave, you hold the master.

    Args:
        rows: Terminal height reported to the child (os.get_terminal_size).
        cols: Terminal width reported to the child.

    Returns:
        (master_fd, slave_fd). Caller closes both.
    """
    master, slave = pty.openpty()
    set_window_size(slave, rows, cols)
    return master, slave


def set_window_size(fd: int, rows: int, cols: int) -> None:
    """
    Set the rows/cols a terminal reports (TIOCSWINSZ ioctl).
    Useful so full-width tools (tables, progress bars) format to a known width.

    Args:
        fd: Either end of a pty pair.
        rows: Height in character cells.
        cols: Width in character cells.
    """
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def describe_fds(fds: List[int]) -> List[str]:
    """
    Report which descriptors are terminals.
    Useful when debugging "works in my shell, breaks in cron/CI": that's usually isatty().

    Args:
        fds: File descriptors to check.

    Returns:
        One "fd N: tty <name>" or "fd N: not a tty" line per descriptor.
    """
    lines = []
    for fd in fds:
        if not os.isatty(fd):
            lines.append(f"fd {fd}: not a tty")
            continue
        try:
            lines.append(f"fd {fd}: tty {os.ttyname(fd)}")
        except OSError:  # macOS: the master side is a tty with no /dev name
            lines.append(f"fd {fd}: tty (no device name: pty master)")
    return lines


def _pump(
    master: int,
    input_data: bytes,
    deadline: float,
    child_done: Callable[[], bool],
    wait_for: Optional[bytes] = None,
) -> Tuple[bytes, bool]:
    """
    Read and write the master fd together until EOF, child exit, or deadline.
    Non-blocking + select: never blocks on a full buffer in either direction.

    Args:
        master: Master side of the pty.
        input_data: Bytes to type into the child.
        deadline: time.monotonic() value to give up at.
        child_done: Returns True once the child has exited.
        wait_for: Hold input until this prompt appears in the output (expect-style).

    Returns:
        (output, timed_out).
    """
    os.set_blocking(master, False)
    out, pending = bytearray(), input_data
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return bytes(out), True
        ready_to_send = pending and (wait_for is None or wait_for in out)
        r, w, _ = select.select([master], [master] if ready_to_send else [], [], min(remaining, 0.05))
        if r:
            try:
                chunk = os.read(master, 4096)
            except BlockingIOError:
                chunk = None
            except OSError:  # Linux: EIO once the slave side is fully closed
                chunk = b""
            if chunk == b"":  # macOS/BSD signal EOF this way
                return bytes(out), False
            if chunk:
                out += chunk
        if w:
            try:
                pending = pending[os.write(master, pending[:1024]) :]
            except BlockingIOError:
                pass
        if not r and child_done():  # exited and nothing left to read
            return bytes(out), False


def run_in_pty(argv: List[str], input_data: bytes = b"", timeout: float = 5.0, wait_for: Optional[bytes] = None) -> PtyResult:
    """
    Run a command with stdin/stdout/stderr on a pty (via subprocess), with a timeout.
    Useful for automating tools that check isatty() before prompting or coloring output.
    Note: the child gets tty fds but no CONTROLLING terminal; use fork_in_pty for /dev/tty.

    Args:
        argv: Command and arguments.
        input_data: Keystrokes to send ("\\n" = Enter).
        timeout: Seconds before the child is killed.
        wait_for: Send input only after this prompt appears.

    Returns:
        PtyResult with exit code, combined output (stdout+stderr, \\r\\n line endings), timeout flag.
    """
    master, slave = open_pty_pair()
    proc = None
    try:
        proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        os.close(slave)  # parent must drop its copy, or EOF never arrives
        slave = -1
        out, timed_out = _pump(master, input_data, time.monotonic() + timeout, lambda: proc.poll() is not None, wait_for)
        if timed_out:
            os.killpg(proc.pid, signal.SIGKILL)  # own session -> kill the whole group
        return PtyResult(proc.wait(timeout=2), out, timed_out)
    finally:
        if proc and proc.poll() is None:
            proc.kill()
            proc.wait()
        if slave != -1:
            os.close(slave)
        os.close(master)


def run_with_pipes(argv: List[str], input_data: bytes = b"", timeout: float = 5.0) -> PtyResult:
    """
    Same command through ordinary pipes, for side-by-side comparison with run_in_pty.
    Useful to see exactly what a tool does differently in scripts and CI.

    Args:
        argv: Command and arguments.
        input_data: Bytes for stdin.
        timeout: Seconds before giving up.

    Returns:
        PtyResult with combined output.
    """
    try:
        cp = subprocess.run(argv, input=input_data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
        return PtyResult(cp.returncode, cp.stdout, False)
    except subprocess.TimeoutExpired as e:
        return PtyResult(None, e.stdout or b"", True)


def fork_in_pty(argv: List[str], input_data: bytes = b"", timeout: float = 5.0, wait_for: Optional[bytes] = None) -> PtyResult:
    """
    pty.fork + exec: the child gets the pty as its CONTROLLING terminal.
    Useful for programs that open /dev/tty directly (getpass, ssh, sudo prompts).

    Args:
        argv: Command and arguments.
        input_data: Keystrokes to send.
        timeout: Seconds before the child is killed.
        wait_for: Send input only after this prompt appears.

    Returns:
        PtyResult; child is always reaped and the master closed.
    """
    pid, master = pty.fork()
    if pid == pty.CHILD:
        try:
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)  # exec failed: never fall back into the parent's code

    status: List[int] = []

    def done() -> bool:
        if not status:
            wpid, st = os.waitpid(pid, os.WNOHANG)
            if wpid:
                status.append(st)
        return bool(status)

    try:
        out, timed_out = _pump(master, input_data, time.monotonic() + timeout, done, wait_for)
        grace = time.monotonic() + 1.0  # EOF can arrive just before the exit status
        while not timed_out and not done() and time.monotonic() < grace:
            time.sleep(0.01)
        if not done():
            os.kill(pid, signal.SIGKILL)
            status.append(os.waitpid(pid, 0)[1])
        return PtyResult(os.waitstatus_to_exitcode(status[0]), out, timed_out)
    finally:
        if not done():
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            status.append(os.waitpid(pid, 0)[1])
        os.close(master)


def spawn_and_capture(argv: List[str], timeout: float = 5.0) -> Tuple[int, bytes]:
    """
    pty.spawn: the stdlib's built-in "run this under a pty, wire it to MY terminal" helper.
    Useful for wrapping an interactive program (e.g. a `script`-style session recorder).
    Gotcha: spawn has no timeout and echoes child output to your stdout; SIGALRM is a backstop here.

    Args:
        argv: Command and arguments.
        timeout: Seconds before SIGALRM aborts the copy loop.

    Returns:
        (exit code, captured output).
    """
    captured = bytearray()

    def master_read(fd: int) -> bytes:
        data = os.read(fd, 1024)
        captured.extend(data)
        return data  # returned bytes are copied to stdout; b"" means EOF

    def on_alarm(signum, frame):
        raise TimeoutError(f"pty.spawn exceeded {timeout}s")

    sys.stdout.flush()  # spawn writes straight to fd 1; flush Python's buffer first or output interleaves
    old = signal.signal(signal.SIGALRM, on_alarm)
    signal.setitimer(signal.ITIMER_REAL, timeout)
    try:
        status = pty.spawn(argv, master_read, stdin_read=lambda fd: b"")  # ignore our stdin
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)
    return os.waitstatus_to_exitcode(status), bytes(captured)


# Child that reports how it sees its environment: isatty, buffering, size, color choice.
PROBE = (
    "import os, sys\n"
    "print('isatty  stdin/stdout:', sys.stdin.isatty(), sys.stdout.isatty())\n"
    "print('line_buffering:', sys.stdout.line_buffering)\n"
    "try: print('terminal size:', tuple(os.get_terminal_size()))\n"
    "except OSError: print('terminal size: n/a')\n"
    "print('\\033[32mcolor\\033[0m' if sys.stdout.isatty() else 'plain (no color)')\n"
)

# Child that refuses to run without a terminal, like many installers and REPLs.
NEEDS_TTY = (
    "import sys\n"
    "if not sys.stdin.isatty(): sys.exit('refusing: stdin is not a terminal')\n"
    "name = input('name? ')\n"
    "print('hello,', name)\n"
)

# Child using getpass: prefers /dev/tty (the controlling terminal), falls back to a tty stdin.
GETPASS = "import getpass; pw = getpass.getpass('password: '); print('got', len(pw), 'chars')"

# Child that checks for a controlling terminal, as ssh/sudo do when they open /dev/tty.
CTTY_PROBE = (
    "import os\n"
    "try:\n"
    "    os.close(os.open('/dev/tty', os.O_RDWR)); print('/dev/tty: available')\n"
    "except OSError as e:\n"
    "    print('/dev/tty:', e.strerror)\n"
)

# Child that counts lines until EOF (Ctrl-D).
COUNT_LINES = "import sys; print('lines read:', sum(1 for _ in sys.stdin))"


if __name__ == "__main__":
    py = sys.executable

    print("== openpty: master/slave pair ==")
    m, s = open_pty_pair(rows=30, cols=100)
    try:
        print("\n".join(describe_fds([m, s])))
        os.write(m, b"typed into master\n")  # line discipline delivers it to the slave
        print("slave reads:", os.read(s, 1024))
    finally:
        os.close(m)
        os.close(s)

    print("\n== same probe: pipes vs pty ==")
    print("[pipes]\n" + run_with_pipes([py, "-c", PROBE]).output.decode())
    res = run_in_pty([py, "-c", PROBE])
    print("[pty]\n" + res.output.decode().replace("\r\n", "\n"))
    print("raw pty bytes end with:", res.output[-20:], "<- \\r\\n (ONLCR) and ANSI color codes")

    print("\n== program that demands a terminal ==")
    print("[pipes]", run_with_pipes([py, "-c", NEEDS_TTY], b"Ada\n").output.decode().strip())
    res = run_in_pty([py, "-c", NEEDS_TTY], b"Ada\n", wait_for=b"name? ")
    print("[pty]  ", res.output.decode().replace("\r\n", " | "), f"(exit {res.returncode})")
    print("        'Ada' appears twice: the terminal ECHOES typed input back")

    print("\n== big input without deadlock ==")
    # 200 KB in, ~200 KB of echo out: writing it all before reading would fill both buffers and hang.
    # Lines stay short: canonical mode caps one line at MAX_CANON (1024 bytes on macOS).
    big = b"".join(f"row {i:05d} {'x' * 30}\n".encode() for i in range(5000)) + b"\x04"  # \x04 = Ctrl-D = EOF
    res = run_in_pty([py, "-c", COUNT_LINES], big, timeout=10)
    print(f"sent {len(big):,} bytes; got {len(res.output):,} back; {res.output[res.output.rfind(b'lines read'):].decode().strip()}; timed_out={res.timed_out}")

    print("\n== timeout: child that never exits ==")
    res = run_in_pty([py, "-c", "import time; time.sleep(60)"], timeout=0.5)
    print(f"timed_out={res.timed_out}, returncode={res.returncode} (killed + reaped)")

    print("\n== controlling terminal: pty.fork vs subprocess on a pty ==")
    print("[subprocess + pty]", run_in_pty([py, "-c", CTTY_PROBE]).output.decode().strip())
    print("[pty.fork]        ", fork_in_pty([py, "-c", CTTY_PROBE]).output.decode().strip())
    print("(without start_new_session, a subprocess child's /dev/tty is YOUR terminal: prompts leak to the user)")
    res = fork_in_pty([py, "-c", GETPASS], b"hunter2\n", wait_for=b"password: ")
    print("[pty.fork getpass]", res.output.decode().replace("\r\n", " | "), f"(exit {res.returncode}; password not echoed)")

    print("\n== pty.spawn ==")
    try:
        code, captured = spawn_and_capture([py, "-c", "print('hello from spawn')"])
        print(f"exit {code}; captured {captured!r}")
    except (TimeoutError, OSError) as e:
        print("spawn failed:", e)
