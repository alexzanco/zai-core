"""Stable identities for semantic gate evaluations."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from typing import Any

# Opaque revision tags hashed into every gate-definition fingerprint. They keep
# their pre-0.8 spelling on purpose: renaming them would change every
# fingerprint and silently void the stored green/red verdicts a store would
# otherwise reuse (each miss re-runs a paid judge). They are not contract ids.
_CONTRACT_REVISION = "zanco-verdict.v1"
_GATE_RUNNER_REVISION = "zanco-gate.v2"
# How a judge turns a rubric and an artifact into a verdict: prompt, output
# schema, sample merge and engine invocation. Only llm checks carry it. Bump it
# when such a change can change a verdict: each is then judged again, once.
_JUDGE_RUNTIME_REVISION = "judge.v1"


def _fingerprint(value: object) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def gate_definition_fingerprint(
    *,
    module: str,
    stage: str,
    checks: Sequence[object],
    contract_revision: str = _CONTRACT_REVISION,
    gate_runner_revision: str = _GATE_RUNNER_REVISION,
    output_schema_revision: str = _CONTRACT_REVISION,
    input_projection_revision: str = "v1",
) -> str:
    """Fingerprint an explicitly versioned gate definition.

    Checks deliberately provide their own revisions.  Hashing callable source is
    neither stable across packaging nor a substitute for an earned revision.
    """
    normalized: list[dict[str, Any]] = []
    for check in checks:
        if isinstance(check, Mapping):
            item = dict(check)
        else:
            item = {
                "id": getattr(check, "id"),
                "kind": getattr(check, "kind"),
                "revision": getattr(check, "revision", "v1"),
                "tier": getattr(check, "tier", None),
                "earned_by": getattr(check, "earned_by", None),
                "fixture_ref": getattr(check, "fixture_ref", None),
                "rubric_hash": getattr(check, "rubric_hash", None),
                "provider": getattr(check, "provider", None),
                "model": getattr(check, "model", None),
                "effort": getattr(check, "effort", None),
                "samples": getattr(check, "samples", None),
            }
        normalized.append(
            {
                "id": item["id"],
                "kind": item["kind"],
                "revision": item.get("revision", "v1"),
                "tier": item.get("tier"),
                "earnedBy": item.get("earned_by", item.get("earnedBy")),
                "fixtureRef": item.get("fixture_ref", item.get("fixtureRef")),
                "rubricHash": item.get("rubric_hash", item.get("rubricHash")),
                "provider": item.get("provider"),
                "model": item.get("model"),
                "effort": item.get("effort"),
                "samples": item.get("samples"),
            }
        )
        if item["kind"] == "llm":
            normalized[-1]["judgeRuntime"] = _JUDGE_RUNTIME_REVISION
    return _fingerprint(
        {
            "contractRevision": contract_revision,
            "gateRunnerRevision": gate_runner_revision,
            "module": module,
            "stage": stage,
            "checks": normalized,
            "outputSchemaRevision": output_schema_revision,
            "inputProjectionRevision": input_projection_revision,
        }
    )


def semantic_input_fingerprint(inputs: Mapping[str, str] | None = None) -> str:
    """Fingerprint declared immutable semantic inputs by name and content hash."""
    return _fingerprint({"inputs": dict(sorted((inputs or {}).items()))})


__all__ = ["gate_definition_fingerprint", "semantic_input_fingerprint"]
