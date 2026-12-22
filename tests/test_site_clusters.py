from zai_core.site.clusters import (
    bucket_urls_by_cluster,
    cluster_groups,
    detect_hot_paths,
)


def test_cluster_rules_and_summary_order() -> None:
    urls = [
        "https://example.com/2026/a",
        "https://example.com/one",
        "https://example.com/blog/a",
        "https://example.com/blog/b",
        "https://example.com/blog/c",
    ]
    groups = cluster_groups(urls)
    assert groups["/2026/a/"] == ["https://example.com/2026/a"]
    assert groups["/"] == ["https://example.com/one"]
    summaries = bucket_urls_by_cluster(
        urls, {"https://example.com/blog/b": "2026-07-18"}
    )
    assert summaries[0].prefix == "/blog/"
    assert summaries[0].sample_urls[0].endswith("/blog/b")
    assert summaries[0].newest_lastmod == "2026-07-18"


def test_hot_path_kinds() -> None:
    blog = [f"https://example.com/blog/{index}" for index in range(4)]
    archive = [f"https://example.com/docs/{index}" for index in range(8)]
    static = [f"https://example.com/team/{index}" for index in range(4)]
    hot = detect_hot_paths([*blog, *archive, *static])
    kinds = {item.prefix: item.kind for item in hot}
    assert kinds == {
        "/blog/": "feed",
        "/docs/": "archive",
        "/team/": "static",
    }
