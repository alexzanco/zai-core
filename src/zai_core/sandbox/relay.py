"""Host-side credential relay: the jail talks to this, never to a real credential.

A jail that holds the real model credential lets a prompt-injected step read it
from its environment and send it to any public host. The relay keeps the
credential out of the jail. It runs on the host, in the process that started the
run (the supervisor, or the judge runner), for the duration of one run:

* it listens on host loopback on an ephemeral port;
* the jailed CLI is pointed at it with ``ANTHROPIC_BASE_URL`` and holds only a
  per-run random secret (``ANTHROPIC_AUTH_TOKEN``) that is useless anywhere
  else;
* it accepts only requests carrying that secret, only for the Anthropic API
  paths the CLI uses, and forwards them to the fixed upstream with the real
  credential swapped in.

It is deliberately not a general proxy: one fixed upstream host, no CONNECT, no
redirects followed, no proxy environment variables, a request header allowlist,
a request body cap, limits on the requests in flight and on the body bytes held
for them, and no secret is ever logged.

Header assumptions (checked against the Claude Code gateway compatibility guide,
https://code.claude.com/docs/en/llm-gateway-protocol):

* With ``ANTHROPIC_AUTH_TOKEN`` set the CLI sends ``Authorization: Bearer <it>``
  (and ``x-api-key`` only if an API key is also set; accepted here too).
* Inference posts to ``/v1/messages?beta=true``; optional
  ``/v1/messages/count_tokens``; model discovery ``GET /v1/models?limit=1000``.
  Paths are matched without the query.
* ``anthropic-beta`` and ``anthropic-version`` are forwarded unchanged.
* A claude.ai OAuth credential needs an OAuth capability value in
  ``anthropic-beta`` ("stripping it fails those requests with 401"). The docs do
  not name the value. ASSUMPTION: it is ``oauth-2025-04-20`` (the value Claude
  Code and the OAuth-aware SDKs have used); the relay adds it for the
  ``claude-setup-token`` kind because the jailed CLI, holding only a gateway
  token, will not send it. If Anthropic renames it, subscription mode through the
  relay fails with 401 until ``OAUTH_BETA`` is updated; API-key mode is
  unaffected.
"""

from __future__ import annotations

import contextlib
import hmac
import http.client
import http.server
import logging
import os
import re
import secrets
import socketserver
import stat
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from zai_core.sandbox.jail import PolicyError

LOG = logging.getLogger("zai_core.relay")

UPSTREAM = "https://api.anthropic.com"
KIND_API_KEY = "anthropic-api-key"
KIND_SETUP_TOKEN = "claude-setup-token"
CREDENTIAL_KINDS = frozenset({KIND_API_KEY, KIND_SETUP_TOKEN})
OAUTH_BETA = "oauth-2025-04-20"  # assumption, see module docstring

MAX_BODY_BYTES = 32 * 1024 * 1024
# Claude Code runs up to 64 subagents at once by default, each with a request
# open (CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS).
MAX_CONCURRENT_REQUESTS = 64
# Request bodies the relay holds at one moment. A body is dropped once it has
# been sent upstream, so only requests still being uploaded count.
MAX_BUFFERED_BYTES = 256 * 1024 * 1024
UPSTREAM_TIMEOUT_S = 600.0
_CHUNK = 64 * 1024

# (method, path regex) the CLI uses; everything else is refused.
_ROUTES = (
    ("POST", re.compile(r"/v1/messages")),
    ("POST", re.compile(r"/v1/messages/count_tokens")),
    ("GET", re.compile(r"/v1/models")),
    ("GET", re.compile(r"/v1/models/[A-Za-z0-9._:-]{1,128}")),
)
# Request headers forwarded to the upstream (lower case). The client's own
# credentials, host and hop-by-hop headers are never forwarded.
_FORWARD_EXACT = frozenset(
    {
        "content-type",
        "accept",
        "accept-encoding",
        "accept-language",
        "user-agent",
        "x-app",
    }
)
_FORWARD_PREFIXES = ("anthropic-", "x-claude-code-", "x-stainless-")
_DROP_RESPONSE = frozenset(
    {
        "connection",
        "keep-alive",
        "transfer-encoding",
        "proxy-authenticate",
        "upgrade",
        "trailer",
        "te",
    }
)


@dataclass(frozen=True)
class CredentialSpec:
    """Which real credential a run uses and where it lives on the host."""

    kind: str
    path: Path

    @classmethod
    def parse(cls, value: object) -> CredentialSpec:
        if not isinstance(value, dict) or set(value) != {"kind", "path"}:
            raise PolicyError('credential must be {"kind": ..., "path": ...}')
        kind, path = value["kind"], value["path"]
        if kind not in CREDENTIAL_KINDS:
            raise PolicyError(
                f"unsupported credential kind {kind!r}; "
                f"allowed: {', '.join(sorted(CREDENTIAL_KINDS))}"
            )
        if not isinstance(path, str) or not path:
            raise PolicyError("credential path must be a non-empty string")
        return cls(kind, Path(path).expanduser())

    @classmethod
    def parse_flag(cls, text: str) -> CredentialSpec:
        kind, sep, path = text.partition(":")
        if not sep:
            raise PolicyError("credential flag must be KIND:PATH")
        return cls.parse({"kind": kind, "path": path})

    def as_policy(self) -> dict[str, str]:
        return {"kind": self.kind, "path": str(self.path)}


