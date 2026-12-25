"""Bounded observation of AGY's private transcript for one invocation."""

from __future__ import annotations

import json
import os
import re
import stat
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import BinaryIO

from zai_core._agy import (
    APP_DIR,
    TRANSCRIPT_PARTS,
    UNKNOWN_FORMAT_ROWS,
    UnknownAgyFormat,
    is_transcript_row,
)


class AgyTurnProbe:
    """Inspect complete JSONL rows of the selected conversation."""

    _MAX_ROW = 1024 * 1024
    _MAX_CONVERSATIONS = 128
    _TASK_TOKEN = re.compile(
        r'\bTask id "([^"/\r\n]+)/task-([0-9]{1,18})"|( with result\b)|[\r\n]'
    )

    def __init__(
        self,
        capture_root: Path,
        *,
        conversation_id: str | None = None,
        start_at_current_end: bool = False,
    ):
        if conversation_id is not None and not re.fullmatch(
            r"[A-Za-z0-9_-]+", conversation_id
        ):
            raise ValueError("invalid conversation ID")
        self._root = capture_root
        self._brain = capture_root / "author-home" / APP_DIR / "brain"
        self._conversation_id = conversation_id
        self._active: Path | None = None
        self._identity: tuple[int, int] | None = None
        self._offset = 0
        self._pending = b""
        self._skip_partial = False
        self._complete = False
        self._rows_seen = 0
        self._rows_recognised = 0
        self._running_steps: set[int] = set()
        self._unidentified_running = False
        if start_at_current_end:
            transcript = self._latest_transcript()
            if transcript is not None:
                with self._open_transcript(transcript) as stream:
                    info = os.fstat(stream.fileno())
                    self._active = transcript
                    self._identity = (info.st_dev, info.st_ino)
                    self._offset = info.st_size
                    if info.st_size:
                        stream.seek(-1, os.SEEK_END)
                        self._skip_partial = stream.read(1) != b"\n"

    def __call__(self) -> bool:
        transcript = self._latest_transcript()
        if transcript is None:
            return False
        if transcript != self._active:
            self._active = transcript
            self._identity = None
            self._offset = 0
            self._pending = b""
            self._skip_partial = False
            self._complete = False
            self._running_steps.clear()
            self._unidentified_running = False
        with self._open_transcript(transcript) as stream:
            info = os.fstat(stream.fileno())
            identity = (info.st_dev, info.st_ino)
            if identity != self._identity or info.st_size < self._offset:
                self._identity = identity
                self._offset = 0
                self._pending = b""
                self._skip_partial = False
                self._complete = False
                self._running_steps.clear()
                self._unidentified_running = False
            stream.seek(self._offset)
            chunk = stream.read(self._MAX_ROW)
            self._offset += len(chunk)
        *rows, self._pending = (self._pending + chunk).split(b"\n")
        if self._skip_partial and rows:
            rows = rows[1:]
            self._skip_partial = False
        if len(self._pending) > self._MAX_ROW or any(
            len(row) > self._MAX_ROW for row in rows
        ):
            raise ValueError("transcript row exceeds observation limit")
        for raw in rows:
            if not raw.strip():
                continue
            self._rows_seen += 1
            try:
                row = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            self._rows_recognised += is_transcript_row(row)
            if not isinstance(row, dict):
                continue
            step_index = row.get("step_index")
            if row.get("status") == "RUNNING":
                self._complete = False
                if type(step_index) is int and step_index >= 0:
                    self._running_steps.add(step_index)
                else:
                    # Without an identity, a later row cannot prove this work
                    # finished. Keep the completion signal conservative.
                    self._unidentified_running = True
            if (
                row.get("source") == "SYSTEM"
                and row.get("type") == "SYSTEM_MESSAGE"
                and row.get("status") == "DONE"
                and isinstance(row.get("content"), str)
            ):
                conversation_id = transcript.parents[2].name
                for owner, task_index in self._finished_tasks(row["content"]):
                    if owner != conversation_id:
                        continue
                    if task_index in self._running_steps:
                        self._running_steps.remove(task_index)
                        self._complete = False
            if row.get("source") == "MODEL":
                # Later model activity invalidates an earlier final response.
                self._complete = (
                    row.get("type") == "PLANNER_RESPONSE"
                    and row.get("status") == "DONE"
                    and isinstance(row.get("content"), str)
                    and bool(row["content"].strip())
                    and not row.get("tool_calls")
                )
        if not self._rows_recognised and self._rows_seen >= UNKNOWN_FORMAT_ROWS:
            raise UnknownAgyFormat(
                "unrecognised agy transcript format: completion and stall "
                "detection cannot work with this agy version"
            )
        return (
            self._complete
            and not self._running_steps
            and not self._unidentified_running
        )

    @classmethod
    def _finished_tasks(cls, content: str) -> Iterator[tuple[str, int]]:
        """Yield each `Task id "<conversation>/task-<n>" ... with result` of a line.

        One pass over the tokens: the author writes this text, and a pattern that
        spans from the id to the result rescans the line from every id.
        """
        task: tuple[str, int] | None = None
        for token in cls._TASK_TOKEN.finditer(content):
            if token.group(1) is not None:
                task = task or (token.group(1), int(token.group(2)))
            else:
                if token.group(3) is not None and task is not None:
                    yield task
                task = None

    @contextmanager
    def _open_transcript(self, transcript: Path) -> Iterator[BinaryIO]:
        with ExitStack() as stack:
            directory_flags = (
                os.O_RDONLY | os.O_DIRECTORY | getattr(os, "O_NOFOLLOW", 0)
            )
            parent_fd = os.open(self._root, directory_flags)
            stack.callback(os.close, parent_fd)
            for part in transcript.relative_to(self._root).parts[:-1]:
                parent_fd = os.open(part, directory_flags, dir_fd=parent_fd)
                stack.callback(os.close, parent_fd)
            # The author can swap in a FIFO after the check above; a blocking open
            # would then wait for a writer that never comes.
            file_fd = os.open(
                transcript.name,
                os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=parent_fd,
            )
            stream = stack.enter_context(os.fdopen(file_fd, "rb"))
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise OSError("transcript is not a regular file")
            yield stream

    def _latest_transcript(self) -> Path | None:
        current = self._root
        for part in self._brain.relative_to(self._root).parts:
            current = current / part
            if current.is_symlink():
                raise OSError("unsafe transcript directory")
            if not current.exists():
                return None
            if not current.is_dir():
                raise OSError("unsafe transcript directory")
        if self._conversation_id is not None:
            conversation = self._brain / self._conversation_id
            if conversation.is_symlink():
                raise OSError("unsafe conversation directory")
            if not conversation.exists():
                return None
            if not conversation.is_dir():
                raise OSError("unsafe conversation directory")
        else:
            conversations: list[tuple[int, Path]] = []
            for count, conversation in enumerate(self._brain.iterdir()):
                if count >= self._MAX_CONVERSATIONS:
                    raise ValueError("too many conversations in capture")
                if conversation.is_symlink() or not conversation.is_dir():
                    raise OSError("unsafe conversation directory")
                conversations.append((conversation.lstat().st_mtime_ns, conversation))
            if not conversations:
                return None
            conversation = max(conversations)[1]
        generated = conversation / TRANSCRIPT_PARTS[0]
        logs = generated / TRANSCRIPT_PARTS[1]
        transcript = logs / TRANSCRIPT_PARTS[2]
        for directory in (generated, logs):
            if directory.is_symlink():
                raise OSError("unsafe transcript directory")
            if not directory.exists():
                return None
            if not directory.is_dir():
                raise OSError("unsafe transcript directory")
        if transcript.is_symlink():
            raise OSError("unsafe transcript file")
        if not transcript.exists():
            return None
        if not stat.S_ISREG(transcript.stat().st_mode):
            raise OSError("transcript is not a regular file")
        return transcript
