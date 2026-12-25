"""An httpx transport that only connects to public addresses it checked itself.

Every new connection, the first request's and each redirect hop's, resolves its
host through `zai_core.netguard.public_addresses` and connects to one of exactly
those addresses. TLS still verifies the certificate against the URL's host name,
because httpcore takes the server name from the request, not from the socket.

Environment proxies are not used: a proxy would resolve the name itself.
"""

from __future__ import annotations

import httpcore
import httpx

from zai_core.fetch.deadline import current_deadline
from zai_core.netguard import NonPublicHostError, public_addresses


class _PublicOnlyBackend(httpcore.SyncBackend):
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.NetworkStream:
        deadline = current_deadline()
        try:
            if deadline is None:
                addresses = public_addresses(host, port)
            else:
                addresses = deadline.bounded(lambda: public_addresses(host, port))
        except TimeoutError as exc:
            raise httpcore.ConnectTimeout(str(exc)) from exc
        except (NonPublicHostError, OSError) as exc:
            raise httpcore.ConnectError(str(exc)) from exc
        failure: Exception | None = None
        for address in addresses:
            attempt = timeout
            if deadline is not None:
                left = deadline.remaining()
                if left <= 0:
                    raise httpcore.ConnectTimeout("the fetch deadline passed")
                attempt = left if timeout is None else min(timeout, left)
            try:
                stream = super().connect_tcp(
                    address, port, attempt, local_address, socket_options
                )
                if deadline is not None:
                    deadline.adopt(stream.get_extra_info("socket"))
                return stream
            except (httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                failure = exc
        assert failure is not None
        raise failure


class PublicOnlyTransport(httpx.HTTPTransport):
    """`httpx.HTTPTransport` whose connections go through the public-host check."""

    def __init__(self) -> None:
        super().__init__(trust_env=False)
        # httpx has no public hook for the network backend; httpcore does.
        self._pool = httpcore.ConnectionPool(
            ssl_context=httpx.create_ssl_context(),
            max_connections=100,
            max_keepalive_connections=20,
            keepalive_expiry=5.0,
            network_backend=_PublicOnlyBackend(),
        )


def non_public_cause(exc: BaseException) -> NonPublicHostError | None:
    """The public-host refusal behind an httpx error, if that is what it was."""
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, NonPublicHostError):
            return seen
        seen = seen.__cause__ or seen.__context__
    return None
