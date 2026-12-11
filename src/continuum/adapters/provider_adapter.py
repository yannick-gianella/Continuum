"""Unified table-driven adapter for external AI providers (Claude, OpenAI, Gemini, DeepSeek, Mistral)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path

from continuum.adapters.mock_adapter import MockAgentAdapter, MockSessionState
from continuum.models import AgentHealth, QuotaStatus


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    kind: str
    api_style: str  # "anthropic" | "openai" | "gemini"
    api_url: str
    model_name: str
    cli_binary: str | None = None
    env_key: str | None = None


PROVIDER_CATALOG: dict[str, ProviderSpec] = {
    "claude-code": ProviderSpec(
        id="claude-code",
        label="Anthropic — Claude Code CLI",
        kind="agent",
        api_style="anthropic",
        api_url="https://api.anthropic.com/v1/messages",
        model_name="claude-sonnet-4-20250514",
        cli_binary="claude",
        env_key="ANTHROPIC_API_KEY",
    ),
    "anthropic-api": ProviderSpec(
        id="anthropic-api",
        label="Anthropic — API",
        kind="cloud-api",
        api_style="anthropic",
        api_url="https://api.anthropic.com/v1/messages",
        model_name="claude-sonnet-4-20250514",
        env_key="ANTHROPIC_API_KEY",
    ),
    "openai-api": ProviderSpec(
        id="openai-api",
        label="OpenAI — API",
        kind="cloud-api",
        api_style="openai",
        api_url="https://api.openai.com/v1/chat/completions",
        model_name="gpt-4o",
        env_key="OPENAI_API_KEY",
    ),
    "gemini-api": ProviderSpec(
        id="gemini-api",
        label="Google — Gemini API",
        kind="cloud-api",
        api_style="gemini",
        api_url="https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent",
        model_name="gemini-2.5-pro",
        env_key="GEMINI_API_KEY",
    ),
    "deepseek-api": ProviderSpec(
        id="deepseek-api",
        label="DeepSeek — API",
        kind="cloud-api",
        api_style="openai",
        api_url="https://api.deepseek.com/chat/completions",
        model_name="deepseek-chat",
        env_key="DEEPSEEK_API_KEY",
    ),
    "mistral-api": ProviderSpec(
        id="mistral-api",
        label="Mistral — API",
        kind="cloud-api",
        api_style="openai",
        api_url="https://api.mistral.ai/v1/chat/completions",
        model_name="mistral-large-latest",
        env_key="MISTRAL_API_KEY",
    ),
}


def send_jsonrpc_request(
    executable: str,
    args: list[str],
    method: str,
    params: dict[str, object] | None = None,
    timeout: int = 10,
) -> dict[str, object]:
    """Send a single JSON-RPC 2.0 request over stdio to an agent CLI (e.g. Codex App Server)."""
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}) + "\n"
    proc = subprocess.run(
        [executable, *args],
        input=payload,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            return json.loads(line)
    return {"error": proc.stderr.strip() or "No JSON-RPC response"}


class ExternalProviderAdapter(MockAgentAdapter):
    """Probes local CLI / API key env vars and executes real API calls when keys are set."""

    def __init__(self, spec: ProviderSpec, *, use_real_cli: bool = True) -> None:
        super().__init__(provider_name=spec.id, authenticated=None, quota=QuotaStatus.UNKNOWN)
        self.spec = spec
        self.use_real_cli = use_real_cli
        self.executable = shutil.which(spec.cli_binary) if (use_real_cli and spec.cli_binary) else None
        self.responses: dict[str, str] = {}

    def _api_key(self) -> str:
        return os.environ.get(self.spec.env_key, "") if self.spec.env_key else ""

    def _call_remote_api(self, prompt: str, api_key: str) -> str:
        if self.spec.api_style == "anthropic":
            body = {
                "model": self.spec.model_name,
                "max_tokens": 1024,
                "messages": [{"role": "user", "content": prompt}],
            }
            headers = {
                "Content-Type": "application/json",
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
            }
            url = self.spec.api_url
        elif self.spec.api_style == "gemini":
            body = {"contents": [{"parts": [{"text": prompt}]}]}
            headers = {"Content-Type": "application/json"}
            url = f"{self.spec.api_url}?key={api_key}"
        else:  # openai-compatible (OpenAI, DeepSeek, Mistral)
            body = {
                "model": self.spec.model_name,
                "messages": [{"role": "user", "content": prompt}],
            }
            headers = {
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            }
            url = self.spec.api_url

        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        if self.spec.api_style == "anthropic":
            parts = data.get("content", [])
            return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
        if self.spec.api_style == "gemini":
            cands = data.get("candidates", [])
            if cands:
                parts = cands[0].get("content", {}).get("parts", [])
                return "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
            return ""
        choices = data.get("choices", [])
        if choices:
            return str(choices[0].get("message", {}).get("content", "")).strip()
        return ""

    def discover(self, workspace_path: str) -> list[str]:
        if self.spec.id == "claude-code":
            claude_dir = Path.home() / ".claude" / "projects"
            if claude_dir.is_dir():
                for jsonl in sorted(claude_dir.rglob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)[:5]:
                    if jsonl.stem not in self.sessions:
                        self.sessions[jsonl.stem] = MockSessionState(
                            session_id=jsonl.stem,
                            workspace_path=workspace_path,
                            goal=f"Claude Code session ({jsonl.stem})",
                        )
        return super().discover(workspace_path)

    def health(self) -> AgentHealth:
        has_key = bool(self._api_key())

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
                    provider=self.spec.id,
                    available=True,
                    authenticated=True if has_key else None,
                    quota=QuotaStatus.UNKNOWN,
                    quota_detail="UNKNOWN",
                    version=version,
                    mode="cli",
                    message=f"CLI detected at {self.executable}",
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return AgentHealth(
                    provider=self.spec.id,
                    available=False,
                    authenticated=None,
                    quota=QuotaStatus.UNKNOWN,
                    quota_detail="UNKNOWN",
                    mode="cli",
                    message=f"CLI probe failed: {exc}",
                )

        if has_key:
            return AgentHealth(
                provider=self.spec.id,
                available=True,
                authenticated=True,
                quota=QuotaStatus.AVAILABLE,
                quota_detail="API_KEY_SET",
                version=self.spec.model_name,
                mode="api-live",
                message=f"{self.spec.env_key} detected; live API enabled",
            )

        hint = f"Set {self.spec.env_key}" if self.spec.env_key else "Configure credentials"
        return AgentHealth(
            provider=self.spec.id,
            available=True,
            authenticated=None,
            quota=QuotaStatus.UNKNOWN,
            quota_detail="UNKNOWN",
            version="simulated",
            mode="simulated",
            message=f"{hint} for live calls (running in simulated fallback)",
        )

    def start(self, workspace_path: str, prompt: str, *, read_only: bool = True) -> str:
        api_key = self._api_key()
        if api_key and not self.fail_on_start:
            text = self._call_remote_api(prompt, api_key)
            sid = f"{self.spec.id}-{uuid.uuid4().hex[:8]}"
            self.sessions[sid] = MockSessionState(
                session_id=sid,
                workspace_path=workspace_path,
                last_prompt=prompt,
                read_only=read_only,
                active=True,
            )
            self.responses[sid] = text
            return sid
        return super().start(workspace_path, prompt, read_only=read_only)


class WebChatAdapter(MockAgentAdapter):
    """Target adapter for browser-based AI web chats (DeepSeek Web, ChatGPT, Claude, Gemini)."""

    def __init__(self) -> None:
        super().__init__(provider_name="web-chat", authenticated=True, quota=QuotaStatus.UNKNOWN)
        self.last_compiled_prompt: str = ""

    def health(self) -> AgentHealth:
        return AgentHealth(
            provider="web-chat",
            available=True,
            authenticated=True,
            quota=QuotaStatus.UNKNOWN,
            quota_detail="WEB_CLIPBOARD",
            version="web-v1",
            mode="clipboard-handoff",
            message="Ready: compiles sanitized prompt for DeepSeek / ChatGPT / Claude Web",
        )

    def start(self, workspace_path: str, prompt: str, *, read_only: bool = True) -> str:
        if not read_only:
            self.last_compiled_prompt = prompt
        return super().start(workspace_path, prompt, read_only=read_only)
