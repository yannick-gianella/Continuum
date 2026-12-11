"""Codex adapter: probes local `codex` CLI/App Server when present, or delegates to simulated mode."""

from __future__ import annotations

import shutil
import subprocess

from continuum.adapters.mock_adapter import MockAgentAdapter
from continuum.models import AgentCapabilities, AgentHealth, QuotaStatus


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
