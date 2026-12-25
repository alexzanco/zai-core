# From the library to a jailed Archon node

zai-core is a library. To run an agent in a jail from an Archon workflow you
write two small things: a step that stages the work, and a **supervisor**, an
executable that builds the jail and answers the agent's requests. The
[hello-note example](../examples/hello-note) has both. Every code block on this
page comes from it.

```text
stage step (your code)    packet.json + policy.json
        |
Archon agent node         sandbox: policy_path, supervisor_bin
        |
Archon plugin             supervisor run --policy ... -- claude ...
        |
your supervisor           zai_core.sandbox.run_supervised + your broker
        |
bwrap jail                packet read-only, one output folder, the `stage` client
```

The plugin is
[archon-jailed-providers](https://github.com/alexzanco/archon-jailed-providers).
The quickstart installs it: [quickstart.md](quickstart.md).

**`zai-core-sandbox` alone runs nothing.** It has no broker, and only your code
knows what the agent may ask for. It refuses every run with `sandbox supervisor
requires a consumer-owned broker factory`.

## The packet

The packet is the agent's only input file. Your stage step writes it on the host,
before the agent node. The agent cannot change it.

It is one JSON object in a UTF-8 file. The supervisor checks three header fields
against the policy and refuses the run when one differs:

| Field | Must equal | Meaning |
|---|---|---|
| `packet` | the policy's `packet_type` | What kind of packet this is, with your own version, such as `hello.v1`. |
| `runId` | the policy's `run_id` | The workflow run. |
| `externalId` | the policy's `external_id` | The thing this run works on. |

All other fields are yours; the supervisor does not read them. `stage` and
`itemKey` in the example are such fields.

```python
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
```

Limits:

- The file must exist and be a regular file.
- zai-core sets no size limit on it. The agent reads it, so its size costs tokens.
- With `packet_sha256` (`sha256:<hex>`) in the policy, the bytes must match.
- In the jail it is read-only at `/workspace/inputs/<file name>`.
- The policy's `rw_output` must lie below the packet's folder, or below
  `output_root` when the policy names one.

## The policy

The stage step also writes the policy: who the run is, where the packet and the
output folder are, which capabilities exist, the network class and the limits.
Keys, types and defaults are listed in
[contracts/agent-execution-policy.md](../contracts/agent-execution-policy.md#supervisor-policy-file-zai-core-sandbox-run---policy).
See `cmd_stage` in [hello.py](../examples/hello-note/hello.py).

## The supervisor

Your supervisor is one program with one subcommand, `run`. The plugin calls it
like this, and it must accept every flag:

```python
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
```

The broker is your part. It declares each capability the policy names, for one
run. Here there is one, `gate.run-deterministic`, which the agent calls as
`stage run-gate`. It gives the agent early feedback only; the commit still needs
the gate on the host.

```python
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
```

Then hand everything to `run_supervised`. It builds the jail, starts the broker
and the credential relay, runs the command after `--`, and cleans up:

```python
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
```

The last line on stdout is the result the plugin reads. Exit 0 means the agent
ran to its end. `supervisor_exit_code` gives every other status its own exit code
([table](../PUBLIC-API.md#exit-codes)). For those, read `status` and `stderr` in the result
([operations.md](operations.md#inspect-a-failed-run)).

Archon runs an executable, so the example has a small wrapper,
`hello-sandbox`, that starts `supervisor.py` in the project's environment:

```bash
#!/usr/bin/env bash
# Supervisor executable (runs on the host, outside the jail). Archon's jailed
# provider calls it as: hello-sandbox run --policy ... [--credential KIND:PATH] -- <cli>
HERE="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
exec uv run -q --project "$HERE" python "$HERE/supervisor.py" "$@"
```

## Try it without a model

Run these in `examples/hello-note`. They stage a run and start `cat` in the jail
in place of an agent:

<!-- test: try-it -->
```bash
uv run python hello.py stage my-test-run
capture="$(mktemp -d)"
./hello-sandbox run --policy work/my-test-run/stage/policy.json \
  --capture-root "$capture" -- /bin/cat /workspace/inputs/packet.json
```

The output is one JSON line with `"status":"ok"` and the packet in `stdout`.

## The workflow

Archon does not substitute `$node.output` inside `sandbox:`. So a bash node
copies the staged policy and links the supervisor to a fixed place for the run
([jail.py](../examples/hello-note/jail.py)):

```yaml
- id: jail
  depends_on: [stage]
  always_run: true
  bash: |
    set -euo pipefail
    POLICY=$stage.output.policyPath
    SUPERVISOR=$stage.output.supervisorBinary
    uv run -q python jail.py publish --slot note --policy "$POLICY" --supervisor "$SUPERVISOR"
```

The agent node names that place:

```yaml
- id: write
  command: hello-author
  context: same
  idle_timeout: 600000
  sandbox:
    os: bwrap
    policy_path: ${XDG_RUNTIME_DIR}/archon-jail/${WORKFLOW_ID}/note/policy.json
    supervisor_bin: ${XDG_RUNTIME_DIR}/archon-jail/${WORKFLOW_ID}/note/supervisor
    fail_closed: true
    budget:
      enforcement: report
      max_tool_calls: 12
      max_wall_seconds: 600
```

A jailed turn must be a `prompt` or `command` node. Archon ignores `sandbox` on
`loop:` nodes, so use `loop_group:` to revise, as the example does.

## Trust the supervisor

A workflow file names the supervisor, and the supervisor is what confines the
agent. So the plugin runs only a supervisor that the operator's Archon config
trusts. `supervisor_bin` on a node does not grant that trust. One of these does,
under `assistants.claude-cli` in `~/.archon/config.yaml`:

- `supervisorBin`: this one file. `zai-core setup --supervisor PATH` writes it.
- `supervisorPaths`: any executable below these folders. List only folders the
  jail cannot write to.

Symlinks are followed first, so the file the link leads to must be trusted.

## After the agent

The jail only produces a file. Copy it out without following links, evaluate it
on the host with `StageRuntime.evaluate`, and commit with `StageRuntime.commit`.
See `cmd_promote`, `cmd_gate` and `cmd_commit` in
[hello.py](../examples/hello-note/hello.py) and [PLAYBOOK.md](../PLAYBOOK.md).
