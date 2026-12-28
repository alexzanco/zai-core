"""Load and validate earned LLM judge rubrics."""

from __future__ import annotations

import ast
import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from zai_core.errors import IoError, ValidationError

RUBRIC_CONTRACT_VERSION = "zai-rubric.v1"

# The shape of a rubric's `earnedBy` and of a check's `earned_by`.
EARNED_BY_PATTERN = re.compile(
    r"^(?:[^#\s]+/)?DECISIONS\.md#\d{4}-\d{2}-\d{2}(?:-[a-z0-9-]+)?$"
)
_REQUIRED = {
    "contractVersion",
    "id",
    "description",
    "provider",
    "model",
    "effort",
    "codes",
    "earnedBy",
}
_ALLOWED = _REQUIRED | {
    "upstream",
    "scope",
    "advisoryCodes",
    "samples",
    "sampleRule",
    "allowUnsafeJudge",
}
SAMPLE_RULES = ("all", "any")
_ID_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_CODE_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")


@dataclass(frozen=True)
class Rubric:
    id: str
    description: str
    provider: str
    model: str
    effort: str
    codes: tuple[str, ...]
    scope: str | None
    upstream: tuple[str, ...]
    earned_by: str
    body: str
    file_hash: str
    path: Path
    # Codes a judge may report without failing the gate. The finding is still
    # recorded on the verdict; it just does not block a commit on its own. Use
    # for completeness observations, never for dishonesty. Defaulted and last so
    # a rubric without advisory codes constructs exactly as before.
    advisory_codes: tuple[str, ...] = ()
    samples: int = 1
    # How sampled findings merge: "all" keeps findings every sample shares
    # (a lone reader cannot block); "any" keeps every sample's
    # findings, so one reader's blocking finding blocks.
    sample_rule: str = "all"
    # Opt-in to a judge engine that cannot be run without tools and network
    # (`EngineAdapter.safe_for_untrusted_input` is False: today `antigravity`).
    # The judge refuses such an engine unless the rubric sets this.
    allow_unsafe_judge: bool = False


def _scalar(value: str) -> object:
    value = value.strip()
    if value.startswith("[") and value.endswith("]"):
        try:
            parsed = ast.literal_eval(value)
        except (SyntaxError, TypeError, ValueError):
            parsed = [part.strip() for part in value[1:-1].split(",") if part.strip()]
        return parsed
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        try:
            return ast.literal_eval(value)
        except (SyntaxError, ValueError):
            return value[1:-1]
    value = re.split(r"\s+#", value, maxsplit=1)[0].rstrip()
    if re.fullmatch(r"[0-9]+", value):
        return int(value)
    return value


def _frontmatter(text: str) -> tuple[dict[str, object], str]:
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        raise ValidationError(
            "invalid-rubric-frontmatter", "Rubric must start with YAML frontmatter."
        )
    try:
        end = next(i for i, line in enumerate(lines[1:], 1) if line.strip() == "---")
    except StopIteration as exc:
        raise ValidationError(
            "invalid-rubric-frontmatter", "Rubric frontmatter is not closed."
        ) from exc
    # Taken as the end, it would leave the keys after it in the judge's prompt.
    if not lines[end].startswith("---"):
        raise ValidationError(
            "invalid-rubric-frontmatter",
            f"Line {end + 1} is an indented ---. The line that closes the "
            "frontmatter must not be indented.",
        )
    values: dict[str, object] = {}
    for line in lines[1:end]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        key, separator, value = line.partition(":")
        if not separator or not key.strip():
            raise ValidationError(
                "invalid-rubric-frontmatter",
                f"Unsupported rubric frontmatter line: {line.rstrip()}",
            )
        normalized_key = key.strip()
        if normalized_key in values:
            raise ValidationError(
                "invalid-rubric-frontmatter",
                f"Duplicate rubric frontmatter key: {normalized_key}",
            )
        values[normalized_key] = _scalar(value)
    return values, "".join(lines[end + 1 :]).lstrip("\r\n")


