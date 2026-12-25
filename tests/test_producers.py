"""`command`: a stub executable stands in for a model CLI or a coding agent."""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

import zai_core as zc
from zai_core.errors import IoError, ResourceLimitError, ValidationError


def _py(code: str, *arguments: str) -> list[str]:
    return [sys.executable, "-c", code, *arguments]


ECHO = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"


def test_the_prompt_goes_to_stdin_and_stdout_is_the_answer() -> None:
    ask = zc.command(_py(ECHO))

    assert ask("héllo") == "héllo".encode()
    assert ask(b"\xff\x00") == b"\xff\x00"


def test_a_long_prompt_and_answer_do_not_block() -> None:
    assert len(zc.command(_py(ECHO))("x" * 3_000_000)) == 3_000_000


def test_a_placeholder_puts_the_prompt_in_an_argument() -> None:
    code = "import sys; print(sys.argv[1], repr(sys.stdin.read()))"

    ask = zc.command(_py(code, "--say={prompt}"))

    assert ask("$(echo no); `x`") == b"--say=$(echo no); `x` ''\n"


@pytest.mark.parametrize(
    "code, error",
    [
        ("import sys; print('why', file=sys.stderr); sys.exit(3)", "exited 3: why"),
        ("import time; time.sleep(30)", "did not finish"),
        ("print('x' * 2000)", "more than 1000 bytes"),
        ("while True: print('x' * 2000)", "more than 1000 bytes"),
    ],
)
def test_a_failed_run_raises(code: str, error: str) -> None:
    ask = zc.command(_py(code), timeout=3, max_bytes=1000)

    with pytest.raises((IoError, ResourceLimitError), match=error):
        ask("p")


def test_a_missing_program_raises() -> None:
    with pytest.raises(IoError):
        zc.command(["no-such-program-here"])("p")


@pytest.mark.parametrize("argv", ["claude -p", []])
def test_a_command_line_string_is_refused(argv: object) -> None:
    with pytest.raises(ValidationError):
        zc.command(argv)  # type: ignore[arg-type]


def test_children_left_behind_are_killed(tmp_path: Path) -> None:
    code = (
        "import subprocess, sys; subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(1); open(\"late\", \"w\")']); print('done')"
    )

    assert zc.command(_py(code), cwd=tmp_path, timeout=20)("p") == b"done\n"
    time.sleep(1.5)

    assert not (tmp_path / "late").exists()


def test_the_answer_can_be_a_file_and_an_old_one_is_never_read(
    tmp_path: Path,
) -> None:
    (tmp_path / "note.md").write_text("from the last round")
    write = "open('note.md', 'w').write('new')"

    assert zc.command(_py(write), output="note.md", cwd=tmp_path)("p") == b"new"
    with pytest.raises(IoError, match="Cannot read"):
        zc.command(_py("pass"), output="note.md", cwd=tmp_path)("p")


@pytest.mark.parametrize(
    "code",
    [
        "import os; os.symlink('../secret', 'note.md')",
        "import os; os.symlink('..', 'sub'); ",
        "import os; os.mkfifo('note.md')",
    ],
)
def test_the_output_file_cannot_lead_elsewhere(tmp_path: Path, code: str) -> None:
    (tmp_path / "secret").write_text("secret")
    work = tmp_path / "work"
    work.mkdir()
    output = "sub/secret" if "'sub'" in code else "note.md"

    with pytest.raises(IoError):
        zc.command(_py(code), output=output, cwd=work)("p")

    assert (tmp_path / "secret").read_text() == "secret"


def test_an_output_behind_a_link_is_not_removed(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("secret")
    work = tmp_path / "work"
    work.mkdir()
    os.symlink("..", work / "sub")

    with pytest.raises(IoError, match="leads out"):
        zc.command(_py("pass"), output="sub/secret", cwd=work)("p")

    assert (tmp_path / "secret").exists()


def test_a_failing_command_uses_no_round(tmp_path: Path) -> None:
    ask = zc.command(_py("raise SystemExit(1)"))

    result = zc.run(
        lambda attempt: ask("p"),
        key="k",
        checks=[lambda _d: []],
        store=tmp_path / "gate.db",
    )

    assert (result.status, result.round) == ("error", 0)
