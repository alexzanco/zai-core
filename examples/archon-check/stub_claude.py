#!/usr/bin/env python3
"""Stands in for the `claude` program Archon starts, so that no model is called.

It speaks just enough of the stream-json protocol for one turn: it writes the
file the prompt names. Its first draft has a wrong price, so that you see a
rejection and a second round. Each prompt it gets is one line in STUB_LOG.
"""

import json
import os
import re
import sys
import uuid


def send(message: dict) -> None:
    print(json.dumps(message), flush=True)


def main() -> None:
    session = str(uuid.uuid4())
    args = sys.argv[1:]
    if args[:2] == ["plugin", "list"]:
        print("[]")  # Archon asks which Claude plugins are installed.
        return
    for flag in ("--resume", "--session-id"):
        if flag in args:
            session = args[args.index(flag) + 1]
    for line in sys.stdin:
        message = json.loads(line)
        if message["type"] == "control_request":
            send(
                {
                    "type": "control_response",
                    "response": {
                        "subtype": "success",
                        "request_id": message["request_id"],
                        "response": {},
                    },
                }
            )
        elif message["type"] == "user":
            answer(json.dumps(message["message"]["content"]), session)


def answer(prompt: str, session: str) -> None:
    path = re.search(r"(/[^\s\"\\]+/note\.md)", prompt)[1]
    retry = "NUMBER_NOT_IN_SOURCE" in prompt
    price = "34.50" if retry else "35"
    with open(path, "w", encoding="utf-8") as note:
        note.write(f"Heron lamp: {price} euro, ships on Monday.\n")
    if log := os.environ.get("STUB_LOG"):
        with open(log, "a", encoding="utf-8") as calls:
            calls.write(f"wrote {price}\n")
    send(
        {
            "type": "system",
            "subtype": "init",
            "session_id": session,
            "tools": [],
            "plugins": [],
        }
    )
    send(
        {
            "type": "assistant",
            "session_id": session,
            "parent_tool_use_id": None,
            "message": {
                "role": "assistant",
                "content": [{"type": "text", "text": "done"}],
            },
        }
    )
    send(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "done",
            "session_id": session,
            "num_turns": 1,
            "duration_ms": 1,
            "duration_api_ms": 0,
            "total_cost_usd": 0,
            "usage": {"input_tokens": 0, "output_tokens": 0},
        }
    )
    # Archon ends the turn when the session says it is idle.
    send(
        {
            "type": "system",
            "subtype": "session_state_changed",
            "state": "idle",
            "session_id": session,
        }
    )


if __name__ == "__main__":
    main()
