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
    from zai_core._claude_judge import claude_judge
    from zai_core.adapters import ADAPTERS
    from zai_core.light import (
        Attempt,
        Draft,
        Reason,
        Result,
        Verdict,
        approve,
        check,
        human,
        reject,
        run,
    )
    from zai_core.producers import Jail, command
    from zai_core.targets import CallbackTarget, FileTarget, SqliteTarget

__all__ = [
    "ADAPTERS",
    "Attempt",
    "CallbackTarget",
    "Draft",
    "FetchQualityError",
    "FileTarget",
    "IoError",
    "Jail",
    "Reason",
    "Result",
    "SqliteTarget",
    "ValidationError",
    "Verdict",
    "ZaiCoreError",
    "approve",
    "check",
    "claude_judge",
    "command",
    "human",
    "judge_check",
    "judge_named_check",
    "load_rubric",
    "reject",
    "run",
]

# Names that live in a module which is loaded on first use.
_LAZY = (
    {
        "ADAPTERS": "zai_core.adapters",
        "claude_judge": "zai_core._claude_judge",
    }
    | {name: "zai_core.producers" for name in ("Jail", "command")}
    | {
        name: "zai_core.light"
        for name in (
            "Attempt",
            "Draft",
            "Reason",
            "Result",
            "Verdict",
            "approve",
            "check",
            "human",
            "reject",
            "run",
        )
    }
    | {
        name: "zai_core.targets"
        for name in ("CallbackTarget", "FileTarget", "SqliteTarget")
    }
)
# Submodules reachable as `zai_core.<name>` after a plain `import zai_core`.
_SUBMODULES = frozenset(
    {
        "adapters",
        "atomic",
        "checks",
        "judge",
        "light",
        "netguard",
        "producers",
        "provenance",
        "sandbox",
        "state",
        "targets",
    }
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
