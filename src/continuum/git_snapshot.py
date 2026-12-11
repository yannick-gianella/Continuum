"""Git workspace inspection without duplicating repository files."""

from __future__ import annotations

import subprocess
from pathlib import Path

from continuum.models import WorkspaceState


def _run_git(workspace: Path, args: list[str]) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=10,
        )
        return proc.returncode, proc.stdout.strip()
    except (FileNotFoundError, subprocess.SubprocessError):
        return 1, ""


def capture_workspace_state(workspace_path: Path, lock_owner: str | None = None) -> WorkspaceState:
    """Inspect local Git branch, commit, modified/untracked files, and diff summary."""
    workspace = Path(workspace_path).resolve()
    rc_repo, _ = _run_git(workspace, ["rev-parse", "--is-inside-work-tree"])
    if rc_repo != 0:
        return WorkspaceState(path=str(workspace), lock_owner=lock_owner)

    _, branch = _run_git(workspace, ["rev-parse", "--abbrev-ref", "HEAD"])
    _, commit = _run_git(workspace, ["rev-parse", "--short", "HEAD"])
    _, status_out = _run_git(workspace, ["status", "--porcelain"])
    _, diff_stat = _run_git(workspace, ["diff", "--stat"])

    modified: list[str] = []
    untracked: list[str] = []
    for line in status_out.splitlines():
        if not line.strip():
            continue
        code = line[:2]
        rel_path = line[3:].strip()
        if code == "??":
            untracked.append(rel_path)
        else:
            modified.append(rel_path)

    return WorkspaceState(
        path=str(workspace),
        branch=branch or "unknown",
        commit=commit or "unknown",
        dirty=bool(modified or untracked),
        modified_files=modified,
        untracked_files=untracked,
        diff_summary=diff_stat,
        lock_owner=lock_owner,
    )
