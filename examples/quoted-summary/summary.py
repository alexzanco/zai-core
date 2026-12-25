"""Write a summary whose quotes and links are real.

    python summary.py [FOLDER]

The result goes to FOLDER/out/summary.md and the job to FOLDER/gate.db. FOLDER
is the current folder by default. It runs with a stub instead of a model, and
with a stub judge. The link check asks the linked site, so it needs a network;
without one the job ends in `error` and keeps the draft.
"""

import sys
from pathlib import Path

import zai_core as zc

HERE = Path(__file__).resolve().parent
MODEL = [sys.executable, str(HERE / "stub_model.py")]


def judge(draft: zc.Draft) -> zc.Verdict:
    """Put your model call here. A new `identity` judges drafts again."""
    if "Saturday" in draft.text:
        return zc.Verdict(True)
    return zc.Verdict(False, ["the new day of the seed swap is missing"])


judge.identity = "stub-judge-1"


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    notes = (HERE / "meeting.md").read_text(encoding="utf-8")
    ask = zc.command(MODEL)

    def write(attempt: zc.Attempt) -> bytes:
        return ask(
            "Write a short summary. Quote only words that are in the notes, "
            f"link only real pages.\nFix: {attempt.feedback}\n\n{notes}"
        )

    result = zc.run(
        write,
        key="allotment-summary",
        inputs={"notes": notes},
        checks=[zc.checks.quotes_in("notes"), zc.checks.links_reachable()],
        judge=judge,
        save_to=folder / "out" / "summary.md",
        store=folder / "gate.db",
    )
    print(result)
    sys.exit(0 if result.status == "passed" else 1)


if __name__ == "__main__":
    main()
