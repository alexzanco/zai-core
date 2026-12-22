"""Seeded author credentials are private copies, never binds to host state.

The jailed author gets a fresh, empty HOME, so AGY resolved its model ~190ms
before D-Bus auth completed and silently downgraded the workflow's pinned model
(2026-08-06 rehearsal, `agy.log:1`). Seeding the existing OAuth token fixes the
race. It must stay a copy: a bind would hand the confined process write access to
the host's real credential file, and the copy must die with the capture root.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from zai_core.sandbox.supervisor import SupervisorError, _prepare_capture_root

TOKEN_DESTINATION = ".gemini/antigravity-cli/antigravity-oauth-token"


def _capture_root(tmp_path: Path) -> Path:
    root = tmp_path / "capture"
    root.mkdir(mode=0o700)
    return root


def _token(tmp_path: Path, body: str = "host-token") -> Path:
    source = tmp_path / "antigravity-oauth-token"
    source.write_text(body, encoding="utf-8")
    return source


def test_seed_is_copied_private_and_not_linked_to_the_host_file(
    tmp_path: Path,
) -> None:
    source = _token(tmp_path)
    root = _prepare_capture_root(
        _capture_root(tmp_path), [f"{source}:{TOKEN_DESTINATION}"]
    )

    seeded = root / "author-home" / TOKEN_DESTINATION
    assert seeded.read_text(encoding="utf-8") == "host-token"
    assert stat.S_IMODE(seeded.stat().st_mode) == 0o600
    assert not seeded.is_symlink()
    # A copy, not a bind or a hard link: writing through the jail's view must not
    # reach the host credential.
    assert seeded.stat().st_ino != source.stat().st_ino
    seeded.write_text("author-scribbled", encoding="utf-8")
    assert source.read_text(encoding="utf-8") == "host-token"


def test_seeding_creates_missing_parents_inside_author_home(tmp_path: Path) -> None:
    source = _token(tmp_path)
    root = _prepare_capture_root(
        _capture_root(tmp_path), [f"{source}:{TOKEN_DESTINATION}"]
    )

    seeded = root / "author-home" / TOKEN_DESTINATION
    assert seeded.is_file()
    assert seeded.resolve().is_relative_to((root / "author-home").resolve())


def test_no_seed_files_leaves_an_empty_author_home(tmp_path: Path) -> None:
    root = _prepare_capture_root(_capture_root(tmp_path))

    author_home = root / "author-home"
    assert sorted(child.name for child in author_home.iterdir()) == [
        ".cache",
        ".config",
        ".local",
    ]


@pytest.mark.parametrize(
    "destination",
    [
        "/etc/passwd",
        "../escape",
        ".gemini/../../escape",
    ],
)
def test_seed_destinations_that_escape_author_home_are_refused(
    tmp_path: Path, destination: str
) -> None:
    source = _token(tmp_path)

    with pytest.raises(SupervisorError):
        _prepare_capture_root(_capture_root(tmp_path), [f"{source}:{destination}"])


def test_a_symlinked_seed_source_is_refused(tmp_path: Path) -> None:
    real = _token(tmp_path)
    link = tmp_path / "linked-token"
    link.symlink_to(real)

    with pytest.raises(SupervisorError):
        _prepare_capture_root(_capture_root(tmp_path), [f"{link}:{TOKEN_DESTINATION}"])


def test_a_missing_seed_source_is_refused(tmp_path: Path) -> None:
    missing = tmp_path / "absent-token"

    with pytest.raises(SupervisorError):
        _prepare_capture_root(
            _capture_root(tmp_path), [f"{missing}:{TOKEN_DESTINATION}"]
        )


def test_a_seed_without_a_destination_separator_is_refused(tmp_path: Path) -> None:
    source = _token(tmp_path)

    with pytest.raises(SupervisorError):
        _prepare_capture_root(_capture_root(tmp_path), [str(source)])


def test_seeding_a_directory_source_is_refused(tmp_path: Path) -> None:
    directory = tmp_path / "a-directory"
    directory.mkdir()

    with pytest.raises(SupervisorError):
        _prepare_capture_root(
            _capture_root(tmp_path), [f"{directory}:{TOKEN_DESTINATION}"]
        )


def test_capture_root_must_be_empty_and_private(tmp_path: Path) -> None:
    reused = tmp_path / "reused"
    reused.mkdir(mode=0o700)
    (reused / "leftover").write_text("previous run", encoding="utf-8")
    with pytest.raises(SupervisorError):
        _prepare_capture_root(reused)

    world_readable = tmp_path / "world-readable"
    world_readable.mkdir(mode=0o755)
    os.chmod(world_readable, 0o755)
    with pytest.raises(SupervisorError):
        _prepare_capture_root(world_readable)


def test_explicit_reuse_preserves_private_author_state(tmp_path: Path) -> None:
    root = _prepare_capture_root(_capture_root(tmp_path))
    state = root / "author-home/.gemini/antigravity-cli/brain/session"
    state.mkdir(parents=True)
    (state / "marker").write_text("synthetic state", encoding="utf-8")

    with pytest.raises(SupervisorError, match="non-reusable"):
        _prepare_capture_root(root)
    assert _prepare_capture_root(root, reuse=True) == root
    assert (state / "marker").read_text(encoding="utf-8") == "synthetic state"


def test_reuse_rejects_seed_and_unsafe_home(tmp_path: Path) -> None:
    root = _prepare_capture_root(_capture_root(tmp_path))
    source = _token(tmp_path)
    with pytest.raises(SupervisorError, match="cannot be seeded"):
        _prepare_capture_root(root, [f"{source}:{TOKEN_DESTINATION}"], reuse=True)

    config = root / "author-home/.config"
    config.rmdir()
    config.symlink_to(tmp_path)
    with pytest.raises(SupervisorError, match="symlink"):
        _prepare_capture_root(root, reuse=True)
    config.unlink()
    config.mkdir(mode=0o755)
    with pytest.raises(SupervisorError, match="owned private"):
        _prepare_capture_root(root, reuse=True)

    config.chmod(0o700)
    home = root / "author-home"
    home.rename(root / "moved-home")
    home.symlink_to(root / "moved-home")
    with pytest.raises(SupervisorError, match="symlink"):
        _prepare_capture_root(root, reuse=True)
