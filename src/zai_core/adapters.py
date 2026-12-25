"""Headless agent-CLI adapters, used by rubric judges and by consumers' engine calls."""

from __future__ import annotations

import json
import os
import re
import selectors
import shutil
import subprocess
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from zai_core.claude_auth import SETUP_HINT as CLAUDE_SETUP_HINT
from zai_core.claude_auth import TOKEN_ENV as CLAUDE_TOKEN_ENV
from zai_core.claude_auth import claude_oauth_token, relay_credential
from zai_core.sandbox._capture import TRUNCATED_PREFIX
from zai_core.sandbox.jail import AgentExecutionPolicy, JailRunner, PolicyError
from zai_core.sandbox.relay import KIND_API_KEY, CredentialSpec, load_credential


@dataclass(frozen=True)
class EngineRequest:
    prompt_path: Path
    input_paths: tuple[Path, ...]
    workdir: Path
    model: str
    effort: str
    output_schema: Mapping[str, object] | None = None
    timeout_s: int = 300
    no_tools: bool = False
    execution_cwd: Path | None = None
    execution_policy: AgentExecutionPolicy | None = None


@dataclass(frozen=True)
class EngineResult:
    status: str
    output_json: dict[str, object] | None
    raw_output_path: Path
    duration_ms: int
    engine_meta: dict[str, object]


@dataclass(frozen=True)
class AdapterPrereqs:
    """What an engine needs from its host before it can be invoked."""

    channel: str
    detail: str
    refusal: str | None = None
    rw_binds: tuple[Path, ...] = ()
    env: tuple[tuple[str, str], ...] = ()
    # A host credential the judge relays (zai_core.sandbox.relay): the jail gets a
    # base URL and a per-run secret instead of the credential itself.
    credential: CredentialSpec | None = None


class SchemaError(ValueError):
    """A caller supplied an invalid generic engine output schema."""


class EngineAdapter(Protocol):
    id: str
    supports_schema: bool
    supports_effort: bool
    # False when the engine runs with tools or network it cannot switch off, so
    # an injected artifact could act through it. The judge then refuses the
    # engine unless the rubric sets `allowUnsafeJudge: true`. Read with a True
    # default, so adapters that predate the attribute keep working.
    safe_for_untrusted_input: bool

    def prerequisites(self) -> AdapterPrereqs: ...
    def is_auth_failure(self, engine_meta: Mapping[str, object]) -> bool: ...
    def execute(self, req: EngineRequest) -> EngineResult: ...


def _first_object(text: str) -> dict[str, object] | None:
    start = text.find("{")
    while start >= 0:
        depth = 0
        in_string = False
        escaped = False
        for index in range(start, len(text)):
            char = text[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[start : index + 1])
                    except json.JSONDecodeError:
                        break
                    return value if isinstance(value, dict) else None
        start = text.find("{", start + 1)
    return None


def _valid(value: object, schema: Mapping[str, object]) -> bool:
    if "enum" in schema and value not in schema["enum"]:
        return False
    expected = schema.get("type")
    if expected == "object":
        if not isinstance(value, dict):
            return False
        required = schema.get("required", [])
        if any(key not in value for key in required):
            return False
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False and any(
            key not in properties for key in value
        ):
            return False
        return all(
            key not in value or _valid(value[key], child)
            for key, child in properties.items()
        )
    if expected == "array":
        if "items" not in schema:
            raise SchemaError("Array schemas must declare items.")
        if not isinstance(value, list):
            return False
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        return (
            (not isinstance(minimum, int) or len(value) >= minimum)
            and (not isinstance(maximum, int) or len(value) <= maximum)
            and all(_valid(item, schema["items"]) for item in value)
        )
    if expected == "string":
        if not isinstance(value, str):
            return False
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        return (not isinstance(minimum, int) or len(value) >= minimum) and (
            not isinstance(maximum, int) or len(value) <= maximum
        )
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return True


def _safe_write_text(path: Path, text: str) -> None:
    """Write an adapter artifact without following a pre-existing symlink."""
    if path.is_symlink():
        raise PolicyError(f"Refusing to write through symlink: {path}")
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    if hasattr(os, "O_NOFOLLOW"):
        flags |= os.O_NOFOLLOW
    descriptor = os.open(path, flags, 0o644)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)


