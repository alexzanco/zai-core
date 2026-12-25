"""Total time limits for one HTTP fetch and for one browser run.

httpx and Playwright limit single operations: each read, each navigation. A
server that sends a byte now and then, or a page that never leaves its main
thread, stays inside every one of them for ever. Both guards here act from a
timer: the first shuts the fetch's sockets down, the second kills the browser.
"""

from __future__ import annotations

import contextlib
import os
import signal
import socket
import threading
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from zai_core.errors import ResourceLimitError

_KILL_EVERY_S = 0.2
# The deadline of the fetch running in this context; the public-only transport
# reads it when it connects, so its constructor stays without arguments.
_CURRENT: ContextVar[Deadline | None] = ContextVar("zai_core_deadline", default=None)


def current_deadline() -> Deadline | None:
    return _CURRENT.get()


def deadline_error(url: str, seconds: float) -> ResourceLimitError:
    return ResourceLimitError(
        "fetch-deadline-exceeded",
        f"Fetch for {url} did not finish within {seconds:g} seconds.",
        {"url": url, "deadline_seconds": seconds},
    )


class Deadline:
    """A monotonic deadline that shuts down the sockets opened under it.

    Use as a context manager around the whole fetch. A shut socket can read as
    the proper end of a body that has no declared length, so the caller must
    check `expired` before it keeps anything it read.
    """

    def __init__(self, seconds: float) -> None:
        if not seconds > 0:
            raise ValueError("a total timeout must be positive")
        self.seconds = seconds
        self.connected = False
        self._ends = time.monotonic() + seconds
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._timer = threading.Timer(seconds, self._shut)
        self._timer.daemon = True

    def __enter__(self) -> Deadline:
        self._token = _CURRENT.set(self)
        self._timer.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._timer.cancel()
        _CURRENT.reset(self._token)
        with self._lock:
            for duplicate in self._sockets:
                duplicate.close()
            self._sockets.clear()

    def remaining(self) -> float:
        return self._ends - time.monotonic()

    @property
    def expired(self) -> bool:
        return self.remaining() <= 0

    def adopt(self, sock: Any) -> None:
        """Shut `sock` down when the time is up.

        A duplicate is kept: wrapping a socket in TLS detaches the original,
        while shutting down any duplicate still ends the connection.
        """
        duplicate = socket.fromfd(sock.fileno(), sock.family, sock.type)
        with self._lock:
            self.connected = True
            self._sockets.append(duplicate)
        if self.expired:
            self._shut()

    def bounded(self, function: Callable[[], Any]) -> Any:
        """Run a call that cannot be interrupted, such as a name lookup.

        Raises `TimeoutError` at the deadline and leaves the call to end on its
        own thread.
        """
        outcome: list[tuple[bool, Any]] = []

        def run() -> None:
            try:
                outcome.append((True, function()))
            except BaseException as exc:  # noqa: BLE001 - re-raised below
                outcome.append((False, exc))

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(max(self.remaining(), 0))
        if not outcome:
            raise TimeoutError("the fetch deadline passed")
        succeeded, value = outcome[0]
        if not succeeded:
            raise value
        return value

    def _shut(self) -> None:
        with self._lock:
            for duplicate in self._sockets:
                with contextlib.suppress(OSError):
                    duplicate.shutdown(socket.SHUT_RDWR)


class BrowserWatchdog:
    """Kill one browser and its child processes when time or a budget runs out.

    The browser is found by the address of its private proxy, which is on its
    command line, among the descendants of this process only.
    """

    def __init__(self, url: str, proxy_port: int, seconds: float) -> None:
        if not seconds > 0:
            raise ValueError("a total timeout must be positive")
        self._url = url
        self._marker = f"--proxy-server=http://127.0.0.1:{proxy_port}".encode()
        self._seconds = seconds
        self._failure: ResourceLimitError | None = None
        self._wake = threading.Event()
        self._done = False
        self._thread = threading.Thread(
            target=self._watch, name="zai-core-browser-watchdog", daemon=True
        )
        self._thread.start()

    @property
    def failure(self) -> ResourceLimitError | None:
        return self._failure

    def trip(self, failure: ResourceLimitError) -> None:
        """Record why the run failed and kill the browser now."""
        if self._failure is None:
            self._failure = failure
        self._wake.set()

    def stop(self) -> None:
        self._done = True
        self._wake.set()
        self._thread.join(timeout=5)

    def _watch(self) -> None:
        if not self._wake.wait(self._seconds):
            self._failure = deadline_error(self._url, self._seconds)
        # Again and again until stopped: a slow launch may not have started the
        # browser yet.
        while not self._done:
            _kill_browser(self._marker)
            time.sleep(_KILL_EVERY_S)


@contextlib.contextmanager
def guarded_browser(
    url: str, proxy_port: int, seconds: float
) -> Iterator[BrowserWatchdog]:
    """Run a browser under a watchdog; report what it was killed for.

    Whatever the body raised or returned after the watchdog tripped is replaced
    by the limit, so a partial page is never returned.
    """
    watchdog = BrowserWatchdog(url, proxy_port, seconds)
    try:
        yield watchdog
    except Exception as exc:
        if watchdog.failure is None:
            raise
        raise watchdog.failure from exc
    else:
        if watchdog.failure is not None:
            raise watchdog.failure
    finally:
        watchdog.stop()


def _process_tree() -> dict[int, list[int]]:
    children: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = (entry / "stat").read_bytes()
        except OSError:
            continue
        parent = int(stat.rpartition(b")")[2].split()[1])
        children.setdefault(parent, []).append(int(entry.name))
    return children


def _descendants(tree: dict[int, list[int]], root: int) -> list[int]:
    found = list(tree.get(root, ()))
    for pid in found:  # grows while it is walked
        found.extend(tree.get(pid, ()))
    return found


def _command_line(pid: int) -> bytes:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return b""


def _kill_browser(marker: bytes) -> None:
    tree = _process_tree()
    doomed: set[int] = set()
    for pid in _descendants(tree, os.getpid()):
        command = _command_line(pid)
        at = command.find(marker)
        # The port must end here: 4000 is not 40001.
        if at >= 0 and not command[at + len(marker) : at + len(marker) + 1].isdigit():
            doomed.update((pid, *_descendants(tree, pid)))
    for pid in doomed:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)