@dataclass(frozen=True)
class RelayCredential:
    """A loaded real credential. Never printed: repr hides the secret."""

    kind: str
    secret: str = field(repr=False)

    def upstream_headers(self, beta: str | None) -> dict[str, str]:
        if self.kind == KIND_API_KEY:
            return {"x-api-key": self.secret} | (
                {"anthropic-beta": beta} if beta else {}
            )
        values = [v.strip() for v in (beta or "").split(",") if v.strip()]
        if OAUTH_BETA not in values:
            values.append(OAUTH_BETA)
        return {
            "authorization": f"Bearer {self.secret}",
            "anthropic-beta": ",".join(values),
        }


def load_credential(spec: CredentialSpec) -> RelayCredential:
    """Read the credential file: regular, not a symlink, mode 0600, one line."""
    path = spec.path
    try:
        info = path.lstat()
    except OSError as exc:
        raise PolicyError(f"credential file is unavailable: {path}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise PolicyError(
            f"credential file must be a regular, non-symlink file: {path}"
        )
    if info.st_mode & 0o077:
        raise PolicyError(
            f"credential file must not be group/other accessible: {path} (chmod 600)"
        )
    if info.st_uid != os.geteuid():
        raise PolicyError(f"credential file must be owned by the current user: {path}")
    try:
        text = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise PolicyError(f"credential file is unreadable: {path}") from exc
    if (
        not text
        or len(text) > 4096
        or not text.isprintable()
        or any(c.isspace() for c in text)
    ):
        raise PolicyError(
            f"credential file must hold exactly one token on one line: {path}"
        )
    return RelayCredential(spec.kind, text)


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    # A CLI opens its parallel requests in one burst.
    request_queue_size = MAX_CONCURRENT_REQUESTS
    relay: CredentialRelay


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server
    timeout = UPSTREAM_TIMEOUT_S

    # Nothing from BaseHTTPRequestHandler's default logging: it would print
    # request lines. The relay logs its own, secret-free, lines.
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def _refuse(
        self,
        status: int,
        reason: str,
        public: str = "forbidden",
        *,
        body: bytes | None = None,
    ) -> None:
        LOG.warning("relay refused %s %s: %s", self.command, self._safe_path(), reason)
        body = body or b'{"error":"' + public.encode() + b'"}'
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _safe_path(self) -> str:
        return urlsplit(self.path).path[:80]

    def _authorised(self) -> bool:
        secret = self.server.relay.secret.encode()
        presented = []
        auth = self.headers.get("authorization", "")
        if auth[:7].lower() == "bearer ":
            presented.append(auth[7:].strip())
        if key := self.headers.get("x-api-key"):
            presented.append(key.strip())
        # Compare every presented value (no early exit on the first match).
        ok = False
        for value in presented:
            ok |= hmac.compare_digest(value.encode(), secret)
        return ok

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def do_PUT(self) -> None:  # noqa: N802
        self._handle()

    do_DELETE = do_PATCH = do_PUT  # noqa: N815

    def do_CONNECT(self) -> None:  # noqa: N802
        self._refuse(403, "CONNECT is not supported")

    def _handle(self) -> None:
        if not self._authorised():
            return self._refuse(403, "missing or wrong per-run secret")
        parts = urlsplit(self.path)
        if (
            parts.scheme
            or parts.netloc
            or parts.fragment
            or not any(
                self.command == method and pattern.fullmatch(parts.path)
                for method, pattern in _ROUTES
            )
        ):
            return self._refuse(403, "path or method not allowed")
        if "transfer-encoding" in self.headers:
            return self._refuse(411, "Content-Length is required", "length required")
        try:
            length = int(self.headers.get("content-length") or 0)
        except ValueError:
            return self._refuse(400, "bad Content-Length", "bad request")
        if length < 0 or length > self.server.relay.max_body:
            return self._refuse(413, "request body too large", "payload too large")
        relay = self.server.relay
        if not relay._enter(length):
            return self._refuse_busy(length)
        try:
            self._forward(
                parts.path + (f"?{parts.query}" if parts.query else ""), length
            )
        finally:
            relay._leave()

    def _refuse_busy(self, length: int) -> None:
        # Read the body and drop it: closing on unread bytes resets the
        # connection, and the client would never see the answer.
        while length and (chunk := self.rfile.read(min(length, _CHUNK))):
            length -= len(chunk)
        # 503 is an error a model CLI retries with a growing pause.
        self._refuse(
            503,
            "too many requests in flight",
            body=b'{"type":"error","error":{"type":"overloaded_error",'
            b'"message":"relay: too many requests at once, retry later"}}',
        )

    def _send(
        self, connection: http.client.HTTPConnection, target: str, length: int
    ) -> bool:
        """Read the body and send the request; False if the body was cut short.

        The body lives only here, so it is freed before the answer is streamed.
        """
        relay = self.server.relay
        try:
            body = self.rfile.read(length) if length else None
        except OSError:
            return False  # the client stalled or went away, not the upstream
        if body is not None and len(body) != length:
            return False
        headers = {
            name.lower(): value
            for name, value in self.headers.items()
            if name.lower() in _FORWARD_EXACT
            or name.lower().startswith(_FORWARD_PREFIXES)
        }
        beta = headers.pop("anthropic-beta", None)
        headers.update(relay.credential.upstream_headers(beta))
        if body is not None:
            headers["content-length"] = str(len(body))
        connection.request(self.command, relay.base_path + target, body, headers)
        return True

    def _forward(self, target: str, length: int) -> None:
        relay = self.server.relay
        connection = relay.connect()
        try:
            try:
                try:
                    sent = self._send(connection, target, length)
                finally:
                    relay._release(length)
                if not sent:
                    return self._refuse(400, "short request body", "bad request")
                response = connection.getresponse()
            except (OSError, http.client.HTTPException) as exc:
                LOG.warning("relay upstream failure: %s", type(exc).__name__)
                return self._refuse(502, "upstream unreachable", "bad gateway")
            if 300 <= response.status < 400:
                # Never hand a redirect to the jail or follow it ourselves.
                return self._refuse(502, "upstream redirect refused", "bad gateway")
            LOG.info(
                "relay %s %s -> %s", self.command, self._safe_path(), response.status
            )
            self.send_response(response.status, response.reason)
            for name, value in response.getheaders():
                if name.lower() not in _DROP_RESPONSE:
                    self.send_header(name, value)
            # Close-delimited framing keeps streamed (SSE) bodies unbuffered
            # whatever framing the upstream used.
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            try:
                while chunk := response.read1(_CHUNK):
                    self.wfile.write(chunk)
                    self.wfile.flush()
            except (OSError, http.client.HTTPException):
                return  # client or upstream went away mid-stream
        finally:
            connection.close()


