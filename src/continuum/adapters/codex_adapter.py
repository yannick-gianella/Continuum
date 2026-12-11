"""Codex adapter: probes local `codex` CLI/App Server when present, or delegates to simulated mode."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from continuum.adapters.mock_adapter import MockAgentAdapter, MockSessionState
from continuum.models import AgentCapabilities, AgentHealth, QuotaStatus


def _discover_codex_jsonl_sessions(workspace_path: str) -> list[MockSessionState]:
    """Scan ~/.codex/sessions for real local JSONL session files matching workspace."""
    sessions_root = Path.home() / ".codex" / "sessions"
    if not sessions_root.is_dir():
        return []
    found: list[MockSessionState] = []
    for jsonl in sorted(sessions_root.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
        goal = ""
        try:
            for line in jsonl.read_text(encoding="utf-8", errors="ignore").splitlines()[:30]:
                data = json.loads(line)
                if isinstance(data, dict) and data.get("role") == "user" and data.get("content"):
                    goal = str(data["content"])[:200]
                    break
        except Exception:
            continue
        found.append(
            MockSessionState(
                session_id=jsonl.stem,
                workspace_path=workspace_path,
                goal=goal or f"Codex local session ({jsonl.stem})",
            )
        )
    return found


class CodexAdapter(MockAgentAdapter):
    """Codex adapter with real CLI capability probing and safe simulated fallback."""

    def __init__(self, *, use_real_cli: bool = True, **kwargs: object) -> None:
        super().__init__(provider_name="codex", **kwargs)  # type: ignore[arg-type]
        self.use_real_cli = use_real_cli
        self.executable = shutil.which("codex") if use_real_cli else None

    def capabilities(self) -> AgentCapabilities:
        caps = super().capabilities()
        if not self.executable:
            caps.exposes_quota = self.quota != QuotaStatus.UNKNOWN
        return caps

    def discover(self, workspace_path: str) -> list[str]:
        for s in _discover_codex_jsonl_sessions(workspace_path):
            if s.session_id not in self.sessions:
                self.sessions[s.session_id] = s
        return super().discover(workspace_path)

    def health(self) -> AgentHealth:
        if self.executable:
            try:
                proc = subprocess.run(
                    [self.executable, "--version"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                version = proc.stdout.strip() or proc.stderr.strip() or "installed"
                return AgentHealth(
                    provider="codex",
                    available=True,
                    authenticated=self.authenticated,
                    quota=self.quota,
                    quota_detail=self.quota.value,
                    version=version,
                    mode="cli",
                    message=f"Codex CLI detected at {self.executable}",
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return AgentHealth(
                    provider="codex",
                    available=False,
                    authenticated=None,
                    quota=QuotaStatus.UNKNOWN,
                    quota_detail="UNKNOWN",
                    mode="cli",
                    message=f"Codex CLI probe failed: {exc}",
                )
        base = super().health()
        base.message = "Codex CLI not found in PATH; running in simulated adapter mode"
        return base
