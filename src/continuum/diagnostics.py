"""Phase 0 diagnostics: OS, Python, Git, Codex, and Antigravity availability & capabilities."""

from __future__ import annotations

import platform
import shutil
import subprocess
import sys
from typing import Any

from continuum.adapters import AntigravityAdapter, CodexAdapter


def _probe_version(cmd: list[str]) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
        if proc.returncode == 0:
            return proc.stdout.strip() or proc.stderr.strip() or "ok"
    except (OSError, subprocess.SubprocessError):
        pass
    return None


def run_diagnostics() -> dict[str, Any]:
    git_path = shutil.which("git")
    git_ver = _probe_version([git_path, "--version"]) if git_path else None

    codex = CodexAdapter(use_real_cli=True)
    agy = AntigravityAdapter(use_real_cli=True)

    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "git": {"installed": bool(git_path), "path": git_path, "version": git_ver},
        "codex": codex.health().model_dump(),
        "antigravity": agy.health().model_dump(),
        "capabilities": {
            "codex": codex.capabilities().model_dump(),
            "antigravity": agy.capabilities().model_dump(),
        },
    }
