import functools
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

import zai_core.sandbox.jail as jail
import zai_core.sandbox.supervisor as supervisor
from zai_core.sandbox._capture import BoundedCapture
from zai_core.sandbox.broker import BrokerContext, CapabilityBroker
from zai_core.sandbox.jail import AgentExecutionPolicy
from zai_core.sandbox.supervisor import (
    SupervisorError,
    SupervisorPolicy,
    _author_runtime,
    _prepare_capture_root,
    run_supervised,
)
from zai_core.sandbox.turn_probe import AgyTurnProbe


def _execution_policy(
    packet: Path, output: Path, *, network_class: str = "none"
) -> AgentExecutionPolicy:
    return AgentExecutionPolicy(
        allowed_inputs=(packet,),
        output_path=output,
        network_class=network_class,
        allow_host_network=network_class == "host",
        capability_names=frozenset({"source.get-slice"}),
        max_broker_calls=1,
        max_result_bytes=256,
        max_cumulative_result_bytes=256,
        max_wall_time_s=10,
    )


def test_author_runtime_strict_posture_binds_nothing(monkeypatch) -> None:
    monkeypatch.setenv("HOME", "/home/whoever")
    assert _author_runtime("none") == ((), (), ())


def test_author_runtime_host_posture_uses_private_home_and_no_session_bus(
    tmp_path: Path, monkeypatch
) -> None:
    home = tmp_path
    (home / ".gemini").mkdir()
    (home / ".local" / "share" / "keyrings").mkdir(parents=True)
    bus = tmp_path / "bus"
    bus.write_bytes(b"")  # stand-in for the session-bus socket
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={bus}")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)

    root = _prepare_capture_root(capture)
    rw_binds, ro_binds, env = _author_runtime("host", root)
    env_map = dict(env)

    assert rw_binds == (root,)
    assert home / ".gemini" not in rw_binds
    assert bus not in rw_binds  # the session bus would expose keyring + systemd
    assert not ro_binds
    assert env_map["HOME"] == str(capture / "author-home")
    assert env_map["XDG_CONFIG_HOME"].startswith(str(capture))
    assert "DBUS_SESSION_BUS_ADDRESS" not in env_map
    assert "XDG_RUNTIME_DIR" not in env_map


def test_author_runtime_host_posture_requires_private_capture_root(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)

    try:
        _author_runtime("host")
    except Exception as exc:
        assert "capture root" in str(exc)
    else:
        raise AssertionError("host author runtime accepted no capture root")


def test_supervisor_host_runtime_hides_host_gemini_and_clears_environment(
    tmp_path: Path, monkeypatch
) -> None:
    host_home = tmp_path / "host-home"
    host_gemini = host_home / ".gemini"
    host_gemini.mkdir(parents=True)
    (host_gemini / "brain-sentinel").write_text("private")
    consumer_project = tmp_path / "consumer-project"
    other_repo = tmp_path / "other-repo"
    other_slot = tmp_path / "other-slot"
    for sentinel in (consumer_project, other_repo, other_slot):
        sentinel.mkdir()
        (sentinel / "private").write_text("private")
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    monkeypatch.setenv("HOME", str(host_home))
    monkeypatch.setenv("ZAI_CORE_HOST_SENTINEL", "must-not-enter-jail")
    policy = _policy(tmp_path)
    policy = SupervisorPolicy(
        **{
            **policy.__dict__,
            "execution_policy": _execution_policy(
                policy.packet, policy.rw_output, network_class="host"
            ),
        }
    )

    result = run_supervised(
        policy,
        [
            "/bin/sh",
            "-c",
            f'test ! -e "{host_gemini}" '
            f'&& test ! -e "{consumer_project}" '
            f'&& test ! -e "{other_repo}" '
            f'&& test ! -e "{other_slot}" '
            '&& test -z "${ZAI_CORE_HOST_SENTINEL-}" '
            '&& test -d "$HOME/.config" '
            "&& printf ok > /workspace/output/result",
        ],
        broker_factory=_broker,
        capture_root=capture,
    )

    assert result.status == "ok", result.stderr
    assert (tmp_path / "output" / "result").read_text() == "ok"
    assert (capture / "author-home").is_dir()


def test_supervisor_rejects_reused_or_unsafe_capture_root(tmp_path: Path) -> None:
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    (capture / "used").write_text("no")
    try:
        _prepare_capture_root(capture)
    except Exception as exc:
        assert "non-reusable" in str(exc)
    else:
        raise AssertionError("reused capture root was accepted")


def _policy(tmp_path: Path) -> SupervisorPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text(
        json.dumps(
            {
                "packet": "prov.curate.v1",
                "runId": "run-1",
                "externalId": "ext-1",
                "committed": {"sourceSummaries": []},
            }
        )
    )
    return SupervisorPolicy(
        run_id="run-1",
        stage="curate",
        item_key="slot-1",
        external_id="ext-1",
        packet_type="prov.curate.v1",
        fail_closed=True,
        execution_policy=_execution_policy(packet, tmp_path / "output"),
    )


def _broker(
    policy: SupervisorPolicy, execution: AgentExecutionPolicy
) -> CapabilityBroker:
    return CapabilityBroker(
        context=BrokerContext(
            policy.run_id,
            f"{policy.stage}:{policy.item_key}",
            policy.external_id,
            frozenset(),
            execution.output_path,
        ),
        policy=execution,
        capabilities={
            "source.fetch": lambda **_args: {},
            "source.get-slice": lambda **_args: {},
            "gate.run-deterministic": lambda: {},
        },
    )


def test_supervisor_runs_jailed_child_and_cleans_runtime_dir(
    tmp_path: Path, monkeypatch
) -> None:
    runtime = tmp_path.parents[2]
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    result = run_supervised(
        _policy(tmp_path),
        ["/bin/sh", "-c", "printf done > /workspace/output/result"],
        broker_factory=_broker,
    )

    assert result.status == "ok", result.stderr
    assert (tmp_path / "output" / "result").read_text() == "done"
    assert not list((runtime / "zai-core").iterdir())


def test_supervisor_fails_closed_without_consumer_adapter(tmp_path: Path) -> None:
    result = run_supervised(_policy(tmp_path), ["/bin/true"])
    assert result.status == "SANDBOX_FAIL_CLOSED"
    assert "consumer-owned broker factory" in result.stderr


