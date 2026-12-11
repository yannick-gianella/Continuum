"""Antigravity / Gemini adapter: probes `agy` / `antigravity` CLI or runs in simulated mode."""

from __future__ import annotations

import shutil
import subprocess

from continuum.adapters.mock_adapter import MockAgentAdapter
from continuum.models import AgentHealth, QuotaStatus


class AntigravityAdapter(MockAgentAdapter):
    """Gemini / Antigravity CLI adapter with real CLI probing and simulated fallback."""

    def __init__(self, *, use_real_cli: bool = True, **kwargs: object) -> None:
        super().__init__(provider_name="antigravity", **kwargs)  # type: ignore[arg-type]
        self.use_real_cli = use_real_cli
        self.executable = (
            (shutil.which("agy") or shutil.which("antigravity")) if use_real_cli else None
        )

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
                    provider="antigravity",
                    available=True,
                    authenticated=self.authenticated,
                    quota=self.quota,
                    quota_detail=self.quota.value,
                    version=version,
                    mode="cli",
                    message=f"Antigravity CLI detected at {self.executable}",
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return AgentHealth(
                    provider="antigravity",
                    available=False,
                    authenticated=None,
                    quota=QuotaStatus.UNKNOWN,
                    quota_detail="UNKNOWN",
                    mode="cli",
                    message=f"Antigravity CLI probe failed: {exc}",
                )
        base = super().health()
        base.message = "Antigravity CLI not found in PATH; running in simulated adapter mode"
        return base
