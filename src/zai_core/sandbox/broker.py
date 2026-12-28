"""Trusted, domain-level capabilities for a jailed author process."""

from __future__ import annotations

import inspect
import json
import re
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import BaseModel, ValidationError

from zai_core.netguard import NonPublicHostError, public_addresses
from zai_core.sandbox.broker_results import BUILTIN_RESULTS, closed_schema_violations
from zai_core.sandbox.jail import AgentExecutionPolicy


def encode_json(value: object) -> bytes:
    """The bytes the broker meters and sends: UTF-8, not `\\uXXXX` escapes.

    A lone surrogate has no UTF-8 form, so such a payload stays escaped.
    """
    try:
        return json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode(
            "utf-8"
        )
    except UnicodeEncodeError:
        return json.dumps(value, separators=(",", ":")).encode("ascii")


class BrokerDenied(PermissionError):
    """A caller asked for authority outside its assigned stage instance."""


@dataclass(frozen=True)
class Arg:
    """One declared argument of a brokered capability.

    `bool` declares a flag: present means true, absent means false. Flags are
    never `required` — an author writes `--render` or omits it.
    """

    name: str
    type: type[str] | type[int] | type[bool]
    positional: bool = False
    required: bool = False

    def describe(self) -> dict[str, object]:
        return {
            "name": self.name,
            "type": self.type.__name__,
            "positional": self.positional,
            "required": self.required,
        }


@dataclass(frozen=True)
class CapabilitySpec:
    """A consumer-owned capability contract and author command.

    `result` is the closed pydantic model the broker validates the handler's
    return against before anything reaches the author. It must refuse unknown
    keys at every level (see `zai_core.sandbox.broker_results`).
    """

    name: str
    arguments: tuple[Arg, ...] = ()
    command: str | None = None
    result: type[BaseModel] = field(kw_only=True)

    def __post_init__(self) -> None:
        if not (isinstance(self.result, type) and issubclass(self.result, BaseModel)):
            raise ValueError(f"{self.name}: result must be a pydantic model")
        violations = closed_schema_violations(self.result)
        if violations:
            raise ValueError(
                f"{self.name}: result model is not closed: " + "; ".join(violations)
            )
        if re.fullmatch(r"[a-z]+(\.[a-z][a-z-]*)+", self.name) is None:
            raise ValueError(f"invalid capability name: {self.name}")
        if (
            self.command is not None
            and re.fullmatch(r"[a-z][a-z-]*", self.command) is None
        ):
            raise ValueError(f"invalid capability command: {self.command}")


CAPABILITY_ARGUMENTS: Mapping[str, tuple[Arg, ...]] = {
    "source.fetch": (
        Arg("url", str, positional=True),
        Arg("kind", str, required=True),
        Arg("render", bool),
    ),
    "source.get-slice": (
        Arg("source_id", str, positional=True),
        Arg("offset", int, required=True),
        Arg("limit", int, required=True),
    ),
    "gate.run-deterministic": (),
    "gate.run": (),
    "gate.report": (),
}

CAPABILITY_COMMANDS: Mapping[str, str] = {
    "source.fetch": "fetch-source",
    "source.get-slice": "get-source-slice",
    "gate.run-deterministic": "run-gate",
}


def _deny_non_public_host(hostname: str | None) -> None:
    """Refuse loopback, link-local, and private targets for a brokered fetch.

    The broker runs host-side and trusted, so a URL argument is a request for the
    host to make a connection on the author's behalf. Without this check the
    author can reach anything the host can, loopback services included.

    The name is resolved and every address must be public (`zai_core.netguard`).
    This refuses early; the connection itself is pinned by the fetcher, which
    repeats the check per hop. A handler that fetches with its own client gets
    only this check, which a DNS answer that changes in between can defeat.
    """
    if not hostname:
        raise BrokerDenied("source.fetch requires an absolute http(s) URL")
    try:
        public_addresses(hostname)
    except NonPublicHostError:
        raise BrokerDenied("source.fetch requires a public host") from None
    except OSError:
        raise BrokerDenied("source.fetch host does not resolve") from None


@dataclass(frozen=True)
class BrokerContext:
    run_id: str
    stage_instance_id: str
    external_id: str
    source_ids: frozenset[str]
    output_path: Path


