from __future__ import annotations

import importlib
import json
import os
import pkgutil
import re
import subprocess
import sys
from pathlib import Path

import zai_core

ROOT = Path(__file__).parents[1]

# Modules without a supported name. Every other module without an underscore
# must be listed under "Names" in PUBLIC-API.md.
INTERNAL_MODULES = {
    "zai_core.claude_auth",
    "zai_core.cli.module",
    "zai_core.fetch.browser_proxy",
    "zai_core.fetch.convert_child",
    "zai_core.fetch.core",
    "zai_core.fetch.deadline",
    "zai_core.fetch.extract",
    "zai_core.fetch.headed",
    "zai_core.fetch.http",
    "zai_core.fetch.metadata",
    "zai_core.fetch.nesting",
    "zai_core.fetch.playwright_provider",
    "zai_core.fetch.probe",
    "zai_core.fetch.public_transport",
    "zai_core.fetch.quality",
    "zai_core.fetch.rawstore",
    "zai_core.fetch.reader",
    "zai_core.sandbox.broker",
    "zai_core.sandbox.broker_results",
    "zai_core.sandbox.broker_server",
    "zai_core.sandbox.client",
    "zai_core.sandbox.host_proxy",
    "zai_core.sandbox.jail",
    "zai_core.sandbox.relay",
    "zai_core.sandbox.supervisor",
    "zai_core.sandbox.turn_probe",
    "zai_core.setup_cli",
    "zai_core.site.clusters",
    "zai_core.site.feeds",
    "zai_core.site.health",
    "zai_core.site.inspect",
    "zai_core.site.links",
    "zai_core.site.models",
    "zai_core.site.pacing",
    "zai_core.site.robots",
    "zai_core.site.select",
    "zai_core.site.sitemap",
    "zai_core.site.transport",
    "zai_core.site.url",
    "zai_core.state.fingerprint",
    "zai_core.state.migrations",
    "zai_core.state.runtime",
    "zai_core.zfetch",
    "zai_core.zfetch.capability",
    "zai_core.zfetch.config",
    "zai_core.zfetch.store",
}


def _documented_names() -> dict[str, set[str]]:
    """The "Names" section: one `### module` heading, then backticked names."""
    text = (ROOT / "PUBLIC-API.md").read_text(encoding="utf-8")
    section = text.split("\n## Names\n", 1)[1].split("\n## ", 1)[0]
    documented: dict[str, set[str]] = {}
    for block in section.split("\n### ")[1:]:
        heading, _, body = block.partition("\n")
        module = heading.split("`")[1]
        assert module not in documented, module
        names = re.findall(r"`([A-Za-z_][A-Za-z0-9_]*)`", body)
        leftover = re.sub(r"`[A-Za-z_][A-Za-z0-9_]*`|[,\s]", "", body)
        assert not leftover, f"{module}: only names belong here, not {leftover!r}"
        assert len(names) == len(set(names)), module
        documented[module] = set(names)
    return documented


def test_every_documented_name_exists_and_is_exported() -> None:
    for module, names in _documented_names().items():
        loaded = importlib.import_module(module)
        assert not names - set(loaded.__all__), module
        assert all(hasattr(loaded, name) for name in names), module


def test_every_exported_name_of_a_public_module_is_documented() -> None:
    documented = _documented_names()
    modules = {"zai_core"} | {
        info.name
        for info in pkgutil.walk_packages(zai_core.__path__, "zai_core.")
        if not any(part.startswith("_") for part in info.name.split("."))
    }
    assert set(documented) == modules - INTERNAL_MODULES
    for module, names in documented.items():
        assert set(importlib.import_module(module).__all__) <= names, module


def test_documented_imports_from_installed_wheel(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(dist), str(ROOT)],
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
from zai_core.judge import JudgeOutcome, JudgeSourceDoc, merge_samples
from zai_core.rubric import Rubric, load_rubric
from zai_core.sandbox import AgentExecutionPolicy, CapabilityBroker, run_supervised
from zai_core.sandbox import supervisor_exit_code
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
