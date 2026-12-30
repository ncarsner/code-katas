"""
File-descriptor control: advisory file locks, descriptor flags, and ioctl device queries.
Useful for single-instance guards on cron jobs and ETL runs, coordinating unrelated processes
that share a file, non-blocking pipes, and asking a device or tty for its state.

Unix-only. Related katas: `module_struct.py` (packing ioctl arguments), `module_pty.py`
(TIOCSWINSZ window-size ioctl), `module_multiprocessing.py` (in-process locks).

Two lock families, and they do not see each other:
  flock()       whole-file lock, owned by the OPEN FILE DESCRIPTION (each open() is separate,
                even in one process); released when every fd sharing it is closed
  lockf()/F_SETLK  POSIX byte-range lock, owned by the PROCESS: a process never conflicts
                with itself, and closing ANY fd to the file drops ALL its locks on it

Both are ADVISORY: they only stop processes that also ask for the lock. A plain write() still
succeeds. Linux's old mandatory locking was removed in kernel 5.15; macOS never had it.
Locks on network filesystems (NFS, SMB) vary by server; keep lock files on local disk.
"""

import contextlib
import os
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterator, Optional, Tuple

try:
    import fcntl
    import termios
except ImportError:  # Windows: no fcntl
    _MSG = "module_fcntl requires a Unix-like OS (Linux, macOS); fcntl is unavailable on this platform."
    if __name__ == "__main__":
        sys.exit(_MSG)
    raise ImportError(_MSG)


class AlreadyLocked(RuntimeError):
    """Another holder has the lock."""


def try_flock(fd: int, exclusive: bool = True) -> bool:
    """
    Attempt a non-blocking flock; never waits.
    Useful as the primitive for "skip this run if another is in progress".

    Args:
        fd: Open file descriptor.
        exclusive: LOCK_EX (one holder) if True, else LOCK_SH (many readers).

    Returns:
        True if acquired, False if someone else holds a conflicting lock.
    """
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


