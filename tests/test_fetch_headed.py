"""Headed-Chrome escalation for bot walls (issue #6), without a live browser."""

from __future__ import annotations

import fcntl
from pathlib import Path

import pytest

import zai_core.fetch.headed as headed
from zai_core.errors import IoError, ValidationError
from zai_core.fetch import HeadedFetch, core
from zai_core.fetch.headed import is_walled
from zai_core.fetch.http import FetchedResponse
from zai_core.fetch.playwright_provider import RenderedPage

DATADOME = (
    "<html><head><title>captcha.example</title></head><body><iframe "
    'src="https://geo.captcha-delivery.com/interstitial/?x=1"></iframe></body></html>'
)
ARTICLE = "<html><body><article>" + "<p>word " * 400 + "</article></body></html>"
ALLOW_X = HeadedFetch(frozenset({"x.test"}))


# --- what counts as a wall ----------------------------------------------------


@pytest.mark.parametrize("status", [403, 405, 503])
def test_refusal_statuses_are_walls(status: int) -> None:
    assert is_walled(status, "<html>anything</html>")


@pytest.mark.parametrize("status", [200, 401, 404, 429, 500])
def test_login_rate_limit_and_errors_are_not_walls(status: int) -> None:
    assert not is_walled(status, "<html>anything</html>")


def test_a_datadome_interstitial_is_a_wall_even_at_200() -> None:
    assert is_walled(200, DATADOME)


def test_a_page_with_a_contact_form_recaptcha_is_not_a_wall() -> None:
    page = '<html><script src="https://www.google.com/recaptcha/api.js"></script>'
    assert not is_walled(200, page + "</html>")


# --- the policy ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://walled.example/Restaurant", True),
        ("https://www.walled.example/Restaurant", True),
        ("https://WWW.Walled.Example/x", True),
        ("https://evil-walled.example/x", False),
        ("https://walled.example.evil.test/x", False),
        ("https://captcha.example/x", False),
        ("ftp://walled.example/x", False),
        ("not a url", False),
    ],
)
def test_a_policy_covers_its_hosts_and_their_subdomains(url, allowed) -> None:
    policy = HeadedFetch(frozenset({".Walled.Example"}))
    assert policy.allows(url) is allowed


@pytest.mark.parametrize(
    "host", ["", "https://x.test", "x.test/path", "x.test:80", "x"]
)
def test_a_policy_refuses_anything_but_bare_domains(host: str) -> None:
    with pytest.raises(ValidationError):
        HeadedFetch(frozenset({host}))


def test_a_policy_needs_hosts_as_a_set() -> None:
    with pytest.raises(ValidationError):
        HeadedFetch("x.test")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        HeadedFetch(frozenset())


@pytest.mark.parametrize("seconds", [-1, 601])
def test_the_human_wait_is_bounded(seconds: int) -> None:
    with pytest.raises(ValidationError):
        HeadedFetch(frozenset({"x.test"}), human_captcha_seconds=seconds)


def test_for_url_names_the_host_of_the_url() -> None:
    policy = HeadedFetch.for_url(
        "https://www.captcha.example/a", human_captcha_seconds=90
    )
    assert policy.hosts == frozenset({"www.captcha.example"})
    assert policy.human_captcha_seconds == 90
    assert policy.allows("https://captcha.example/a")
    assert not policy.allows("https://other.captcha.example/a")


def test_a_malformed_url_is_a_typed_error_and_never_allowed() -> None:
    assert not ALLOW_X.allows("http://[")
    with pytest.raises(ValidationError):
        HeadedFetch.for_url("http://[")


def test_render_headed_refuses_a_host_outside_the_policy() -> None:
    with pytest.raises(ValidationError, match="not allowed"):
        headed.render_headed("https://other.test/", ALLOW_X)


# --- host hygiene -------------------------------------------------------------


