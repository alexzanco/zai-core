"""Shared CLI construction for zai-core module capabilities.

`zcap.Capability` is the only CLI substrate: it owns declarations, the output
envelope and exit codes. This package adds the stage gate operations.
"""

from zai_core.cli.module import ModuleCapability, StageAdapter, StageBinding

__all__ = [
    "ModuleCapability",
    "StageAdapter",
    "StageBinding",
]
