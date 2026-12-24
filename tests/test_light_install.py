"""`pip install zai-core-python` without extras stays light, fails loud for `[fetch]`.

Builds the wheel, installs it into a fresh venv with no extras, and checks the
core imports there. This is the only test that proves the extras split: the
development environment always has every extra installed.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from importlib.metadata import metadata
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

# Every third-party package that belongs to the `fetch` extra.
FETCH_PACKAGES = (
    "markitdown",
    "pdfminer",
    "pdfplumber",
    "playwright",
    "playwright_stealth",
    "py3langid",
    "readability",
    "selectolax",
)

PROBE = """
import importlib.util
import json
import sys

import zai_core
import zai_core.gate
import zai_core.judge
import zai_core.netguard
import zai_core.sandbox

packages = {packages!r}
report = {{
    "installed": [n for n in packages if importlib.util.find_spec(n) is not None],
    "loaded": [n for n in packages if n in sys.modules],
    "errors": {{}},
}}
for module in ("zai_core.fetch", "zai_core.site", "zai_core.zfetch.capability"):
    try:
        __import__(module)
    except ImportError as exc:
        report["errors"][module] = str(exc)
print(json.dumps(report))
"""


def _zcap_requirement() -> str:
    """The sibling checkout the dev environment uses, else the released range."""
    import zcap

    source = Path(zcap.__file__).resolve().parents[2]
    if (source / "pyproject.toml").is_file():
        return str(source)
    return "zcap-python>=0.6,<0.8"


@pytest.fixture(scope="module")
def light_venv(tmp_path_factory: pytest.TempPathFactory) -> Path:
    uv = shutil.which("uv")
    if uv is None:
        pytest.skip("uv is not installed")
    root = tmp_path_factory.mktemp("light-install")
    dist = root / "dist"
    subprocess.run(
        [uv, "build", "--wheel", "--out-dir", str(dist), str(REPO)],
        check=True,
        capture_output=True,
        text=True,
    )
    (wheel,) = dist.glob("zai_core_python-*.whl")
    venv = root / "venv"
    subprocess.run([uv, "venv", str(venv)], check=True, capture_output=True, text=True)
    python = venv / "bin" / "python"
    subprocess.run(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(python),
            str(wheel),
            _zcap_requirement(),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return venv


def _probe(venv: Path) -> dict[str, object]:
    # `-I` ignores PYTHONPATH and the working directory: only the wheel is seen.
    completed = subprocess.run(
        [
            str(venv / "bin" / "python"),
            "-I",
            "-c",
            PROBE.format(packages=FETCH_PACKAGES),
        ],
        check=True,
        capture_output=True,
        text=True,
        cwd=venv,
    )
    return json.loads(completed.stdout)


def test_core_imports_without_extras(light_venv: Path) -> None:
    report = _probe(light_venv)

    assert report["installed"] == []
    assert report["loaded"] == []


@pytest.mark.parametrize(
    "module", ["zai_core.fetch", "zai_core.site", "zai_core.zfetch.capability"]
)
def test_fetch_packages_name_the_extra_when_it_is_missing(
    light_venv: Path, module: str
) -> None:
    errors = _probe(light_venv)["errors"]

    assert isinstance(errors, dict)
    assert "zai-core-python[fetch]" in errors[module]


def test_the_zfetch_script_names_the_extra(light_venv: Path) -> None:
    completed = subprocess.run(
        [str(light_venv / "bin" / "zfetch"), "--help"],
        capture_output=True,
        text=True,
        cwd=light_venv,
    )

    assert completed.returncode != 0
    assert "zai-core-python[fetch]" in completed.stderr


def test_the_extras_are_declared_in_the_metadata() -> None:
    meta = metadata("zai-core-python")
    assert sorted(meta.get_all("Provides-Extra") or []) == ["fetch", "sandbox"]
    core = [r for r in meta.get_all("Requires-Dist") or [] if "extra ==" not in r]
    names = sorted(re.match(r"[A-Za-z0-9_.-]+", r).group() for r in core)  # type: ignore[union-attr]
    assert names == ["httpx", "pydantic", "zcap-python"]
