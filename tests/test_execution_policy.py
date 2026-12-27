from pathlib import Path

import pytest

from zai_core.sandbox.jail import AgentExecutionPolicy, PolicyError


def _policy(tmp_path: Path, **changes: object) -> AgentExecutionPolicy:
    packet = tmp_path / "packet.json"
    packet.write_text("{}")
    values: dict[str, object] = {
        "allowed_inputs": (packet,),
        "output_path": tmp_path / "output",
        "network_class": "none",
        "capability_names": frozenset({"source.get-slice"}),
        "max_broker_calls": 2,
        "max_result_bytes": 100,
        "max_cumulative_result_bytes": 200,
        "max_wall_time_s": 10,
    }
    values.update(changes)
    return AgentExecutionPolicy(**values)  # type: ignore[arg-type]


def test_execution_policy_accepts_explicit_supported_authority(tmp_path: Path) -> None:
    _policy(tmp_path).validate()


def test_execution_policy_allows_zero_tool_calls_for_toolless_judges(
    tmp_path: Path,
) -> None:
    _policy(tmp_path, capability_names=frozenset(), max_broker_calls=0).validate()


@pytest.mark.parametrize(
    "changes",
    [
        {"network_class": "proxy"},
        {"capability_names": frozenset({"shell.exec"})},
        {"max_result_bytes": 201},
    ],
)
def test_execution_policy_fails_closed_for_unsupported_or_unbounded_fields(
    tmp_path: Path, changes: dict[str, object]
) -> None:
    with pytest.raises(PolicyError):
        _policy(tmp_path, **changes).validate()


@pytest.mark.parametrize(
    "path", [Path("/"), Path.home(), pytest.param("gemini", id="gemini")]
)
def test_execution_policy_rejects_forbidden_runtime_mounts(
    tmp_path: Path, path: Path | str
) -> None:
    bind = tmp_path / ".gemini" if path == "gemini" else path
    if bind == tmp_path / ".gemini":
        bind.mkdir()
    with pytest.raises(PolicyError):
        _policy(tmp_path, runtime_ro_binds=(bind,)).validate()


@pytest.mark.parametrize(
    "path",
    [
        Path("/"),
        Path.home(),
        Path.cwd(),
        Path.cwd() / "src",
        pytest.param(
            Path.home() / ".ssh",
            marks=pytest.mark.skipif(
                not (Path.home() / ".ssh").exists(), reason="no SSH directory"
            ),
        ),
    ],
)
def test_execution_policy_rejects_mounts_outside_the_runtime_parents(
    tmp_path: Path, path: Path
) -> None:
    with pytest.raises(PolicyError, match="outside allowed runtime parents"):
        _policy(tmp_path, runtime_ro_binds=(path,)).validate()


def test_execution_policy_accepts_runtime_parent_mount(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "runtime"
    capture = runtime / "capture"
    capture.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))

    _policy(tmp_path, runtime_rw_binds=(capture,)).validate()


def test_execution_policy_ignores_forbidden_names_in_runtime_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = tmp_path / "scratch" / "runtime"
    capture = runtime / "capture"
    capture.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))

    _policy(tmp_path, runtime_rw_binds=(capture,)).validate()


def test_execution_policy_names_forbidden_runtime_component(tmp_path: Path) -> None:
    bind = tmp_path / ".gemini"
    bind.mkdir()

    with pytest.raises(PolicyError, match=r"forbidden component: '.gemini'"):
        _policy(tmp_path, runtime_ro_binds=(bind,)).validate()
