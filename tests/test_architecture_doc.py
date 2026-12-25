"""ARCHITECTURE.md and PLAYBOOK.md checked against the tree they describe."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[1]
PACKAGE = ROOT / "src" / "zai_core"

# The sdist carries neither document.
pytestmark = pytest.mark.skipif(
    not (ROOT / ".git").exists(), reason="needs a repository checkout"
)


def _modules() -> set[str]:
    names = set()
    for path in PACKAGE.rglob("*.py"):
        parts = list(path.relative_to(PACKAGE.parent).with_suffix("").parts)
        if parts[-1] == "__init__":
            parts.pop()
        names.add(".".join(parts))
    return names


def test_the_module_map_lists_exactly_the_modules_of_the_package() -> None:
    text = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    mapped = re.findall(r"^\| `(zai_core[\w.]*)` \|", text, flags=re.MULTILINE)

    assert len(mapped) == len(set(mapped)), "a module is listed twice"
    assert set(mapped) == _modules()


def test_the_tests_the_playbook_cites_exist() -> None:
    text = (ROOT / "PLAYBOOK.md").read_text(encoding="utf-8")
    cited = re.findall(r"`(tests/\w+\.py)::(\w+)`", text)
    assert cited

    missing = []
    for file, name in cited:
        path = ROOT / file
        tree = ast.parse(path.read_text(encoding="utf-8")) if path.is_file() else None
        defined = {
            node.name
            for node in ast.walk(tree or ast.Module(body=[], type_ignores=[]))
            if isinstance(node, ast.FunctionDef)
        }
        if name not in defined:
            missing.append(f"{file}::{name}")

    assert missing == []
