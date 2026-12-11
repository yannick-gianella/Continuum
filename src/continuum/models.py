"""Core domain models, state machine enums, and portable manifest schema v0.1."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from pydantic import BaseModel, Field


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class BridgeState(str, Enum):
    IDLE = "IDLE"
    RUNNING = "RUNNING"
    LIMIT_REACHED = "LIMIT_REACHED"
    QUIESCING = "QUIESCING"
    SNAPSHOTTING = "SNAPSHOTTING"
    VALIDATING = "VALIDATING"
    HANDOFF_READY = "HANDOFF_READY"
    TARGET_STARTING = "TARGET_STARTING"
    TARGET_VERIFIED = "TARGET_VERIFIED"
    BLOCKED = "BLOCKED"
    RECOVERY = "RECOVERY"
    PAUSED = "PAUSED"


class InterruptReason(str, Enum):
    QUOTA_EXHAUSTED = "quota_exhausted"
    NETWORK_ERROR = "network_error"
    AGENT_ERROR = "agent_error"
    MANUAL_STOP = "manual_stop"


class QuotaStatus(str, Enum):
    AVAILABLE = "AVAILABLE"
    LOW = "LOW"
    EXHAUSTED = "EXHAUSTED"
    UNKNOWN = "UNKNOWN"


class PermissionPolicy(str, Enum):
    ALLOWED = "allowed"
    REQUIRES_APPROVAL = "requires_approval"
    DENIED = "denied"


class WorkspaceState(BaseModel):
    path: str
    branch: str = "unknown"
    commit: str = "unknown"
    dirty: bool = False
    modified_files: list[str] = Field(default_factory=list)
    untracked_files: list[str] = Field(default_factory=list)
    diff_summary: str = ""
    lock_owner: str | None = None


class ArtifactRef(BaseModel):
    path: str
    sha256: str
    size_bytes: int = 0
    verified: bool = True


class EventRef(BaseModel):
    event_id: str
    timestamp: str
    source: str
    kind: str
    summary: str


class TestSummary(BaseModel):
    total: int = 0
    passed: int = 0
    failed: int = 0
    command: str = ""
    output_excerpt: str = ""


class PortableManifest(BaseModel):
    """Portable checkpoint manifest (schema v0.1)."""

    schema_version: str = "0.1"
    checkpoint_id: str
    created_at: str = Field(default_factory=utc_now_iso)
    project_id: str
    session_id: str
    source: str
    target: str
    trigger: InterruptReason
    goal: str
    constraints: list[str] = Field(default_factory=list)
    workspace: WorkspaceState
    completed: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    artifacts: list[ArtifactRef] = Field(default_factory=list)
    event_refs: list[EventRef] = Field(default_factory=list)
    test_summary: TestSummary = Field(default_factory=TestSummary)
    permissions: dict[str, str] = Field(
        default_factory=lambda: {"remote_write": PermissionPolicy.REQUIRES_APPROVAL.value}
    )
    uncertain_actions: list[str] = Field(default_factory=list)
    source_quiesced: bool = False
    quota_status: dict[str, QuotaStatus] = Field(default_factory=dict)
    omissions: list[str] = Field(default_factory=list)


class AgentCapabilities(BaseModel):
    discover: bool = False
    observe: bool = False
    snapshot: bool = False
    stop: bool = False
    start: bool = False
    health: bool = False
    supports_read_only_probe: bool = False
    exposes_quota: bool = False


class AgentHealth(BaseModel):
    provider: str
    available: bool
    authenticated: bool | None = None
    quota: QuotaStatus = QuotaStatus.UNKNOWN
    quota_detail: str = "UNKNOWN"
    version: str = "unknown"
    mode: str = "simulated"
    message: str = ""


class AgentSessionSnapshot(BaseModel):
    session_id: str
    provider: str
    goal: str
    constraints: list[str] = Field(default_factory=list)
    completed: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    transcript_excerpt: list[dict[str, str]] = Field(default_factory=list)
    uncertain_actions: list[str] = Field(default_factory=list)
    test_summary: TestSummary = Field(default_factory=TestSummary)
    raw_metadata: dict[str, Any] = Field(default_factory=dict)


class AuditEvent(BaseModel):
    id: int | None = None
    timestamp: str = Field(default_factory=utc_now_iso)
    checkpoint_id: str | None = None
    state: BridgeState
    event_type: str
    actor: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
