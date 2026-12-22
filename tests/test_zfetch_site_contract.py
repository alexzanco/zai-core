from __future__ import annotations

import json

import zai_core.zfetch.capability as capability
from zai_core.site.models import (
    DiscoveredUrl,
    RobotsResult,
    SiteDiscovery,
    SiteInspection,
    SitemapHealth,
)


def _invoke(args: list[str]) -> tuple[int, dict]:
    result = capability.zfetch.cli().invoke([*args, "--json"])
    stream = result.stdout or result.stderr
    assert stream
    return result.exit_code, json.loads(stream)


def _health() -> SitemapHealth:
    return SitemapHealth("fresh", 1, 1, "2026-07-18", "2026-07-18T00:00:00Z", 0)


def _robots() -> RobotsResult:
    return RobotsResult("fetched", "https://example.com/robots.txt", ())


def test_agent_context_lists_nested_verbs_and_limit_default() -> None:
    code, payload = _invoke(["agent-context", "--command", "site discover"])
    assert code == 0
    command = payload["result"]["commands"][0]
    assert command["operation"] == "site.discover"
    limit = next(item for item in command["flags"] if item["name"] == "--limit")
    assert limit["default"] == 500


def test_site_inspect_without_workspace_is_inline_and_read_only(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("ZFETCH_DATA_DIR", raising=False)
    monkeypatch.setattr(
        capability,
        "inspect_site",
        lambda _url: SiteInspection(
            "https://example.com",
            "https://example.com",
            _robots(),
            _health(),
            (),
            None,
            "2026-07-18T00:00:00Z",
        ),
    )
    code, payload = _invoke(["site", "inspect", "--url", "example.com"])
    assert code == 0
    assert payload["result"]["base_url"] == "https://example.com"
    assert not (tmp_path / "sources.sqlite").exists()


def test_large_discovery_spills_without_creating_store(tmp_path, monkeypatch) -> None:
    urls = tuple(
        DiscoveredUrl(
            f"https://example.com/articles/{index}-{'x' * 30}", "sitemap", None
        )
        for index in range(200)
    )
    monkeypatch.setenv("ZCAP_STATE_HOME", str(tmp_path))
    monkeypatch.setattr(
        capability,
        "discover_site",
        lambda _url, **_kwargs: SiteDiscovery(
            "https://example.com",
            urls,
            1,
            0,
            (),
            (),
            _health(),
            _robots(),
            True,
        ),
    )
    code, payload = _invoke(["site", "discover", "--url", "example.com"])
    assert code == 0
    receipt = payload["result"]
    assert set(receipt) == {"path", "hash", "bytes"}
    spill_path = tmp_path / "zfetch" / "results" / receipt["path"].split("/")[-1]
    spilled = json.loads(spill_path.read_text())
    assert spilled["truncated"] is True
    assert "--path-prefix" in spilled["hint"]
    assert not (tmp_path / "sources.sqlite").exists()
