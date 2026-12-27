from __future__ import annotations

import stat

import pytest

from zai_core.atomic import write_bytes_atomic, write_text_atomic

WRITERS = [(write_text_atomic, "new"), (write_bytes_atomic, b"new")]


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


@pytest.mark.parametrize("write,content", WRITERS, ids=["text", "bytes"])
@pytest.mark.parametrize("mode", [0o644, 0o664, 0o755, 0o400])
def test_replacing_a_file_keeps_its_mode(tmp_path, write, content, mode) -> None:
    target = tmp_path / "shared"
    target.write_bytes(b"old")
    target.chmod(mode)
    write(target, content)
    assert stat.S_IMODE(target.stat().st_mode) == mode
    assert target.read_bytes() == b"new"


@pytest.mark.parametrize("write,content", WRITERS, ids=["text", "bytes"])
def test_a_new_file_is_private(tmp_path, write, content) -> None:
    target = tmp_path / "new"
    write(target, content)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.parametrize("write,content", WRITERS, ids=["text", "bytes"])
def test_a_replaced_symlink_does_not_lend_its_mode(tmp_path, write, content) -> None:
    other = tmp_path / "other"
    other.write_bytes(b"other")
    other.chmod(0o644)
    target = tmp_path / "link"
    target.symlink_to(other)
    write(target, content)
    assert not target.is_symlink()
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert other.read_bytes() == b"other"
