"""The light examples of the README, the engine guide and `examples/`, run."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
EXAMPLES = ROOT / "examples"

pytestmark = pytest.mark.skipif(
    not (EXAMPLES / "extract-price").is_dir(), reason="needs a repository checkout"
)

# Runs an example with the link request answered here, not by the network.
OFFLINE = """
import runpy, sys
from zai_core import checks
checks._request = lambda url, method, timeout: (200, None)
script = sys.argv.pop(1)
runpy.run_path(script, run_name="__main__")
"""


def run_example(python: str, script: str, folder: Path) -> str:
    completed = subprocess.run(
        [python, "-I", "-c", OFFLINE, str(EXAMPLES / script), str(folder)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=folder,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    return completed.stdout


def check_examples(python: str, folder: Path) -> None:
    for _ in range(2):  # the second run finds the job finished
        out = run_example(python, "extract-price/extract.py", folder)
        assert out.startswith("passed in round 2 of 3, saved "), out
    assert json.loads((folder / "out" / "price.json").read_text()) == {
        "product": "Heron",
        "price_eur": 34.5,
    }
    out = run_example(python, "quoted-summary/summary.py", folder)
    assert out.startswith("passed in round 2 of 3, saved "), out
    assert "autumn rain" in (folder / "out" / "summary.md").read_text()
    check_readme(python, folder / "readme")


def marked(name: str) -> str:
    """The fenced block of README.md under `<!-- name -->`."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    pattern = rf"<!-- {re.escape(name)} -->\n```\w+\n(.*?)^```$"
    (body,) = re.findall(pattern, readme, re.MULTILINE | re.DOTALL)
    return body


def check_readme(python: str, folder: Path) -> None:
    """The first example of the README prints what the README says."""
    folder.mkdir()
    (folder / "lamp.py").write_text(marked("example: lamp.py"), encoding="utf-8")
    for run in ("first", "second"):
        completed = subprocess.run(
            [python, "-I", "lamp.py"],
            capture_output=True,
            text=True,
            timeout=60,
            cwd=folder,
        )
        assert completed.returncode == 0, completed.stderr
        assert completed.stdout == marked(f"output: {run} run")
    assert (folder / "out" / "heron.txt").read_text() == (
        "Heron lamp: 34.50 euro, ships on Monday.\n"
    )


def test_the_examples(tmp_path: Path) -> None:
    check_examples(sys.executable, tmp_path)


# Stands in for the `kestra` package, which only the Kestra worker needs.
KESTRA = """
import sys, types
class Kestra:
    outputs = staticmethod(lambda values: print("outputs", values))
sys.modules["kestra"] = types.SimpleNamespace(Kestra=Kestra)
"""


def test_the_script_in_the_kestra_flow(tmp_path: Path) -> None:
    flow = (EXAMPLES / "kestra-run" / "checked-note.yaml").read_text()
    (body,) = re.findall(r"^    script: \|\n((?:      .*\n|\n)+)", flow, re.MULTILINE)
    script = KESTRA + textwrap.dedent(body)
    outputs = []
    for _ in range(2):
        completed = subprocess.run(
            [sys.executable, "-I", "-c", script],
            capture_output=True,
            text=True,
            timeout=60,
            env={"NOTE_DATA": str(tmp_path)},
        )
        assert completed.returncode == 0, completed.stderr
        outputs.append(completed.stdout)

    first, second = outputs
    assert first.count("asked for round") == 2
    assert "asked for round" not in second
    assert "'status': 'passed', 'round': 2" in second


def test_the_archon_example_allows_this_version() -> None:
    gate = (EXAMPLES / "archon-check" / "gate.py").read_text()
    (low, high) = re.findall(r"zai-core-python>=([\d.]+),<([\d.]+)", gate)[0]
    project = (ROOT / "pyproject.toml").read_text()
    (version,) = re.findall(r'^version = "([\d.]+)"$', project, re.MULTILINE)

    def parts(text: str) -> list[int]:
        return [int(part) for part in text.split(".")]

    assert parts(low) <= parts(version) < parts(high)
