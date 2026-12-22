from zai_core.site.links import extract_link_candidates


def test_link_kinds_handles_phones_and_zone_merge() -> None:
    html = """
    <body>
      <a href="https://shop.example.com/x">shop</a>
      <a href="https://external.test/a">external</a>
      <a href="https://t.me/example">telegram</a>
      <a href="https://t.me/+49123456789">phone</a>
      <a href="https://www.example.com/internal">same site</a>
    </body>
    <nav><a href="https://external.test/b">external again</a></nav>
    """
    candidates = extract_link_candidates(html, base_url="https://example.com")
    assert {item.kind for item in candidates} == {
        "subdomain",
        "external",
        "social",
    }
    telegram = [
        item for item in candidates if item.platform == "telegram" and item.handle
    ][0]
    phone = [item for item in candidates if item.phone][0]
    external = [item for item in candidates if item.kind == "external"][0]
    assert telegram.handle == "@example"
    assert phone.handle is None
    assert phone.phone == "+49123456789"
    assert external.occurrences == 2
    assert external.source_zone == "nav"


def test_contact_candidates_from_tel_and_mailto() -> None:
    html = """
    <body>
      <a href="tel:+49 (30) 123-4567">call</a>
      <a href="mailto:Info@Example.com?subject=Hello">mail</a>
      <a href="mailto:broken-address">bad mail</a>
      <a href="tel:12">bad phone</a>
    </body>
    <footer><a href="tel:+49301234567">call again</a></footer>
    """
    candidates = extract_link_candidates(html, base_url="https://example.com")
    assert all(item.kind == "contact" for item in candidates)
    phone = [item for item in candidates if item.phone][0]
    email = [item for item in candidates if item.email][0]
    assert phone.phone == "+49301234567"
    assert phone.url == "tel:+49301234567"
    assert phone.occurrences == 2
    assert phone.source_zone == "footer"
    assert email.email == "info@example.com"
    assert email.url == "mailto:info@example.com"
    assert len(candidates) == 2


def test_linkedin_and_github_handles() -> None:
    html = """
    <body>
      <a href="https://www.linkedin.com/company/acme-gmbh">li company</a>
      <a href="https://de.linkedin.com/in/alex-example">li person</a>
      <a href="https://www.linkedin.com/feed/">li chrome</a>
      <a href="https://github.com/acme-org">gh org</a>
      <a href="https://github.com/features/actions">gh chrome</a>
    </body>
    """
    candidates = extract_link_candidates(html, base_url="https://example.com")
    assert all(item.kind == "social" for item in candidates)
    handles = {item.handle for item in candidates if item.platform == "linkedin"}
    assert handles == {"@acme-gmbh", "@alex-example", None}
    github_handles = {item.handle for item in candidates if item.platform == "github"}
    assert github_handles == {"@acme-org", None}


def test_min_occurrences_and_empty_html() -> None:
    assert extract_link_candidates("", base_url="https://example.com") == []
    assert (
        extract_link_candidates(
            '<a href="https://other.test">one</a>',
            base_url="https://example.com",
            min_occurrences=2,
        )
        == []
    )
