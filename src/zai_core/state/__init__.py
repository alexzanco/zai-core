"""Public facade for framework-owned stage state."""

from __future__ import annotations

from zai_core.state._ledger import SINGLETON_ITEM_KEY, RestrictedWriter
from zai_core.state.migrations import ensure_state_schema
from zai_core.state.runtime import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageEvaluationResult,
    StageReport,
    StageRuntime,
    VerdictRecord,
)

__all__ = [
    "SINGLETON_ITEM_KEY",
    "RestrictedWriter",
    "StageCommitRequest",
    "StageEvaluationRequest",
    "StageEvaluationResult",
    "StageReport",
    "StageRuntime",
    "VerdictRecord",
    "ensure_state_schema",
]
