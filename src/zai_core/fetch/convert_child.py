"""Convert a binary document in a child process with memory and time limits.

A PDF, docx, epub or zip decides how much memory and time its parser takes: a
300 KB PDF stream can expand to gigabytes, and no limit of the parsing
libraries covers that. So they run in a fresh interpreter that the parent
kills when it grows or runs too long. A limit reached is a
`ResourceLimitError`, never a shorter text.

The child gets none of the host's environment. It is a resource limit, not a
sandbox: the child runs as the same user.

This module is also the child's entry point.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import resource
import subprocess
import sys
import tempfile
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from zai_core.errors import IoError, ResourceLimitError

# Resident memory of the child: about 100 MB of it is the parsing libraries.
CONVERSION_MAX_RSS_BYTES = 350 * 1024 * 1024
CONVERSION_TIMEOUT_S = 300.0
# A backstop for one huge allocation between two looks at the child.
_DATA_HEADROOM_BYTES = 1024 * 1024 * 1024
_POLL_S = 0.02
_ENV_KEYS = ("LANG", "LC_ALL", "LC_CTYPE", "TMPDIR")

# The parent's import path, so the child imports the same zai_core.
_BOOTSTRAP = (
    "import json, sys; sys.path[:] = json.loads(sys.argv[1]); "
    "from zai_core.fetch.convert_child import child_main; child_main(sys.argv[2])"
)


def child_env() -> dict[str, str]:
    env = {key: os.environ[key] for key in _ENV_KEYS if key in os.environ}
    env["PATH"] = "/usr/bin:/bin"
    return env


def run_conversion(data: bytes, request: dict[str, Any]) -> dict[str, Any]:
    """Run one conversion in a child and return its answer.

    Raises `ResourceLimitError` for a limit and `IoError` when the child ends
    without an answer.
    """
    timeout_s = request.setdefault("timeout_s", CONVERSION_TIMEOUT_S)
    import_path = [str(Path(entry).resolve()) for entry in sys.path if entry]
    with tempfile.TemporaryFile() as source, tempfile.TemporaryFile() as answer:
        source.write(data)
        source.seek(0)
        process = subprocess.Popen(
            [
                sys.executable,
                "-I",
                "-c",
                _BOOTSTRAP,
                json.dumps(import_path),
                json.dumps(request),
            ],
            stdin=source,
            stdout=answer,
            stderr=subprocess.DEVNULL,
            env=child_env(),
            cwd="/",
        )
        try:
            _watch(process, timeout_s)
        finally:
            if process.returncode is None:
                process.kill()
                process.wait()
        answer.seek(0)
        raw = answer.read()
    try:
        result = json.loads(raw)
    except ValueError:
        raise IoError(
            "conversion-failed",
            f"The document converter ended without an answer "
            f"(exit status {process.returncode}).",
        ) from None
    if limit := result.get("limit"):
        raise ResourceLimitError(limit["code"], limit["message"])
    return result


def _watch(process: subprocess.Popen[bytes], timeout_s: float) -> None:
    ends = time.monotonic() + timeout_s
    status = Path(f"/proc/{process.pid}/status")
    while process.poll() is None:
        if _resident_bytes(status) > CONVERSION_MAX_RSS_BYTES:
            raise _memory_error()
        if time.monotonic() >= ends:
            raise ResourceLimitError(
                "conversion-time-limit-exceeded",
                f"The document conversion took more than {timeout_s:g} seconds.",
            )
        time.sleep(_POLL_S)


def _resident_bytes(status: Path) -> int:
    try:
        for line in status.read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return 0


def _memory_error() -> ResourceLimitError:
    return ResourceLimitError(
        "conversion-memory-limit-exceeded",
        "The document needed more than "
        f"{CONVERSION_MAX_RSS_BYTES // (1024 * 1024)} MB to convert.",
    )


def reraise(error: dict[str, str]) -> None:
    """Raise the parser's own error, as it was raised before there was a child."""
    module, _, name = error["type"].rpartition(".")
    if module.partition(".")[0] == "pdfminer":
        kind = getattr(importlib.import_module(module), name)
        raise kind(error["message"])
    raise IoError("conversion-failed", f"{error['type']}: {error['message']}")


# Everything below runs in the child.


