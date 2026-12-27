# /// script
# requires-python = ">=3.12"
# dependencies = ["zai-core-python>=0.14.1,<0.15"]
# ///
"""One round of the gate: check a draft, and save it if it passes.

    uv run gate.py DRAFT

Prints {"status": ..., "reasons": ...}. It exits 0 for `passed` and `rejected`,
so the workflow's loop can go on. It exits 1 for anything else, so the run stops
instead of asking the model again.

The job and the saved note are in NOTE_DATA, by default
~/.local/state/checked-note.
"""

import json
import os
import sys
from pathlib import Path

import zai_core as zc

HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("NOTE_DATA") or "~/.local/state/checked-note").expanduser()


def main() -> None:
    result = zc.check(
        Path(sys.argv[1]).read_bytes(),
        key="heron-note",
        inputs={"notice": (HERE / "notice.txt").read_text(encoding="utf-8")},
        checks=[zc.checks.numbers_in("notice")],
        save_to=DATA / "note.md",
        store=DATA / "gate.db",
    )
    reasons = "\n".join(map(str, result.reasons))
    print(json.dumps({"status": result.status, "reasons": reasons}))
    sys.exit(0 if result.status in ("passed", "rejected") else 1)


if __name__ == "__main__":
    main()
