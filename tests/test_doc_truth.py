"""Numbers and lists the docs state, checked against the code that owns them."""

from __future__ import annotations

import json
import re
from pathlib import Path

from zai_core import judge
from zai_core.sandbox.broker_results import BUILTIN_RESULTS
from zai_core.sandbox.supervisor import SupervisorPolicy

ROOT = Path(__file__).parents[1]


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def test_execution_policy_doc_lists_exactly_the_builtin_capabilities() -> None:
    text = " ".join(_read("contracts/agent-execution-policy.md").split())
    match = re.search(r"built-in capabilities \(([^;]*);", text)
    assert match, "built-in capability list not found"
    assert set(re.findall(r"`([^`]+)`", match.group(1))) == set(BUILTIN_RESULTS)


def test_execution_policy_doc_states_the_supervisor_defaults(tmp_path) -> None:
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(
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
            }
        )
    )
    policy = SupervisorPolicy.from_file(policy_file).execution_policy
    documented = dict(
        re.findall(
            r"^\| `(max_[a-z_]+)` \| no \| Default (\d+)\. \|$",
            _read("contracts/agent-execution-policy.md"),
            flags=re.MULTILINE,
        )
    )
    assert {name: int(value) for name, value in documented.items()} == {
        "max_broker_calls": policy.max_broker_calls,
        "max_result_bytes": policy.max_result_bytes,
        "max_cumulative_result_bytes": policy.max_cumulative_result_bytes,
        "max_wall_time_s": policy.max_wall_time_s,
    }


def test_cli_contract_states_the_agent_context_schema_version() -> None:
    snapshot = json.loads(_read("tests/fixtures/zfetch_agent_context.snapshot.json"))
    text = " ".join(_read("contracts/cli-contract.md").split())
    stated = set(re.findall(r"schema_version\D{0,12}(\d+)", text))
    assert stated == {str(snapshot["schema_version"])}


def test_cli_contract_states_the_infrastructure_exit_code() -> None:
    from zcap.envelope import STANDARD_EXIT_CODES

    text = " ".join(_read("contracts/cli-contract.md").split())
    assert f"`vendor_error`, process exit {STANDARD_EXIT_CODES['vendor_error']}" in (
        text
    )


def test_engine_adapter_doc_states_the_judge_retry_budget() -> None:
    text = " ".join(_read("contracts/engine-adapter.md").split())
    words = {1: "once", 3: "up to three times"}
    assert "once after a transient `error`" in text
    assert judge.JUDGE_ENGINE_RETRIES == 1, "update engine-adapter.md rule 2"
    assert words[judge.JUDGE_QUOTA_RETRIES] in text
