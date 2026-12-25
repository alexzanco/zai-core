"""hello-sandbox: zai-core supervisor executable with a one-capability broker."""

from __future__ import annotations

import argparse
import json
import signal
import threading
from pathlib import Path

from zai_core.sandbox import (
    BrokerContext,
    CapabilityBroker,
    CredentialSpec,
    PolicyError,
    SupervisorPolicy,
    SupervisorResult,
    run_supervised,
    supervisor_exit_code,
)


def broker(policy: SupervisorPolicy, execution_policy):
    def deterministic() -> dict:
        import hello

        from zai_core.sandbox import gate_feedback

        out = execution_policy.output_path / "note.md"
        raw = out.read_bytes() if out.is_file() and not out.is_symlink() else b""
        reasons = hello.three_sentences(raw, {})
        return gate_feedback(
            {
                "verdict": "green" if not reasons else "red",
                "checks": [
                    {
                        "id": "three-sentences",
                        "kind": "deterministic",
                        "status": "pass" if not reasons else "fail",
                        "reasons": reasons,
                    }
                ],
            }
        )

    return CapabilityBroker(
        context=BrokerContext(
            run_id=policy.run_id,
            stage_instance_id=f"{policy.stage}:{policy.item_key}",
            external_id=policy.item_key,
            source_ids=frozenset(),
            output_path=execution_policy.output_path,
        ),
        policy=execution_policy,
        capabilities={"gate.run-deterministic": deterministic},
    )


def main() -> int:
    p = argparse.ArgumentParser(prog="hello-sandbox")
    run = p.add_subparsers(dest="command", required=True).add_parser("run")
    run.add_argument("--policy", required=True, type=Path)
    run.add_argument("--capture-root", required=True, type=Path)
    run.add_argument("--seed-file", action="append", default=[])
    run.add_argument("--reuse-capture-root", action="store_true")
    run.add_argument("--pass-env", action="append", default=[])
    run.add_argument("--stdin-file", type=Path)
    run.add_argument("--credential", metavar="KIND:PATH")
    run.add_argument("agent", nargs=argparse.REMAINDER)
    a = p.parse_args()
    if not a.agent or a.agent[0] != "--" or len(a.agent) == 1:
        p.error("run requires -- followed by the agent command")
    abort = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: abort.set())
    signal.signal(signal.SIGINT, lambda *_: abort.set())
    try:
        result = run_supervised(
            SupervisorPolicy.from_file(a.policy),
            a.agent[1:],
            broker_factory=broker,
            abort_event=abort,
            capture_root=a.capture_root,
            seed_files=a.seed_file,
            reuse_capture_root=a.reuse_capture_root,
            pass_env=a.pass_env,
            credential=CredentialSpec.parse_flag(a.credential)
            if a.credential
            else None,
            stdin_path=a.stdin_file,
        )
    except PolicyError as exc:
        # A refused policy is a documented status, not a crash.
        result = SupervisorResult("SANDBOX_FAIL_CLOSED", None, stderr=str(exc))
    print(json.dumps(result.__dict__, separators=(",", ":")))
    return supervisor_exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
