"""Typed errors shared across zai-core library consumers."""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar


class ZaiCoreError(Exception):
    """Base class for errors intended to cross a CLI boundary."""

    exit_code: ClassVar[int] = 4

    def __init__(
        self,
        code: str,
        message: str,
        payload: dict[str, object] | None = None,
        *,
        valid_values: Sequence[str] | None = None,
        suggestion: str | None = None,
        help_command: str | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.payload = payload
        self.valid_values = list(valid_values) if valid_values is not None else None
        self.suggestion = suggestion
        self.help_command = help_command

    def as_dict(self) -> dict[str, object]:
        result: dict[str, object] = {
            "code": self.code,
            "message": self.message,
        }
        if self.valid_values is not None:
            result["valid_values"] = self.valid_values
        if self.suggestion is not None:
            result["suggestion"] = self.suggestion
        if self.help_command is not None:
            result["help_command"] = self.help_command
        if self.payload is not None:
            result["payload"] = self.payload
        return result


class ValidationError(ZaiCoreError):
    exit_code = 2


class IoError(ZaiCoreError):
    exit_code = 4


class ResourceLimitError(IoError):
    """A bounded resource budget was exceeded."""


class GateRefusedError(ZaiCoreError):
    """A state advance was refused because no matching green verdict exists."""

    exit_code = 1


class FetchQualityError(ZaiCoreError):
    # Not 5, 6 or 8: zcap 1.0 uses those for approvals.
    exit_code = 11

    def __init__(
        self,
        code: str,
        message: str,
        payload: dict[str, object],
        *,
        valid_values: Sequence[str] | None = None,
        suggestion: str | None = None,
        help_command: str | None = None,
    ) -> None:
        super().__init__(
            code,
            message,
            payload,
            valid_values=valid_values,
            suggestion=suggestion,
            help_command=help_command,
        )


__all__ = [
    "FetchQualityError",
    "GateRefusedError",
    "IoError",
    "ResourceLimitError",
    "ValidationError",
    "ZaiCoreError",
]
