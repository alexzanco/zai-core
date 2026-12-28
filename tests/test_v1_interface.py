"""The 0.13 interface: what left it, what replaced it, and the exit codes."""

from __future__ import annotations

import ast
import importlib
import json
import sys
from pathlib import Path

import pytest

import zai_core
from zai_core import judge, sandbox
from zai_core.sandbox import SupervisorError, SupervisorPolicy, SupervisorResult

ROOT = Path(__file__).parents[1]


@pytest.mark.parametrize(
    ("module", "name"),
    [
        *(
            ("zai_core.state", name)
            for name in (
                "open_run",
                "finish_run",
                "commit_guard",
                "stage_instance_id",
                "start_attempt",
                "finish_attempt",
                "record_verdict",
                "record_artifact",
                "latest_verdict",
                "recover_interrupted_attempts",
            )
        ),
        ("zai_core.gate", "run_gate"),
        ("zai_core.judge", "run_judge"),
        ("zai_core.judge", "judge_output_schema"),
        ("zai_core", "run_judge"),
        ("zai_core", "judge_output_schema"),
    ],
)
def test_removed_names_are_gone(module: str, name: str) -> None:
    loaded = importlib.import_module(module)
    assert not hasattr(loaded, name)
    assert name not in loaded.__all__


def test_artifact_headings_are_the_normalised_markdown_headings() -> None:
    text = "# The  Title\nbody # not one\n## Key Takeaways\n"
    assert judge.artifact_headings(text) == {"the title", "key takeaways"}


def test_quoted_phrases_leave_out_headings_and_short_quotes() -> None:
    reason = {
        "code": "X",
        "message": 'In «Key Takeaways» the "Term  is three months…" and «ab».',
    }
    assert judge.quoted_phrases(reason) == {"key takeaways", "term is three months"}
    assert judge.quoted_phrases(reason, frozenset({"key takeaways"})) == {
        "term is three months"
    }


def test_merge_samples_returns_the_merge_meta_only(tmp_path: Path) -> None:
    from zai_core.rubric import Rubric

    rubric = Rubric(
        id="r",
        description="d",
        provider="claude",
        model="m",
        effort="low",
        codes=("BAD",),
        scope=None,
        upstream=(),
        earned_by="DECISIONS.md#2026-01-01",
        body="Judge.",
        file_hash="sha256:0",
        path=tmp_path / "r.md",
        samples=2,
    )
    first = {"code": "BAD", "message": "«the first phrase here»"}
    second = {"code": "BAD", "message": "«another phrase entirely»"}
    outcomes = [
        judge.JudgeOutcome("fail", (first,), {"model": "m"}),
        judge.JudgeOutcome("fail", (second,), {}),
    ]

    merged = judge.merge_samples(outcomes, rubric)

    assert merged.status == "fail"
    assert merged.reasons == (first, second)
    assert merged.judge_meta == {
        "sampleRule": "all",
        "sampleDisagreement": True,
        "sampleReasonCounts": [1, 1],
    }
    assert outcomes[0].judge_meta == {"model": "m"}


def _policy_file(tmp_path: Path, **extra: object) -> Path:
    path = tmp_path / "policy.json"
    path.write_text(
        json.dumps(
            {
                "run_id": "r",
                "stage": "s",
                "item_key": "i",
                "external_id": "e",
                "packet_type": "t",
                "packet": str(tmp_path / "packet.json"),
                "rw_output": str(tmp_path / "out"),
                "capabilities": ["source.fetch"],
                **extra,
            }
        )
    )
    return path


def test_policy_takes_max_broker_calls(tmp_path: Path) -> None:
    policy = SupervisorPolicy.from_file(_policy_file(tmp_path, max_broker_calls=7))
    assert policy.execution_policy.max_broker_calls == 7


def test_policy_refuses_the_old_budget_key_and_names_the_new(tmp_path: Path) -> None:
    with pytest.raises(SupervisorError, match="renamed to max_broker_calls"):
        SupervisorPolicy.from_file(_policy_file(tmp_path, max_tool_calls=7))


EXIT_CODES = {
    "ok": 0,
    "SANDBOX_FAIL_CLOSED": 120,
    "BROKER_FAILED": 121,
    "AUTHOR_EXIT_NONZERO": 122,
    "SOMETHING_NEW": 123,
    "BUDGET_ABORT": 124,
    "AUTHOR_TURN_EXIT_STALLED": 125,
}


@pytest.mark.parametrize(("status", "code"), EXIT_CODES.items())
def test_supervisor_exit_code(status: str, code: int) -> None:
    assert sandbox.supervisor_exit_code(SupervisorResult(status, None)) == code


def test_every_status_the_supervisor_builds_has_its_own_exit_code() -> None:
    source = (ROOT / "src/zai_core/sandbox/supervisor.py").read_text()
    built: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "id", None) == "SupervisorResult"
        ):
            built.update(
                item.value
                for item in ast.walk(node.args[0])
                if isinstance(item, ast.Constant) and item.value != 0
            )
    assert built == set(EXIT_CODES) - {"SOMETHING_NEW"}


def _no_broker(*_args):
    raise AssertionError("the broker is not built for a refused call")


def test_refused_policy_exits_120(tmp_path: Path, capsys) -> None:
    code = sandbox.supervisor_main(
        _no_broker,
        argv=["run", "--policy", str(tmp_path / "absent.json"), "--", "true"],
    )

    assert code == 120
    assert json.loads(capsys.readouterr().out)["status"] == "SANDBOX_FAIL_CLOSED"


def test_usage_error_exits_2() -> None:
    with pytest.raises(SystemExit) as caught:
        sandbox.supervisor_main(_no_broker, argv=["run", "--policy", "p.json"])
    assert caught.value.code == 2


@pytest.mark.parametrize(
    "module",
    ["zai_core.zfetch", "zai_core.token_accounting", "zai_core.gate_governance"],
)
def test_experimental_modules_say_so(module: str) -> None:
    doc = importlib.import_module(module).__doc__ or ""
    assert "Experimental: may change in a minor release." in doc


def test_rubric_does_not_import_an_experimental_module() -> None:
    source = (Path(zai_core.__file__).parent / "rubric.py").read_text()
    assert "gate_governance" not in source


def test_the_sandbox_exports_what_consumer_tests_need() -> None:
    from zai_core.sandbox import broker, client

    assert sandbox.CAPABILITY_ARGUMENTS is broker.CAPABILITY_ARGUMENTS
    assert sandbox.CAPABILITY_COMMANDS is broker.CAPABILITY_COMMANDS
    assert sandbox.BROKER_CLIENT_TIMEOUT_S == client.BROKER_CLIENT_TIMEOUT_S


def test_the_stage_client_stays_standard_library_only() -> None:
    """It runs inside the jail with no zai_core on the path."""
    source = (Path(zai_core.__file__).parent / "sandbox/client.py").read_text()
    imported = {
        name.split(".")[0]
        for node in ast.walk(ast.parse(source))
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for name in (
            [node.module]
            if isinstance(node, ast.ImportFrom)
            else [alias.name for alias in node.names]
        )
    }
    assert imported <= sys.stdlib_module_names
