from zai_core.site.robots import fetch_robots, is_allowed
from zai_core.site.transport import FetchedText


def test_fetched_robots_has_sitemap_seeds_and_star_rules() -> None:
    body = "User-agent: *\nDisallow: /private\nSitemap: https://example.com/site.xml\n"
    result, parser = fetch_robots(
        "https://example.com",
        fetch_text=lambda _url: FetchedText(200, body, False),
    )
    assert result.status == "fetched"
    assert result.sitemap_seeds == ("https://example.com/site.xml",)
    assert not is_allowed(parser, "https://example.com/private/page")
    assert is_allowed(parser, "https://example.com/public")


def test_missing_and_unreachable_are_explicit() -> None:
    missing, _ = fetch_robots(
        "https://example.com",
        fetch_text=lambda _url: FetchedText(404, None, False),
    )
    unreachable, parser = fetch_robots(
        "https://example.com",
        fetch_text=lambda _url: FetchedText(0, None, False),
    )
    assert missing.status == "missing"
    assert unreachable.status == "unreachable"
    assert is_allowed(parser, "https://example.com/anything")


def test_fetch_exception_is_unreachable() -> None:
    def fail(_url: str) -> FetchedText:
        raise RuntimeError("network")

    result, _ = fetch_robots("https://example.com", fetch_text=fail)
    assert result.status == "unreachable"