def _antigravity_token_file() -> Path:
    """The host file AGY keeps its OAuth credential in.

    AGY 1.6 moves the login to ``antigravity-oauth-token-unified`` and removes
    the legacy file. The legacy name wins while it exists, and it is the one
    named when neither does.
    """
    legacy = Path.home() / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    if legacy.exists() or legacy.is_symlink():
        return legacy
    unified = legacy.with_name("antigravity-oauth-token-unified")
    return unified if unified.exists() or unified.is_symlink() else legacy


QUOTA_MAX_WAIT_S = 120.0


class AntigravityAdapter:
    id = "antigravity"
    supports_schema = True
    supports_effort = True
    # agy has no switch that turns tools off, runs headless only with
    # --dangerously-skip-permissions, and the judge jail gives it outbound
    # public-internet network ("egress": host and LAN are blocked) and a copy
    # of the AGY OAuth token. Tool use is detected only after the run. A
    # prompt-injected artifact can therefore act and send the token to any
    # public host; see contracts/engine-adapter.md.
    safe_for_untrusted_input = False
    # Each call runs in its own jail and workdir, so judge samples may overlap.
    supports_parallel = True

    def argv(self, req: EngineRequest, prompt: str) -> Sequence[str]:
        agy = shutil.which("agy")
        if agy is None:
            raise PolicyError("Engine binary 'agy' is not on PATH")
        argv = [
            str(Path(agy).resolve()),
            "--print",
            prompt,
            "--model",
            req.model,
            "--effort",
            req.effort,
            "--output-format",
            "json",
        ]
        if req.output_schema is not None:
            schema_path = req.workdir / "antigravity-schema.json"
            _safe_write_text(
                schema_path, json.dumps(req.output_schema, separators=(",", ":"))
            )
            schema_arg = schema_path
            if req.execution_policy is not None:
                # JailRunner binds workdir at /workspace/output, not at its host path.
                schema_arg = Path("/workspace/output") / schema_path.name
            argv.extend(["--json-schema", str(schema_arg)])
        argv.extend(
            [
                "--print-timeout",
                # Let the engine finish before the adapter subprocess deadline.
                f"{max(1, req.timeout_s - 5)}s",
                "--dangerously-skip-permissions",
            ]
        )
        return argv

    def _engine_output(
        self, stdout: str, schema: Mapping[str, object] | None
    ) -> dict[str, object] | None:
        """Unwrap an engine transport envelope without interpreting judge content."""
        outer = _first_object(stdout)
        if outer is None:
            return None
        if schema is None or _valid(outer, schema):
            return outer
        structured = outer.get("structured_output")
        return structured if isinstance(structured, dict) else outer

    def prerequisites(self) -> AdapterPrereqs:
        # The judge authenticates from a copy of the host token file seeded into
        # its private HOME (see judge._judge_runtime). The session bus is never
        # passed in: it would expose the whole desktop keyring and every other
        # session service (systemd --user included) to the jailed engine, and
        # AGY's keyring-first auth chain would prefer a stale keyring account
        # over the seeded file.
        token = _antigravity_token_file()
        if not token.is_file() or token.is_symlink():
            return AdapterPrereqs(
                "token-file",
                "missing-token",
                refusal=(
                    f"Judge authentication requires the AGY credential at {token}; "
                    "log into AGY on the host first."
                ),
            )
        return AdapterPrereqs("token-file", "ok")

    def quota_retry_after(self, engine_meta: Mapping[str, object]) -> float | None:
        """Seconds to wait when Antigravity reports a retryable quota error, else None.

        agy prints `RESOURCE_EXHAUSTED (code 429) ... Resets in 42s.` with
        `"retryable":true` when the per-minute quota is spent (seen in
        a live run, 2026-09-30).
        """
        text = " ".join(
            value
            for key in ("stdout", "stderr", "error")
            if isinstance(value := engine_meta.get(key), str)
        )
        if "RESOURCE_EXHAUSTED" not in text and '"error_code":429' not in text:
            return None
        # A daily quota reads "Resets in 2h33m58s" (seen in a live run). Return
        # the full wait; the judge refuses at once when it exceeds its cap.
        match = re.search(r"Resets in ((?:\d+h)?(?:\d+m)?(?:\d+s)?)", text)
        seconds = 0.0
        if match:
            for amount, unit in re.findall(r"(\d+)([hms])", match.group(1)):
                seconds += int(amount) * {"h": 3600, "m": 60, "s": 1}[unit]
        if seconds <= 0:
            seconds = 60.0
        return max(seconds, 1.0) + 2.0

    def is_auth_failure(self, engine_meta: Mapping[str, object]) -> bool:
        signatures = ("accounts.google.com/o/oauth2/auth", "Authentication required")
        return any(
            isinstance(value, str)
            and any(signature in value for signature in signatures)
            for key in ("stdout", "stderr", "error")
            if (value := engine_meta.get(key)) is not None
        )

    def execute(self, req: EngineRequest) -> EngineResult:
        req.workdir.mkdir(parents=True, exist_ok=True)
        if req.workdir.is_symlink() or not req.workdir.is_dir():
            raise PolicyError("Adapter workdir must be a non-symlink directory.")
        raw_path = req.workdir / f"{self.id}-{time.time_ns()}.json"
        started = time.perf_counter()
        stdout = ""
        meta: dict[str, object] = {}
        try:
            prompt = req.prompt_path.read_text(encoding="utf-8")
            argv = list(self.argv(req, prompt))
            cwd = req.execution_cwd or req.workdir
            if req.execution_policy is not None:
                # JailRunner captures its child internally, so the streaming fuse cannot
                # observe this path. The jail prevents tool use; inspect captured stdout
                # afterward for direct tool-call evidence.
                completed = JailRunner().run(
                    argv,
                    input_paths=req.input_paths,
                    policy=req.execution_policy,
                    timeout_s=req.timeout_s,
                )
                meta["isolation"] = "jail"
                if completed.stdout.startswith(TRUNCATED_PREFIX):
                    raise PolicyError(
                        "engine output passed the capture limit, so it cannot be "
                        "inspected for tool calls"
                    )
            elif req.no_tools:
                completed, tool_call_blocked = _run_with_tool_fuse(
                    argv, cwd, req.timeout_s
                )
                if tool_call_blocked:
                    meta["toolCallBlocked"] = True
            else:
                completed = subprocess.run(
                    argv,
                    cwd=cwd,
                    timeout=req.timeout_s,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            stdout = completed.stdout
            meta["returncode"] = completed.returncode
            if completed.stderr:
                meta["stderr"] = completed.stderr
            if req.execution_policy is not None and _TOOL_CALL_RE.search(stdout):
                meta["toolCallBlocked"] = True
            envelope = _first_object(stdout)
            if isinstance(envelope, dict):
                usage = envelope.get("usage") or envelope.get("usage_metadata")
                if isinstance(usage, dict):
                    meta["tokenUsage"] = usage
                # The model the engine reports it ran (claude names it in
                # modelUsage), recorded beside the requested one.
                reported = _reported_models(envelope)
                if reported:
                    meta["reportedModels"] = reported
                cost = envelope.get("total_cost_usd")
                if isinstance(cost, int | float) and not isinstance(cost, bool):
                    meta["totalCostUsd"] = cost
                num_turns = envelope.get("num_turns")
                if isinstance(num_turns, int) and not isinstance(num_turns, bool):
                    meta["numTurns"] = num_turns
                engine_error = envelope.get("error")
                if isinstance(engine_error, str) and engine_error:
                    # agy reports refusals such as an invalid model selection here.
                    meta["error"] = engine_error
            status = "error" if completed.returncode else "malformed"
            output = (
                self._engine_output(stdout, req.output_schema)
                if completed.returncode == 0
                else None
            )
            if output is not None and (
                req.output_schema is None or _valid(output, req.output_schema)
            ):
                status = "ok"
        except (
            OSError,
            PolicyError,
            SchemaError,
            subprocess.SubprocessError,
            UnicodeError,
        ) as exc:
            status = "error"
            output = None
            stdout = stdout or str(exc)
            meta["error"] = f"{type(exc).__name__}: {exc}"
        try:
            _safe_write_text(raw_path, stdout)
        except OSError as exc:
            status = "error"
            output = None
            meta["error"] = f"{type(exc).__name__}: {exc}"
        duration = max(0, round((time.perf_counter() - started) * 1000))
        return EngineResult(status, output, raw_path, duration, meta)


class ClaudeCliAdapter(AntigravityAdapter):
    """Run a judge through the unmodified `claude -p` binary.

    Credential delivery depends on `zai-core setup`: with a relayed credential the
    jail holds only a base URL and a per-run secret and the host-side relay
    (`zai_core.sandbox.relay`) injects the real credential; without one, the setup
    token (`zai_core.claude_auth`) enters the jail, which is unprotected. The jail
    gets an empty HOME either way; tools are switched off with `--tools ""`,
    sessions are not persisted, and the verdict comes back as
    `structured_output` validated against the rubric's schema by the CLI.
    """

    id = "claude"
    supports_schema = True
    supports_effort = True
    supports_parallel = True
    # `--tools ""` removes every tool before the model sees the prompt.
    safe_for_untrusted_input = True

    def argv(self, req: EngineRequest, prompt: str) -> Sequence[str]:
        claude = shutil.which("claude")
        if claude is None:
            raise PolicyError("Engine binary 'claude' is not on PATH")
        argv = [
            str(Path(claude).resolve()),
            "-p",
            prompt,
            "--model",
            req.model,
            "--effort",
            req.effort,
            "--output-format",
            "json",
            "--tools",
            "",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--disable-slash-commands",
        ]
        if req.output_schema is not None:
            argv.extend(
                ["--json-schema", json.dumps(req.output_schema, separators=(",", ":"))]
            )
        return argv

    def prerequisites(self) -> AdapterPrereqs:
        quiet_env = (
            ("IS_SANDBOX", "1"),
            ("DISABLE_AUTOUPDATER", "1"),
            ("CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC", "1"),
            # A judge call is one request whose prompt is never read again
            # (parallel samples each write their own copy), so a cache write
            # only adds its premium: 2x the input price at the 1-hour TTL a
            # subscription login uses.
            ("DISABLE_PROMPT_CACHING", "1"),
        )
        try:
            spec = relay_credential()
            if spec is not None:
                load_credential(spec)  # fail the preflight, not the first call
        except PolicyError as exc:
            return AdapterPrereqs(
                "relay", "unusable-credential", refusal=f"Claude judges: {exc}"
            )
        if spec is not None:
            channel = (
                "relay-api-key" if spec.kind == KIND_API_KEY else "relay-setup-token"
            )
            return AdapterPrereqs(channel, "ok", env=quiet_env, credential=spec)
        token = claude_oauth_token()
        if token is None:
            return AdapterPrereqs(
                "oauth-token",
                "missing-token",
                refusal="Claude judges need a setup token. " + CLAUDE_SETUP_HINT,
            )
        return AdapterPrereqs(
            "oauth-token",
            "ok",
            env=((CLAUDE_TOKEN_ENV, token), *quiet_env),
        )

    def quota_retry_after(self, engine_meta: Mapping[str, object]) -> float | None:
        """Seconds to wait on a rate limit or overload; a spent plan limit is long."""
        text = " ".join(
            value
            for key in ("stdout", "stderr", "error")
            if isinstance(value := engine_meta.get(key), str)
        ).lower()
        if "usage limit" in text or "hit your limit" in text:
            # The plan's 5-hour or weekly window; waiting would stall the gate.
            return 3600.0 * 5
        if any(
            signature in text
            for signature in ("rate_limit", "rate limit", "overloaded", "529", '"429"')
        ):
            return 60.0
        return None

    def execute(self, req: EngineRequest) -> EngineResult:
        """Surface the CLI's own error text: claude reports it in `result`."""
        result = super().execute(req)
        try:
            envelope = _first_object(result.raw_output_path.read_text("utf-8"))
        except OSError:
            return result
        if not isinstance(envelope, dict) or envelope.get("is_error") is not True:
            return result
        meta = dict(result.engine_meta)
        message = envelope.get("result")
        if isinstance(message, str) and message:
            meta["error"] = message[:2000]
        return EngineResult(
            "error", None, result.raw_output_path, result.duration_ms, meta
        )

    def is_auth_failure(self, engine_meta: Mapping[str, object]) -> bool:
        signatures = (
            "invalid api key",
            "please run /login",
            "oauth token has expired",
            "authentication_error",
            "not logged in",
        )
        return any(
            isinstance(value, str)
            and any(signature in value.lower() for signature in signatures)
            for key in ("stdout", "stderr", "error")
            if (value := engine_meta.get(key)) is not None
        )


def _reported_models(envelope: Mapping[str, object]) -> list[str]:
    models: list[str] = []
    usage = envelope.get("modelUsage")
    if isinstance(usage, dict):
        models.extend(str(name) for name in usage if name)
    model = envelope.get("model")
    if isinstance(model, str) and model and model not in models:
        models.append(model)
    return sorted(models)


_TOOL_CALL_RE = re.compile(
    r'"(?:type|event|kind)"\s*:\s*"(?:tool_use|tool_call|function_call)"'
)


def _run_with_tool_fuse(
    argv: Sequence[str], cwd: Path, timeout_s: int
) -> tuple[subprocess.CompletedProcess[str], bool]:
    """Stop agy as soon as its streamed transport reports a tool call."""
    process = subprocess.Popen(
        list(argv),
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None and process.stderr is not None
    streams = selectors.DefaultSelector()
    streams.register(process.stdout, selectors.EVENT_READ, "stdout")
    streams.register(process.stderr, selectors.EVENT_READ, "stderr")
    for stream in (process.stdout, process.stderr):
        os.set_blocking(stream.fileno(), False)
    output = {"stdout": bytearray(), "stderr": bytearray()}
    buffers = {"stdout": bytearray(), "stderr": bytearray()}
    deadline = time.monotonic() + timeout_s
    tool_call_blocked = False
    try:
        while streams.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout_s)
            events = streams.select(remaining)
            if not events:
                continue
            for key, _ in events:
                try:
                    chunk = os.read(key.fileobj.fileno(), 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    streams.unregister(key.fileobj)
                    continue
                output[key.data].extend(chunk)
                buffers[key.data].extend(chunk)
                completed_lines = buffers[key.data].split(b"\n")
                buffers[key.data] = bytearray(completed_lines.pop())
                candidates = [
                    line.decode("utf-8", errors="replace") for line in completed_lines
                ]
                # A transport stream need not be newline-delimited.  Scan its
                # unfinished tail too, rather than waiting for a line boundary.
                if buffers[key.data]:
                    candidates.append(
                        buffers[key.data].decode("utf-8", errors="replace")
                    )
                if key.data == "stdout" and any(
                    _TOOL_CALL_RE.search(candidate) for candidate in candidates
                ):
                    tool_call_blocked = True
                    process.terminate()
                    break
                if time.monotonic() >= deadline:
                    raise subprocess.TimeoutExpired(argv, timeout_s)
            if tool_call_blocked:
                break
        if tool_call_blocked:
            try:
                tail_stdout, tail_stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                tail_stdout, tail_stderr = process.communicate(timeout=5)
            output["stdout"].extend(tail_stdout.encode("utf-8"))
            output["stderr"].extend(tail_stderr.encode("utf-8"))
        else:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
    except BaseException:
        process.kill()
        process.communicate()
        raise
    finally:
        streams.close()
    return (
        subprocess.CompletedProcess(
            list(argv),
            process.returncode,
            output["stdout"].decode("utf-8", errors="replace"),
            output["stderr"].decode("utf-8", errors="replace"),
        ),
        tool_call_blocked,
    )


ADAPTERS: dict[str, EngineAdapter] = {
    "antigravity": AntigravityAdapter(),
    "claude": ClaudeCliAdapter(),
}

__all__ = [
    "ADAPTERS",
    "AdapterPrereqs",
    "AntigravityAdapter",
    "ClaudeCliAdapter",
    "EngineAdapter",
    "EngineRequest",
    "EngineResult",
]
