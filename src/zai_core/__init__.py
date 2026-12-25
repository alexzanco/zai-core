"""Shared deterministic substrate for zai-core modules.

``import zai_core`` stays light: it loads neither zcap, the jail nor a model
adapter. Names and submodules that need them load on first use.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING

from zai_core.errors import FetchQualityError, IoError, ValidationError, ZaiCoreError
from zai_core.gate import judge_check, judge_named_check
from zai_core.rubric import load_rubric

if TYPE_CHECKING:
    from zai_core.adapters import ADAPTERS

__all__ = [
    "ADAPTERS",
    "FetchQualityError",
    "IoError",
    "ValidationError",
    "ZaiCoreError",
    "judge_check",
    "judge_named_check",
    "load_rubric",
]

# Names that live in a module which is loaded on first use.
_LAZY = {"ADAPTERS": "zai_core.adapters"}
# Submodules reachable as `zai_core.<name>` after a plain `import zai_core`.
_SUBMODULES = frozenset(
    {"adapters", "atomic", "judge", "netguard", "provenance", "sandbox", "state"}
)


def __getattr__(name: str) -> object:
    if name in _SUBMODULES:
        return import_module(f"zai_core.{name}")
    if name in _LAZY:
        value = getattr(import_module(_LAZY[name]), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module 'zai_core' has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__) | _SUBMODULES)
