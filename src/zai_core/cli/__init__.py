"""Shared CLI construction for zai-core module capabilities.

The hand-written `Registry`/`flag`/`positional` layer that used to live here was
a second implementation of what `zcap` already provides. It was removed once
`prov` migrated to `ModuleCapability`; `zcap.Capability` is now the only CLI
substrate in the backbone and its consumers.
"""

from zai_core.cli.module import ModuleCapability, StageAdapter, StageBinding

__all__ = [
    "ModuleCapability",
    "StageAdapter",
    "StageBinding",
]
