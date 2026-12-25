"""One `zc.run` job in its own process, for the tests that kill it.

Run as `python light_job.py FOLDER`. `KILL_AT` names the point where the process
kills itself. `WAIT_FOR` names a file the producer waits for. The producer and
the judge add a line to a file for every call, so a test can count them.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path

import zai_core as zc

FOLDER = Path(sys.argv[1])
KILL_AT = os.environ.get("KILL_AT", "")


def die(point: str) -> None:
    if KILL_AT == point:
        os.kill(os.getpid(), signal.SIGKILL)


def count(name: str) -> None:
    with (FOLDER / f"{name}.calls").open("a") as calls:
        calls.write("call\n")


def produce(_attempt: zc.Attempt) -> str:
    count("producer")
    die("in-producer")
    wait_for = os.environ.get("WAIT_FOR")
    while wait_for and not Path(wait_for).exists():
        time.sleep(0.02)
    return "good draft"


def passes(_draft: zc.Draft) -> list[str]:
    die("after-producer")
    return []


def main() -> None:
    print(
        zc.run(
            produce,
            key="job",
            inputs={"page": "text"},
            checks=[passes],
            store=FOLDER / "gate.db",
        )
    )


if __name__ == "__main__":
    main()
