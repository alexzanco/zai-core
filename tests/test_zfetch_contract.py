from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime

import pytest

import zai_core.zfetch.capability as capability
from zai_core.fetch import FetchResult


def _invoke(args: list[str]) -> tuple[int, dict]:
    result = capability.zfetch.cli().invoke([*args, "--json"])
    stream = result.stdout or result.stderr
    assert stream
    return result.exit_code, json.loads(stream)


def _result() -> FetchResult:
    content = b"<html><body>example</body></html>"
    return FetchResult(
        content=content,
        content_hash=hashlib.sha256(content).hexdigest(),
        text_hash=hashlib.sha256(b"example text").hexdigest(),
        medium="html",
        suffix=".html",
        title="Example",
        language="en",
        text="example text",
        error_kind=None,
        fetched_at=datetime.now(UTC).isoformat(),
        status_code=200,
    )


def test_agent_context_contract() -> None:
    code, payload = _invoke(["agent-context"])
    assert code == 0
    result = payload["result"]
    assert payload["contract"] == "zcap.v3"
    assert result["schema_version"] == 4
    assert result["contract_version"] == "zcap-cli.v1"
    assert result["exit_codes"]["not_found"] == 3
    assert {command["operation"] for command in result["commands"]} == {
        "fetch",
        "get",
        "list",
        "site.inspect",
        "site.discover",
        "agent-context",
        "config.list",
        "config.get",
        "doctor",
    }


def test_workspace_is_explicit() -> None:
    code, payload = _invoke(["list"])
    assert code == 2
    assert "--data-dir" in payload["error"]["message"]
    assert "ZFETCH_DATA_DIR" in payload["error"]["message"]


def test_fetch_is_idempotent_by_url(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capability, "fetch_url", lambda _url, **_kwargs: _result())
    args = ["fetch", "--url", "https://example.com", "--data-dir", str(tmp_path)]

    first_code, first = _invoke(args)
    second_code, second = _invoke(args)

    assert first_code == second_code == 0
    assert first["result"]["existing"] is False
    assert second["result"]["existing"] is True
    assert first["result"]["id"] == second["result"]["id"]
    assert (tmp_path / first["result"]["raw_path"]).read_bytes() == _result().content


def test_fetch_is_not_headed_unless_asked(tmp_path, monkeypatch) -> None:
    seen: list[object] = []

    def fake_fetch(_url, **kwargs):
        seen.append(kwargs.get("headed"))
        return _result()

    monkeypatch.setattr(capability, "fetch_url", fake_fetch)
    base = ["fetch", "--data-dir", str(tmp_path)]
    assert _invoke([*base, "--url", "https://www.captcha.example/a"])[0] == 0
    code, _ = _invoke(
        [*base, "--url", "https://www.captcha.example/b", "--headed"]
        + ["--human-captcha-seconds", "90"]
    )
    assert code == 0
    assert seen[0] is None
    assert seen[1].hosts == frozenset({"www.captcha.example"})
    assert seen[1].human_captcha_seconds == 90


def test_a_human_captcha_wait_needs_headed(tmp_path) -> None:
    code, payload = _invoke(
        ["fetch", "--url", "https://x.test/", "--data-dir", str(tmp_path)]
        + ["--human-captcha-seconds", "30"]
    )
    assert code == 2
    assert "--headed" in payload["error"]["message"]
