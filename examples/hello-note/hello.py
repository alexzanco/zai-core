"""hello-note: the smallest jailed-author consumer of zai-core.

Run from this directory. HELLO_NET picks the author network class (none, egress,
host; default egress). HELLO_TOPIC overrides the note topic.

stage <run>    write packet + sandbox policy, print {policyPath, supervisorBinary, ...}
promote <run>  copy the author's out/note.md (no symlinks, regular file, <=16 KiB)
               to the trusted artifact path work/<run>/note.md
gate <run>     authoritative evaluation: deterministic check + Claude judge
commit <run>   guarded commit (domain write is an upsert keyed by run)
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import stat
import sys
from pathlib import Path

from zai_core.gate import NamedCheck, judge_named_check
from zai_core.state import StageCommitRequest, StageEvaluationRequest, StageRuntime

ROOT = Path(__file__).resolve().parent
DB = ROOT / "data" / "hello.sqlite"
STAGE = "hello"
TOPIC = os.environ.get(
    "HELLO_TOPIC", "why a sandboxed author should never commit its own work"
)
NET = os.environ.get("HELLO_NET", "egress")  # none | egress | host


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE TABLE IF NOT EXISTS notes (run_id TEXT PRIMARY KEY, body TEXT, "
        "committed_at TEXT DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.commit()
    return conn


def three_sentences(raw: bytes, ctx: dict) -> object:
    text = raw.decode("utf-8", "replace").strip()
    n = sum(text.count(c) for c in ".!?")
    return (
        []
        if n == 3
        else [{"code": "NOT_THREE_SENTENCES", "message": f"found {n} sentence ends"}]
    )


def checks() -> list[NamedCheck]:
    return [
        NamedCheck(id="three-sentences", kind="deterministic", fn=three_sentences),
        judge_named_check(ROOT / "rubrics" / "hello-note.md", fixture_ref="hello.py"),
    ]


def stage_dir(run: str) -> Path:
    return ROOT / "work" / run / "stage"


def artifact(run: str) -> Path:
    return ROOT / "work" / run / "note.md"


def cmd_stage(run: str) -> dict:
    d = stage_dir(run)
    (d / "out").mkdir(parents=True, exist_ok=True)
    packet = {
        "packet": "hello.v1",
        "stage": STAGE,
        "runId": run,
        "itemKey": run,
        "externalId": run,
        "topic": TOPIC,
        "instructions": (
            "Write exactly three sentences about the topic "
            "to /workspace/output/note.md."
        ),
    }
    raw = (json.dumps(packet, indent=1) + "\n").encode()
    (d / "packet.json").write_bytes(raw)
    net = {"none": False, "egress": True, "host": "host"}[NET]
    policy = {
        "run_id": run,
        "stage": STAGE,
        "item_key": run,
        "external_id": run,
        "packet_type": "hello.v1",
        "packet": str(d / "packet.json"),
        "packet_sha256": "sha256:" + hashlib.sha256(raw).hexdigest(),
        "rw_output": str(d / "out"),
        "capabilities": ["gate.run-deterministic"],
        "net": net,
        # "host" also needs the explicit opt-in.
        "allow_host_network": NET == "host",
        "fail_closed": True,
        "max_broker_calls": 12,
        "max_wall_time_s": 600,
    }
    (d / "policy.json").write_text(json.dumps(policy))
    return {
        "runId": run,
        "policyPath": str(d / "policy.json"),
        "supervisorBinary": str(ROOT / "hello-sandbox"),
        "noWork": False,
    }


def cmd_promote(run: str) -> dict:
    src = stage_dir(run) / "out" / "note.md"
    fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size > 16384:
            raise SystemExit("author output is not a regular file under 16 KiB")
        raw = os.read(fd, 16385)
    finally:
        os.close(fd)
    artifact(run).write_bytes(raw)
    return {"artifact": str(artifact(run)), "bytes": len(raw)}


def cmd_gate(run: str) -> dict:
    res = StageRuntime(connect()).evaluate(
        StageEvaluationRequest(
            module="hello-note",
            workflow="hello-note",
            run_id=run,
            stage=STAGE,
            item_key=run,
            artifact_path=artifact(run),
            checks=checks(),
            semantic_inputs={"topic": TOPIC},
        )
    )
    if res.verdict == "error":
        # Infrastructure, not the author's fault: stop the loop instead of
        # paying for another author turn.
        print(json.dumps(res.report)[:4000], file=sys.stderr)
        raise SystemExit(3)
    return {
        "verdict": "pass" if res.verdict == "green" else res.verdict,
        "receipt": json.dumps(res.report)[:4000],
    }


def cmd_commit(run: str) -> dict:
    def write(db, raw: bytes):
        db.execute(
            "INSERT INTO notes (run_id, body) VALUES (?, ?) ON CONFLICT(run_id) "
            "DO UPDATE SET body=excluded.body",
            (run, raw.decode()),
        )
        return run

    StageRuntime(connect()).commit(
        StageCommitRequest(
            module="hello-note",
            run_id=run,
            stage=STAGE,
            item_key=run,
            artifact_path=artifact(run),
            checks=checks(),
            domain_write=write,
            semantic_inputs={"topic": TOPIC},
        )
    )
    return {"committed": True}


if __name__ == "__main__":
    cmd, run = sys.argv[1], sys.argv[2]
    print(json.dumps(globals()[f"cmd_{cmd}"](run)))