class CapabilityBroker:
    """Expose only declared, bounded operations for one stage instance."""

    def __init__(
        self,
        *,
        context: BrokerContext,
        policy: AgentExecutionPolicy,
        capabilities: Mapping[str, Callable[..., Mapping[str, object]]],
        declarations: Sequence[CapabilitySpec] = (),
        call_log: Callable[[dict[str, object]], None] | None = None,
    ) -> None:
        self._call_log = call_log
        declared_names = {declaration.name for declaration in declarations}
        if len(declared_names) != len(declarations):
            raise ValueError("duplicate capability declaration")
        if declared_names & CAPABILITY_ARGUMENTS.keys():
            raise ValueError("declared capability shadows a built-in")
        self._arguments = {
            **CAPABILITY_ARGUMENTS,
            **{declaration.name: declaration.arguments for declaration in declarations},
        }
        self._results: dict[str, type[BaseModel]] = {
            **BUILTIN_RESULTS,
            **{declaration.name: declaration.result for declaration in declarations},
        }
        self._commands = {
            **CAPABILITY_COMMANDS,
            **{
                declaration.name: declaration.command
                for declaration in declarations
                if declaration.command is not None
            },
        }
        if set(capabilities) - self._arguments.keys():
            raise ValueError("undeclared capability handler")
        policy = replace(
            policy,
            declared_capability_names=policy.declared_capability_names | declared_names,
        )
        policy.validate()
        self.context = context
        self.policy = policy
        self._calls = 0
        self._bytes = 0
        self._handlers = dict(capabilities)
        self._source_ids = {str(source_id) for source_id in context.source_ids}

    def _charge_call(self, capability: str) -> None:
        """Authorize a capability request and consume one tool-call budget unit."""
        if self._calls >= self.policy.max_broker_calls:
            raise BrokerDenied("tool-call budget exhausted")
        # Denied requests consume budget too, so capability probing is not free.
        self._calls += 1
        if capability not in self.policy.capability_names:
            raise BrokerDenied(f"capability not allowed by policy: {capability}")

    def _scope(self, external_id: str, run_id: str) -> None:
        if external_id != self.context.external_id or run_id != self.context.run_id:
            raise BrokerDenied("foreign run or externalId")

    def _validate_result(
        self, capability: str, result: Mapping[str, object]
    ) -> BaseModel:
        """Refuse a handler result its declared model does not accept.

        The denial names field locations and error types only, never values:
        the values are host data that failed to qualify for the author.
        """
        try:
            return self._results[capability].model_validate(dict(result))
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '<root>'}: "
                f"{error['type']}"
                for error in exc.errors()[:5]
            )
            raise BrokerDenied(
                f"{capability} result does not match its declared model ({problems})"
            ) from None

    def _record(self, result: Mapping[str, object]) -> dict[str, object]:
        try:
            encoded = encode_json(dict(result))
        except TypeError as exc:
            raise BrokerDenied("capability result is not JSON-serializable") from exc
        if len(encoded) > self.policy.max_result_bytes:
            raise BrokerDenied("single capability result exceeds byte budget")
        if self._bytes + len(encoded) > self.policy.max_cumulative_result_bytes:
            raise BrokerDenied("cumulative capability result budget exhausted")
        self._bytes += len(encoded)
        return dict(result)

    def budget_remaining(self) -> dict[str, int]:
        """Return the author-visible balance after every charged request."""
        return {
            "calls": max(0, self.policy.max_broker_calls - self._calls),
            "bytes": max(0, self.policy.max_cumulative_result_bytes - self._bytes),
        }

    def _validate_arguments(
        self, capability: str, arguments: Mapping[str, Any]
    ) -> None:
        """Enforce the declared contract for this one capability."""
        spec = self._arguments.get(capability)
        if spec is None:
            raise BrokerDenied("unknown capability")
        declared = {argument.name: argument for argument in spec}
        if set(arguments) - set(declared):
            raise BrokerDenied("unsupported capability argument")
        for argument in spec:
            mandatory = argument.positional or argument.required
            if mandatory and argument.name not in arguments:
                raise BrokerDenied("unsupported capability argument")
            if argument.name not in arguments:
                continue
            value = arguments[argument.name]
            if argument.type is bool:
                well_typed = isinstance(value, bool)
            else:
                # `isinstance(True, int)` is True in Python, so a bool would
                # otherwise satisfy an `int` argument. Reject it explicitly.
                well_typed = not isinstance(value, bool) and isinstance(
                    value, argument.type
                )
            if not well_typed:
                raise BrokerDenied("unsupported capability argument")
        if "url" in arguments:
            url = arguments["url"]
            if not isinstance(url, str):
                raise BrokerDenied("source.fetch requires an absolute http(s) URL")
            parsed = urlparse(url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise BrokerDenied("source.fetch requires an absolute http(s) URL")
            _deny_non_public_host(parsed.hostname)
        if "source_id" in arguments:
            source_id = str(arguments["source_id"])
            if source_id not in self._source_ids:
                raise BrokerDenied("source does not belong to this stage instance")
        if "offset" in arguments:
            offset = arguments["offset"]
            if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                raise BrokerDenied("invalid bounded source slice")
        if "limit" in arguments:
            limit = arguments["limit"]
            if (
                isinstance(limit, bool)
                or not isinstance(limit, int)
                or limit < 1
                or limit > self.policy.max_result_bytes
            ):
                raise BrokerDenied("invalid bounded source slice")
        if "kind" in arguments:
            kind = arguments["kind"]
            if not isinstance(kind, str) or not kind or len(kind) > 80:
                raise BrokerDenied("invalid source kind")

    def dispatch(self, request: Mapping[str, Any]) -> dict[str, object]:
        """Serve one request and record it in the call log, if there is one."""
        error: Exception | None = None
        try:
            return self._dispatch(request)
        except Exception as exc:
            error = exc
            raise
        finally:
            if self._call_log is not None:
                self._log_call(request, error)

    def _log_call(self, request: Mapping[str, Any], error: Exception | None) -> None:
        entry: dict[str, object] = {
            "at": datetime.now(UTC).isoformat(),
            "runId": self.context.run_id,
            "externalId": self.context.external_id,
            "capability": request.get("name"),
            "arguments": request.get("arguments"),
            "ok": error is None,
        }
        if error is not None:
            entry["error"] = f"{type(error).__name__}: {error}"
        try:
            assert self._call_log is not None
            self._call_log(entry)
        except Exception as exc:  # noqa: BLE001 - the call already happened
            warnings.warn(
                f"broker call log failed: {type(exc).__name__}",
                RuntimeWarning,
                stacklevel=2,
            )

    def _dispatch(self, request: Mapping[str, Any]) -> dict[str, object]:
        """JSON-tool adapter that rejects arbitrary commands, SQL, and paths."""
        name = request.get("name")
        arguments = request.get("arguments")
        if not isinstance(name, str) or not isinstance(arguments, Mapping):
            raise BrokerDenied("invalid capability request")
        if name == "describe":
            granted = sorted(set(self.policy.capability_names) & set(self._handlers))
            return {
                "capabilities": [
                    {
                        "name": capability,
                        "command": self._commands.get(
                            capability, capability.replace(".", "-")
                        ),
                        "arguments": [
                            arg.describe() for arg in self._arguments[capability]
                        ],
                    }
                    for capability in granted
                ]
            }
        self._charge_call(name)
        handler = self._handlers.get(name)
        if handler is None:
            raise BrokerDenied("unknown capability")
        scoped = dict(arguments)
        external_id = scoped.pop("external_id", None)
        run_id = scoped.pop("run_id", None)
        if external_id is not None or run_id is not None:
            if not isinstance(external_id, str) or not isinstance(run_id, str):
                raise BrokerDenied("invalid capability scope")
            self._scope(external_id, run_id)
        self._validate_arguments(name, scoped)
        # Only a handler that cannot take the arguments is the author's to fix.
        # A TypeError from inside it is a host error like any other.
        try:
            inspect.signature(handler).bind(**scoped)
        except TypeError as exc:
            raise BrokerDenied("unsupported capability argument") from exc
        except ValueError:
            pass  # a callable without a readable signature
        result = handler(**scoped)
        if not isinstance(result, Mapping):
            raise BrokerDenied("capability result must be a JSON object")
        validated = self._validate_result(name, result)
        # Keys the handler did not set stay absent: the author receives what the
        # consumer returned, minus nothing, once the model has accepted all of it.
        payload = validated.model_dump(mode="json", exclude_unset=True)
        if name == "source.fetch":
            source_id = payload.get("id")
            if source_id is not None:
                self._source_ids.add(str(source_id))
        return self._record(payload)
