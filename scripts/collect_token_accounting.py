#!/usr/bin/env python3
"""Collect AGY gen_metadata token diagnostics into a durable JSON run report.

AGY stores accounting protobufs in per-conversation SQLite databases rather
than the workflow store. Conversation databases do not contain an Archon node
id, so callers may provide ``--session-node-map`` after correlating transcript
paths with workflow tool events (as documented in the token postmortem).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from zai_core.token_accounting import collect, workflow_metrics


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--conversations", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--session-node-map", type=Path)
    parser.add_argument("--archon-db", type=Path)
    parser.add_argument("--workflow-run-id")
    args = parser.parse_args()
    mapping = (
        json.loads(args.session_node_map.read_text()) if args.session_node_map else None
    )
    if (args.archon_db is None) != (args.workflow_run_id is None):
        parser.error("--archon-db and --workflow-run-id must be used together")
    metrics = (
        workflow_metrics(args.archon_db, args.workflow_run_id)
        if args.archon_db is not None
        else None
    )
    report = collect(args.conversations.glob("*.db"), mapping, metrics)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
