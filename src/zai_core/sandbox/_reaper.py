"""Owner of a pasta-wrapped jail's processes: none of them outlives it.

``python -I -S _reaper.py <supervisor pid> <command> [args...]``

pasta wraps bwrap, and nothing ties their lifetimes to each other or to the
supervisor: the parent-death signal does not survive pasta (its AppArmor profile
blocks it on Ubuntu). This process is a child subreaper, so whatever is orphaned
below it stays its descendant. It kills all of them when the command ends (pasta
dying alone), when the supervisor is gone (SIGKILL included), or when it is
signalled itself: a SIGTERM to the process group ends pasta, but not the author,
who is in a session of its own.

Standalone: standard library only, run by path without ``site``.
"""

import ctypes
import os
import signal
import subprocess
import sys
import time

_PR_SET_CHILD_SUBREAPER = 36
_INTERVAL_S = 0.05
_ENDING_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGQUIT, signal.SIGTERM)


def _processes() -> dict[int, tuple[int, bytes]]:
    """(parent, state) of every process, read from /proc."""
    found = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as handle:
                fields = handle.read().rpartition(b")")[2].split()
        except OSError:
            continue
        found[int(entry)] = (int(fields[1]), fields[0])
    return found


def _descendants() -> list[int]:
    """Live processes below this one."""
    processes = _processes()
    family = {os.getpid()}
    grew = True
    while grew:
        grew = False
        for pid, (parent, _state) in processes.items():
            if pid not in family and parent in family:
                family.add(pid)
                grew = True
    family.discard(os.getpid())
    return [pid for pid in family if processes[pid][1] not in (b"Z", b"X")]


def _signal(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def _kill_all() -> None:
    # Stop first, so nothing forks behind the walk; repeat until none is left.
    deadline = time.monotonic() + 5
    while (alive := _descendants()) and time.monotonic() < deadline:
        for pid in alive:
            _signal(pid, signal.SIGSTOP)
        for pid in _descendants():
            _signal(pid, signal.SIGKILL)
        time.sleep(0.01)


def main(argv: list[str]) -> int:
    supervisor, command = int(argv[1]), argv[2:]
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.prctl(_PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
        print("zai-core: cannot become a subreaper", file=sys.stderr)
        return 1
    # The environment exactly as given: Python may add locale variables.
    with open("/proc/self/environ", "rb") as handle:
        env = dict(
            item.split(b"=", 1) for item in handle.read().split(b"\0") if b"=" in item
        )
    received: list[int] = []
    for signum in _ENDING_SIGNALS:
        # One the caller ignores stays ignored, for the jail as well.
        if signal.getsignal(signum) is not signal.SIG_IGN:
            signal.signal(signum, lambda number, _frame: received.append(number))
    if os.getppid() != supervisor:
        return 1
    child = subprocess.Popen(command, env=env)
    code = None
    while code is None and not received and os.getppid() == supervisor:
        time.sleep(_INTERVAL_S)
        code = child.poll()
    _kill_all()
    if received:
        code = -received[0]
    if code is None:
        return 1
    if code < 0:
        if -code not in (signal.SIGKILL, signal.SIGSTOP):
            signal.signal(-code, signal.SIG_DFL)
        os.kill(os.getpid(), -code)
    return code


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
