"""One hostile document cannot take the host's memory."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from pdf_fixtures import blank_stream, pdf, text_pages
from zai_core.errors import ResourceLimitError
from zai_core.fetch.extract import extract_via_markitdown
from zai_core.fetch.pdf import extract_pdf_sections

MIB = 1 << 20
TESTS = Path(__file__).parent
# The limit is 350 MB. The child looks at intervals, so a busy machine sees it late.
PEAK_MB = 500

# Runs one conversion in a fresh, capped interpreter and reports the peak of
# that interpreter and of its largest child. The interpreter's own peak is
# VmHWM: ru_maxrss survives exec, so it would include the test run's memory.
_MEASURE = """
import json, resource, sys, time
resource.setrlimit(resource.RLIMIT_AS, (6 << 30, 6 << 30))
from zai_core.fetch.extract import extract_via_markitdown
from zai_core.fetch.pdf import extract_pdf_sections
data = sys.stdin.buffer.read()
started = time.monotonic()
try:
    if sys.argv[1] == "sections":
        sections = extract_pdf_sections(data)
        words = sum(len(section.text.split()) for section in sections)
    else:
        result = extract_via_markitdown(data, file_extension=".pdf")
        words = len(result.markdown.split())
    code = "ok"
except Exception as exc:
    words, code = 0, getattr(exc, "code", type(exc).__name__)
status = dict(line.split(":", 1) for line in open("/proc/self/status"))
print(json.dumps({
    "code": code,
    "words": words,
    "seconds": time.monotonic() - started,
    "self_mb": int(status["VmHWM"].split()[0]) // 1024,
    "child_mb": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss // 1024,
}))
"""


def _measure(path: str, data: bytes, timeout: float = 400) -> dict:
    done = subprocess.run(
        [sys.executable, "-c", _MEASURE, path],
        input=data,
        capture_output=True,
        timeout=timeout,
        check=True,
    )
    report = json.loads(done.stdout.splitlines()[-1])
    print(path, report)
    return report


@pytest.mark.parametrize("path", ["sections", "markitdown"])
def test_a_pdf_stream_bomb_stays_under_the_memory_limit(path: str) -> None:
    bomb = pdf([blank_stream(b"BT /F1 12 Tf 72 700 Td (hi) Tj ET\n", 300)])
    assert len(bomb) < 400_000

    report = _measure(path, bomb, timeout=120)

    assert report["code"] == "conversion-memory-limit-exceeded"
    assert max(report["self_mb"], report["child_mb"]) < PEAK_MB


def test_a_long_pdf_is_read_in_bounded_memory() -> None:
    report = _measure("sections", text_pages(150))

    assert (report["code"], report["words"] > 80_000) == ("ok", True)
    assert max(report["self_mb"], report["child_mb"]) < PEAK_MB


def test_pdf_page_limit_is_reported() -> None:
    with pytest.raises(ResourceLimitError) as caught:
        extract_pdf_sections(text_pages(3, lines=2), max_pages=2)

    assert caught.value.code == "pdf-page-limit-exceeded"


def test_pdf_character_limit_is_reported() -> None:
    with pytest.raises(ResourceLimitError) as caught:
        extract_pdf_sections(text_pages(3), max_chars=200)

    assert caught.value.code == "conversion-text-limit-exceeded"


def test_a_slow_conversion_is_stopped(monkeypatch) -> None:
    from zai_core.fetch import convert_child

    monkeypatch.setattr(convert_child, "CONVERSION_TIMEOUT_S", 0.05)

    with pytest.raises(ResourceLimitError) as caught:
        extract_via_markitdown(text_pages(2), file_extension=".pdf")

    assert caught.value.code == "conversion-time-limit-exceeded"


def test_markitdown_budget_is_reported_not_returned_as_empty_text() -> None:
    # One page over markitdown's own 100,000 characters.
    with pytest.raises(ResourceLimitError) as caught:
        extract_via_markitdown(text_pages(1, lines=1900), file_extension=".pdf")

    assert caught.value.code == "conversion-text-limit-exceeded"


def test_an_archive_bomb_is_reported() -> None:
    packed = io.BytesIO()
    with zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        with archive.open("big.txt", "w") as member:
            for _ in range(600):
                member.write(b"a " * (MIB // 2))

    with pytest.raises(ResourceLimitError) as caught:
        extract_via_markitdown(packed.getvalue(), file_extension=".zip")

    assert caught.value.code == "conversion-archive-limit-exceeded"


def test_conversion_child_does_not_see_the_environment(monkeypatch) -> None:
    from zai_core.fetch import convert_child

    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "secret-value")
    monkeypatch.setenv("LANG", "C.UTF-8")

    assert "CLAUDE_CODE_OAUTH_TOKEN" not in convert_child.child_env()
    assert convert_child.child_env()["LANG"] == "C.UTF-8"


def test_an_unreadable_pdf_still_raises_and_converts_to_nothing() -> None:
    with pytest.raises(Exception, match="(?i)pdf|root"):
        extract_pdf_sections(b"%PDF-1.4 not a pdf")

    assert extract_via_markitdown(b"%PDF-1.4 x", file_extension=".pdf").markdown == ""
