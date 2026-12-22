from __future__ import annotations

from zai_core.atomic import write_bytes_atomic, write_text_atomic


def test_write_text_atomic_creates_parent_and_replaces_content(tmp_path) -> None:
    target = tmp_path / "nested" / "value.txt"
    write_text_atomic(target, "long original value")
    write_text_atomic(target, "short")
    assert target.read_text(encoding="utf-8") == "short"


def test_write_bytes_atomic_creates_parent_and_replaces_content(tmp_path) -> None:
    target = tmp_path / "nested" / "value.bin"
    write_bytes_atomic(target, b"long original value")
    write_bytes_atomic(target, b"short")
    assert target.read_bytes() == b"short"
