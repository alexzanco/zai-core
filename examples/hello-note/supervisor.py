"""hello-sandbox: zai-core supervisor executable with a one-capability broker."""

from __future__ import annotations

from zai_core.sandbox import (
    BrokerContext,
    CapabilityBroker,
    SupervisorPolicy,
    supervisor_main,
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


if __name__ == "__main__":
    raise SystemExit(supervisor_main(broker, prog="hello-sandbox"))
