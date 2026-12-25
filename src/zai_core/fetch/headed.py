"""Headed-Chrome fallback for bot walls (issue #6). Off unless a caller opts in.

DataDome answers headless Chromium with 403 whatever its User-Agent says. Real
Chrome, headed, can get the same 403 on its first response, after which the
challenge script clears itself and reloads the real page a few seconds later.
Other sites instead keep a captcha up, which only a person can answer.

So a walled headless render may be retried in real Chrome, in a window: on a
private Xvfb by default, on the operator's screen only when they asked to solve
a captcha themselves. The status that counts is the *last* main-frame
navigation's, because the 403 belongs to the challenge shell. A persistent
profile keeps a cleared challenge's cookie for the next fetch of the same site.
Nothing here answers a captcha.

Responsible use: a bot wall is the site saying it does not want automated
traffic. Use this only for pages you are allowed to fetch: read the site's terms
and the law that applies to you, keep the request rate low, and stop if the
operator asks. The caller is responsible for that, not this library.

The fallback starts a browser on the host, keeps cookies between calls and can
block for minutes, so it is never ambient: no environment variable turns it on.
Trusted code passes a `HeadedFetch` naming the hosts it may be used for, per
call. The hosts bound where the window may go: a redirect or script that takes
the page elsewhere is refused before the request is sent, and popups load nothing.
The profile is never expired or cleared by this library; delete its directory to
drop the cookies it holds. A brokered `source.fetch` from a jailed author gets it
only if the consumer's own handler passes one.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import select
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from zai_core.errors import IoError, ValidationError
from zai_core.fetch.browser_proxy import BrowserProxy
from zai_core.fetch.deadline import guarded_browser
from zai_core.fetch.http import FETCH_MAX_BYTES
from zai_core.fetch.playwright_provider import (
    RenderedPage,
    _byte_limit,
    _content_after_navigation,
    _scroll_to_bottom,
    _unavailable_error,
    browser_env,
    guard_public_hosts,
    launch_args,
    limit_bytes,
    raise_if_sandbox_failed,
    refused_note,
    sandbox_enabled,
)
from zai_core.fetch.quality import BLOCK_PAGE_TITLES

# Statuses a bot wall answers with. Some sites answer headless Chromium with 405,
# and some serve their own challenge page, with a challenge cookie, as 503, so a
# real outage costs one extra render. 401 (a login) and 429 (a rate limit) are
# deliberately absent: a heavier browser is the wrong answer to either.
WALL_STATUSES = frozenset({403, 405, 503})

# Interstitials, not widgets: a contact form's reCAPTCHA or Cloudflare's
# ordinary page script must not read as a wall.
_WALL_MARKERS = (
    "captcha-delivery.com",
    "<title>Just a moment...</title>",
    *BLOCK_PAGE_TITLES,
)

HUMAN_CAPTCHA_MAX_SECONDS = 600
UNAVAILABLE_CODES = frozenset(
    {
        "headed-display-unavailable",
        "headed-chrome-unavailable",
        "headed-profile-busy",
        "playwright-unavailable",
        # The page led outside the permission: the headless answer stands.
        "headed-redirect-not-allowed",
    }
)

_CHALLENGE_SECONDS = 15.0
_POLL_MS = 500
_READ_TIMEOUT_MS = 10_000
_PROFILE_LOCK_SECONDS = 60.0
# Launch, scroll and page reads, on top of the navigation and challenge waits.
_HEADED_EXTRA_SECONDS = 45.0
_XVFB_START_SECONDS = 10.0
_PROFILE_ENV = "ZAI_CORE_FETCH_CHROME_PROFILE"


def is_walled(status_code: int, html: str) -> bool:
    """Whether a rendered response is a bot wall rather than the page."""
    return status_code in WALL_STATUSES or any(m in html for m in _WALL_MARKERS)


def default_profile_dir() -> Path:
    configured = os.environ.get(_PROFILE_ENV)
    if configured:
        return Path(configured).expanduser()
    return _state_dir() / "zai-core" / "chrome-profile"


def _state_dir() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")


def _refuse_to_drop_old_profile() -> None:
    """The pre-0.8 profile holds solved-captcha cookies: ask for it to be moved."""
    if os.environ.get(_PROFILE_ENV):
        return
    new, old = default_profile_dir(), _state_dir() / "zanco" / "chrome-profile"
    if new.exists() or not old.exists():
        return
    raise IoError(
        "headed-profile-moved",
        f"zai-core no longer reads the browser profile {old}. Move it with "
        f"`mkdir -p {shlex.quote(str(new.parent))} && "
        f"mv {shlex.quote(str(old))} {shlex.quote(str(new))}`, "
        "or delete it to start with an empty one.",
    )


def _normalise_host(host: str) -> str:
    value = host.strip().lower().lstrip(".")
    if not value or any(ch in value for ch in "/:@ ") or "." not in value:
        raise ValidationError(
            "headed-host-invalid",
            f"Headed fetch host must be a bare domain such as example.com, "
            f"not {host!r}.",
        )
    return value


@dataclass(frozen=True)
class HeadedFetch:
    """Permission to escalate a walled render to headed Chrome.

    `hosts` are bare domains; each also covers its subdomains
    (`example.com` covers `www.example.com`, not `evil-example.com`). A `www.`
    host also covers the bare domain, but none of its other subdomains.
    `human_captcha_seconds` > 0 shows a captcha the challenge does not clear on
    the operator's screen and waits that long for them to solve it; it needs a
    real `DISPLAY` and is skipped without one. `profile_dir` defaults to
    `$ZAI_CORE_FETCH_CHROME_PROFILE` or `$XDG_STATE_HOME/zai-core/chrome-profile`.
    """

    hosts: frozenset[str]
    human_captcha_seconds: int = 0
    profile_dir: Path | None = field(default=None)

    def __post_init__(self) -> None:
        if isinstance(self.hosts, str):
            raise ValidationError(
                "headed-host-invalid", "HeadedFetch.hosts must be a set of domains."
            )
        hosts = frozenset(_normalise_host(host) for host in self.hosts)
        if not hosts:
            raise ValidationError(
                "headed-host-invalid", "HeadedFetch needs at least one host."
            )
        object.__setattr__(self, "hosts", hosts)
        seconds = self.human_captcha_seconds
        if not 0 <= seconds <= HUMAN_CAPTCHA_MAX_SECONDS:
            raise ValidationError(
                "headed-captcha-seconds-invalid",
                f"human_captcha_seconds must be 0..{HUMAN_CAPTCHA_MAX_SECONDS}, "
                f"not {seconds}.",
            )

    @classmethod
    def for_url(cls, url: str, *, human_captcha_seconds: int = 0) -> HeadedFetch:
        """Permission for exactly the host of `url`."""
        try:
            host = urlsplit(url).hostname
        except ValueError:
            host = None
        if host is None:
            raise ValidationError(
                "headed-host-invalid", f"No host in {url!r} to allow headed fetch for."
            )
        return cls(frozenset({host}), human_captcha_seconds=human_captcha_seconds)

    def allows(self, url: str) -> bool:
        try:
            parts = urlsplit(url)
        except ValueError:
            return False
        host = (parts.hostname or "").lower()
        if parts.scheme not in {"http", "https"} or not host:
            return False
        return any(
            # `www.example.com` also names the site at `example.com`, which
            # sites commonly redirect to; its other subdomains it does not.
            host == h or host.endswith(f".{h}") or h == f"www.{host}" and "." in host
            for h in self.hosts
        )


def _chrome_env(display: str) -> dict[str, str]:
    return {**browser_env(), "DISPLAY": display}


@contextmanager
def _profile_lock(profile: Path, *, timeout_s: float) -> Iterator[None]:
    """Chrome refuses a profile another Chrome holds; serialise the callers.

    Bounded: a caller that cannot get the profile in time keeps its headless
    answer instead of queueing behind an operator solving a captcha.
    """
    profile.mkdir(parents=True, exist_ok=True, mode=0o700)
    with open(profile.parent / f"{profile.name}.lock", "a") as handle:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise IoError(
                        "headed-profile-busy",
                        f"Headed Chrome profile {profile} stayed in use for "
                        f"{timeout_s:.0f}s.",
                    ) from None
                time.sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def _private_xvfb(xvfb: str) -> Iterator[str]:
    read_fd, write_fd = os.pipe()
    proc = subprocess.Popen(
        [xvfb, "-displayfd", str(write_fd), "-screen", "0", "1366x900x24"]
        + ["-nolisten", "tcp"],
        pass_fds=(write_fd,),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.close(write_fd)
    try:
        number = b""
        deadline = time.monotonic() + _XVFB_START_SECONDS
        while not number.endswith(b"\n"):
            remaining = deadline - time.monotonic()
            ready, _, _ = select.select([read_fd], [], [], max(remaining, 0))
            chunk = os.read(read_fd, 16) if ready else b""
            if not chunk:
                raise IoError("headed-display-unavailable", "Xvfb did not start.")
            number += chunk
        yield f":{number.decode().strip()}"
    finally:
        os.close(read_fd)
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


@contextmanager
def _display(*, want_real: bool) -> Iterator[tuple[str, bool]]:
    """Yield (DISPLAY, is_real).

    A private Xvfb unless the operator's screen is wanted, so an unattended
    fetch never opens a window on someone's desktop. The real display is the
    fallback when Xvfb is not installed.
    """
    existing = os.environ.get("DISPLAY")
    if want_real and existing:
        yield existing, True
        return
    xvfb = shutil.which("Xvfb")
    if xvfb is not None:
        with _private_xvfb(xvfb) as display:
            yield display, False
        return
    if existing:
        yield existing, True
        return
    raise IoError(
        "headed-display-unavailable",
        "Headed fetch needs Xvfb on PATH or a DISPLAY.",
    )


def _confine_main_frame(context, page, policy: HeadedFetch, error_type) -> list[str]:
    """Refuse every main-frame request to a host `policy` does not allow.

    Returns the list the refused hosts are added to. This needs the DevTools
    protocol: Playwright's own routes see only the first URL of a redirect
    chain. A request is held until it is answered here, so none goes out
    unchecked.
    """
    session = context.new_cdp_session(page)
    main_frame = session.send("Page.getFrameTree")["frameTree"]["frame"]["id"]
    refused: list[str] = []

    def check(event) -> None:
        url = event["request"]["url"]
        answer = ("Fetch.continueRequest", {"requestId": event["requestId"]})
        if event["frameId"] == main_frame and not policy.allows(url):
            refused.append(urlsplit(url).hostname or url)
            # "204 No Content" cancels a navigation and leaves the page as it
            # is, so it settles at once; a failed request leaves it pending.
            answer = (
                "Fetch.fulfillRequest",
                {"requestId": event["requestId"], "responseCode": 204},
            )
        # The page may be closing under us.
        with contextlib.suppress(error_type):
            session.send(*answer)

    session.on("Fetch.requestPaused", check)
    session.send(
        "Fetch.enable",
        {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]},
    )
    return refused


def _refuse_popup_navigations(context, page, error_type) -> None:
    """A popup is a page the main-frame check does not cover: it loads nothing."""

    def check(route) -> None:
        request = route.request
        if request.is_navigation_request():
            try:
                own = request.frame.page is page
            except error_type:  # the popup's frame does not exist yet
                own = False
            if not own:
                route.abort("blockedbyclient")
                return
        route.fallback()

    context.route("**/*", check)


def _left_allowed_hosts(url: str, refused: list[str]) -> IoError:
    return IoError(
        "headed-redirect-not-allowed",
        f"Headed fetch of {url} was stopped: it led to {refused[0]}, which the "
        "headed permission does not cover.",
    )


def _wait_until_parsed(
    page, error_type, refused: list[str], *, timeout_ms: int
) -> None:
    """Wait for the document, unless it was refused a navigation: then stop."""
    deadline = time.monotonic() + timeout_ms / 1000
    while not refused and time.monotonic() < deadline:
        with contextlib.suppress(error_type):
            page.wait_for_load_state("domcontentloaded", timeout=_POLL_MS)
            return


def _last(statuses: list[int]) -> int:
    return statuses[-1] if statuses else 0


def _wait_out_wall(page, error_type, statuses: list[int], *, seconds: float) -> str:
    """Re-read the page until it is no longer a wall, for at most `seconds`."""
    deadline = time.monotonic() + seconds

    def remaining_ms() -> int:
        return int((deadline - time.monotonic()) * 1000)

    html = _content_after_navigation(page, error_type, timeout_ms=_READ_TIMEOUT_MS)
    while is_walled(_last(statuses), html) and remaining_ms() > 0:
        page.wait_for_timeout(min(_POLL_MS, remaining_ms()))
        html = _content_after_navigation(
            page,
            error_type,
            timeout_ms=max(1, min(_READ_TIMEOUT_MS, remaining_ms())),
        )
    return html


def render_headed(
    url: str,
    policy: HeadedFetch,
    *,
    timeout_ms: int = 30_000,
    max_bytes: int | None = None,
    scroll: bool = False,
    lock_timeout_s: float = _PROFILE_LOCK_SECONDS,
    total_timeout_ms: int | None = None,
) -> RenderedPage:
    """Render `url` in real Chrome with a window, on the persistent profile."""
    if not policy.allows(url):
        raise ValidationError(
            "headed-host-not-allowed", f"Headed fetch is not allowed for {url}."
        )
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        raise _unavailable_error(str(exc)) from exc

    human_seconds = policy.human_captcha_seconds
    if policy.profile_dir is None:
        _refuse_to_drop_old_profile()
    profile = policy.profile_dir or default_profile_dir()
    if max_bytes is None:
        max_bytes = FETCH_MAX_BYTES
    total_s = (
        total_timeout_ms / 1000
        if total_timeout_ms is not None
        else timeout_ms / 1000
        + _CHALLENGE_SECONDS
        + human_seconds
        + _HEADED_EXTRA_SECONDS
    )
    with (
        _profile_lock(profile, timeout_s=lock_timeout_s),
        _display(want_real=human_seconds > 0) as (display, real_display),
        BrowserProxy() as proxy,
        guarded_browser(url, proxy.port, total_s) as watchdog,
    ):
        playwright = None
        context = None
        refused: list[str] = []
        try:
            playwright = sync_playwright().start()
            try:
                context = playwright.chromium.launch_persistent_context(
                    str(profile),
                    channel="chrome",
                    headless=False,
                    args=[*launch_args(), *proxy.chromium_args],
                    chromium_sandbox=sandbox_enabled(),
                    env=_chrome_env(display),
                    locale="de-DE",
                    viewport={"width": 1366, "height": 900},
                    service_workers="block",
                )
            except PlaywrightError as exc:
                raise_if_sandbox_failed(exc)
                raise IoError(
                    "headed-chrome-unavailable",
                    f"Could not start headed Chrome: {exc}",
                ) from exc
            guard_public_hosts(context)
            page = context.pages[0] if context.pages else context.new_page()
            _refuse_popup_navigations(context, page, PlaywrightError)
            limit_bytes(page, url, proxy, watchdog, max_bytes)
            statuses: list[int] = []

            def note(response) -> None:
                if (
                    response.request.is_navigation_request()
                    and response.frame == page.main_frame
                    and not 300 <= response.status <= 399
                ):
                    statuses.append(response.status)

            page.on("response", note)
            refused = _confine_main_frame(context, page, policy, PlaywrightError)
            # Not "domcontentloaded": a refused navigation started by the page
            # while it parses would hold that back until the timeout.
            page.goto(url, wait_until="commit", timeout=timeout_ms)
            _wait_until_parsed(page, PlaywrightError, refused, timeout_ms=timeout_ms)
            html = _wait_out_wall(
                page, PlaywrightError, statuses, seconds=_CHALLENGE_SECONDS
            )
            if is_walled(_last(statuses), html) and human_seconds:
                if real_display:
                    page.bring_to_front()
                    print(
                        f"zai_core.fetch: {url} is behind a captcha. Solve it in the "
                        f"Chrome window within {human_seconds}s.",
                        file=sys.stderr,
                        flush=True,
                    )
                    html = _wait_out_wall(
                        page, PlaywrightError, statuses, seconds=human_seconds
                    )
                else:
                    print(
                        f"warning: {url} is behind a captcha, but there is no "
                        "DISPLAY to show it on.",
                        file=sys.stderr,
                    )
            if scroll and not is_walled(_last(statuses), html):
                _scroll_to_bottom(page, steps=14, pause_ms=400)
                html = _content_after_navigation(
                    page, PlaywrightError, timeout_ms=_READ_TIMEOUT_MS
                )
            if refused:
                raise _left_allowed_hosts(url, refused)
            observed_bytes = len(html.encode("utf-8"))
            if observed_bytes > max_bytes:
                raise _byte_limit(url, observed_bytes, max_bytes)
            return RenderedPage(
                html=html, status_code=_last(statuses), final_url=page.url
            )
        except PlaywrightError as exc:
            if refused:
                raise _left_allowed_hosts(url, refused) from exc
            raise IoError(
                "playwright-render-failed",
                f"Could not render {url}: {exc}{refused_note(proxy)}",
            ) from exc
        finally:
            if context is not None:
                context.close()
            if playwright is not None:
                playwright.stop()
