"""Site discovery finds the right pages with a bounded number of requests."""

from __future__ import annotations

import multiprocessing
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import UTC, datetime

import pytest

import zai_core.zfetch.capability as capability
from zai_core.fetch import FetchResult
from zai_core.site.feeds import discover_feed_urls
from zai_core.site.sitemap import MAX_SITEMAP_DOCUMENTS, bfs_discover, walk_sitemaps
from zai_core.site.transport import FetchedText
from zai_core.zfetch import store

# --- REV2-R3-013: relative links ----------------------------------------------


@pytest.mark.parametrize(
    ("start", "final", "expected"),
    [
        # A directory page: the slash is part of the base.
        ("https://a.example/docs/", None, "https://a.example/docs/intro.html"),
        # A redirected page: links belong to where it ended up.
        (
            "https://a.example/docs",
            "https://a.example/v2/docs/",
            "https://a.example/v2/docs/intro.html",
        ),
    ],
)
def test_relative_links_resolve_against_the_final_url(start, final, expected) -> None:
    def fetch(url: str) -> FetchedText:
        html = '<a href="intro.html">x</a>' if url == start else None
        extra = {"final_url": final} if final else {}
        return FetchedText(200 if html else 404, html, False, **extra)

    assert expected in bfs_discover(start, limit=10, fetch_text=fetch)


def test_an_advertised_feed_resolves_against_the_homepage_final_url() -> None:
    asked = []

    def fetch(url: str) -> FetchedText:
        asked.append(url)
        if url == "https://a.example":
            html = '<link rel="alternate" type="application/rss+xml" href="rss.xml">'
            return FetchedText(200, html, False, final_url="https://a.example/en/")
        return FetchedText(404, None, False)

    discover_feed_urls("https://a.example", fetch_text=fetch)
    assert "https://a.example/en/rss.xml" in asked


# --- REV2-R3-014: request limits ----------------------------------------------


def _counting(pages):
    asked = []

    def fetch(url: str) -> FetchedText:
        asked.append(url)
        text = pages(url)
        return FetchedText(200 if text else 404, text, False)

    return fetch, asked


def test_failing_sitemaps_count_against_the_limit() -> None:
    children = "".join(
        f"<sitemap><loc>https://a.example/{n}.xml</loc></sitemap>" for n in range(5000)
    )
    index = f"<sitemapindex>{children}</sitemapindex>"
    fetch, asked = _counting(
        lambda url: index if url.endswith("/sitemap.xml") else None
    )
    walk_sitemaps("https://a.example", fetch_text=fetch)
    assert len(asked) <= MAX_SITEMAP_DOCUMENTS


def test_many_robots_seeds_neither_fan_out_nor_hide_the_default_sitemap() -> None:
    fetch, asked = _counting(
        lambda url: (
            "<urlset><url><loc>https://a.example/p</loc></url></urlset>"
            if url == "https://a.example/sitemap.xml"
            else None
        )
    )
    seeds = [f"https://elsewhere.example/{n}.xml" for n in range(20_000)]
    walk = walk_sitemaps("https://a.example", seeds=seeds, fetch_text=fetch)
    assert len(asked) <= MAX_SITEMAP_DOCUMENTS
    assert walk.urls == ("https://a.example/p",)


def test_advertised_feeds_are_capped() -> None:
    html = "".join(
        f'<link rel="alternate" type="application/rss+xml" href="/f{n}">'
        for n in range(5000)
    )
    fetch, asked = _counting(lambda url: None)
    discover_feed_urls("https://a.example", homepage_html=html, fetch_text=fetch)
    assert len(asked) <= 30


# --- REV-L8-005: per-host limit ------------------------------------------------


@pytest.mark.parametrize(("kwargs", "allowed"), [({}, 1), ({"per_host_limit": 3}, 3)])
def test_feed_probes_respect_the_per_host_limit(kwargs, allowed) -> None:
    lock, running, peak = threading.Lock(), [0], [0]

    def fetch(url: str) -> FetchedText:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.02)
        with lock:
            running[0] -= 1
        return FetchedText(404, None, False)

    discover_feed_urls(
        "https://a.example", homepage_html="<p>", fetch_text=fetch, **kwargs
    )
    assert peak[0] == allowed


def test_a_delay_spaces_requests_to_one_host() -> None:
    started = []

    def fetch(url: str) -> FetchedText:
        started.append(time.monotonic())
        return FetchedText(404, None, False)

    discover_feed_urls(
        "https://a.example",
        homepage_html="<p>",
        fetch_text=fetch,
        request_delay=0.05,
    )
    gaps = [b - a for a, b in zip(started, started[1:])]
    assert min(gaps) >= 0.045


# --- REV2-R3-021: a bad stored result is not final ----------------------------


def _result(error_kind: str | None, text: str) -> FetchResult:
    return FetchResult(
        content=text.encode(),
        content_hash=f"{abs(hash(text)):064x}"[:64],
        text_hash="0" * 64,
        medium="html",
        suffix=".html",
        title=None,
        language=None,
        text=text,
        error_kind=error_kind,
        fetched_at=datetime.now(UTC).isoformat(),
        status_code=200,
    )


def _zfetch(tmp_path, monkeypatch, results, *flags):
    monkeypatch.setattr(capability, "fetch_url", lambda url, **_kw: results.pop(0))
    return capability.fetch(
        capability.FetchArgs(
            url="https://a.example",
            data_dir=tmp_path,
            **({"refresh": True} if "refresh" in flags else {}),
        ),
        _Binding(),
    )


class _Binding:
    class value:
        data_dir = None


def test_a_row_with_an_error_kind_is_fetched_again(tmp_path, monkeypatch) -> None:
    thin, good = _result("parse_thin", "loading"), _result(None, "the real page")
    results = [thin, good, replace(good, title="unused")]
    first = _zfetch(tmp_path, monkeypatch, results)
    second = _zfetch(tmp_path, monkeypatch, results)
    third = _zfetch(tmp_path, monkeypatch, results)
    assert (second["id"], second["error_kind"]) == (first["id"], None)
    assert second["existing"] is False
    assert third["existing"] is True and len(results) == 1


def test_refresh_replaces_a_good_row(tmp_path, monkeypatch) -> None:
    results = [_result(None, "old"), _result(None, "new words here")]
    first = _zfetch(tmp_path, monkeypatch, results)
    second = _zfetch(tmp_path, monkeypatch, results, "refresh")
    assert second["id"] == first["id"]
    assert store.get_source(tmp_path, first["id"])["text"] == "new words here"


# --- REV2-R3-022: parallel first use ------------------------------------------


def test_opening_a_workspace_waits_for_a_writer(tmp_path) -> None:
    other = sqlite3.connect(tmp_path / "sources.sqlite", check_same_thread=False)
    other.execute("BEGIN EXCLUSIVE")
    other.execute("CREATE TABLE held (x)")
    release = threading.Timer(0.3, other.commit)
    release.start()
    try:
        store._connect(tmp_path).close()
    finally:
        release.join()
        other.close()


def _open(path, barrier, failures) -> None:
    barrier.wait()
    try:
        store._connect(path).close()
    except Exception as exc:
        failures.put(str(exc))


def test_parallel_first_opens_all_succeed(tmp_path) -> None:
    context = multiprocessing.get_context("fork")
    failures = context.Queue()
    for round_ in range(10):
        barrier = context.Barrier(8)
        workers = [
            context.Process(
                target=_open, args=(tmp_path / str(round_), barrier, failures)
            )
            for _ in range(8)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
    assert failures.empty(), failures.get()
