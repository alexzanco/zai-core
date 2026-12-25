"""Keep discovery polite: few requests to one host at a time, spaced if asked."""

from __future__ import annotations

import threading
import time
from urllib.parse import urlsplit

from zai_core.site.transport import FetchedText, TextFetcher


class _Host:
    def __init__(self, limit: int) -> None:
        self.slots = threading.BoundedSemaphore(limit)
        self.lock = threading.Lock()
        self.next_start = 0.0


class _PacedFetcher:
    def __init__(self, fetch: TextFetcher, limit: int, delay: float) -> None:
        self._fetch, self._limit, self._delay = fetch, limit, delay
        self._lock = threading.Lock()
        self._hosts: dict[str, _Host] = {}

    def __call__(self, url: str) -> FetchedText:
        try:
            name = (urlsplit(url).hostname or "").rstrip(".")
        except ValueError:
            name = ""
        with self._lock:
            host = self._hosts.setdefault(name, _Host(self._limit))
        with host.slots:
            with host.lock:
                wait = host.next_start - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                host.next_start = time.monotonic() + self._delay
            return self._fetch(url)


def paced_fetcher(fetch: TextFetcher, limit: int, delay: float) -> TextFetcher:
    """Wrap `fetch`; a fetcher already paced keeps its own pace."""
    if isinstance(fetch, _PacedFetcher):
        return fetch
    if limit < 1 or delay < 0:
        raise ValueError("per_host_limit must be at least 1 and request_delay >= 0")
    return _PacedFetcher(fetch, limit, delay)
