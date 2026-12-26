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


class Judge:
    identity = "stub-1"

    def __call__(self, _draft: zc.Draft) -> zc.Verdict:
        count("judge")
        die("in-judge")
        return zc.Verdict(True)


def rows(writer: zc.state.RestrictedWriter, data: bytes) -> None:
    writer.execute("CREATE TABLE IF NOT EXISTS notes (body BLOB)")
    writer.execute("INSERT INTO notes VALUES (?)", (data,))
    die("in-write")


def deliver(data: bytes, digest: str) -> None:
    count("delivery")
    die("after-callback")


def arm() -> None:
    """Patch the library so that it dies at one step of the save."""
    evaluate = zc.state.StageRuntime.evaluate

    def evaluating(self, request):
        die("after-judge")
        return evaluate(self, request)

    zc.state.StageRuntime.evaluate = evaluating
    commit = zc.state.StageRuntime.commit

    def committing(self, request):
        die("before-save")
        return commit(self, request)

    zc.state.StageRuntime.commit = committing
    for name in ("link", "replace", "fsync"):
        original = getattr(os, name)

        def patched(*args, _name=name, _original=original):
            if _name != "fsync":
                die(f"before-{_name}")
                _original(*args)
                die(f"after-{_name}")
            else:
                die("before-fsync")
                _original(*args)

        setattr(os, name, patched)


def main() -> None:
    kind = os.environ.get("TARGET", "file")
    store = FOLDER / "gate.db"
    target = {
        "file": FOLDER / "out.txt",
        "sqlite": zc.SqliteTarget(store, rows),
        "callback": zc.CallbackTarget(deliver),
    }[kind]
    if KILL_AT:
        arm()
    print(
        zc.run(
            produce,
            key="job",
            inputs={"page": "text"},
            checks=[passes],
            judge=Judge(),
            save_to=target,
            store=store,
        )
    )


if __name__ == "__main__":
    main()
