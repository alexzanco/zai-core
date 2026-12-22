"""Publish a staged jail where the Archon jailed provider plugin looks for it.

Archon does not substitute `$stage.output.policyPath` inside a node's `sandbox:`.
The plugin (alexzanco/archon-jailed-providers) expands only `${VAR}` from the
turn's environment, which carries `WORKFLOW_ID` and `XDG_RUNTIME_DIR`. So the
workflow runs a `jail` node before the author:

    jail.py publish --slot <group-id> --policy <policyPath> --supervisor <bin>

and the author node points at the fixed per-run convention

    ${XDG_RUNTIME_DIR}/archon-jail/${WORKFLOW_ID}/<group-id>/policy.json
    ${XDG_RUNTIME_DIR}/archon-jail/${WORKFLOW_ID}/<group-id>/supervisor

The policy is copied (mode 0600, directories 0700). The supervisor is a symlink
to the `hello-sandbox` script the stage named. `jail.py cleanup` removes the
run's folder; the workflow calls it from a final `trigger_rule: all_done` node.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
from pathlib import Path

# Infrastructure failure: the run must stop, never loop on it.
UNUSABLE_EXIT = 3
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*")


def run_dir(env: dict[str, str] | os._Environ[str] = os.environ) -> Path:
    runtime = env.get("XDG_RUNTIME_DIR", "")
    run_id = env.get("WORKFLOW_ID", "")
    if not runtime or not Path(runtime).is_absolute() or not Path(runtime).is_dir():
        raise ValueError(f"XDG_RUNTIME_DIR is not an absolute dir: {runtime!r}")
    if not _ID.fullmatch(run_id) or ".." in run_id:
        raise ValueError(f"WORKFLOW_ID is missing or not a plain id: {run_id!r}")
    return Path(runtime) / "archon-jail" / run_id


def publish(slot: str, policy: Path, supervisor: Path, env=os.environ) -> Path:
    if not _ID.fullmatch(slot) or ".." in slot:
        raise ValueError(f"slot is not a plain id: {slot!r}")
    if not policy.is_absolute() or not policy.is_file():
        raise ValueError(f"policy is not an existing absolute file: {policy}")
    if not supervisor.is_absolute() or not os.access(supervisor, os.X_OK):
        raise ValueError(f"supervisor is not an absolute executable: {supervisor}")
    root = run_dir(env)
    target = root / slot
    for directory in (root.parent, root, target):
        directory.mkdir(mode=0o700, exist_ok=True)
        directory.chmod(0o700)
    staged = target / ".policy.json.tmp"
    shutil.copyfile(policy, staged)
    staged.chmod(0o600)
    staged.replace(target / "policy.json")
    link = target / ".supervisor.tmp"
    link.unlink(missing_ok=True)
    link.symlink_to(supervisor)
    link.replace(target / "supervisor")
    return target


def cleanup(env=os.environ) -> Path:
    root = run_dir(env)
    shutil.rmtree(root, ignore_errors=True)
    return root


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="jail.py")
    commands = parser.add_subparsers(dest="command", required=True)
    pub = commands.add_parser("publish")
    pub.add_argument("--slot", required=True, help="the loop_group node id")
    pub.add_argument("--policy", required=True, type=Path)
    pub.add_argument("--supervisor", required=True, type=Path)
    commands.add_parser("cleanup")
    args = parser.parse_args(argv)
    try:
        if args.command == "publish":
            path = publish(args.slot, args.policy, args.supervisor)
        else:
            path = cleanup()
    except (ValueError, OSError) as exc:
        sys.stderr.write(f"jail.py: {exc}\n")
        return UNUSABLE_EXIT
    sys.stderr.write(f"jail.py: {args.command} {path}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
