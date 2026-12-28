from __future__ import annotations

import hashlib

import pytest

from zai_core.errors import ValidationError
from zai_core.rubric import load_rubric


def _write(tmp_path, *, rubric_id="honesty", effort="medium"):
    path = tmp_path / "honesty.md"
    raw = (
        "---\n"
        "contractVersion: zai-rubric.v1\n"
        f"id: {rubric_id}\n"
        "description: Catch false dismissals.\n"
        "provider: antigravity\n"
        "model: haiku\n"
        f"effort: {effort}\n"
        "codes: [FALSE_DISMISSAL, MISLEADING_EXCERPT]\n"
        "upstream: [curate, inspect]\n"
        "earnedBy: DECISIONS.md#2026-07-19-real-miss\n"
        "---\n"
        "Judge the evidence.\n"
    ).encode()
    path.write_bytes(raw)
    return path, raw


def test_loads_frontmatter_body_and_exact_file_hash(tmp_path) -> None:
    path, raw = _write(tmp_path)
    rubric = load_rubric(path)
    assert rubric.id == "honesty"
    assert rubric.upstream == ("curate", "inspect")
    assert rubric.codes == ("FALSE_DISMISSAL", "MISLEADING_EXCERPT")
    assert rubric.body == "Judge the evidence.\n"
    assert rubric.file_hash == f"sha256:{hashlib.sha256(raw).hexdigest()}"
    assert rubric.samples == 1


def test_samples_policy_accepts_two_and_rejects_invalid_values(tmp_path) -> None:
    path, _ = _write(tmp_path)
    original = path.read_text()
    path.write_text(
        original.replace(
            "effort: medium\n", "effort: medium\nsamples: 2\nsampleRule: all\n"
        )
    )
    assert load_rubric(path).samples == 2
    for value in ("0", "6", "true", "2.0", "two", "-1", '"2"'):
        path.write_text(
            original.replace("effort: medium\n", f"effort: medium\nsamples: {value}\n")
        )
        with pytest.raises(ValidationError, match="samples"):
            load_rubric(path)


def test_several_samples_need_a_sample_rule(tmp_path) -> None:
    path, _ = _write(tmp_path)
    original = path.read_text()
    path.write_text(
        original.replace("effort: medium\n", "effort: medium\nsamples: 2\n")
    )
    with pytest.raises(ValidationError, match="must set sampleRule") as caught:
        load_rubric(path)
    assert caught.value.code == "invalid-rubric-sample-rule"
    path.write_text(
        original.replace("effort: medium\n", "effort: medium\nsamples: 1\n")
    )
    assert load_rubric(path).samples == 1


def test_sample_rule_defaults_to_all_and_accepts_any(tmp_path) -> None:
    path, _ = _write(tmp_path)
    assert load_rubric(path).sample_rule == "all"
    original = path.read_text()
    path.write_text(
        original.replace("effort: medium\n", "effort: medium\nsampleRule: any\n")
    )
    assert load_rubric(path).sample_rule == "any"
    for value in ("either", "ALL", "1", "[any]", '""'):
        path.write_text(
            original.replace(
                "effort: medium\n", f"effort: medium\nsampleRule: {value}\n"
            )
        )
        with pytest.raises(ValidationError) as refused:
            load_rubric(path)
        assert refused.value.code == "invalid-rubric-sample-rule"


def test_rejects_filename_mismatch_and_invalid_effort(tmp_path) -> None:
    path, _ = _write(tmp_path, rubric_id="different")
    with pytest.raises(ValidationError, match="filename stem"):
        load_rubric(path)
    path, _ = _write(tmp_path, effort="maximum")
    with pytest.raises(ValidationError, match="low, medium, or high"):
        load_rubric(path)


def test_allows_provider_absent_from_adapter_registry(tmp_path) -> None:
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text().replace("provider: antigravity", "provider: claude-code")
    )
    assert load_rubric(path).provider == "claude-code"


def test_rejects_missing_or_invalid_reason_codes(tmp_path) -> None:
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text().replace("codes: [FALSE_DISMISSAL, MISLEADING_EXCERPT]\n", "")
    )
    with pytest.raises(ValidationError, match="missing codes"):
        load_rubric(path)
    path, _ = _write(tmp_path)
    path.write_text(path.read_text().replace("FALSE_DISMISSAL", "not-a-code"))
    with pytest.raises(ValidationError, match="UPPER_SNAKE_CASE"):
        load_rubric(path)


def test_rejects_missing_earned_by(tmp_path) -> None:
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text().replace("earnedBy: DECISIONS.md#2026-07-19-real-miss\n", "")
    )
    with pytest.raises(ValidationError, match="missing earnedBy"):
        load_rubric(path)