def test_chrome_never_sees_the_hosts_secrets(monkeypatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret")
    monkeypatch.setenv("CLAUDE_OAUTH_TOKEN_FILE", "/secret")
    monkeypatch.setenv("HOME", "/home/someone")
    env = headed._chrome_env(":99")
    assert env["DISPLAY"] == ":99"
    assert env["HOME"] == "/home/someone"
    assert "ANTHROPIC_API_KEY" not in env
    assert "CLAUDE_OAUTH_TOKEN_FILE" not in env


def test_a_busy_profile_gives_up_in_bounded_time(tmp_path: Path) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    with open(tmp_path / "profile.lock", "a") as holder:
        fcntl.flock(holder, fcntl.LOCK_EX)
        with pytest.raises(IoError) as raised:
            with headed._profile_lock(profile, timeout_s=0.3):
                pass
    assert raised.value.code == "headed-profile-busy"
    with headed._profile_lock(profile, timeout_s=0.3):
        pass


def test_the_default_profile_follows_xdg_state(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("ZAI_CORE_FETCH_CHROME_PROFILE", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert headed.default_profile_dir() == tmp_path / "zai-core" / "chrome-profile"
    monkeypatch.setenv("ZAI_CORE_FETCH_CHROME_PROFILE", str(tmp_path / "p"))
    assert headed.default_profile_dir() == tmp_path / "p"


def test_an_unattended_fetch_prefers_a_private_display(monkeypatch) -> None:
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.setattr(headed.shutil, "which", lambda _name: "/usr/bin/Xvfb")

    class FakeXvfb:
        def __init__(self, _path):
            pass

        def __enter__(self):
            return ":42"

        def __exit__(self, *_exc):
            return False

    monkeypatch.setattr(headed, "_private_xvfb", FakeXvfb)
    with headed._display(want_real=False) as answer:
        assert answer == (":42", False)
    with headed._display(want_real=True) as answer:
        assert answer == (":0", True)


def test_no_display_and_no_xvfb_is_unavailable(monkeypatch) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    monkeypatch.setattr(headed.shutil, "which", lambda _name: None)
    with pytest.raises(IoError) as raised:
        with headed._display(want_real=False):
            pass
    assert raised.value.code == "headed-display-unavailable"


# --- escalation from the fetch core -------------------------------------------


def _wire(monkeypatch, *, headless: RenderedPage, headed_answer=None):
    calls: list[str] = []

    def fake_render(url, **_kwargs):
        calls.append("headless")
        return headless

    def fake_headed(url, policy, **_kwargs):
        calls.append("headed")
        assert policy.allows(url)
        if isinstance(headed_answer, Exception):
            raise headed_answer
        return headed_answer

    monkeypatch.setattr(core, "render", fake_render)
    monkeypatch.setattr(core, "render_headed", fake_headed)
    return calls


def test_a_walled_render_escalates_when_the_host_is_allowed(monkeypatch) -> None:
    real = RenderedPage(html=ARTICLE, status_code=200)
    calls = _wire(
        monkeypatch,
        headless=RenderedPage(html=DATADOME, status_code=403),
        headed_answer=real,
    )
    got = core._render_via_playwright("https://x.test", max_bytes=10**6, headed=ALLOW_X)
    assert got is real
    assert calls == ["headless", "headed"]


def test_without_a_policy_a_walled_render_never_opens_a_window(monkeypatch) -> None:
    walled = RenderedPage(html=DATADOME, status_code=403)
    calls = _wire(monkeypatch, headless=walled)
    assert core._render_via_playwright("https://x.test", max_bytes=10**6) is walled
    assert calls == ["headless"]


def test_a_host_outside_the_policy_never_opens_a_window(monkeypatch) -> None:
    walled = RenderedPage(html=DATADOME, status_code=403)
    calls = _wire(monkeypatch, headless=walled)
    got = core._render_via_playwright(
        "https://other.test", max_bytes=10**6, headed=ALLOW_X
    )
    assert got is walled
    assert calls == ["headless"]


def test_a_clean_render_never_opens_a_window(monkeypatch) -> None:
    clean = RenderedPage(html=ARTICLE, status_code=200)
    calls = _wire(monkeypatch, headless=clean)
    got = core._render_via_playwright("https://x.test", max_bytes=10**6, headed=ALLOW_X)
    assert got is clean
    assert calls == ["headless"]


@pytest.mark.parametrize(
    "code",
    [
        "headed-display-unavailable",
        "headed-chrome-unavailable",
        "headed-profile-busy",
        "headed-redirect-not-allowed",
        "playwright-unavailable",
    ],
)
def test_an_unavailable_headed_browser_keeps_the_headless_answer(
    monkeypatch, code: str
) -> None:
    walled = RenderedPage(html=DATADOME, status_code=403)
    _wire(monkeypatch, headless=walled, headed_answer=IoError(code, "unavailable"))
    got = core._render_via_playwright("https://x.test", max_bytes=10**6, headed=ALLOW_X)
    assert got is walled


def test_a_real_headed_failure_is_not_swallowed(monkeypatch) -> None:
    _wire(
        monkeypatch,
        headless=RenderedPage(html=DATADOME, status_code=403),
        headed_answer=IoError("playwright-render-failed", "boom"),
    )
    with pytest.raises(IoError, match="boom"):
        core._render_via_playwright("https://x.test", max_bytes=10**6, headed=ALLOW_X)


# --- fetch_url end to end (transport faked) -----------------------------------


def _http(monkeypatch, status: int) -> None:
    monkeypatch.setattr(
        core,
        "http_get",
        lambda _url, **_kwargs: FetchedResponse(b"<html>no</html>", status, None, None),
    )


@pytest.mark.parametrize("status", [403, 405, 503])
def test_fetch_url_renders_after_a_wall_status(monkeypatch, status: int) -> None:
    _http(monkeypatch, status)
    seen: list[HeadedFetch | None] = []

    def fake_render(_url, *, max_bytes, headed=None, **_kwargs):
        seen.append(headed)
        return RenderedPage(ARTICLE, 200)

    monkeypatch.setattr(core, "_render_via_playwright", fake_render)
    result = core.fetch_url("https://x.test/", headed=ALLOW_X)
    assert result.status_code == 200
    assert result.error_kind is None
    assert seen == [ALLOW_X]


@pytest.mark.parametrize("status", [401, 429])
def test_fetch_url_does_not_render_a_login_or_rate_limit(monkeypatch, status) -> None:
    _http(monkeypatch, status)

    def no_render(*_args, **_kwargs):
        raise AssertionError("must not render")

    monkeypatch.setattr(core, "_render_via_playwright", no_render)
    with pytest.raises(IoError, match=f"HTTP {status}"):
        core.fetch_url("https://x.test/", headed=ALLOW_X)


def test_fetch_url_fails_when_even_headed_chrome_stays_walled(monkeypatch) -> None:
    _http(monkeypatch, 403)
    walled = RenderedPage(html=DATADOME, status_code=403)
    _wire(monkeypatch, headless=walled, headed_answer=walled)
    with pytest.raises(IoError, match="HTTP 403"):
        core.fetch_url("https://x.test/", headed=ALLOW_X)


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://www.example.org/x", True),
        ("https://example.org/x", True),
        ("https://shop.www.example.org/x", True),
        ("https://other.example.org/x", False),
        ("https://www2.example.org/x", False),
        ("https://org/x", False),
    ],
)
def test_a_www_permission_also_covers_the_bare_domain_only(url, allowed) -> None:
    assert HeadedFetch.for_url("https://www.example.org/").allows(url) is allowed
