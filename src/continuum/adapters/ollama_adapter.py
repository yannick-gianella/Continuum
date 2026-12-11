"""Ollama local LLM adapter (e.g. qwen2.5:7b) via local HTTP API."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field

from continuum.adapters.base import AgentAdapter, ObservedStatus, UnsupportedOperationError
from continuum.models import (
    AgentCapabilities,
    AgentHealth,
    AgentSessionSnapshot,
    EventRef,
    InterruptReason,
    QuotaStatus,
    TestSummary,
    utc_now_iso,
)


@dataclass
class OllamaSessionRecord:
    session_id: str
    workspace_path: str
    prompt: str
    response_text: str
    read_only: bool
    eval_count: int = 0
    done_reason: str = "stop"
    goal: str = ""
    constraints: list[str] = field(default_factory=list)
    completed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)


class OllamaAdapter(AgentAdapter):
    """Adapter for local Ollama models (default: qwen2.5:7b), supporting both source and target roles."""

    def __init__(
        self,
        model: str = "qwen2.5:7b",
        base_url: str = "http://127.0.0.1:11434",
        timeout_seconds: int = 120,
    ) -> None:
        self.provider_name = f"ollama/{model}"
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.sessions: dict[str, OllamaSessionRecord] = {}

    def _get_installed_models(self) -> list[str]:
        req = urllib.request.Request(f"{self.base_url}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return [m.get("name", "") for m in data.get("models", [])]

    def _generate(self, prompt: str, *, num_predict: int | None = None) -> tuple[str, int, str]:
        options: dict[str, object] = {"temperature": 0.1}
        if num_predict is not None:
            options["num_predict"] = num_predict
        payload = json.dumps(
            {
                "model": self.model,
                "prompt": prompt,
                "stream": False,
                "options": options,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (
            str(data.get("response", "")).strip(),
            int(data.get("eval_count", 0) or 0),
            str(data.get("done_reason", "stop")),
        )

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            discover=True,
            observe=True,
            snapshot=True,
            stop=True,
            start=True,
            health=True,
            supports_read_only_probe=True,
            exposes_quota=False,
        )

    def health(self) -> AgentHealth:
        try:
            models = self._get_installed_models()
        except (OSError, urllib.error.URLError, TimeoutError, ValueError) as exc:
            return AgentHealth(
                provider=self.provider_name,
                available=False,
                authenticated=True,
                quota=QuotaStatus.UNKNOWN,
                quota_detail="UNKNOWN",
                mode="local-http",
                message=f"Ollama unreachable at {self.base_url}: {exc}",
            )

        has_model = any(m == self.model or m.startswith(f"{self.model}:") for m in models)
        if not has_model:
            return AgentHealth(
                provider=self.provider_name,
                available=False,
                authenticated=True,
                quota=QuotaStatus.AVAILABLE,
                quota_detail="LOCAL",
                mode="local-http",
                message=f"Model '{self.model}' not installed in Ollama. Run: ollama pull {self.model}",
            )

        return AgentHealth(
            provider=self.provider_name,
            available=True,
            authenticated=True,
            quota=QuotaStatus.AVAILABLE,
            quota_detail="LOCAL_UNLIMITED",
            version=self.model,
            mode="local-http",
            message=f"Ollama ready with model {self.model}",
        )

    def discover(self, workspace_path: str) -> list[str]:
        return [sid for sid, rec in self.sessions.items() if rec.workspace_path == workspace_path]

    def observe(self, session_id: str) -> ObservedStatus:
        rec = self.sessions.get(session_id)
        if not rec:
            return ObservedStatus(active=False, message=f"Unknown session {session_id}")
        hit_limit = rec.done_reason == "length"
        return ObservedStatus(
            active=not hit_limit,
            interrupt_reason=InterruptReason.QUOTA_EXHAUSTED if hit_limit else None,
            latest_event=EventRef(
                event_id=f"ev-{uuid.uuid4().hex[:8]}",
                timestamp=utc_now_iso(),
                source=self.provider_name,
                kind="token_limit_reached" if hit_limit else "ollama_response",
                summary=f"Ollama session {session_id} eval_count={rec.eval_count} done_reason={rec.done_reason}",
            ),
        )

    def snapshot(self, session_id: str) -> AgentSessionSnapshot:
        rec = self.sessions.get(session_id)
        if not rec:
            return AgentSessionSnapshot(
                session_id=session_id,
                provider=self.provider_name,
                goal="Continue interrupted local Ollama session in target environment",
                constraints=["Preserve workspace state and avoid redoing completed steps"],
                completed=["Initial local Ollama work"],
                pending=["Complete remaining task in target environment"],
                test_summary=TestSummary(),
            )
        return AgentSessionSnapshot(
            session_id=rec.session_id,
            provider=self.provider_name,
            goal=rec.goal or "Completare task interrotto da Ollama",
            constraints=list(rec.constraints),
            completed=list(rec.completed),
            pending=list(rec.pending),
            transcript_excerpt=[
                {"role": "user", "text": rec.prompt[:500]},
                {"role": "assistant", "text": rec.response_text},
            ],
            test_summary=TestSummary(),
            raw_metadata={"eval_count": rec.eval_count, "done_reason": rec.done_reason},
        )

    def stop(self, session_id: str) -> bool:
        return True

    def start(
        self,
        workspace_path: str,
        prompt: str,
        *,
        read_only: bool = True,
        num_predict: int | None = None,
        goal: str = "",
        constraints: list[str] | None = None,
        completed: list[str] | None = None,
        pending: list[str] | None = None,
    ) -> str:
        response, eval_count, done_reason = self._generate(prompt, num_predict=num_predict)
        sid = f"ollama-{uuid.uuid4().hex[:8]}"
        self.sessions[sid] = OllamaSessionRecord(
            session_id=sid,
            workspace_path=workspace_path,
            prompt=prompt,
            response_text=response,
            read_only=read_only,
            eval_count=eval_count,
            done_reason=done_reason,
            goal=goal,
            constraints=constraints or [],
            completed=completed or [],
            pending=pending or [],
        )
        return sid

    def verify_takeover(self, session_id: str, expected_goal: str, expected_next_step: str) -> bool:
        rec = self.sessions.get(session_id)
        if not rec or not rec.response_text:
            return False
        return len(rec.response_text.strip()) >= 10

    def get_response(self, session_id: str) -> str:
        rec = self.sessions.get(session_id)
        return rec.response_text if rec else ""
