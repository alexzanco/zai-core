from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def test_documented_imports_from_installed_wheel(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist), str(REPO)],
        check=True,
        capture_output=True,
        text=True,
    )
    (wheel,) = dist.glob("zai_core_python-*.whl")
    target = tmp_path / "installed"
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            sys.executable,
            "--target",
            str(target),
            "--no-deps",
            str(wheel),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    script = """
import json
import zai_core
from zai_core import adapters, atomic, errors
from zai_core.cli import ModuleCapability, StageAdapter, StageBinding
from zai_core.fetch import FetchResult, extract_html, raw_file
from zai_core.gate import NamedCheck, judge_check, judge_named_check
from zai_core.gate_governance import validate_inventory
from zai_core.judge import JudgeOutcome, JudgeSourceDoc, judge_output_schema, run_judge
from zai_core.rubric import Rubric, load_rubric
from zai_core.sandbox import AgentExecutionPolicy, CapabilityBroker, run_supervised
from zai_core.site import SiteInspection, canonical_site_key, inspect_site
from zai_core.state import StageCommitRequest, StageRuntime
print(json.dumps({"package": zai_core.__file__, "ok": True}))
"""
    environment = dict(os.environ)
    environment["PYTHONPATH"] = str(target)
    completed = subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
        env=environment,
    )
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert Path(payload["package"]).is_relative_to(target)