@contextlib.contextmanager
def file_lock(path: Path, exclusive: bool = True, timeout: float = 0.0, poll: float = 0.05) -> Iterator[int]:
    """
    flock-based lock with a bounded wait: LOCK_NB plus polling, so it can never block forever.
    Useful for serializing writers to a shared CSV/SQLite/export file across unrelated processes.

    Args:
        path: Lock file (created if missing).
        exclusive: Exclusive (writer) or shared (reader) lock.
        timeout: Seconds to keep retrying; 0 = try once.
        poll: Seconds between attempts.

    Yields:
        The locked fd.

    Raises:
        AlreadyLocked: Not acquired within timeout.
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.monotonic() + timeout
        while not try_flock(fd, exclusive):
            if time.monotonic() >= deadline:
                raise AlreadyLocked(f"{path} is locked by another holder")
            time.sleep(poll)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


@contextlib.contextmanager
def single_instance(path: Path) -> Iterator[None]:
    """
    Guard a job so only one copy runs at a time; records the holder's PID in the lock file.
    Useful for cron/scheduled jobs that may overrun into the next start. The lock vanishes
    with the process (even on kill -9), so there are no stale-PID-file cleanups.

    Args:
        path: Lock file path.

    Raises:
        AlreadyLocked: Another instance is running (message includes its PID).
    """
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if not try_flock(fd):
            holder = os.pread(fd, 32, 0).decode().strip() or "?"
            raise AlreadyLocked(f"already running (pid {holder})")
        os.ftruncate(fd, 0)
        os.pwrite(fd, f"{os.getpid()}\n".encode(), 0)
        yield
    finally:
        os.close(fd)  # closing releases the flock


def lock_range(fd: int, start: int, length: int, exclusive: bool = True) -> bool:
    """
    Non-blocking POSIX byte-range lock (lockf); other ranges of the same file stay available.
    Useful when processes update different fixed-size records of one file.

    Args:
        fd: Open fd (must be writable for an exclusive lock).
        start: First byte offset.
        length: Number of bytes (0 = to end of file and beyond).
        exclusive: Write lock if True, read lock if False.

    Returns:
        True if acquired, False if another PROCESS holds a conflicting range.
    """
    try:
        fcntl.lockf(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB, length, start, os.SEEK_SET)
        return True
    except (BlockingIOError, PermissionError):  # EAGAIN or EACCES, platform-dependent
        return False


def set_nonblocking(fd: int, enabled: bool = True) -> bool:
    """
    Toggle O_NONBLOCK with F_GETFL/F_SETFL (os.set_blocking is the modern shortcut).
    Useful for draining pipes or sockets without hanging when no data is ready.

    Args:
        fd: File descriptor.
        enabled: True for non-blocking.

    Returns:
        The previous non-blocking state.
    """
    flags = fcntl.fcntl(fd, fcntl.F_GETFL)
    fcntl.fcntl(fd, fcntl.F_SETFL, (flags | os.O_NONBLOCK) if enabled else (flags & ~os.O_NONBLOCK))
    return bool(flags & os.O_NONBLOCK)


def close_on_exec(fd: int, enabled: Optional[bool] = None) -> bool:
    """
    Read (and optionally set) FD_CLOEXEC via F_GETFD/F_SETFD.
    Useful for deciding which fds a child process inherits. Python opens fds with CLOEXEC set
    by default (PEP 446); os.set_inheritable is the high-level equivalent.

    Args:
        fd: File descriptor.
        enabled: New state, or None to only read it.

    Returns:
        The close-on-exec state after any change.
    """
    flags = fcntl.fcntl(fd, fcntl.F_GETFD)
    if enabled is not None:
        flags = (flags | fcntl.FD_CLOEXEC) if enabled else (flags & ~fcntl.FD_CLOEXEC)
        fcntl.fcntl(fd, fcntl.F_SETFD, flags)
    return bool(fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC)


def bytes_available(fd: int) -> int:
    """
    ioctl FIONREAD: how many bytes can be read right now without blocking.
    Useful for sizing reads from pipes, sockets, and terminals.

    Args:
        fd: Pipe, socket, or tty fd.

    Returns:
        Byte count.
    """
    return struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, struct.pack("i", 0)))[0]


def terminal_size(fd: int) -> Tuple[int, int]:
    """
    ioctl TIOCGWINSZ with a struct-packed buffer: what os.get_terminal_size does underneath.
    Useful as the general pattern: pack an input struct, ioctl, unpack the result.

    Args:
        fd: Terminal fd.

    Returns:
        (rows, cols).
    """
    rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, struct.pack("HHHH", 0, 0, 0, 0)))
    return rows, cols


def run_child(code: str, *args: str, timeout: float = 10.0) -> str:
    """
    Run a short Python snippet in a separate process (locks are only interesting across processes).

    Args:
        code: Python source; receives args via sys.argv[1:].
        args: Arguments.
        timeout: Seconds before the child is killed.

    Returns:
        The child's stripped stdout+stderr.
    """
    prelude = f"import sys; sys.path.insert(0, {str(Path(__file__).parent)!r})\n"
    cp = subprocess.run([sys.executable, "-c", prelude + code, *args], capture_output=True, text=True, timeout=timeout)
    return (cp.stdout + cp.stderr).strip()


CHILD_FLOCK = "from module_fcntl import file_lock, AlreadyLocked\n" \
    "from pathlib import Path\n" \
    "try:\n" \
    "    with file_lock(Path(sys.argv[1]), exclusive=sys.argv[2] == 'ex', timeout=float(sys.argv[3])): print('acquired')\n" \
    "except AlreadyLocked as e: print('blocked:', e.__class__.__name__)\n"

CHILD_INSTANCE = "from module_fcntl import single_instance, AlreadyLocked\n" \
    "from pathlib import Path\n" \
    "try:\n" \
    "    with single_instance(Path(sys.argv[1])): print('running')\n" \
    "except AlreadyLocked as e: print('refused:', e)\n"

CHILD_RANGE = "import os\nfrom module_fcntl import lock_range\n" \
    "fd = os.open(sys.argv[1], os.O_RDWR)\n" \
    "print('bytes', sys.argv[2], '+', sys.argv[3], '->', 'acquired' if lock_range(fd, int(sys.argv[2]), int(sys.argv[3])) else 'blocked')\n"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        lock = Path(tmp) / "export.lock"

        print("== flock across processes ==")
        with file_lock(lock):
            print("parent holds LOCK_EX")
            print("  child, try once        :", run_child(CHILD_FLOCK, str(lock), "ex", "0"))
            print("  child, wait up to 0.3s :", run_child(CHILD_FLOCK, str(lock), "ex", "0.3"))
        print("  child after release    :", run_child(CHILD_FLOCK, str(lock), "ex", "0"))

        print("\n== shared vs exclusive (flock is per open(), even in one process) ==")
        a, b, c = (os.open(lock, os.O_RDWR) for _ in range(3))
        try:
            print(f"  LOCK_SH #1: {try_flock(a, exclusive=False)}  LOCK_SH #2: {try_flock(b, exclusive=False)}"
                  f"  LOCK_EX #3: {try_flock(c)}  <- readers share; a writer must wait")
        finally:
            for fd in (a, b, c):
                os.close(fd)

        print("\n== single-instance guard ==")
        guard = Path(tmp) / "nightly_etl.pid"
        with single_instance(guard):
            print(f"  this process (pid {os.getpid()}) is the running instance")
            print("  second launch          :", run_child(CHILD_INSTANCE, str(guard)))
        print("  launch after exit      :", run_child(CHILD_INSTANCE, str(guard)))

        print("\n== lockf byte ranges (per process) ==")
        records = Path(tmp) / "records.dat"
        records.write_bytes(b"\0" * 40)  # four 10-byte records
        fd = os.open(records, os.O_RDWR)
        try:
            print("  parent locks bytes 0-9 :", lock_range(fd, 0, 10))
            print("  parent re-locks 0-9    :", lock_range(fd, 0, 10), "<- a process never conflicts with itself")
            print("  child                  :", run_child(CHILD_RANGE, str(records), "0", "10"))
            print("  child                  :", run_child(CHILD_RANGE, str(records), "10", "10"))
            os.close(os.open(records, os.O_RDONLY))  # open + close a second, unrelated fd...
            print("  after closing another fd:", run_child(CHILD_RANGE, str(records), "0", "10"), "<- ...dropped the parent's lock")
        finally:
            os.close(fd)

        print("\n== advisory only ==")
        with file_lock(lock):
            n = run_child("open(sys.argv[1], 'a').write('ignored the lock\\n'); print('write succeeded')", str(lock))
            print("  non-cooperating child  :", n)

        print("\n== descriptor flags ==")
        r, w = os.pipe()
        try:
            print("  pipe close-on-exec by default:", close_on_exec(r), "(PEP 446)")
            print("  after clearing          :", close_on_exec(r, False), "| os.get_inheritable:", os.get_inheritable(r))
            was = set_nonblocking(r)
            try:
                os.read(r, 10)
            except BlockingIOError:
                print(f"  O_NONBLOCK on (was {was}): read of empty pipe raises BlockingIOError instead of hanging")

            print("\n== ioctl ==")
            os.write(w, b"twelve bytes")
            print("  FIONREAD on pipe        :", bytes_available(r), "bytes ready")
        finally:
            os.close(r)
            os.close(w)

        try:
            import pty

            m, s = pty.openpty()
            try:
                fcntl.ioctl(s, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 132, 0, 0))
                print("  TIOCGWINSZ on a pty     :", terminal_size(s), "(rows, cols)")
            finally:
                os.close(m)
                os.close(s)
        except OSError as e:
            print("  pty ioctl unavailable:", e)

    # vs multiprocessing.Lock: that lock lives in memory shared by a parent and the children it
    # starts; flock/lockf coordinate UNRELATED processes (two cron jobs, two terminals) through the filesystem.
