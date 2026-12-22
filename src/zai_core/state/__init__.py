"""Public facade for framework-owned stage state."""

from __future__ import annotations

import functools
import warnings

import zai_core.state._ledger as _ledger
from zai_core.state._ledger import (
    SINGLETON_ITEM_KEY,
    RestrictedWriter,
    commit_guard,
    finish_run,
    open_run,
    stage_instance_id,
)
from zai_core.state.migrations import ensure_state_schema
from zai_core.state.runtime import (
    StageCommitRequest,
    StageEvaluationRequest,
    StageEvaluationResult,
    StageReport,
    StageRuntime,
    VerdictRecord,
)


def _deprecate(fn, replacement):
    @functools.wraps(fn)
    def shim(*args, **kwargs):
        warnings.warn(
            f"{fn.__name__} is deprecated; use {replacement}.",
            DeprecationWarning,
            stacklevel=2,
        )
        return fn(*args, **kwargs)

    return shim


start_attempt = _deprecate(_ledger.start_attempt, "StageRuntime.evaluate")
finish_attempt = _deprecate(_ledger.finish_attempt, "StageRuntime.evaluate")
recover_interrupted_attempts = _deprecate(
    _ledger.recover_interrupted_attempts, "StageRuntime.finish_running_runs"
)
record_artifact = _deprecate(_ledger.record_artifact, "StageRuntime.evaluate")
latest_verdict = _deprecate(_ledger.latest_verdict, "StageRuntime.report")
record_verdict = _deprecate(_ledger.record_verdict, "StageRuntime.evaluate")


__all__ = [
    "SINGLETON_ITEM_KEY",
    "RestrictedWriter",
    "StageCommitRequest",
    "StageEvaluationRequest",
    "StageEvaluationResult",
    "StageReport",
    "StageRuntime",
    "VerdictRecord",
    "commit_guard",
    "ensure_state_schema",
    "finish_attempt",
    "finish_run",
    "latest_verdict",
    "open_run",
    "record_artifact",
    "record_verdict",
    "recover_interrupted_attempts",
    "stage_instance_id",
    "start_attempt",
]