def test_a_failing_author_is_not_reported_as_a_containment_failure(
    tmp_path: Path, monkeypatch
) -> None:
    """A jailed process that runs and exits nonzero did not breach anything.

    Both outcomes were `SANDBOX_FAIL_CLOSED`, so a 2026-08-06 discovery author
    that exited 1 because it could not reach its model API was investigated as a
    containment refusal. The statuses must name different faults: this one is the
    author's, `SANDBOX_FAIL_CLOSED` is the sandbox's.
    """
    # Short runtime root: a nested tmp_path overruns the AF_UNIX path limit.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path.parents[2]))
    result = run_supervised(
        _policy(tmp_path), ["/bin/sh", "-c", "exit 7"], broker_factory=_broker
    )
    assert result.status == "AUTHOR_EXIT_NONZERO", result.stderr
    assert result.returncode == 7


def test_supervisor_rejects_foreign_instance_packet(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    policy.packet.write_text(
        '{"packet":"prov.curate.v1","runId":"other","externalId":"ext-1"}'
    )

    try:
        run_supervised(policy, ["/bin/true"], broker_factory=_broker)
    except Exception as exc:
        assert "foreign stage-instance packet" in str(exc)
    else:
        raise AssertionError("foreign stage packet was accepted")


def test_supervisor_accepts_packet_matching_declared_digest(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    digest = f"sha256:{hashlib.sha256(policy.packet.read_bytes()).hexdigest()}"
    policy = SupervisorPolicy(**{**policy.__dict__, "packet_sha256": digest})

    result = run_supervised(policy, ["/bin/true"], broker_factory=_broker)

    assert result.status == "ok"


def test_supervisor_rejects_packet_not_matching_declared_digest(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    digest = f"sha256:{hashlib.sha256(policy.packet.read_bytes()).hexdigest()}"
    packet = json.loads(policy.packet.read_text())
    packet["committed"] = {"sourceSummaries": ["mutated"]}
    policy.packet.write_text(json.dumps(packet))
    policy = SupervisorPolicy(**{**policy.__dict__, "packet_sha256": digest})

    with pytest.raises(SupervisorError, match="does not match its declared digest"):
        run_supervised(policy, ["/bin/true"], broker_factory=_broker)


def test_supervisor_sigterm_cleans_socket_and_reaps_child(tmp_path: Path) -> None:
    policy = _policy(tmp_path)
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(
        json.dumps(
            {
                "run_id": policy.run_id,
                "stage": policy.stage,
                "item_key": policy.item_key,
                "external_id": policy.external_id,
                "packet_type": policy.packet_type,
                "packet": str(policy.packet),
                "rw_output": str(policy.rw_output),
                "capabilities": ["source.get-slice"],
                "max_broker_calls": 1,
                "max_result_bytes": 256,
                "max_cumulative_result_bytes": 256,
                "max_wall_time_s": 10,
            }
        )
    )
    runtime = tmp_path.parents[2]
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    env = os.environ | {"XDG_RUNTIME_DIR": str(runtime)}
    runner_code = f"""
import os, signal, sys, threading
from pathlib import Path
from zai_core.sandbox.broker import BrokerContext, CapabilityBroker
from zai_core.sandbox.supervisor import SupervisorPolicy, run_supervised

policy = SupervisorPolicy.from_file(Path({str(policy_file)!r}))

def broker(pol, exec_pol):
    return CapabilityBroker(
        context=BrokerContext(
            pol.run_id,
            f"{{pol.stage}}:{{pol.item_key}}",
            pol.external_id,
            frozenset(),
            exec_pol.output_path,
        ),
        policy=exec_pol,
        capabilities={{
            "source.fetch": lambda **_args: {{}},
            "source.get-slice": lambda **_args: {{}},
            "gate.run-deterministic": lambda: {{}},
        }},
    )

abort = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: abort.set())
signal.signal(signal.SIGINT, lambda *_: abort.set())

res = run_supervised(
    policy,
    ["/bin/sh", "-c", "sleep 10"],
    broker_factory=broker,
    abort_event=abort,
    capture_root=Path({str(capture)!r}),
)
sys.exit(124 if res.status == "BUDGET_ABORT" else (res.returncode or 0))
"""
    process = subprocess.Popen(
        [sys.executable, "-c", runner_code],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    # Generous for a loaded machine; the loop ends as soon as the socket exists.
    deadline = time.monotonic() + 30
    while not list((runtime / "zai-core").glob("*/broker.sock")):
        if process.poll() is not None or time.monotonic() > deadline:
            # A living process would keep the pipes open and hide its message.
            process.kill()
            stdout, stderr = process.communicate(timeout=10)
            raise AssertionError(f"supervisor did not start: {stdout} {stderr}")
        time.sleep(0.02)
    process.send_signal(signal.SIGTERM)
    # A stop may use its own five seconds before it kills; allow for those.
    stdout, stderr = process.communicate(timeout=20)

    assert process.returncode == 124, (stdout, stderr)
    assert not list((runtime / "zai-core").iterdir())


def test_supervisor_maps_wall_clock_timeout_to_budget_abort(tmp_path: Path) -> None:
    class TimeoutRunner:
        def run(self, *_: object, **__: object) -> object:
            raise subprocess.TimeoutExpired("agent", 1)

    result = run_supervised(
        _policy(tmp_path),
        ["/bin/true"],
        broker_factory=_broker,
        runner=TimeoutRunner(),  # type: ignore[arg-type]
    )
    assert result.status == "BUDGET_ABORT"


def _agy_capture(tmp_path: Path) -> tuple[Path, Path]:
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    transcript = (
        capture
        / "author-home/.gemini/antigravity-cli/brain/conversation"
        / ".system_generated/logs/transcript_full.jsonl"
    )
    return capture, transcript


def _agy_policy(tmp_path: Path) -> SupervisorPolicy:
    policy = _policy(tmp_path)
    return replace(
        SupervisorPolicy(
            **{
                **policy.__dict__,
                "execution_policy": _execution_policy(
                    policy.packet, policy.rw_output, network_class="host"
                ),
            }
        ),
        engine="agy",
    )


def _direct_agy_runner() -> jail.JailRunner:
    class DirectRunner(jail.JailRunner):
        def argv(self, command, **_kwargs):  # type: ignore[override]
            return [sys.executable, command[0], *command[1:]]

    return DirectRunner(executable=sys.executable)


def _agy_script(
    tmp_path: Path, transcript: Path, rows: list[dict], delay: float
) -> Path:
    script = tmp_path / "agy"
    script.write_text(
        "import json,time\n"
        "from pathlib import Path\n"
        f"p=Path({str(transcript)!r})\n"
        "p.parent.mkdir(parents=True,exist_ok=True)\n"
        f"rows={rows!r}\n"
        "with p.open('w') as f:\n"
        " for row in rows:\n"
        "  f.write(json.dumps(row)+'\\n');f.flush()\n"
        f"time.sleep({delay!r})\n"
    )
    return script


def _final_row(**extra: object) -> dict:
    return {
        "source": "MODEL",
        "type": "PLANNER_RESPONSE",
        "status": "DONE",
        "content": "finished",
        "tool_calls": [],
        **extra,
    }


def _append_rows(transcript: Path, *rows: dict) -> None:
    transcript.parent.mkdir(parents=True, exist_ok=True)
    with transcript.open("a") as stream:
        for row in rows:
            stream.write(json.dumps(row) + "\n")


def _task_finished_row(
    step_index: int,
    *,
    task_index: int | None = None,
    conversation: str = "conversation",
    row_index: int | None = None,
    outcome: str = "finished",
) -> dict:
    task = step_index if task_index is None else task_index
    return {
        "step_index": step_index + 2 if row_index is None else row_index,
        "source": "SYSTEM",
        "type": "SYSTEM_MESSAGE",
        "status": "DONE",
        "content": (
            f'Task id "{conversation}/task-'
            f'{task}" {outcome} with result: synthetic result'
        ),
    }


def test_turn_probe_waits_for_background_step_and_new_final(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    probe = AgyTurnProbe(capture)
    _append_rows(
        transcript,
        {
            "step_index": 61,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "tool_calls": [
                {"name": "run_command", "args": {"WaitMsBeforeAsync": 10000}}
            ],
        },
        {
            "step_index": 62,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "RUNNING",
            "content": "synthetic background task",
        },
        _final_row(step_index=63),
    )
    assert not probe()
    _append_rows(transcript, _task_finished_row(62))
    assert not probe()  # completion alone does not make the earlier final current
    _append_rows(transcript, _final_row(step_index=65))
    assert probe()
    _append_rows(
        transcript,
        {
            "step_index": 66,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "content": "more work",
        },
    )
    assert not probe()


def test_resumed_probe_ignores_prior_final_and_running_rows(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    _append_rows(
        transcript,
        {"step_index": 1, "source": "MODEL", "status": "RUNNING"},
        _final_row(step_index=2),
    )
    probe = AgyTurnProbe(
        capture, conversation_id="conversation", start_at_current_end=True
    )
    assert not probe()
    _append_rows(transcript, _final_row(step_index=3))
    assert probe()
    _append_rows(
        transcript,
        {"step_index": 4, "source": "MODEL", "status": "RUNNING"},
        _final_row(step_index=5),
    )
    assert not probe()
    _append_rows(transcript, _task_finished_row(4), _final_row(step_index=7))
    assert probe()


def test_resumed_probe_discards_partial_prior_row(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    transcript.parent.mkdir(parents=True)
    transcript.write_text('{"source":"MODEL"', encoding="utf-8")
    probe = AgyTurnProbe(
        capture, conversation_id="conversation", start_at_current_end=True
    )
    with transcript.open("a", encoding="utf-8") as stream:
        stream.write(',"type":"PLANNER_RESPONSE","status":"DONE","content":"old"}\n')
    assert not probe()
    _append_rows(transcript, _final_row(step_index=1))
    assert probe()


def test_supervised_resume_uses_only_new_transcript_rows(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    _prepare_capture_root(capture)
    _append_rows(
        transcript,
        {"step_index": 1, "source": "MODEL", "status": "RUNNING"},
        _final_row(step_index=2),
    )
    script = tmp_path / "agy"
    script.write_text("import time\ntime.sleep(0.3)\n", encoding="utf-8")
    command = [str(script), "--print", "--conversation", "conversation"]
    result = run_supervised(
        _agy_policy(tmp_path),
        command,
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        reuse_capture_root=True,
        turn_exit_grace_s=0.1,
    )
    assert result.status == "ok", result.stderr

    script.write_text(
        "import json,time\n"
        "from pathlib import Path\n"
        f"p=Path({str(transcript)!r})\n"
        "with p.open('a') as f:\n"
        f" f.write(json.dumps({_final_row(step_index=3)!r})+'\\n');f.flush()\n"
        "time.sleep(10)\n",
        encoding="utf-8",
    )
    result = run_supervised(
        _agy_policy(tmp_path),
        command,
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        reuse_capture_root=True,
        turn_exit_grace_s=0.1,
    )
    assert result.status == "AUTHOR_TURN_EXIT_STALLED", result.stderr


def test_resumed_agy_requires_safe_conversation_id(tmp_path: Path) -> None:
    capture, _ = _agy_capture(tmp_path)
    _prepare_capture_root(capture)
    for command in (
        ["agy", "--print"],
        ["agy", "--print", "--conversation", "../outside"],
    ):
        result = run_supervised(
            _agy_policy(tmp_path),
            command,
            broker_factory=_broker,
            capture_root=capture,
            reuse_capture_root=True,
        )
        assert result.status == "SANDBOX_FAIL_CLOSED"


def test_turn_probe_releases_canceled_background_task(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    probe = AgyTurnProbe(capture)
    _append_rows(
        transcript,
        {"step_index": 8, "source": "MODEL", "type": "GENERIC", "status": "RUNNING"},
        _final_row(step_index=9),
    )
    assert not probe()
    _append_rows(transcript, _task_finished_row(8, outcome="was canceled"))
    assert not probe()
    _append_rows(transcript, _final_row(step_index=11))
    assert probe()


def test_turn_probe_never_finishes_without_matching_task_message(
    tmp_path: Path,
) -> None:
    capture, transcript = _agy_capture(tmp_path)
    probe = AgyTurnProbe(capture)
    _append_rows(
        transcript,
        {"step_index": 10, "source": "MODEL", "type": "GENERIC", "status": "RUNNING"},
        _final_row(step_index=11),
    )
    assert not probe()
    _append_rows(transcript, _task_finished_row(10, task_index=99))
    assert not probe()
    _append_rows(transcript, _task_finished_row(10, conversation="other", row_index=13))
    assert not probe()
    _append_rows(
        transcript,
        {
            "step_index": 14,
            "source": "SYSTEM",
            "type": "SYSTEM_MESSAGE",
            "status": "DONE",
            "content": 'Task id "conversation/task-nope" finished with result',
        },
    )
    assert not probe()
    _append_rows(transcript, _final_row(step_index=15))
    assert not probe()


def test_unfinished_background_task_remains_bounded_by_wall_budget(
    tmp_path: Path,
) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _agy_script(
        tmp_path,
        transcript,
        [
            {
                "step_index": 10,
                "source": "MODEL",
                "type": "GENERIC",
                "status": "RUNNING",
            },
            _final_row(step_index=11),
        ],
        10,
    )
    policy = _agy_policy(tmp_path)
    policy = replace(
        policy,
        execution_policy=replace(policy.execution_policy, max_wall_time_s=1),
    )
    result = run_supervised(
        policy,
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.2,
    )
    assert result.status == "BUDGET_ABORT"


def test_turn_probe_keeps_unidentified_or_partial_background_work_pending(
    tmp_path: Path,
) -> None:
    capture, transcript = _agy_capture(tmp_path)
    probe = AgyTurnProbe(capture)
    _append_rows(
        transcript,
        {"source": "MODEL", "type": "GENERIC", "status": "RUNNING"},
        _final_row(step_index=2),
    )
    assert not probe()
    _append_rows(
        transcript,
        {"step_index": 1, "source": "MODEL", "type": "GENERIC", "status": "DONE"},
    )
    assert not probe()
    transcript.write_text(json.dumps(_final_row(step_index=3)) + "\n")
    assert probe()  # replacement/truncation starts a new observation


def _timed_agy_script(
    tmp_path: Path, transcript: Path, events: list[tuple[float, dict]]
) -> Path:
    script = tmp_path / "agy"
    script.write_text(
        "import json,time\n"
        "from pathlib import Path\n"
        f"p=Path({str(transcript)!r})\n"
        "p.parent.mkdir(parents=True,exist_ok=True)\n"
        f"events={events!r}\n"
        "with p.open('w') as f:\n"
        " for delay,row in events:\n"
        "  time.sleep(delay);f.write(json.dumps(row)+'\\n');f.flush()\n"
        "time.sleep(10)\n"
    )
    return script


def test_background_gate_delays_watchdog_until_new_final(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _timed_agy_script(
        tmp_path,
        transcript,
        [
            (
                0,
                {
                    "step_index": 61,
                    "source": "MODEL",
                    "type": "PLANNER_RESPONSE",
                    "status": "DONE",
                    "tool_calls": [
                        {"name": "run_command", "args": {"WaitMsBeforeAsync": 10000}}
                    ],
                },
            ),
            (
                0,
                {
                    "step_index": 62,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "RUNNING",
                },
            ),
            (0, _final_row(step_index=63)),
            (
                0.5,
                _task_finished_row(62),
            ),
            (0, _final_row(step_index=65)),
        ],
    )
    started = time.monotonic()
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.2,
    )
    elapsed = time.monotonic() - started
    assert result.status == "AUTHOR_TURN_EXIT_STALLED", result.stderr
    assert 0.5 <= elapsed < 3


def test_new_model_turn_cancels_started_grace(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _timed_agy_script(
        tmp_path,
        transcript,
        [
            (0, _final_row(step_index=1)),
            (
                0.1,
                {
                    "step_index": 2,
                    "source": "MODEL",
                    "type": "GENERIC",
                    "status": "DONE",
                },
            ),
            (0.35, _final_row(step_index=3)),
        ],
    )
    started = time.monotonic()
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.2,
    )
    elapsed = time.monotonic() - started
    assert result.status == "AUTHOR_TURN_EXIT_STALLED", result.stderr
    assert 0.45 <= elapsed < 3


def test_final_turn_stalled_child_has_distinct_status_and_reaps_resources(
    tmp_path: Path, monkeypatch
) -> None:
    runtime = tmp_path.parents[2]
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.delenv("DBUS_SESSION_BUS_ADDRESS", raising=False)
    capture, transcript = _agy_capture(tmp_path)
    script = _agy_script(tmp_path, transcript, [_final_row()], 10)
    started = time.monotonic()
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print", "prompt"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.2,
    )
    assert result.status == "AUTHOR_TURN_EXIT_STALLED", result.stderr
    assert "0.2s" in result.stderr
    assert "finished" not in result.stderr
    assert time.monotonic() - started < 3
    assert not list((runtime / "zai-core").iterdir())
    assert not any(t.name.startswith("zai-core-broker") for t in threading.enumerate())


@pytest.mark.parametrize(
    "rows",
    [
        [{**_final_row(), "tool_calls": [{"name": "gate"}]}],
        [
            {
                "source": "MODEL",
                "type": "PLANNER_RESPONSE",
                "status": "DONE",
                "content": "",
            }
        ],
    ],
)
def test_tool_calls_and_empty_content_do_not_start_grace(
    tmp_path: Path, rows: list[dict]
) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _agy_script(tmp_path, transcript, rows, 0.3)
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.1,
    )
    assert result.status == "ok"


def test_final_turn_then_normal_exit_is_ok(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _agy_script(tmp_path, transcript, [_final_row()], 1.1)
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.5,
    )
    assert result.status == "ok"


def test_turn_probe_ignores_partial_rows_and_rejects_symlinks(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps(_final_row())[:-2])
    probe = AgyTurnProbe(capture)
    assert not probe()
    with transcript.open("a") as stream:
        stream.write("}\n")
    assert not probe()  # the malformed completed row is ignored
    with transcript.open("a") as stream:
        stream.write(json.dumps(_final_row()) + "\n")
    assert probe()
    transcript.unlink()
    outside = tmp_path / "outside"
    outside.write_text(json.dumps(_final_row()) + "\n")
    transcript.symlink_to(outside)
    with pytest.raises(OSError, match="unsafe transcript file"):
        AgyTurnProbe(capture)()


def test_turn_probe_uses_latest_conversation(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    transcript.parent.mkdir(parents=True)
    transcript.write_text(json.dumps(_final_row()) + "\n")
    newer = transcript.parents[3] / "new-conversation"
    newer.mkdir()
    assert not AgyTurnProbe(capture)()
    current = newer / ".system_generated/logs/transcript_full.jsonl"
    current.parent.mkdir(parents=True)
    current.write_text(json.dumps(_final_row()) + "\n")
    assert AgyTurnProbe(capture)()


def test_turn_probe_does_not_wait_for_a_fifo_swapped_in(
    tmp_path: Path, monkeypatch
) -> None:
    capture, transcript = _agy_capture(tmp_path)
    transcript.parent.mkdir(parents=True)
    os.mkfifo(transcript)
    probe = AgyTurnProbe(capture)
    # The author wins the race: the check saw a regular file, the open does not.
    monkeypatch.setattr(probe, "_latest_transcript", lambda: transcript)
    raised: list[BaseException] = []

    def observe() -> None:
        try:
            probe()
        except OSError as exc:
            raised.append(exc)

    thread = threading.Thread(target=observe, daemon=True)
    thread.start()
    thread.join(5)
    assert not thread.is_alive()
    assert "not a regular file" in str(raised[0])


def test_finished_task_scan_is_linear_in_author_text(tmp_path: Path) -> None:
    capture, transcript = _agy_capture(tmp_path)
    row = _task_finished_row(1) | {"content": 'Task id "a/task-1"' * 50_000}
    _append_rows(transcript, row, _final_row())
    started = time.monotonic()
    assert AgyTurnProbe(capture)()
    assert time.monotonic() - started < 2


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('Task id "c/task-1" finished with result: x', [("c", 1)]),
        ('Task id "c/task-1" a Task id "c/task-2" with result', [("c", 1)]),
        (
            'Task id "c/task-1" with result Task id "c/task-2" with result',
            [("c", 1), ("c", 2)],
        ),
        ('Task id "c/task-1" finished\n with result', []),
        ('Task id "c/task-1" with results', []),
        (' with result Task id "c/task-1"', []),
    ],
)
def test_finished_tasks_need_the_result_on_the_same_line(content, expected) -> None:
    assert list(AgyTurnProbe._finished_tasks(content)) == expected


@pytest.mark.parametrize("stop", ["budget", "abort"])
def test_a_blocked_turn_probe_cannot_hold_up_the_limits(
    tmp_path: Path, stop: str
) -> None:
    process = subprocess.Popen(
        ["sleep", "60"], stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    release, abort = threading.Event(), threading.Event()
    timer = threading.Timer(0.5, abort.set)
    if stop == "abort":
        timer.start()
    started = time.monotonic()
    try:
        watch = functools.partial(
            jail._watch,
            BoundedCapture(process),
            timeout=1 if stop == "budget" else 30,
            abort_event=abort,
            turn_complete=lambda: release.wait(60),
            turn_exit_grace_s=20,
        )
        if stop == "budget":
            with pytest.raises(subprocess.TimeoutExpired):
                watch()
        else:
            watch()
        assert process.returncode is not None
        assert time.monotonic() - started < 10
    finally:
        release.set()
        timer.cancel()
        process.kill()


def test_turn_probe_failure_fails_closed(tmp_path: Path, monkeypatch) -> None:
    capture, transcript = _agy_capture(tmp_path)
    script = _agy_script(tmp_path, transcript, [_final_row()], 10)
    monkeypatch.setattr(AgyTurnProbe, "__call__", lambda self: 1 / 0)
    result = run_supervised(
        _agy_policy(tmp_path),
        [str(script), "--print"],
        broker_factory=_broker,
        runner=_direct_agy_runner(),
        capture_root=capture,
        turn_exit_grace_s=0.1,
    )
    assert result.status == "SANDBOX_FAIL_CLOSED"
    assert "final-turn observation failed" in result.stderr


def test_stall_retains_external_abort_precedence(tmp_path: Path) -> None:
    capture, _ = _agy_capture(tmp_path)
    abort = threading.Event()

    class StalledRunner:
        def run(self, *_: object, **__: object) -> object:
            abort.set()
            raise jail.TurnExitStalled(
                subprocess.CompletedProcess("agy", -15, "", ""), 0.1
            )

    result = run_supervised(
        _agy_policy(tmp_path),
        ["agy", "--print"],
        broker_factory=_broker,
        runner=StalledRunner(),  # type: ignore[arg-type]
        abort_event=abort,
        capture_root=capture,
    )
    assert result.status == "BUDGET_ABORT"


def test_stall_retains_broker_failure_precedence(tmp_path: Path, monkeypatch) -> None:
    capture, _ = _agy_capture(tmp_path)

    class BrokenServer:
        def __init__(self, *_: object) -> None:
            pass

        def start(self) -> None:
            pass

        def serve_until(self, *_: object) -> None:
            raise OSError("broker listener failed")

        def close(self) -> None:
            pass

    class StalledRunner:
        def run(self, *_: object, abort_event: threading.Event, **__: object) -> object:
            assert abort_event.wait(timeout=1)
            raise jail.TurnExitStalled(
                subprocess.CompletedProcess("agy", -15, "", ""), 0.1
            )

    monkeypatch.setattr(supervisor, "BrokerServer", BrokenServer)
    result = run_supervised(
        _agy_policy(tmp_path),
        ["agy", "--print"],
        broker_factory=_broker,
        runner=StalledRunner(),  # type: ignore[arg-type]
        capture_root=capture,
    )
    assert result.status == "BROKER_FAILED"


def test_supervisor_aborts_the_jail_when_the_broker_thread_dies(
    tmp_path: Path, monkeypatch
) -> None:
    class BrokenServer:
        def __init__(self, *_: object) -> None:
            pass

        def start(self) -> None:
            pass

        def serve_until(self, *_: object) -> None:
            raise OSError("broker listener failed")

        def close(self) -> None:
            pass

    class WaitingRunner:
        def run(self, *_: object, abort_event: threading.Event, **__: object) -> object:
            assert abort_event.wait(timeout=1)
            return subprocess.CompletedProcess("agent", -15, "", "terminated")

    monkeypatch.setattr(supervisor, "BrokerServer", BrokenServer)
    result = run_supervised(
        _policy(tmp_path),
        ["/bin/true"],
        broker_factory=_broker,
        runner=WaitingRunner(),  # type: ignore[arg-type]
    )

    assert result.status == "BROKER_FAILED"
    assert "broker listener failed" in result.stderr


def test_supervisor_propagates_timeout_when_not_fail_closed(tmp_path: Path) -> None:
    class TimeoutRunner:
        def run(self, *_: object, **__: object) -> object:
            raise subprocess.TimeoutExpired("agent", 1)

    policy = SupervisorPolicy(**{**_policy(tmp_path).__dict__, "fail_closed": False})
    with pytest.raises(subprocess.TimeoutExpired):
        run_supervised(
            policy,
            ["/bin/true"],
            broker_factory=_broker,
            runner=TimeoutRunner(),  # type: ignore[arg-type]
        )


def test_supervisor_requires_a_declared_packet_type(tmp_path: Path) -> None:
    policy = tmp_path / "policy.json"
    policy.write_text(
        json.dumps(
            {
                "run_id": "run-1",
                "stage": "curate",
                "item_key": "slot-1",
                "external_id": "ext-1",
                "packet": str(tmp_path / "packet.json"),
                "rw_output": str(tmp_path / "output"),
                "capabilities": ["source.get-slice"],
            }
        )
    )
    try:
        SupervisorPolicy.from_file(policy)
    except SupervisorError as exc:
        assert "packet_type" in str(exc)
    else:
        raise AssertionError("missing packet_type was accepted")


def test_policy_net_true_grants_egress_not_the_host_namespace(tmp_path: Path) -> None:
    """`net: true` asks for the internet, not for the host's services.

    It resolved to the host network namespace, which also exposed every service
    on host loopback and let an author bypass the broker entirely. Sharing the
    host namespace is still reachable, but a policy must now say so by name.
    """
    packet = tmp_path / "packet.json"
    packet.write_text('{"packet":"prov.discover.v1"}')
    base = {
        "packet": str(packet),
        "rw_output": str(tmp_path / "out"),
        "run_id": "run-1",
        "stage": "discover",
        "item_key": "__singleton__",
        "external_id": "discover:run-1",
        "packet_type": "prov.discover.v1",
        "capabilities": ["site.inspect"],
    }
    policy_file = tmp_path / "policy.json"

    policy_file.write_text(json.dumps({**base, "net": True}))
    assert SupervisorPolicy.from_file(policy_file).execution_policy.network_class == (
        "egress"
    )

    policy_file.write_text(json.dumps({**base, "net": False}))
    assert SupervisorPolicy.from_file(policy_file).execution_policy.network_class == (
        "none"
    )

    policy_file.write_text(json.dumps({**base, "net": "host"}))
    assert SupervisorPolicy.from_file(policy_file).execution_policy.network_class == (
        "host"
    )

    policy_file.write_text(json.dumps({**base, "net": "sideways"}))
    with pytest.raises(SupervisorError, match="unsupported policy net value"):
        SupervisorPolicy.from_file(policy_file)


def _policy_base(tmp_path: Path) -> dict[str, object]:
    packet = tmp_path / "packet.json"
    packet.write_text('{"packet":"prov.curate.v1"}')
    return {
        "packet": str(packet),
        "rw_output": str(tmp_path / "out"),
        "run_id": "run-1",
        "stage": "curate",
        "item_key": "slot-1",
        "external_id": "ext-1",
        "packet_type": "prov.curate.v1",
        "capabilities": ["source.get-slice"],
    }


@pytest.mark.parametrize("typo", ["max_wall_time", "max_tool_call", "budgets"])
def test_policy_refuses_unknown_keys_naming_them(tmp_path: Path, typo: str) -> None:
    """A misspelt budget used to fall back to its default (300 s, 12 calls)."""
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps({**_policy_base(tmp_path), typo: 30}))
    with pytest.raises(SupervisorError) as exc:
        SupervisorPolicy.from_file(policy_file)
    assert f"unknown keys: {typo}" in str(exc.value)
    assert "max_wall_time_s" in str(exc.value)


@pytest.mark.parametrize(
    "budget",
    [
        "max_broker_calls",
        "max_result_bytes",
        "max_cumulative_result_bytes",
        "max_wall_time_s",
    ],
)
def test_policy_refuses_a_boolean_budget(tmp_path: Path, budget: str) -> None:
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps({**_policy_base(tmp_path), budget: True}))
    with pytest.raises(SupervisorError, match=budget):
        SupervisorPolicy.from_file(policy_file)


def test_policy_accepts_every_documented_key(tmp_path: Path) -> None:
    policy_file = tmp_path / "policy.json"
    full = {
        **_policy_base(tmp_path),
        "packet_sha256": "sha256:" + "0" * 64,
        "net": True,
        "output_root": str(tmp_path),
        "allow_host_network": False,
        "engine": "agy",
        "fail_closed": True,
        "max_broker_calls": 60,
        "max_result_bytes": 32768,
        "max_cumulative_result_bytes": 262144,
        "max_wall_time_s": 900,
        "credential": {"kind": "anthropic-api-key", "path": "/run/keys/anthropic"},
    }
    assert set(full) == supervisor.POLICY_KEYS
    policy_file.write_text(json.dumps(full))
    policy = SupervisorPolicy.from_file(policy_file).execution_policy
    assert policy.max_wall_time_s == 900
    assert policy.max_broker_calls == 60
    assert SupervisorPolicy.from_file(policy_file).credential is not None


# --- stopping an egress run ends the whole jail (REV-L4-010) -------------------

_needs_egress = pytest.mark.skipif(
    shutil.which("pasta") is None
    or shutil.which("nft", path=f"{os.environ.get('PATH', '')}:/usr/sbin:/sbin")
    is None,
    reason="requires the passt and nftables packages",
)

# $0 is a marker that only the jail's own processes carry on their command line.
_BEAT = "while :; do echo $0 >> /workspace/output/beat; sleep 0.1; done"


def _beat_command(tmp_path: Path) -> list[str]:
    return ["/bin/sh", "-c", _BEAT, f"beat-{tmp_path.name}-{os.getpid()}"]


def _pids_with(marker: str) -> list[int]:
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        if marker.encode() in cmdline.split(b"\0"):
            found.append(int(entry.name))
    return found


def _kill_strays(marker: str) -> None:
    """A failing run must not leave an author writing on the host."""
    for pid in _pids_with(marker):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def _assert_jail_is_dead(output: Path, marker: str) -> None:
    beat = output / "beat"
    size = beat.stat().st_size
    assert size > 0, "the author never ran"
    time.sleep(0.5)
    assert beat.stat().st_size == size, "the author kept writing after the stop"
    assert _pids_with(marker) == [], "a jail process survived the stop"


def _egress_run_policy(tmp_path: Path, wall_s: int) -> SupervisorPolicy:
    policy = _policy(tmp_path)
    execution = _execution_policy(
        policy.packet, policy.rw_output, network_class="egress"
    )
    return replace(policy, execution_policy=replace(execution, max_wall_time_s=wall_s))


@_needs_egress
@pytest.mark.parametrize("stop", ["wall-clock", "abort-event"])
def test_stopping_an_egress_run_ends_the_whole_jail(tmp_path: Path, stop: str) -> None:
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    policy = _egress_run_policy(tmp_path, wall_s=2 if stop == "wall-clock" else 30)
    command = _beat_command(tmp_path)
    abort = threading.Event()
    timer = threading.Timer(2, abort.set)
    if stop == "abort-event":
        timer.start()
    try:
        result = run_supervised(
            policy,
            command,
            broker_factory=_broker,
            abort_event=abort,
            capture_root=capture,
        )

        assert result.status == "BUDGET_ABORT", result.stderr
        _assert_jail_is_dead(policy.rw_output, command[-1])
    finally:
        timer.cancel()
        _kill_strays(command[-1])


@_needs_egress
@pytest.mark.parametrize(
    ("stop", "raised"),
    [("turn-stall", jail.TurnExitStalled), ("probe-error", jail.CompletionProbeError)],
)
def test_turn_watching_stops_end_the_whole_egress_jail(
    tmp_path: Path, stop: str, raised: type[Exception]
) -> None:
    policy = _egress_run_policy(tmp_path, wall_s=30).execution_policy
    command = _beat_command(tmp_path)
    beat = policy.output_path / "beat"

    def turn_complete() -> bool:
        if not beat.exists():
            return False
        if stop == "probe-error":
            raise OSError("unreadable transcript")
        return True

    try:
        with pytest.raises(raised):
            jail.JailRunner().run(
                command,
                input_paths=policy.allowed_inputs,
                policy=policy,
                turn_complete=turn_complete,
                turn_exit_grace_s=0.5,
            )

        _assert_jail_is_dead(policy.output_path, command[-1])
    finally:
        _kill_strays(command[-1])


@_needs_egress
def test_killing_the_supervisors_process_group_ends_an_egress_jail(
    tmp_path: Path,
) -> None:
    """The plugin contract: the jail stays in the caller's group, which Archon
    SIGKILLs when a turn is cancelled."""
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    policy = _egress_run_policy(tmp_path, wall_s=30)
    command = _beat_command(tmp_path)
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(
        json.dumps(
            {
                "run_id": policy.run_id,
                "stage": policy.stage,
                "item_key": policy.item_key,
                "external_id": policy.external_id,
                "packet_type": policy.packet_type,
                "packet": str(policy.packet),
                "rw_output": str(policy.rw_output),
                "capabilities": ["source.get-slice"],
                "net": True,
                "max_wall_time_s": 30,
            }
        )
    )
    runner_code = f"""
from pathlib import Path
from zai_core.sandbox.broker import BrokerContext, CapabilityBroker
from zai_core.sandbox.supervisor import SupervisorPolicy, run_supervised

def broker(pol, exec_pol):
    context = BrokerContext(
        pol.run_id, pol.stage, pol.external_id, frozenset(), exec_pol.output_path
    )
    return CapabilityBroker(
        context=context,
        policy=exec_pol,
        capabilities={{"source.get-slice": lambda **_args: {{}}}},
    )

run_supervised(
    SupervisorPolicy.from_file(Path({str(policy_file)!r})),
    {command!r},
    broker_factory=broker,
    capture_root=Path({str(capture)!r}),
)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", runner_code], start_new_session=True
    )
    try:
        deadline = time.monotonic() + 30
        while not (policy.rw_output / "beat").exists():
            assert process.poll() is None, "supervisor exited early"
            assert time.monotonic() < deadline, "the author never started"
            time.sleep(0.05)
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)
        time.sleep(0.5)

        _assert_jail_is_dead(policy.rw_output, command[-1])
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        _kill_strays(command[-1])


# --- output path and runtime folder (REV-L4-002, REV-L4-013) -------------------


def test_policy_file_refuses_a_symlinked_output(tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "out").symlink_to(tmp_path / "elsewhere")
    policy_file = tmp_path / "policy.json"
    policy_file.write_text(json.dumps(_policy_base(tmp_path)))

    with pytest.raises(SupervisorError, match="symlink"):
        SupervisorPolicy.from_file(policy_file)


def _runtime_parent_case(tmp_path: Path, monkeypatch, case: str) -> None:
    runtime = tmp_path / "run"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    parent = runtime / "zai-core"
    target = tmp_path / "elsewhere"
    target.mkdir(mode=0o700)
    if case == "symlink":
        parent.symlink_to(target)
    elif case == "dangling-symlink":
        parent.symlink_to(tmp_path / "missing")
    elif case == "file":
        parent.write_text("")
    else:
        parent.mkdir()
        parent.chmod(int(case, 8))


@pytest.mark.parametrize(
    "case", ["symlink", "dangling-symlink", "file", "0777", "0750"]
)
def test_supervisor_refuses_an_unsafe_runtime_folder(
    tmp_path: Path, monkeypatch, case: str
) -> None:
    _runtime_parent_case(tmp_path, monkeypatch, case)

    with pytest.raises(SupervisorError, match="runtime folder"):
        run_supervised(_policy(tmp_path), ["/bin/true"], broker_factory=_broker)


def test_supervisor_refuses_a_runtime_folder_owned_by_another_user(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(supervisor.os, "getuid", lambda: os.geteuid() + 1)

    with pytest.raises(SupervisorError, match="runtime folder"):
        run_supervised(_policy(tmp_path), ["/bin/true"], broker_factory=_broker)


def test_tmp_fallback_runtime_folder_is_per_user(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(supervisor, "user_runtime_dir", lambda: None)
    # Short: an AF_UNIX socket path has to fit in 108 bytes.
    with tempfile.TemporaryDirectory(dir="/tmp") as root:
        monkeypatch.setattr(supervisor, "_TMP_ROOT", Path(root), raising=False)

        result = run_supervised(
            _policy(tmp_path), ["/bin/true"], broker_factory=_broker
        )

        assert result.status == "ok", result.stderr
        assert [entry.name for entry in Path(root).iterdir()] == [
            f"zai-core-{os.getuid()}"
        ]


def test_capture_memory_does_not_grow_with_the_number_of_writes() -> None:
    # Two-byte writes: counting only payload bytes let the per-read objects use
    # over forty times the limit.
    from zai_core.sandbox._capture import _Tail

    class TinyReads:
        def __init__(self, count: int) -> None:
            self.left = count

        def __enter__(self):
            return self

        def __exit__(self, *_exc) -> None:
            return None

        def read1(self, _size: int) -> bytes:
            self.left -= 1
            return b"ab"[:] if self.left >= 0 else b""

    limit = 64 * 1024
    tail = _Tail(TinyReads(limit * 2), limit)  # type: ignore[arg-type]
    tail.thread.join(30)
    assert not tail.thread.is_alive()
    assert isinstance(tail._kept, bytearray)
    assert len(tail._kept) < 2 * limit
    assert tail.text().endswith("ab" * 100)


def test_cli_hands_the_stdin_file_to_the_supervised_run(
    tmp_path: Path, monkeypatch
) -> None:
    seen: dict[str, object] = {}

    def fake_run(policy, command, **options):
        seen.update(options, command=list(command))
        return supervisor.SupervisorResult("ok", 0)

    monkeypatch.setattr(supervisor, "run_supervised", fake_run)
    monkeypatch.setattr(SupervisorPolicy, "from_file", lambda _path: _policy(tmp_path))

    argv = ["run", "--policy", "p.json", "--stdin-file", "prompt.txt"]
    argv += ["--capture-root", "/c", "--reuse-capture-root", "--seed-file", "s"]
    argv += ["--pass-env", "E", "--credential", "anthropic-api-key:/k", "--", "cat"]
    code = supervisor.supervisor_main(
        _broker, snapshot=lambda policy: policy.stage, argv=argv
    )

    assert code == 0
    assert seen["stdin_path"] == Path("prompt.txt")
    assert seen["broker_factory"] is _broker
    assert seen["snapshot"] == _policy(tmp_path).stage
    assert seen["capture_root"] == Path("/c")
    assert seen["reuse_capture_root"] is True
    assert (seen["seed_files"], seen["pass_env"]) == (["s"], ["E"])
    assert seen["credential"].kind == "anthropic-api-key"
    assert seen["command"] == ["cat"]


@pytest.mark.parametrize("refusal", ["credential", "stage"])
def test_supervisor_main_reports_a_refusal_as_a_status(
    tmp_path: Path, monkeypatch, capsys, refusal: str
) -> None:
    monkeypatch.setattr(SupervisorPolicy, "from_file", lambda _path: _policy(tmp_path))

    def refuse(policy, _execution_policy):
        raise SupervisorError(f"unknown stage: {policy.stage}")

    before = signal.getsignal(signal.SIGTERM)
    flags = ["--credential", "nonsense"] if refusal == "credential" else []
    code = supervisor.supervisor_main(
        refuse, argv=["run", "--policy", "p.json", *flags, "--", "/bin/true"]
    )

    result = json.loads(capsys.readouterr().out)
    assert (code, result["status"]) == (120, "SANDBOX_FAIL_CLOSED")
    assert refusal in result["stderr"]
    assert signal.getsignal(signal.SIGTERM) is before


def test_supervisor_feeds_the_stdin_file_to_the_jailed_command(
    tmp_path: Path,
) -> None:
    source = tmp_path / "prompt"
    source.write_text("a long prompt")

    result = run_supervised(
        _policy(tmp_path), ["/bin/cat"], broker_factory=_broker, stdin_path=source
    )

    assert (result.status, result.stdout) == ("ok", "a long prompt")


def test_supervisor_fails_closed_on_a_symlinked_stdin_file(tmp_path: Path) -> None:
    source = tmp_path / "prompt"
    source.symlink_to("/etc/hostname")

    result = run_supervised(
        _policy(tmp_path), ["/bin/cat"], broker_factory=_broker, stdin_path=source
    )

    assert result.status == "SANDBOX_FAIL_CLOSED"
    assert "stdin file" in result.stderr


PASTA_DNS_WARNING = "Couldn't get any nameserver address\n"
PASTA_NO_IPV6 = "No routable interface for IPv6: IPv6 is disabled\n"


class _StderrRunner:
    def __init__(self, stderr: str) -> None:
        self.stderr = stderr

    def run(self, command, **_options):
        return subprocess.CompletedProcess(command, 0, "", self.stderr)


@pytest.mark.parametrize(
    "resolv_conf,stderr,expected",
    [
        # pasta cannot use a loopback resolver itself, and says so. The jail
        # still resolves through the forwarded port 53.
        ("nameserver 127.0.0.53\n", PASTA_DNS_WARNING + "mine\n", "mine\n"),
        (
            "nameserver 127.0.0.53\n",
            PASTA_NO_IPV6 + PASTA_DNS_WARNING + "mine\n",
            PASTA_NO_IPV6 + "mine\n",
        ),
        # Only pasta's own line, before the author starts, is dropped.
        ("nameserver 127.0.0.53\n", "mine\n" + PASTA_DNS_WARNING, None),
        # With no resolver at all the warning is true.
        ("", PASTA_DNS_WARNING, None),
    ],
    ids=["pasta first", "no IPv6", "author's own line", "no resolver"],
)
def test_the_false_pasta_nameserver_warning_is_not_shown_to_the_author(
    tmp_path: Path, monkeypatch, resolv_conf: str, stderr: str, expected: str | None
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path.parents[2]))
    resolvers = tmp_path / "resolv.conf"
    resolvers.write_text(resolv_conf)
    monkeypatch.setattr(jail, "_RESOLV_CONF", resolvers)
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    policy = _policy(tmp_path)
    policy = replace(
        policy,
        execution_policy=replace(policy.execution_policy, network_class="egress"),
    )
    result = run_supervised(
        policy,
        ["/bin/true"],
        broker_factory=_broker,
        runner=_StderrRunner(stderr),
        capture_root=capture,
    )
    assert result.status == "ok", result.stderr
    assert result.stderr == (stderr if expected is None else expected)


@pytest.mark.skipif(shutil.which("pasta") is None, reason="requires the passt package")
def test_a_quiet_egress_author_sees_no_nameserver_warning(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path.parents[2]))
    capture = tmp_path / "capture"
    capture.mkdir(mode=0o700)
    policy = _policy(tmp_path)
    policy = replace(
        policy,
        execution_policy=replace(policy.execution_policy, network_class="egress"),
    )
    result = run_supervised(
        policy, ["/bin/true"], broker_factory=_broker, capture_root=capture
    )
    assert result.status == "ok", result.stderr
    # On a host without IPv6 pasta also says so, and that is true.
    assert "nameserver" not in result.stderr
