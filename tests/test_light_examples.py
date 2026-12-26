"""The two light examples, run as a reader runs them, with their stub model."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"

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


def test_the_examples(tmp_path: Path) -> None:
    check_examples(sys.executable, tmp_path)
