"""Mechanical provenance validation for consumer gate registries."""

from __future__ import annotations

import argparse
import importlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from zai_core.errors import ValidationError

_REVISION = re.compile(r"^(?:v[1-9][0-9]*|sha256:[0-9a-f]{64})$")
EARNED_BY_PATTERN = re.compile(
    r"^(?:[^#\s]+/)?DECISIONS\.md#\d{4}-\d{2}-\d{2}(?:-[a-z0-9-]+)?$"
)
_TIERS = frozenset({"schema", "integrity", "budget", "policy", "judgment"})


@dataclass(frozen=True)
class GovernanceFinding:
    check_id: str
    field: str
    message: str

    def as_dict(self) -> dict[str, str]:
        return {
            "checkId": self.check_id,
            "field": self.field,
            "message": self.message,
        }


def inventory_findings(
    checks: Iterable[object], *, repository_root: str | Path
) -> list[GovernanceFinding]:
    """Return mechanical provenance findings for one flattened registry."""
    root = Path(repository_root).resolve()
    findings: list[GovernanceFinding] = []
    for check in checks:
        check_id = str(getattr(check, "id", getattr(check, "name", "<unknown>")))
        kind = getattr(check, "kind", None)
        samples = getattr(check, "samples", None)
        if samples is not None and (
            kind != "llm"
            or isinstance(samples, bool)
            or not isinstance(samples, int)
            or not 1 <= samples <= 5
        ):
            findings.append(
                GovernanceFinding(
                    check_id, "samples", "samples must be 1 to 5 on LLM checks"
                )
            )
        values = {
            "revision": getattr(check, "revision", None),
            "tier": getattr(check, "tier", None),
            "earned_by": getattr(check, "earned_by", None),
            "fixture_ref": getattr(check, "fixture_ref", None),
        }
        for field, value in values.items():
            if not isinstance(value, str) or not value.strip():
                findings.append(
                    GovernanceFinding(check_id, field, f"{field} is required")
                )
        revision = values["revision"]
        if isinstance(revision, str) and revision and not _REVISION.fullmatch(revision):
            findings.append(
                GovernanceFinding(
                    check_id, "revision", "revision must be vN or sha256:<64 hex>"
                )
            )
        tier = values["tier"]
        if isinstance(tier, str) and tier and tier not in _TIERS:
            findings.append(
                GovernanceFinding(
                    check_id, "tier", f"tier must be one of {sorted(_TIERS)}"
                )
            )
        if kind == "llm" and tier != "judgment":
            findings.append(
                GovernanceFinding(check_id, "tier", "LLM checks require judgment tier")
            )
        if kind == "deterministic" and tier == "judgment":
            findings.append(
                GovernanceFinding(
                    check_id,
                    "tier",
                    "deterministic checks cannot use the judgment tier",
                )
            )
        earned_by = values["earned_by"]
        if (
            isinstance(earned_by, str)
            and earned_by
            and not EARNED_BY_PATTERN.fullmatch(earned_by)
        ):
            findings.append(
                GovernanceFinding(
                    check_id,
                    "earned_by",
                    "earned_by must reference DECISIONS.md#YYYY-MM-DD[-slug]",
                )
            )
        fixture_ref = values["fixture_ref"]
        if isinstance(fixture_ref, str) and fixture_ref:
            fixture_path = fixture_ref.split("::", 1)[0]
            candidate = (root / fixture_path).resolve()
            if root not in candidate.parents or not candidate.is_file():
                findings.append(
                    GovernanceFinding(
                        check_id,
                        "fixture_ref",
                        f"fixture does not exist inside repository: {fixture_path}",
                    )
                )
    return findings


def validate_inventory(
    checks: Iterable[object], *, repository_root: str | Path
) -> None:
    """Raise when a check registry lacks mechanically valid provenance."""
    findings = inventory_findings(checks, repository_root=repository_root)
    if findings:
        raise ValidationError(
            "invalid-gate-inventory",
            "; ".join(
                f"{item.check_id}.{item.field}: {item.message}" for item in findings
            ),
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="zai-core-gate-inventory")
    parser.add_argument("registry", help="Python module:attribute containing checks")
    parser.add_argument("--repository-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    module_name, separator, attribute = args.registry.partition(":")
    if not separator:
        parser.error("registry must use module:attribute")
    value = getattr(importlib.import_module(module_name), attribute)
    findings = inventory_findings(value, repository_root=args.repository_root)
    payload = {"findings": [item.as_dict() for item in findings]}
    print(json.dumps(payload, sort_keys=True))
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = [
    "EARNED_BY_PATTERN",
    "GovernanceFinding",
    "inventory_findings",
    "validate_inventory",
]
