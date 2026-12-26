"""The quickstart, the jailed-node guide and the operations guide stay true.

CI runs the quickstart itself (scripts/quickstart_ci.sh). These tests keep the
documents, the example and that script telling the same story.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import subprocess
import textwrap
from pathlib import Path

import pytest

from zai_core import adapters, judge
from zai_core.gate import NamedCheck
from zai_core.state import StageEvaluationRequest, StageRuntime

ROOT = Path(__file__).parents[1]
EXAMPLE = ROOT / "examples" / "hello-note"

pytestmark = pytest.mark.skipif(
    not (ROOT / "docs").is_dir(), reason="needs the repository, not the sdist"
)


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _blocks(relative: str) -> list[tuple[str | None, str, str]]:
    """Every fenced block: (comment above it, language, dedented body)."""
    found = re.finditer(
        r"(?:<!-- (?P<mark>[^>]*?) -->\n)?^(?P<indent> *)```(?P<lang>\w+)\n"
        r"(?P<body>.*?)^(?P=indent)```$",
        _read(relative).replace("-->\n\n", "-->\n"),
        re.MULTILINE | re.DOTALL,
    )
    result = []
    for match in found:
        mark = match["mark"]
        result.append((mark, match["lang"], textwrap.dedent(match["body"])))
    return result


def _marked(relative: str, mark: str) -> str:
    (body,) = [b for m, _, b in _blocks(relative) if m and m.strip() == mark]
    return body


# -- the quickstart ---------------------------------------------------------


def test_every_quickstart_command_block_says_whether_ci_runs_it() -> None:
    bash = [mark for mark, lang, _ in _blocks("docs/quickstart.md") if lang == "bash"]
    assert bash.count("ci") >= 7
    assert all(m == "ci" or (m or "").startswith("not-ci: ") for m in bash), bash


def test_the_ci_extractor_prints_the_marked_blocks_in_reading_order() -> None:
    printed = subprocess.run(
        ["python3", "scripts/quickstart_commands.py", "docs/quickstart.md"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    marked = [body for m, _, body in _blocks("docs/quickstart.md") if m == "ci"]
    assert printed == "".join(marked)
    for command in ("zai-core setup", "archon plugin add", "archon workflow run"):
        assert command in printed


def test_the_readme_quickstart_is_the_quickstart() -> None:
    readme = _read("README.md")
    section = readme.split("## Quickstart", 1)[1].split("\n## ", 1)[0]
    (block,) = re.findall(r"```bash\n(.*?)```", section, re.DOTALL)
    guide = _read("docs/quickstart.md").replace("\\\n  ", "")
    for line in block.splitlines():
        assert line in guide, line


def test_the_quickstart_job_runs_the_script_with_the_documented_packages() -> None:
    job = _read(".github/workflows/ci.yml").split("\n  quickstart:\n", 1)[1]
    job = job.split("\n  live-workflow-proof:", 1)[0]
    assert "scripts/quickstart_ci.sh dist/" in job
    (documented,) = re.findall(r"^sudo apt install (bubblewrap .*)$",
                               _read("docs/quickstart.md"), re.MULTILINE)  # fmt: skip
    (installed,) = re.findall(r"apt-get install -y (.*)$", job, re.MULTILINE)
    assert set(documented.split()) == set(installed.split())


def test_the_quickstart_script_replaces_what_the_reader_clones() -> None:
    assert "cd zai-core/examples/hello-note" in _read("docs/quickstart.md")
    source = 'zai-core-python = { path = "../..", editable = true }'
    assert source in _read("examples/hello-note/pyproject.toml")
    assert "examples/hello-note" in _read("scripts/quickstart_ci.sh")


# -- the jailed-node guide ---------------------------------------------------


def test_every_jailed_node_block_is_lifted_from_the_example_or_tested() -> None:
    sources = [
        path.read_text(encoding="utf-8")
        for path in (
            EXAMPLE / "hello.py",
            EXAMPLE / "supervisor.py",
            EXAMPLE / "hello-sandbox",
            EXAMPLE / ".archon" / "workflows" / "hello-note.yaml",
        )
    ]

    def lifted(block: str) -> bool:
        wanted = block.rstrip("\n").splitlines()
        for source in sources:
            lines = source.splitlines()
            for start in range(len(lines) - len(wanted) + 1):
                window = "\n".join(lines[start : start + len(wanted)])
                if textwrap.dedent(window).splitlines() == wanted:
                    return True
        return False

    for mark, lang, body in _blocks("docs/jailed-node.md"):
        if lang == "text" or mark == "test: try-it":
            continue
        assert lifted(body), f"not in the example:\n{body}"


def _jail_available() -> bool:
    if not (shutil.which("pasta") and shutil.which("bwrap")):
        return False
    if not shutil.which("nft", path="/usr/sbin:/sbin:/usr/bin"):
        return False
    probe = ["bwrap", "--unshare-user", "--ro-bind", "/", "/", "/usr/bin/true"]
    return subprocess.run(probe, capture_output=True).returncode == 0


@pytest.mark.skipif(not _jail_available(), reason="needs bwrap, pasta, nft, userns")
def test_the_try_it_without_a_model_commands_work(tmp_path: Path) -> None:
    example = tmp_path / "hello-note"
    shutil.copytree(
        EXAMPLE,
        example,
        ignore=shutil.ignore_patterns(".venv", "data", "work", "uv.lock"),
    )
    project = example / "pyproject.toml"
    project.write_text(project.read_text().replace('"../.."', json.dumps(str(ROOT))))

    done = subprocess.run(
        ["bash", "-euc", _marked("docs/jailed-node.md", "test: try-it")],
        cwd=example,
        capture_output=True,
        text=True,
        timeout=300,
    )

    assert done.returncode == 0, done.stderr + done.stdout
    result = json.loads(done.stdout.splitlines()[-1])
    assert result["status"] == "ok", result
    assert json.loads(result["stdout"])["runId"] == "my-test-run"


# -- the operations guide ----------------------------------------------------


def test_the_operations_snippets_run_against_a_real_store(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    conn = sqlite3.connect("data/hello.sqlite")
    conn.row_factory = sqlite3.Row
    (tmp_path / "note.md").write_text("x")
    for run_id in ("ended", "abandoned"):
        StageRuntime(conn).evaluate(
            StageEvaluationRequest(
                module="hello-note",
                workflow="hello-note",
                run_id=run_id,
                stage="hello",
                artifact_path=tmp_path / "note.md",
                checks=[NamedCheck(id="ok", kind="deterministic", fn=lambda *_: [])],
                semantic_inputs={},
            )
        )
    names: dict[str, object] = {"run_id": "ended"}

    exec(_marked("docs/operations.md", "test: inspect"), names)
    assert " green " in capsys.readouterr().out
    exec(_marked("docs/operations.md", "test: finish"), names)

    statuses = dict(conn.execute("SELECT id, status FROM zai_runs"))
    # The other run was busy just now, so the two-hour rule spares it.
    assert statuses == {"ended": "complete", "abandoned": "running"}


def test_the_operations_guide_lists_every_supervisor_status() -> None:
    code = _read("src/zai_core/sandbox/supervisor.py")
    statuses = set(re.findall(r'SupervisorResult\(\s*"([A-Za-z_]+)"', code))
    statuses |= {"ok", "AUTHOR_EXIT_NONZERO"}
    documented = set(re.findall(r"^   \| `(\w+)` \|", _read("docs/operations.md"),
                                re.MULTILINE))  # fmt: skip
    assert documented - {"status"} == statuses


def test_the_operations_guide_states_the_judge_limits() -> None:
    text = " ".join(_read("docs/operations.md").split())
    assert judge.JUDGE_QUOTA_RETRIES == 3 and "up to three times" in text
    assert judge.JUDGE_ENGINE_RETRIES == 1 and "retried once after five" in text
    assert judge.JUDGE_ENGINE_RETRY_WAIT_S == 5.0
    assert adapters.QUOTA_MAX_WAIT_S == 120.0 and "about two minutes" in text
    # conftest.py replaces the value at run time, so read the source.
    source = _read("src/zai_core/judge.py")
    assert "JUDGE_WORKDIR_RETENTION_S = 7 * 24 * 3600" in source
    assert "Removed after 7 days." in text


def test_the_guides_the_readme_links_exist() -> None:
    for name in re.findall(r"\]\((docs/[\w-]+\.md)\)", _read("README.md")):
        assert (ROOT / name).is_file(), name
