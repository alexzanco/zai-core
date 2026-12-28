"""The published contracts in contracts/ must describe what the code does.

Each test feeds real framework output (or the code's own accepted inputs)
through the matching contract, so code and contract cannot drift apart again.
"""

from __future__ import annotations

import ast
import json
import os
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

import schema_subset
from test_judge import FakeAdapter, _rubric
from zai_core import judge
from zai_core import rubric as rubric_module
from zai_core.adapters import ADAPTERS
from zai_core.errors import ValidationError
from zai_core.gate import NamedCheck, _run_gate
from zai_core.gate_governance import EARNED_BY_PATTERN
from zai_core.judge import JudgeOutcome, _run_judge
from zai_core.state import ensure_state_schema
from zai_core.state._ledger import open_run

ROOT = Path(__file__).parents[1]
CONTRACTS = ROOT / "contracts"
VERDICT_SCHEMA = json.loads(
    (CONTRACTS / "verdict.schema.json").read_text(encoding="utf-8")
)
JUDGE_META = VERDICT_SCHEMA["$defs"]["judgeMeta"]

PASS = ("ok", {"status": "pass", "reasons": []})
FAIL = ("ok", {"status": "fail", "reasons": [{"code": "FALSE_CLAIM", "message": "x"}]})


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    ensure_state_schema(conn)
    open_run(conn, run_id="run-1", module="test-module", workflow="test")
    return conn


def _gate_report(tmp_path: Path, outcome: JudgeOutcome) -> dict[str, object]:
    tmp_path.mkdir(parents=True, exist_ok=True)
    artifact = tmp_path / "gated-artifact.md"
    artifact.write_text("draft")
    _verdict, report = _run_gate(
        _conn(),
        module="test-module",
        stage="draft",
        run_id="run-1",
        attempt=1,
        artifact_path=artifact,
        checks=[
            NamedCheck("schema", "deterministic", lambda _raw, _ctx: []),
            NamedCheck("judge", "llm", lambda _raw, _ctx: outcome),
        ],
    )
    return report


class _QuotaAdapter(FakeAdapter):
    def quota_retry_after(self, engine_meta):
        return 1.0 if engine_meta.get("quota") else None


class _UnsafeAdapter(FakeAdapter):
    safe_for_untrusted_input = False


def _scenarios(tmp_path: Path, monkeypatch) -> dict[str, JudgeOutcome]:
    monkeypatch.setattr("zai_core.judge._sleep", lambda _s: None)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("draft")
    base = _rubric(tmp_path)
    advisory = replace(
        base, codes=("FALSE_CLAIM", "MINOR_NOTE"), advisory_codes=("MINOR_NOTE",)
    )
    note = (
        "ok",
        {"status": "fail", "reasons": [{"code": "MINOR_NOTE", "message": "n"}]},
    )

    def run(name, rubric, results, adapter_cls=FakeAdapter, adapter_id="fake"):
        adapter = adapter_cls(results)
        adapter.id = adapter_id
        return _run_judge(
            rubric, artifact, [], tmp_path / name, {rubric.provider: adapter}
        )

    return {
        "pass": run("pass", base, [PASS]),
        "schema-retry": run("schema-retry", base, [("malformed", None), FAIL]),
        "engine-retry": run(
            "engine-retry", base, [("error", None, {"error": "boom"}), PASS]
        ),
        "quota-wait": run(
            "quota-wait", base, [("error", None, {"quota": True}), PASS], _QuotaAdapter
        ),
        "advisory-only": run("advisory-only", advisory, [note]),
        "samples-any": run(
            "samples-any",
            replace(base, samples=2, sample_rule="any"),
            [FAIL, PASS],
        ),
        "samples-all": run("samples-all", replace(base, samples=2), [FAIL, FAIL]),
        "unsafe-allowed": run(
            "unsafe-allowed",
            replace(base, allow_unsafe_judge=True),
            [PASS],
            _UnsafeAdapter,
        ),
        "unsafe-refused": run("unsafe-refused", base, [PASS], _UnsafeAdapter),
        "missing-adapter": _run_judge(
            replace(base, provider="absent"), artifact, [], tmp_path / "m", {}
        ),
        "engine-error": run("engine-error", base, [("error", None), ("error", None)]),
    }


def test_run_judge_output_matches_verdict_contract(tmp_path, monkeypatch) -> None:
    outcomes = _scenarios(tmp_path, monkeypatch)
    statuses = {name: outcome.status for name, outcome in outcomes.items()}
    assert statuses["advisory-only"] == "pass"
    assert statuses["unsafe-refused"] == "error"
    emitted: set[str] = set()
    for name, outcome in outcomes.items():
        emitted |= set(outcome.judge_meta)
        report = _gate_report(tmp_path / name, outcome)
        try:
            schema_subset.check(report, VERDICT_SCHEMA)
        except AssertionError as exc:
            raise AssertionError(f"scenario {name}: {exc}") from exc
    # The scenarios reach most of the surface; the static scan below covers all.
    assert len(emitted) >= 30


