"""Deterministic mock adapter for testing, demos, and fallback when a CLI is absent."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from continuum.adapters.base import AgentAdapter, ObservedStatus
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
class MockSessionState:
    session_id: str
    workspace_path: str
    goal: str = "Implementare API REST e test di integrazione"
    constraints: list[str] = field(
        default_factory=lambda: ["Non eseguire git push senza approvazione", "Mantenere compatibilità Python 3.11"]
    )
    completed: list[str] = field(default_factory=lambda: ["Schema database SQLite", "Test unitari base"])
    pending: list[str] = field(default_factory=lambda: ["Correggere test di integrazione", "Validare endpoint /health"])
    uncertain_actions: list[str] = field(default_factory=list)
    test_summary: TestSummary = field(
        default_factory=lambda: TestSummary(total=9, passed=7, failed=2, command="pytest")
    )
    active: bool = True
    quiesced: bool = False
    interrupt_reason: InterruptReason | None = None
    last_prompt: str = ""
    read_only: bool = False
    credit_limit: int | None = None
    credits_used: int = 0


class MockAgentAdapter(AgentAdapter):
    """Configurable simulated agent adapter supporting full Adapter SDK."""

    def __init__(
        self,
        provider_name: str = "mock",
        *,
        authenticated: bool | None = True,
        quota: QuotaStatus = QuotaStatus.AVAILABLE,
        fail_on_start: bool = False,
        fail_on_verify: bool = False,
    ) -> None:
        self.provider_name = provider_name
        self.authenticated = authenticated
        self.quota = quota
        self.fail_on_start = fail_on_start
        self.fail_on_verify = fail_on_verify
        self.sessions: dict[str, MockSessionState] = {}

    def register_session(self, session: MockSessionState) -> str:
        self.sessions[session.session_id] = session
        return session.session_id

    def consume_credit(self, session_id: str, completed_step: str | None = None) -> bool:
        """Consume 1 simulated credit; returns True if credit_limit (X) is reached."""
        sess = self.sessions[session_id]
        sess.credits_used += 1
        if completed_step:
            if completed_step in sess.pending:
                sess.pending.remove(completed_step)
            if completed_step not in sess.completed:
                sess.completed.append(completed_step)
        if sess.credit_limit is not None and sess.credits_used >= sess.credit_limit:
            self.trigger_interrupt(session_id, InterruptReason.QUOTA_EXHAUSTED)
            return True
        return False

    def trigger_interrupt(self, session_id: str, reason: InterruptReason) -> None:
        sess = self.sessions[session_id]
        sess.interrupt_reason = reason
        if reason == InterruptReason.QUOTA_EXHAUSTED:
            self.quota = QuotaStatus.EXHAUSTED
            sess.active = False

    def capabilities(self) -> AgentCapabilities:
        return AgentCapabilities(
            discover=True,
            observe=True,
            snapshot=True,
            stop=True,
            start=True,
            health=True,
            supports_read_only_probe=True,
            exposes_quota=self.quota != QuotaStatus.UNKNOWN,
        )

    def health(self) -> AgentHealth:
        return AgentHealth(
            provider=self.provider_name,
            available=True,
            authenticated=self.authenticated,
            quota=self.quota,
            quota_detail=self.quota.value,
            version="mock-0.1.0",
            mode="simulated",
            message=f"Simulated {self.provider_name} adapter ready",
        )

    def discover(self, workspace_path: str) -> list[str]:
        return [sid for sid, s in self.sessions.items() if s.workspace_path == workspace_path]

    def observe(self, session_id: str) -> ObservedStatus:
        sess = self.sessions[session_id]
        kind = sess.interrupt_reason.value if sess.interrupt_reason else "heartbeat"
        return ObservedStatus(
            active=sess.active,
            interrupt_reason=sess.interrupt_reason,
            latest_event=EventRef(
                event_id=f"ev-{uuid.uuid4().hex[:8]}",
                timestamp=utc_now_iso(),
                source=self.provider_name,
                kind=kind,
                summary=f"Session {session_id} status={kind}",
            ),
            message=f"Observed {session_id}",
        )

    def snapshot(self, session_id: str) -> AgentSessionSnapshot:
        sess = self.sessions[session_id]
        return AgentSessionSnapshot(
            session_id=sess.session_id,
            provider=self.provider_name,
            goal=sess.goal,
            constraints=list(sess.constraints),
            completed=list(sess.completed),
            pending=list(sess.pending),
            transcript_excerpt=[
                {"role": "user", "text": sess.goal},
                {"role": "assistant", "text": f"Completed: {', '.join(sess.completed)}"},
            ],
            uncertain_actions=list(sess.uncertain_actions),
            test_summary=sess.test_summary.model_copy(),
        )

    def stop(self, session_id: str) -> bool:
        sess = self.sessions[session_id]
        sess.active = False
        sess.quiesced = True
        return True

    def start(self, workspace_path: str, prompt: str, *, read_only: bool = True) -> str:
        if self.fail_on_start:
            raise RuntimeError(f"{self.provider_name} failed to start target session")
        sid = f"{self.provider_name}-{uuid.uuid4().hex[:8]}"
        self.sessions[sid] = MockSessionState(
            session_id=sid,
            workspace_path=workspace_path,
            last_prompt=prompt,
            read_only=read_only,
            active=True,
        )
        return sid

    def verify_takeover(self, session_id: str, expected_goal: str, expected_next_step: str) -> bool:
        if self.fail_on_verify:
            return False
        sess = self.sessions.get(session_id)
        if not sess:
            return False
        return bool(expected_goal and expected_goal in sess.last_prompt and expected_next_step in sess.last_prompt)
