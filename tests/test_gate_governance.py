from __future__ import annotations

from dataclasses import replace

import pytest

from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck
from zai_core.gate_governance import inventory_findings, validate_inventory


def _check() -> NamedCheck:
    return NamedCheck(
        "schema-valid",
        "deterministic",
        lambda _raw, _ctx: [],
        revision="v1",
        tier="schema",
        earned_by="DECISIONS.md#2026-07-19-schema-miss",
        fixture_ref="tests/test_gate_governance.py",
    )


def test_accepts_complete_existing_provenance() -> None:
    validate_inventory([_check()], repository_root=".")


@pytest.mark.parametrize("field", ["tier", "earned_by", "fixture_ref"])
def test_rejects_missing_provenance(field: str) -> None:
    check = replace(_check(), **{field: None})
    with pytest.raises(ValidationError, match=field):
        validate_inventory([check], repository_root=".")


def test_rejects_invalid_formats_and_missing_fixture() -> None:
    check = replace(
        _check(),
        revision="latest",
        earned_by="trust me",
        fixture_ref="tests/absent.py",
    )
    fields = {item.field for item in inventory_findings([check], repository_root=".")}
    assert fields == {"earned_by", "fixture_ref", "revision"}


def test_rejects_judgment_shaped_deterministic_tier() -> None:
    with pytest.raises(ValidationError, match="cannot use the judgment tier"):
        validate_inventory([replace(_check(), tier="judgment")], repository_root=".")


def test_rejects_invalid_sampling_policy() -> None:
    for value in (0, 6, True, "2"):
        check = replace(_check(), kind="llm", tier="judgment", samples=value)
        with pytest.raises(ValidationError, match="samples"):
            validate_inventory([check], repository_root=".")
