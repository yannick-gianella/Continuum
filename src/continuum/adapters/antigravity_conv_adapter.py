"""Antigravity ConversationService adapter: spawns a new Antigravity conversation on handoff."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
import uuid

from continuum.adapters.base import AgentAdapter, ObservedStatus, UnsupportedOperationError
from continuum.models import (
    AgentCapabilities,
    AgentHealth,
    AgentSessionSnapshot,
    EventRef,
    QuotaStatus,
    utc_now_iso,
)


class AntigravityConversationAdapter(AgentAdapter):
    """Target adapter that creates a new local Antigravity conversation via ConversationService."""

    provider_name = "antigravity-conv"

    def __init__(
        self,
        *,
        ls_address: str | None = None,
        csrf_token: str | None = None,
        project_id: str | None = None,
        model: str = "flash",
    ) -> None:
        self.ls_address = ls_address or os.environ.get("ANTIGRAVITY_LS_ADDRESS", "")
        self.csrf_token = csrf_token or os.environ.get("ANTIGRAVITY_CSRF_TOKEN", "")
        self.project_id = project_id or os.environ.get("ANTIGRAVITY_PROJECT_ID", "")
        self.cli_executable = shutil.which("agy") or shutil.which("antigravity")
        self.model = model
        self._probes: dict[str, str] = {}
        self.created_conversations: dict[str, dict] = {}

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            discover=False,
            observe=True,
            snapshot=False,
            stop=False,
            start=True,
            health=True,
            supports_read_only_probe=True,
            exposes_quota=False,
        )

    def health(self) -> AgentHealth:
        has_ls = bool(self.ls_address and self.csrf_token)
        if has_ls:
            return AgentHealth(
                provider=self.provider_name,
                available=True,
                authenticated=True,
                quota=QuotaStatus.UNKNOWN,
                quota_detail="UNKNOWN",
                mode="conversation-service",
                message=f"ConversationService configured at {self.ls_address}",
            )
        if self.cli_executable:
            return AgentHealth(
                provider=self.provider_name,
                available=True,
                authenticated=True,
                quota=QuotaStatus.UNKNOWN,
                quota_detail="UNKNOWN",
                mode="cli",
                message=f"Antigravity CLI detected at {self.cli_executable}",
            )
        return AgentHealth(
            provider=self.provider_name,
            available=False,
            authenticated=False,
            quota=QuotaStatus.UNKNOWN,
            quota_detail="UNKNOWN",
            mode="not-configured",
            message="ANTIGRAVITY_LS_ADDRESS/TOKEN not set and agy CLI not found in PATH",
        )

    def discover(self, workspace_path: str) -> list[str]:
        raise UnsupportedOperationError("AntigravityConversationAdapter does not list workspace sessions")

    def observe(self, session_id: str) -> ObservedStatus:
        return ObservedStatus(
            active=session_id in self.created_conversations,
            latest_event=EventRef(
                event_id=f"ev-{uuid.uuid4().hex[:8]}",
                timestamp=utc_now_iso(),
                source=self.provider_name,
                kind="conversation_created",
                summary=f"Conversation {session_id}",
            ),
        )

    def snapshot(self, session_id: str) -> AgentSessionSnapshot:
        raise UnsupportedOperationError("AntigravityConversationAdapter is a target-only handoff adapter")

    def stop(self, session_id: str) -> bool:
        return True

    def start(self, workspace_path: str, prompt: str, *, read_only: bool = True) -> str:
        if read_only:
            probe_id = f"agy-probe-{uuid.uuid4().hex[:8]}"
            self._probes[probe_id] = prompt
            return probe_id

        if not (self.ls_address and self.csrf_token) and self.cli_executable:
            subprocess.Popen(
                [self.cli_executable, "--new-window", workspace_path],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            conv_id = f"agy-cli-{uuid.uuid4().hex[:8]}"
            self.created_conversations[conv_id] = {"id": conv_id, "mode": "cli"}
            return conv_id

        body: dict[str, object] = {
            "title": "Continuum — Handoff",
            "model": self.model,
            "tags": ["continuum", "handoff"],
            "prompt": [{"text": prompt}],
        }
        if self.project_id:
            body["projectId"] = self.project_id

        url = f"http://{self.ls_address}/product.v1.ConversationService/CreateConversation"
        req = urllib.request.Request(
            url,
            data=json.dumps(body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Connect-Protocol-Version": "1",
                "x-antigravity-csrf-token": self.csrf_token,
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        conv = data.get("conversation", {})
        conv_id = str(conv.get("id") or f"agy-conv-{uuid.uuid4().hex[:8]}")
        self.created_conversations[conv_id] = conv
        return conv_id

    def verify_takeover(self, session_id: str, expected_goal: str, expected_next_step: str) -> bool:
        prompt = self._probes.get(session_id, "")
        return bool(prompt and expected_goal in prompt and expected_next_step in prompt)