def child_main(request_json: str) -> None:
    request = json.loads(request_json)
    # Keep the answer's channel to ourselves; a library may print.
    answer = os.fdopen(os.dup(1), "w")
    os.dup2(2, 1)
    data = sys.stdin.buffer.read()
    try:
        _import_parsers(request["mode"])
        _limit_child(request["timeout_s"])
        result = _CONVERSIONS[request["mode"]](data, request)
    except BaseException as exc:  # noqa: BLE001 - reported to the parent
        result = _failure(exc)
    json.dump(result, answer)
    answer.flush()


def _import_parsers(mode: str) -> None:
    # Before the limit: these reserve much address space they never touch.
    if mode == "markitdown":
        importlib.import_module("markitdown")
    else:
        importlib.import_module("pdfplumber")
        importlib.import_module("pdfminer.high_level")


def _limit_child(timeout_s: float) -> None:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmData:"):
            ceiling = int(line.split()[1]) * 1024 + _DATA_HEADROOM_BYTES
            resource.setrlimit(resource.RLIMIT_DATA, (ceiling, ceiling))
    # Ends the child even if the parent is gone.
    seconds = int(timeout_s) + 30
    resource.setrlimit(resource.RLIMIT_CPU, (seconds, seconds))


def _failure(exc: BaseException) -> dict[str, Any]:
    causes = list(_causes(exc))
    for cause in causes:
        if isinstance(cause, MemoryError):
            error = _memory_error()
        elif isinstance(cause, ResourceLimitError):
            error = cause
        elif code := _MARKITDOWN_LIMITS.get(_markitdown_limit(cause)):
            error = ResourceLimitError(code, str(cause))
        else:
            continue
        return {"limit": {"code": error.code, "message": error.message}}
    kind = type(exc)
    return {
        "error": {
            "type": f"{kind.__module__}.{kind.__qualname__}",
            "message": str(exc)[:500],
        }
    }


# markitdown's own budgets, by class name so that nothing here imports it early.
_MARKITDOWN_LIMITS = {
    "ArchiveLimitExceeded": "conversion-archive-limit-exceeded",
    "ResourceLimitExceeded": "conversion-text-limit-exceeded",
}


def _markitdown_limit(exc: BaseException) -> str:
    """The most specific markitdown limit class `exc` is, or ""."""
    names = (kind.__name__ for kind in type(exc).__mro__)
    return next((name for name in names if name in _MARKITDOWN_LIMITS), "")


def _causes(exc: BaseException) -> Any:
    """`exc` and everything it wraps; markitdown keeps each attempt's error."""
    pending, seen = [exc], set()
    while pending:
        current = pending.pop()
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        pending += [current.__cause__, current.__context__]
        for attempt in getattr(current, "attempts", None) or ():
            if attempt.exc_info:
                pending.append(attempt.exc_info[1])


def _document_converter(extension: str) -> Any:
    """A MarkItDown that cannot fall back to reading a container as plain text."""
    from markitdown import MarkItDown

    if extension not in {".docx", ".epub", ".zip"}:
        return MarkItDown(enable_plugins=False)
    from markitdown.converters import DocxConverter, EpubConverter, ZipConverter

    strict = MarkItDown(enable_builtins=False, enable_plugins=False)
    if extension == ".docx":
        strict.register_converter(DocxConverter())
    elif extension == ".epub":
        strict.register_converter(EpubConverter())
    else:
        # The files inside an archive still get every converter.
        strict.register_converter(
            ZipConverter(markitdown=MarkItDown(enable_plugins=False))
        )
    return strict


def _markitdown(data: bytes, request: dict[str, Any]) -> dict[str, Any]:
    converter = _document_converter(request["extension"])
    result = converter.convert_stream(
        BytesIO(data), file_extension=request["extension"]
    )
    title = getattr(result, "title", None)
    return {
        "markdown": result.markdown or "",
        "title": str(title) if title else None,
    }


def _pdf_sections(data: bytes, request: dict[str, Any]) -> dict[str, Any]:
    from dataclasses import asdict

    from zai_core.fetch.pdf import parse_sections

    with contextlib.closing(BytesIO(data)):
        sections = parse_sections(data, request["max_pages"], request["max_chars"])
    return {"sections": [asdict(section) for section in sections]}


_CONVERSIONS = {"markitdown": _markitdown, "pdf-sections": _pdf_sections}
