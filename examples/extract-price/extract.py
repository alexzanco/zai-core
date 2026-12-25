"""Extract data from a saved web page and keep it only if the checks pass.

    python extract.py [FOLDER]

The result goes to FOLDER/out/price.json and the job to FOLDER/gate.db. FOLDER
is the current folder by default. It runs with a stub instead of a model. For a
real one, set MODEL to a command that reads the prompt on stdin, for example
["claude", "-p", "--tools", ""].

The page is a file here. Fetch a live page once and save it: a changed input is
a new job, and a new job asks the model again.
"""

import sys
from pathlib import Path

from pydantic import BaseModel

import zai_core as zc

HERE = Path(__file__).resolve().parent
MODEL = [sys.executable, str(HERE / "stub_model.py")]


class Price(BaseModel):
    product: str
    price_eur: float


def main() -> None:
    folder = Path(sys.argv[1] if len(sys.argv) > 1 else ".")
    page = (HERE / "page.html").read_text(encoding="utf-8")
    ask = zc.command(MODEL)

    def extract(attempt: zc.Attempt) -> bytes:
        return ask(
            f"Return only JSON matching {Price.model_json_schema()}.\n"
            f"Problems with your last answer: {attempt.feedback}\n\n{page}"
        )

    result = zc.run(
        extract,
        key="heron-lamp",
        inputs={"page": page},
        checks=[zc.checks.schema(Price), zc.checks.numbers_in("page")],
        save_to=folder / "out" / "price.json",
        store=folder / "gate.db",
    )
    print(result)
    sys.exit(0 if result.status == "passed" else 1)


if __name__ == "__main__":
    main()
