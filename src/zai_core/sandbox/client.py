#!/usr/bin/python3
"""A small standard-library client for the current stage's declared surface."""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import sys
from collections.abc import Mapping, Sequence
from typing import Any


def getenv(name: str) -> str | None:
    """New ZAI_CORE_* name, then the deprecated ZANCO_* one (removed at 1.0).

    This file runs standalone inside the jail with no zai_core on the path, so it
    carries its own copy of zai_core._env.getenv.
    """
    return os.environ.get(name) or os.environ.get("ZANCO_" + name[len("ZAI_CORE_") :])


# Image generation plus read-back can take minutes (observed in a live run).
BROKER_CLIENT_TIMEOUT_S = 300


def _read_exact(connection: socket.socket, size: int) -> bytes:
    chunks: list[bytes] = []
    while size:
        chunk = connection.recv(size)
        if not chunk:
            raise RuntimeError("unexpected end of broker response")
        chunks.append(chunk)
        size -= len(chunk)
    return b"".join(chunks)


def _call(socket_path: str, request: Mapping[str, object]) -> dict[str, Any]:
    payload = json.dumps(request, separators=(",", ":")).encode("utf-8")
    timeout_s = float(getenv("ZAI_CORE_BROKER_TIMEOUT_S") or BROKER_CLIENT_TIMEOUT_S)
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(timeout_s)
            connection.connect(socket_path)
            connection.sendall(struct.pack("!I", len(payload)) + payload)
            size = struct.unpack("!I", _read_exact(connection, 4))[0]
            body = _read_exact(connection, size).decode("utf-8")
            response: dict[str, Any] = json.loads(body)
    except (OSError, RuntimeError, ValueError) as exc:
        reason = str(exc) or exc.__class__.__name__
        raise RuntimeError(f"broker unavailable: {reason}") from exc
    return response


def _print_json(value: object) -> None:
    """Print as UTF-8 whatever the locale; a lone surrogate stays escaped."""
    try:
        line = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
    except UnicodeEncodeError:
        line = json.dumps(value, separators=(",", ":")).encode()
    sys.stdout.flush()
    sys.stdout.buffer.write(line + b"\n")
    sys.stdout.buffer.flush()


def _command_name(capability: Mapping[str, Any]) -> str:
    """Derive the author-visible verb from whatever the broker declared."""
    declared = capability.get("command", capability["name"])
    return str(declared).replace(".", "-")


def _parser(
    program: str, capabilities: Sequence[Mapping[str, Any]]
) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=program)
    commands = parser.add_subparsers(dest="command", required=True)
    for capability in capabilities:
        command = commands.add_parser(_command_name(capability))
        for argument in capability["arguments"]:
            argument_name = str(argument["name"])
            flag = f"--{argument_name.replace('_', '-')}"
            if argument["type"] == "bool":
                # A flag: present is true, absent is false. Nothing to type-cast.
                command.add_argument(flag, dest=argument_name, action="store_true")
                continue
            argument_type = int if argument["type"] == "int" else str
            if argument["positional"]:
                command.add_argument(argument_name, type=argument_type)
            else:
                command.add_argument(
                    flag,
                    dest=argument_name,
                    type=argument_type,
                    required=bool(argument["required"]),
                )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    socket_path = getenv("ZAI_CORE_BROKER_SOCKET")
    if not socket_path:
        print("ZAI_CORE_BROKER_SOCKET is required", file=sys.stderr)
        return 2
    try:
        description = _call(socket_path, {"name": "describe", "arguments": {}})
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    if not description.get("ok"):
        # Surface the broker's own reason. A description that overruns the policy's
        # result cap arrives here as a well-formed refusal, and reporting it as
        # "invalid" would send the author hunting for the wrong fault.
        reason = description.get("error") or "no reason given"
        print(f"broker unavailable: {reason}", file=sys.stderr)
        return 3
    result = description.get("result")
    if not isinstance(result, Mapping) or not isinstance(
        capabilities := result.get("capabilities"), list
    ):
        print("broker unavailable: invalid capability description", file=sys.stderr)
        return 3
    program = os.path.basename(sys.argv[0])
    args = _parser(program, capabilities).parse_args(argv)
    selected = next(
        capability
        for capability in capabilities
        if _command_name(capability) == args.command
    )
    # An omitted optional argument is absent, not null: the broker validates
    # declared types and would reject `None`, and the handler behind it already
    # carries the default.
    arguments = {
        argument["name"]: value
        for argument in selected["arguments"]
        if (value := getattr(args, argument["name"])) is not None
    }
    request = {"name": selected["name"], "arguments": arguments}
    try:
        response = _call(socket_path, request)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 3
    _print_json(response)
    return 0 if response.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