def test_frontmatter_strips_unquoted_comments_but_preserves_earned_by_anchor(
    tmp_path,
) -> None:
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text()
        .replace("effort: medium", "effort: high # temporary")
        .replace(
            "DECISIONS.md#2026-07-19-real-miss",
            "docs/DECISIONS.md#2026-07-19-source-honesty",
        )
    )
    rubric = load_rubric(path)
    assert rubric.effort == "high"
    assert rubric.earned_by == "docs/DECISIONS.md#2026-07-19-source-honesty"


def test_rejects_duplicate_frontmatter_key_and_invalid_earned_by(tmp_path) -> None:
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text().replace("model: haiku\n", "model: haiku\nmodel: opus\n")
    )
    with pytest.raises(ValidationError, match="Duplicate"):
        load_rubric(path)
    path, _ = _write(tmp_path)
    path.write_text(
        path.read_text().replace("DECISIONS.md#2026-07-19-real-miss", "real miss")
    )
    with pytest.raises(ValidationError, match="DECISIONS"):
        load_rubric(path)


def test_advisory_codes_must_be_a_subset_of_codes(tmp_path) -> None:
    path = tmp_path / "r.md"
    path.write_text(
        "---\n"
        "contractVersion: zai-rubric.v1\n"
        "id: r\ndescription: d\nprovider: antigravity\nmodel: m\neffort: medium\n"
        "codes: [A, B]\n"
        "advisoryCodes: [C]\n"
        "earnedBy: DECISIONS.md#2026-08-06\n"
        "---\nbody\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="advisory"):
        load_rubric(path)


def test_a_rubric_cannot_make_every_code_advisory(tmp_path) -> None:
    """An all-advisory rubric can never fail, so it is a silently dead gate."""
    path = tmp_path / "r.md"
    path.write_text(
        "---\n"
        "contractVersion: zai-rubric.v1\n"
        "id: r\ndescription: d\nprovider: antigravity\nmodel: m\neffort: medium\n"
        "codes: [A, B]\n"
        "advisoryCodes: [A, B]\n"
        "earnedBy: DECISIONS.md#2026-08-06\n"
        "---\nbody\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="never fail"):
        load_rubric(path)


def test_allow_unsafe_judge_is_an_explicit_boolean(tmp_path) -> None:
    path, _ = _write(tmp_path)
    assert load_rubric(path).allow_unsafe_judge is False
    original = path.read_text()
    path.write_text(
        original.replace("effort: medium\n", "effort: medium\nallowUnsafeJudge: true\n")
    )
    assert load_rubric(path).allow_unsafe_judge is True
    for value in ("yes", "True", "1", '""'):
        path.write_text(
            original.replace(
                "effort: medium\n", f"effort: medium\nallowUnsafeJudge: {value}\n"
            )
        )
        with pytest.raises(ValidationError) as refused:
            load_rubric(path)
        assert refused.value.code == "invalid-rubric-allow-unsafe-judge"


@pytest.mark.parametrize("body", ["", "\n\n", "   \n\t\n"])
def test_refuses_a_rubric_with_no_instructions(tmp_path, body) -> None:
    path, _ = _write(tmp_path)
    path.write_text(path.read_text().replace("Judge the evidence.\n", body))
    with pytest.raises(ValidationError) as raised:
        load_rubric(path)
    assert raised.value.code == "invalid-rubric"


def _with_lines(tmp_path, old: str, new: str):
    path, _ = _write(tmp_path)
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")
    return path


@pytest.mark.parametrize("indented", ["  ---", "\t---", " --- ", "\u00a0---"])
def test_an_indented_frontmatter_end_is_refused(tmp_path, indented) -> None:
    # It would end the frontmatter early and hand the later keys to the judge.
    path = _with_lines(
        tmp_path,
        "earnedBy: DECISIONS.md#2026-07-19-real-miss\n",
        f"earnedBy: DECISIONS.md#2026-07-19-real-miss\n{indented}\nsampleRule: any\n",
    )
    with pytest.raises(ValidationError) as refused:
        load_rubric(path)
    assert refused.value.code == "invalid-rubric-frontmatter"
    assert "indented" in refused.value.message


def test_an_indented_rule_in_the_body_is_only_text(tmp_path) -> None:
    path = _with_lines(tmp_path, "Judge the evidence.\n", "Judge.\n  ---\n")
    assert load_rubric(path).body == "Judge.\n  ---\n"


@pytest.mark.parametrize(
    "key",
    [
        "contractVersion",
        "id",
        "description",
        "provider",
        "model",
        "effort",
        "scope",
        "earnedBy",
        "samples",
        "sampleRule",
        "allowUnsafeJudge",
    ],
)
@pytest.mark.parametrize("value", ["[a, b]", "[[a]]", "[{[1]}]"])
def test_a_list_for_a_scalar_key_is_a_validation_error(tmp_path, key, value) -> None:
    path, _ = _write(tmp_path)
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    lines = [line for line in lines if not line.startswith(f"{key}:")]
    lines.insert(1, f"{key}: {value}\n")
    path.write_text("".join(lines), encoding="utf-8")
    with pytest.raises(ValidationError):
        load_rubric(path)
