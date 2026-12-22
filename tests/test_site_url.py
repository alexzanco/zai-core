from zai_core.site.url import clean_url, matches_filter, normalize_base_url, same_site


def test_normalization_and_cleaning() -> None:
    assert normalize_base_url("example.com/path") == "https://example.com"
    assert clean_url("https://example.com/path/#part") == "https://example.com/path"


def test_www_hosts_are_equivalent_but_subdomains_are_not() -> None:
    assert same_site("https://www.example.com/a", "example.com")
    assert same_site("https://example.com/a", "www.example.com")
    assert not same_site("https://shop.example.com/a", "example.com")
    assert not same_site("ftp://example.com/a", "example.com")


def test_prefix_and_keyword_filters() -> None:
    url = "https://example.com/news/Summer-Camp"
    assert matches_filter(url, "/news", ["summer"])
    assert not matches_filter(url, "/blog", ["summer"])
    assert not matches_filter(url, "/news", ["winter"])
    assert matches_filter(url, None, None)
