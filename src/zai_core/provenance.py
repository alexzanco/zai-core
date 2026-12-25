"""Collect experiment provenance for ``StageEvaluationRequest.provenance``.

``collect`` fills what it can from the machine: the git SHA and dirty flag of
repositories, zai-core's own version, the sha256 of files (an author command file,
say) and the orchestrator run id. Every value is a string. Consumers add what
only they know (``authorTokens``, ``operatorMinutes``) to the returned dict.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from collections.abc import Mapping
from importlib import metadata
from pathlib import Path

from zai_core.errors import ValidationError

# Archon substitutes $WORKFLOW_ID in workflow bash nodes. It is the Archon run id
# and the run id consumers already pass to ``stage``. Pass it explicitly
# (``orchestrator_run_id=``) unless the node exports it into the environment.
DEFAULT_RUN_ID_ENV = "WORKFLOW_ID"


# These would point git at another repository than the one asked about.
_GIT_LOCATION_ENV = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")


def git_state(
    repo: str | Path, *, tracked: str | Path | None = None
) -> tuple[str, bool] | None:
    """Return (HEAD sha, dirty) for the git work tree at ``repo``, else None.

    With ``tracked``, also None unless that work tree tracks the file.
    """
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in _GIT_LOCATION_ENV
    }
    env["GIT_OPTIONAL_LOCKS"] = "0"

    def run(*args: str) -> str | None:
        try:
            done = subprocess.run(
                ["git", "-C", str(repo), *args],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                env=env,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return done.stdout if done.returncode == 0 else None

    if (
        tracked is not None
        and run("ls-files", "--error-unmatch", "--", str(tracked)) is None
    ):
        return None
    sha = run("rev-parse", "HEAD")
    if sha is None or not sha.strip():
        return None
    status = run("status", "--porcelain")
    if status is None:
        return None
    return sha.strip(), bool(status.strip())


def file_sha256(path: str | Path) -> str:
    """Hash a file as ``sha256:<hex>``; a missing file is a caller error."""
    try:
        return "sha256:" + hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as exc:
        raise ValidationError(
            "provenance-file-unreadable", f"Cannot hash {path}: {exc}"
        ) from exc


def _zai_core_version() -> str | None:
    try:
        return metadata.version("zai-core-python")
    except metadata.PackageNotFoundError:
        return None


def collect(
    *,
    repo: str | Path | None = None,
    files: Mapping[str, str | Path] | None = None,
    author_provider: str | None = None,
    author_model: str | None = None,
    orchestrator_run_id: str | None = None,
    run_id_env: str | None = DEFAULT_RUN_ID_ENV,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return a provenance mapping for ``StageEvaluationRequest.provenance``.

    Keys written when their source is available:

    - ``zaiCoreVersion``; ``zaiCoreCodeSha`` and ``zaiCoreCodeDirty`` when the zai-core
      package is imported from a git checkout (editable or source install).
    - ``codeSha`` and ``codeDirty`` (``"true"``/``"false"``) for ``repo``, the
      consumer repository; omitted if ``repo`` is not a git work tree.
    - ``<name>Sha256`` for each ``files`` entry, e.g. ``files={"authorPrompt":
      ".archon/commands/draft.md"}`` gives ``authorPromptSha256``. A missing
      file raises ``ValidationError``.
    - ``authorProvider`` and ``authorModel`` when given (what the workflow
      requested; record the reported model in ``extra`` if the engine exposes it).
    - ``orchestratorRunId``: ``orchestrator_run_id`` if given, else the value of
      the environment variable ``run_id_env`` (default ``WORKFLOW_ID``).
    - ``extra``: merged last, so a consumer adds ``operatorMinutes``,
      ``authorTokensIn`` and the like.
    """
    out: dict[str, str] = {}
    version = _zai_core_version()
    if version:
        out["zaiCoreVersion"] = version
    # Only when git tracks this module: an installed copy inside a consumer's
    # work tree (.venv) would otherwise report the consumer's commit.
    module = Path(__file__).resolve()
    own = git_state(module.parent, tracked=module)
    if own is not None:
        out["zaiCoreCodeSha"], dirty = own[0], own[1]
        out["zaiCoreCodeDirty"] = _flag(dirty)
    if repo is not None:
        state = git_state(repo)
        if state is not None:
            out["codeSha"] = state[0]
            out["codeDirty"] = _flag(state[1])
    for name, path in (files or {}).items():
        out[f"{name}Sha256"] = file_sha256(path)
    if author_provider:
        out["authorProvider"] = author_provider
    if author_model:
        out["authorModel"] = author_model
    run_id = orchestrator_run_id or (
        os.environ.get(run_id_env, "") if run_id_env else ""
    )
    if run_id:
        out["orchestratorRunId"] = run_id
    out.update(extra or {})
    return out


def _flag(value: bool) -> str:
    return "true" if value else "false"


__all__ = ["DEFAULT_RUN_ID_ENV", "collect", "file_sha256", "git_state"]
