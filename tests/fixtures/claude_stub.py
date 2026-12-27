#!/usr/bin/env python3
"""A stand-in for `claude -p`: logs how it was called and replays an answer.

The plan file next to it is a list of calls, one object each; the last repeats.
"""

import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
calls = HERE / "calls.jsonl"
number = len(calls.read_text().splitlines()) if calls.exists() else 0
plans = json.loads((HERE / "plan.json").read_text())
plan = plans[min(number, len(plans) - 1)]
record = {
    "argv": sys.argv[1:],
    "stdin": sys.stdin.read(),
    "cwd": os.getcwd(),
    "files": os.listdir("."),
    "env": {
        name: value
        for name, value in os.environ.items()
        if name.startswith(("CLAUDE", "DISABLE", "ENABLE", "ZAI_STUB"))
    },
}
with calls.open("a") as handle:
    handle.write(json.dumps(record) + "\n")

if "sleep" in plan:
    time.sleep(plan["sleep"])
if "stderr" in plan:
    sys.stderr.write(plan["stderr"])
if "raw" in plan:
    sys.stdout.write(plan["raw"])
    sys.exit(plan.get("exit", 0))

model = sys.argv[sys.argv.index("--model") + 1]
init = {"type": "system", "subtype": "init", "tools": ["StructuredOutput"]}
builtin = {"name": "b", "path": "builtin", "source": "b@builtin"}
init |= {"mcp_servers": [], "plugins": [builtin]} | plan.get("init", {})
message = {"role": "assistant", "model": plan.get("model", model)}
message["content"] = plan.get("content", [])
result = {"type": "result", "subtype": "success", "is_error": False}
if "verdict" in plan:
    result["structured_output"] = plan["verdict"]
result |= plan.get("result", {})
events = [init, {"type": "assistant", "message": message}, result]
for event in plan.get("events", events):
    print(json.dumps(event))
sys.exit(plan.get("exit", 0))