class CredentialRelay:
    """Forward the Anthropic API for one run, injecting the real credential."""

    def __init__(
        self,
        credential: RelayCredential,
        *,
        max_body: int = MAX_BODY_BYTES,
        max_requests: int = MAX_CONCURRENT_REQUESTS,
        max_buffered: int = MAX_BUFFERED_BYTES,
        _upstream: str | None = None,  # tests only; production is fixed
    ) -> None:
        self.credential = credential
        self.max_body = max_body
        self.max_requests = max_requests
        self.max_buffered = max_buffered
        self.in_flight = 0
        self._buffered = 0
        self._lock = threading.Lock()
        self.secret = secrets.token_urlsafe(32)
        upstream = urlsplit(_upstream or UPSTREAM)
        if upstream.scheme not in {"https", "http"} or not upstream.hostname:
            raise PolicyError("relay upstream must be an http(s) URL")
        self._scheme = upstream.scheme
        self._host = upstream.hostname
        self._port = upstream.port
        self.base_path = upstream.path.rstrip("/")
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None

    def _enter(self, length: int) -> bool:
        """Count a request and the body it is about to buffer, if both fit."""
        with self._lock:
            if (
                self.in_flight >= self.max_requests
                or self._buffered + length > self.max_buffered
            ):
                return False
            self.in_flight += 1
            self._buffered += length
            return True

    def _release(self, length: int) -> None:
        with self._lock:
            self._buffered -= length

    def _leave(self) -> None:
        with self._lock:
            self.in_flight -= 1

    def connect(self) -> http.client.HTTPConnection:
        # http.client never reads proxy environment variables; TLS is verified
        # with the default context (system trust store).
        if self._scheme == "https":
            return http.client.HTTPSConnection(
                self._host, self._port, timeout=UPSTREAM_TIMEOUT_S
            )
        return http.client.HTTPConnection(
            self._host, self._port, timeout=UPSTREAM_TIMEOUT_S
        )

    def start(self) -> tuple[int, str]:
        if self._server is not None:
            raise PolicyError("relay already started")
        server = _Server(("127.0.0.1", 0), _Handler)
        server.relay = self
        self._server = server
        self._thread = threading.Thread(
            target=lambda: server.serve_forever(poll_interval=0.05),
            name="zai-core-relay",
            daemon=True,
        )
        self._thread.start()
        return server.server_address[1], self.secret

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)


def relay_env(port: int, secret: str) -> tuple[tuple[str, str], ...]:
    """The jail environment that points the CLI at the relay."""
    return (
        ("ANTHROPIC_BASE_URL", f"http://127.0.0.1:{port}"),
        ("ANTHROPIC_AUTH_TOKEN", secret),
    )


@contextlib.contextmanager
def credential_relay(spec: CredentialSpec) -> Iterator[tuple[int, str]]:
    """Load the credential, run a relay, yield ``(port, secret)``, always stop."""
    relay = CredentialRelay(load_credential(spec))
    try:
        yield relay.start()
    finally:
        relay.stop()
