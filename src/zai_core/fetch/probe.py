"""HTTP reachability question on the same client as the fetch pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from zai_core.errors import IoError
from zai_core.fetch.deadline import Deadline, deadline_error
from zai_core.fetch.http import FETCH_TOTAL_TIMEOUT_S, UA
from zai_core.fetch.reader import ACCEPT_ENCODING, open_url


@dataclass(frozen=True)
class ProbeAnswer:
    status_code: int
    final_url: str


class ProbeUnanswered(IoError):
    """No HTTP answer arrived; the root transport exception is ``__cause__``."""

    def __init__(self, url: str, cause: BaseException, *, connected: bool) -> None:
        super().__init__("probe-unanswered", f"Could not probe {url}: {cause}")
        self.url = url
        self.connected = connected
        self.__cause__ = cause


def _root_cause(exc: BaseException) -> BaseException:
    while (nxt := exc.__cause__ or exc.__context__) is not None:
        exc = nxt
    return exc


def probe_url(
    url: str,
    *,
    timeout: float = 8.0,
    user_agent: str = UA,
    total_timeout: float | None = None,
) -> ProbeAnswer:
    """Ask HEAD, then a ranged GET if the server declines or resets HEAD.

    One medical practice site required the fetcher's browser User-Agent. A
    government site reset HEAD after connecting, but answered GET. A connect
    failure is never
    re-asked as GET because it would only spend another timeout.

    ``timeout`` limits each connect and read; ``total_timeout`` limits the whole
    probe, HEAD, GET and redirects included (default: twice ``timeout``).
    """
    try:
        import httpx
    except ModuleNotFoundError as exc:
        raise IoError(
            "fetch-dependency-missing",
            "httpx is required for zai_core.fetch. Run `uv sync` first.",
        ) from exc

    from zai_core.fetch.public_transport import PublicOnlyTransport

    total = total_timeout
    if total is None:
        total = 2 * timeout if timeout else FETCH_TOTAL_TIMEOUT_S
    deadline = Deadline(total)
    try:
        with (
            deadline,
            httpx.Client(
                headers={"User-Agent": user_agent, "Accept-Encoding": ACCEPT_ENCODING},
                timeout=timeout,
                follow_redirects=False,
                transport=PublicOnlyTransport(),
            ) as client,
        ):
            try:
                with open_url(client, "HEAD", url) as (_, response):
                    if response.status_code not in (405, 501):
                        return ProbeAnswer(response.status_code, str(response.url))
            except httpx.HTTPError as exc:
                root = _root_cause(exc)
                reset_after_connect = isinstance(exc, httpx.RemoteProtocolError) or (
                    isinstance(exc, httpx.ReadError)
                    and isinstance(root, ConnectionError)
                )
                if not reset_after_connect:
                    raise

            ranged = {"Range": "bytes=0-0"}
            with open_url(client, "GET", url, headers=ranged) as (_, response):
                return ProbeAnswer(response.status_code, str(response.url))
    except httpx.HTTPError as exc:
        if deadline.expired:
            limit = deadline_error(url, total)
            raise ProbeUnanswered(url, limit, connected=deadline.connected) from limit
        root = _root_cause(exc)
        connected = not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
        raise ProbeUnanswered(url, root, connected=connected) from root
