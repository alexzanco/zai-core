"""Content-addressed raw snapshot paths."""

from __future__ import annotations

from pathlib import Path


def _normalize_suffix(suffix: str) -> str:
    suffix = suffix.strip()
    if not suffix:
        return ".html"
    return suffix if suffix.startswith(".") else f".{suffix}"


def relative_raw_path(content_hash: str, suffix: str = ".html") -> str:
    """Return the stable relative path for a content-addressed snapshot."""
    return f"raw/{content_hash}{_normalize_suffix(suffix)}"


def raw_file(
    data_dir: Path,
    content_hash: str,
    suffix: str = ".html",
) -> Path:
    """Return the absolute snapshot path under an explicit data workspace."""
    return Path(data_dir) / relative_raw_path(content_hash, suffix)
