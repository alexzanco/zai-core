"""Shared CLI construction for zai-core module capabilities.

`zcap.Capability` is the only CLI substrate: it owns declarations, the output
envelope and exit codes. This package adds the stage gate operations.
"""

from zai_core._extras import require_extra

require_extra("cli", ("zcap",))

from zai_core.cli.module import (  # noqa: E402
    ModuleCapability,
    StageAdapter,
    StageBinding,
)

__all__ = [
    "ModuleCapability",
    "StageAdapter",
    "StageBinding",
]
