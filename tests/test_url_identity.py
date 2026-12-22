from zai_core.site.url import canonical_site_key


def test_canonical_site_key_normalizes_identity_variants() -> None:
    pairs = [
        (
            "https://studio-one.example.de/",
            "https://www.studio-one.example.de",
        ),
        (
            "https://www.studio-two.example.de/",
            "https://studio-two.example.de",
        ),
        (
            "http://www.studio-three.example.com/",
            "http://www.studio-three.example.com",
        ),
        (
            "https://www.studio-four.example.de/",
            "https://www.studio-four.example.de",
        ),
    ]
    for left, right in pairs:
        assert canonical_site_key(left) == canonical_site_key(right)


def test_canonical_site_key_discards_transport_details() -> None:
    assert (
        canonical_site_key("https://www.Example.de:443/path/?a=1#fragment")
        == "example.de/path"
    )
    assert canonical_site_key("http://example.de:80") == "example.de"
    assert canonical_site_key("https://example.de:8443/") == "example.de:8443"


def test_canonical_site_key_keeps_distinct_sites_distinct() -> None:
    assert canonical_site_key("https://musikhive.com/") != canonical_site_key(
        "https://tonkunst.space"
    )
