"""Bounded capture of a child's stdout and stderr.

The author controls how much it prints, so the supervisor must not hold all of
it. Each stream is drained on its own thread, which keeps reading after the
limit so the author never blocks on a full pipe.
"""

from __future__ import annotations

import subprocess
import threading
import time
from typing import IO

# Bytes kept per stream. The tail is kept: an agent CLI prints its result last.
MAX_STREAM_BYTES = 32 * 1024 * 1024
# First words of a stream that lost its head.
TRUNCATED_PREFIX = "[zai-core: output truncated"


class _Tail:
    def __init__(self, stream: IO[bytes], limit: int) -> None:
        self._stream = stream
        self._limit = limit
        # One flat buffer: a list of reads would cost an object per write, so an
        # author printing two bytes at a time could use many times the limit.
        self._kept = bytearray()
        self._seen = 0
        self._lock = threading.Lock()
        self.thread = threading.Thread(
            target=self._drain, name="zai-core-capture", daemon=True
        )
        self.thread.start()

    def _drain(self) -> None:
        with self._stream:
            while chunk := self._stream.read1(65536):  # type: ignore[attr-defined]
                with self._lock:
                    self._kept += chunk
                    self._seen += len(chunk)
                    if len(self._kept) >= 2 * self._limit:
                        del self._kept[: -self._limit]

    def text(self) -> str:
        with self._lock:
            data = bytes(self._kept[-self._limit :])
            dropped = self._seen - len(data)
        text = data.decode("utf-8", errors="replace")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if dropped:
            text = (
                f"{TRUNCATED_PREFIX}, the first {dropped} bytes were "
                f"dropped]\n{text}"
            )
        return text


class BoundedCapture:
    """`Popen.communicate`, keeping only the tail of each stream."""

    def __init__(
        self, process: subprocess.Popen[bytes], limit: int = MAX_STREAM_BYTES
    ) -> None:
        assert process.stdout is not None and process.stderr is not None
        self.process = process
        self._tails = (_Tail(process.stdout, limit), _Tail(process.stderr, limit))

    def texts(self) -> tuple[str, str]:
        """What has been captured so far."""
        stdout, stderr = self._tails
        return stdout.text(), stderr.text()

    def communicate(self, timeout: float) -> tuple[str, str]:
        """Wait for both streams to close and the process to exit."""
        deadline = time.monotonic() + timeout
        for tail in self._tails:
            tail.thread.join(max(0.0, deadline - time.monotonic()))
            if tail.thread.is_alive():
                raise subprocess.TimeoutExpired(self.process.args, timeout)
        self.process.wait(max(0.0, deadline - time.monotonic()))
        return self.texts()
