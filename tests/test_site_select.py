from zai_core.site.select import cluster_balanced_urls


def test_round_robin_include_exclude_tail_and_shallow_first() -> None:
    a = [
        "https://example.com/a/deep/one",
        "https://example.com/a/two",
        "https://example.com/a/three",
        "https://example.com/a/four",
    ]
    b = [f"https://example.com/b/{index}" for index in range(4)]
    tail = ["https://example.com/lone"]
    result = cluster_balanced_urls([*a, *b, *tail], {}, min_cluster_size=4)
    assert result[:5] == [a[1], b[0], tail[0], a[2], b[1]]
    assert cluster_balanced_urls(
        [*a, *b], {}, include=("/a",), exclude=("/a/three",)
    ) == [a[1], a[3], a[0]]