def load_rubric(path: str | Path) -> Rubric:
    """Load a rubric and validate its zai-rubric.v1 frontmatter."""
    rubric_path = Path(path)
    try:
        raw = rubric_path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise IoError(
            "rubric-read-failed", f"Could not read rubric {rubric_path}: {exc}"
        ) from exc
    values, body = _frontmatter(text)
    missing = _REQUIRED - set(values)
    extra = set(values) - _ALLOWED
    if missing or extra:
        detail = []
        if missing:
            detail.append(f"missing {', '.join(sorted(missing))}")
        if extra:
            detail.append(f"unknown {', '.join(sorted(extra))}")
        raise ValidationError("invalid-rubric", "; ".join(detail))
    if values["contractVersion"] != RUBRIC_CONTRACT_VERSION:
        raise ValidationError(
            "invalid-rubric-version",
            f"contractVersion must be {RUBRIC_CONTRACT_VERSION}, "
            f"not {values['contractVersion']!r}.",
            valid_values=[RUBRIC_CONTRACT_VERSION],
        )
    rubric_id = values["id"]
    if not isinstance(rubric_id, str) or not _ID_RE.fullmatch(rubric_id):
        raise ValidationError("invalid-rubric-id", "Rubric id must be kebab-case.")
    if rubric_id != rubric_path.stem:
        raise ValidationError(
            "rubric-id-mismatch", "Rubric id must equal the filename stem."
        )
    for key in ("description", "provider", "model"):
        if not isinstance(values[key], str) or not values[key]:
            raise ValidationError(
                "invalid-rubric", f"Rubric field {key} must be a non-empty string."
            )
    effort = values["effort"]
    if not isinstance(effort, str) or effort not in {"low", "medium", "high"}:
        raise ValidationError(
            "invalid-rubric-effort",
            "Rubric effort must be low, medium, or high.",
            valid_values=["low", "medium", "high"],
        )
    codes = values["codes"]
    if (
        not isinstance(codes, list)
        or not codes
        or not all(isinstance(code, str) and _CODE_RE.fullmatch(code) for code in codes)
        or len(set(codes)) != len(codes)
    ):
        raise ValidationError(
            "invalid-rubric-codes",
            "Rubric codes must be a non-empty, unique list of "
            "UPPER_SNAKE_CASE strings.",
        )
    scope = values.get("scope")
    if scope is not None and (not isinstance(scope, str) or not scope):
        raise ValidationError(
            "invalid-rubric-scope", "Rubric scope must be a non-empty string."
        )
    upstream = values.get("upstream", [])
    if not isinstance(upstream, list) or not all(
        isinstance(item, str) and item for item in upstream
    ):
        raise ValidationError(
            "invalid-rubric-upstream", "Rubric upstream must be a list of strings."
        )
    earned_by = values["earnedBy"]
    if not isinstance(earned_by, str) or not EARNED_BY_PATTERN.fullmatch(earned_by):
        raise ValidationError(
            "invalid-rubric-earned-by",
            "Rubric earnedBy must reference DECISIONS.md#YYYY-MM-DD[-slug].",
        )
    advisory = values.get("advisoryCodes", [])
    if not isinstance(advisory, list) or not all(
        isinstance(code, str) for code in advisory
    ):
        raise ValidationError(
            "invalid-rubric-advisory-codes",
            "Rubric advisoryCodes must be a list of strings.",
        )
    unknown = sorted(set(advisory) - set(codes))
    if unknown:
        raise ValidationError(
            "invalid-rubric-advisory-codes",
            "Rubric advisoryCodes must all appear in codes.",
            valid_values=sorted(codes),
        )
    if advisory and set(advisory) == set(codes):
        raise ValidationError(
            "invalid-rubric-advisory-codes",
            "A rubric whose every code is advisory can never fail; "
            "keep at least one blocking code or delete the rubric.",
        )
    raw_samples = values.get("samples", 1)
    if type(raw_samples) is not int or not 1 <= raw_samples <= 5:
        raise ValidationError(
            "invalid-rubric-samples", "Rubric samples must be an integer from 1 to 5."
        )
    sample_rule = values.get("sampleRule", "all")
    if sample_rule not in SAMPLE_RULES:
        raise ValidationError(
            "invalid-rubric-sample-rule",
            "Rubric sampleRule must be all or any.",
            valid_values=list(SAMPLE_RULES),
        )
    if raw_samples > 1 and "sampleRule" not in values:
        # Either default loses something without a word: `all` a finding only one
        # sample reports, `any` a pass because of one sample's mistake.
        raise ValidationError(
            "invalid-rubric-sample-rule",
            "A rubric with more than one sample must set sampleRule: "
            "all (block on what every sample finds) or "
            "any (block on what one sample finds).",
            valid_values=list(SAMPLE_RULES),
        )
    allow_unsafe = values.get("allowUnsafeJudge", "false")
    if not isinstance(allow_unsafe, str) or allow_unsafe not in {"true", "false"}:
        raise ValidationError(
            "invalid-rubric-allow-unsafe-judge",
            "Rubric allowUnsafeJudge must be true or false.",
            valid_values=["true", "false"],
        )
    if not body.strip():
        raise ValidationError(
            "invalid-rubric", "Rubric body is empty: the judge needs instructions."
        )
    return Rubric(
        id=rubric_id,
        description=str(values["description"]),
        provider=str(values["provider"]),
        model=str(values["model"]),
        effort=str(effort),
        codes=tuple(codes),
        advisory_codes=tuple(advisory),
        samples=raw_samples,
        sample_rule=str(sample_rule),
        allow_unsafe_judge=allow_unsafe == "true",
        scope=scope,
        upstream=tuple(upstream),
        earned_by=earned_by,
        body=body,
        file_hash=f"sha256:{hashlib.sha256(raw).hexdigest()}",
        path=rubric_path,
    )


__all__ = ["EARNED_BY_PATTERN", "Rubric", "load_rubric"]