def _judge_meta_keys_in_source() -> set[str]:
    """Every literal key judge.py writes into a judge meta dict."""
    tree = ast.parse(Path(judge.__file__).read_text(encoding="utf-8"))
    meta_names = {"meta", "sample_meta", "attempt_meta"}
    keys: set[str] = set()

    def literal_keys(node: ast.Dict) -> set[str]:
        return {
            key.value
            for key in node.keys
            if isinstance(key, ast.Constant) and isinstance(key.value, str)
        }

    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            if isinstance(node.value, ast.Name) and node.value.id in meta_names:
                if isinstance(node.slice, ast.Constant):
                    keys.add(node.slice.value)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            if isinstance(owner, ast.Name) and owner.id in meta_names:
                for arg in node.args:
                    if isinstance(arg, ast.Dict):
                        keys |= literal_keys(arg)
                    elif (
                        isinstance(arg, ast.Constant) and node.func.attr == "setdefault"
                    ):
                        keys.add(arg.value)
        elif isinstance(node, ast.AnnAssign | ast.Assign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if isinstance(node.value, ast.Dict) and any(
                isinstance(t, ast.Name) and t.id in meta_names for t in targets
            ):
                keys |= literal_keys(node.value)
        elif isinstance(node, ast.FunctionDef) and node.name == "_attempt_meta":
            for child in ast.walk(node):
                if isinstance(child, ast.Return) and isinstance(child.value, ast.Dict):
                    keys |= literal_keys(child.value)
    return keys


def test_judge_meta_contract_lists_exactly_the_keys_judge_writes() -> None:
    written = _judge_meta_keys_in_source()
    declared = set(JUDGE_META["properties"])
    assert written, "the source scan found no judge meta keys"
    assert written - declared == set(), "judge.py writes keys the contract omits"
    assert declared - written == {"extensions"}, "contract lists keys nobody writes"
    assert set(JUDGE_META["required"]) <= written


@pytest.mark.parametrize(
    ("meta", "valid"),
    [
        ({}, True),
        ({"extensions": {"advisory": True, "metrics": {"cards": 2}}}, True),
        # Module annotations beside the framework keys break the contract.
        ({"advisory": True}, False),
    ],
)
def test_module_computed_llm_check_meta(tmp_path, meta, valid) -> None:
    report = _gate_report(tmp_path, JudgeOutcome("pass", (), meta))
    assert (not list(schema_subset.errors(report, VERDICT_SCHEMA))) is valid


def test_module_annotations_on_a_real_judge_go_under_extensions(
    tmp_path, monkeypatch
) -> None:
    outcome = _scenarios(tmp_path, monkeypatch)["pass"]
    annotated = dict(outcome.judge_meta)
    annotated["extensions"] = {"lateRound": {"earlierVersions": 2, "demoted": []}}
    schema_subset.check(
        _gate_report(tmp_path / "ok", replace(outcome, judge_meta=annotated)),
        VERDICT_SCHEMA,
    )
    annotated["lateRound"] = {"earlierVersions": 2, "demoted": []}
    assert list(
        schema_subset.errors(
            _gate_report(tmp_path / "bad", replace(outcome, judge_meta=annotated)),
            VERDICT_SCHEMA,
        )
    )


# --- rubric.schema.json vs zai_core.rubric.load_rubric -------------------------

RUBRIC_SCHEMA = json.loads(
    (CONTRACTS / "rubric.schema.json").read_text(encoding="utf-8")
)
# Optional local convenience: set ZAI_CORE_CONSUMER_REPOS to an os.pathsep-separated
# list of consumer repository roots to validate their rubrics/*.md here.
CONSUMER_RUBRICS = sorted(
    path
    for repo in filter(
        None, os.environ.get("ZAI_CORE_CONSUMER_REPOS", "").split(os.pathsep)
    )
    for path in (Path(repo) / "rubrics").glob("*.md")
)

VALID_RUBRIC = """\
contractVersion: zai-rubric.v1
id: {id}
description: Catch one miss.
provider: claude
model: claude-opus-5-5
effort: medium
codes: [FALSE_CLAIM, MINOR_NOTE]
earnedBy: DECISIONS.md#2026-11-01-miss
"""


def _schema_view(path: Path) -> dict[str, object]:
    """The frontmatter as a YAML reader would see it (true/false are booleans)."""
    values, _body = rubric_module._frontmatter(path.read_text(encoding="utf-8"))
    return {
        key: {"true": True, "false": False}.get(value, value)
        if isinstance(value, str)
        else value
        for key, value in values.items()
    }


def _write_rubric(tmp_path: Path, extra: str = "", **replace_lines: str) -> Path:
    text = VALID_RUBRIC.format(id="probe")
    for key, line in replace_lines.items():
        text = "\n".join(
            line if row.startswith(f"{key}:") else row for row in text.splitlines()
        )
        text += "\n"
    path = tmp_path / "probe.md"
    path.write_text(f"---\n{text}{extra}---\nJudge.\n", encoding="utf-8")
    return path


def test_rubric_schema_keys_match_load_rubric() -> None:
    assert set(RUBRIC_SCHEMA["properties"]) == rubric_module._ALLOWED
    assert set(RUBRIC_SCHEMA["required"]) == rubric_module._REQUIRED
    assert RUBRIC_SCHEMA["additionalProperties"] is False
    assert RUBRIC_SCHEMA["properties"]["earnedBy"]["pattern"] == (
        EARNED_BY_PATTERN.pattern
    )
    assert set(RUBRIC_SCHEMA["properties"]["provider"]["enum"]) == set(ADAPTERS)
    assert RUBRIC_SCHEMA["properties"]["sampleRule"]["enum"] == list(
        rubric_module.SAMPLE_RULES
    )


@pytest.mark.parametrize(
    ("extra", "lines"),
    [
        ("", {}),
        ("advisoryCodes: [MINOR_NOTE]\n", {}),
        ("samples: 3\nsampleRule: any\n", {}),
        ("scope: one concern\nupstream: [research, brief]\n", {}),
        ("allowUnsafeJudge: true\n", {"provider": "provider: antigravity"}),
        ("", {"earnedBy": "earnedBy: docs/DECISIONS.md#2026-11-01"}),
    ],
)
def test_rubrics_load_rubric_accepts_pass_the_schema(tmp_path, extra, lines) -> None:
    path = _write_rubric(tmp_path, extra, **lines)
    rubric_module.load_rubric(path)
    schema_subset.check(_schema_view(path), RUBRIC_SCHEMA)


@pytest.mark.parametrize(
    ("extra", "lines"),
    [
        ("unknownKey: 1\n", {}),
        ("", {"earnedBy": "earnedBy: issue-042"}),
        ("", {"effort": "effort: max"}),
        ("samples: 6\nsampleRule: all\n", {}),
        ("samples: 2\n", {}),
        ("sampleRule: most\n", {}),
        ("allowUnsafeJudge: yes\n", {}),
        ("", {"codes": "codes: [lower_case]"}),
        ("", {"id": "id: Not_Kebab"}),
    ],
)
def test_rubrics_load_rubric_refuses_fail_the_schema(tmp_path, extra, lines) -> None:
    path = _write_rubric(tmp_path, extra, **lines)
    with pytest.raises(ValidationError):
        rubric_module.load_rubric(path)
    assert list(schema_subset.errors(_schema_view(path), RUBRIC_SCHEMA))


@pytest.mark.skipif(not CONSUMER_RUBRICS, reason="ZAI_CORE_CONSUMER_REPOS not set")
@pytest.mark.parametrize("path", CONSUMER_RUBRICS, ids=lambda path: path.stem)
def test_consumer_rubrics_pass_code_and_schema(path: Path) -> None:
    rubric_module.load_rubric(path)
    schema_subset.check(_schema_view(path), RUBRIC_SCHEMA)


# --- stage-state.v2.sql vs zai_core.state.ensure_state_schema ------------------


def _normalised_statements(sql: str) -> list[str]:
    without_comments = "\n".join(line.split("--", 1)[0] for line in sql.splitlines())
    return [
        " ".join(statement.split())
        for statement in without_comments.split(";")
        if statement.strip()
    ]


def _live_schema() -> list[str]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure_state_schema(conn)
    rows = conn.execute(
        "SELECT sql FROM sqlite_master WHERE sql IS NOT NULL "
        "ORDER BY type = 'index', rowid"
    ).fetchall()
    return [" ".join(str(row["sql"]).split()) for row in rows]


def test_state_contract_equals_the_schema_migrations_create() -> None:
    contract = (CONTRACTS / "stage-state.v2.sql").read_text(encoding="utf-8")
    assert _normalised_statements(contract) == _live_schema(), (
        "contracts/stage-state.v2.sql is stale: run "
        "`uv run python scripts/dump_state_contract.py`"
    )
    # The contract is itself a runnable schema.
    sqlite3.connect(":memory:").executescript(contract)
