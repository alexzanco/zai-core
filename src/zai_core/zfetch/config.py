"""Configuration for the standalone zfetch capability."""

from pathlib import Path

from pydantic import BaseModel


class ZfetchConfig(BaseModel):
    """Optional defaults for an invocation-scoped zfetch workspace."""

    data_dir: Path | None = None
