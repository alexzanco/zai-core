"""Print the quickstart's bash blocks that CI runs, in the order a reader sees them.

A block is run when the line above its fence is `<!-- ci -->`.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

BLOCK = re.compile(
    r"^(?:<!-- (?P<mark>ci|not-ci: [^>]*?) -->\n)?```bash\n(?P<body>.*?)^```$",
    re.MULTILINE | re.DOTALL,
)


def blocks(text: str) -> list[tuple[str | None, str]]:
    return [(match["mark"], match["body"]) for match in BLOCK.finditer(text)]


def main(argv: list[str]) -> int:
    text = Path(argv[1]).read_text(encoding="utf-8")
    print("".join(body for mark, body in blocks(text) if mark == "ci"), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
