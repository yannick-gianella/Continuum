"""Supervisor: manages process lifecycle, workspace lock, state machine, and handoff pipeline."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from continuum.adapters.base import AgentAdapter
from continuum.checkpoint_store import CheckpointStore
from continuum.context_compiler import ContextCompiler
from continuum.git_snapshot import capture_workspace_state
from continuum.models import (
    AuditEvent,
    BridgeState,
    InterruptReason,
    PortableManifest,
    QuotaStatus,
)
from continuum.policy import ValidationReport, validate_manifest


@dataclass
class HandoffResult:
    checkpoint_id: str | None
    state: BridgeState
    awaiting_approval: bool = False
    target_session_id: str | None = None
    validation: ValidationReport | None = None
    error: str | None = None
    latency_ms: float = 0.0


@dataclass
class BridgeContext:
    project_id: str
    workspace_path: Path
    source_provider: str
    target_provider: str
    source_session_id: str
    target_session_id: str | None = None
    active_provider: str = ""
    active_session_id: str = ""
    failover_enabled: bool = True
    state: BridgeState = BridgeState.RUNNING
    last_checkpoint_id: str | None = None
    pending_approval_checkpoint: str | None = None
    last_error: str | None = None
    network_retries: int = 0
    max_network_retries: int = 2
    last_validation: ValidationReport | None = None
    extra_artifact_paths: list[str] = field(default_factory=list)


class Supervisor:
    """Orchestrates agent monitoring, quiescing, checkpointing, validation, and target takeover."""

    def __init__(
        self,
        store: CheckpointStore,
        adapters: dict[str, AgentAdapter],
        context: BridgeContext,
        compiler: ContextCompiler | None = None,
    ) -> None:
        self.store = store
        self.adapters = adapters
        self.ctx = context
        if not self.ctx.active_provider:
            self.ctx.active_provider = self.ctx.source_provider
        if not self.ctx.active_session_id:
            self.ctx.active_session_id = self.ctx.source_session_id
        self.compiler = compiler or ContextCompiler()
        self._lock = threading.RLock()
        self._subscribers: list[Callable[[AuditEvent], None]] = []
        self._watch_stop = threading.Event()
        self._watch_thread: threading.Thread | None = None

    def is_watching(self) -> bool:
        return self._watch_thread is not None and self._watch_thread.is_alive()

    def start_watcher(self, interval_seconds: float = 3.0) -> bool:
        with self._lock:
            if self.is_watching():
                return True
            self._watch_stop.clear()

            def _loop() -> None:
                while not self._watch_stop.wait(interval_seconds):
                    try:
                        with self._lock:
                            if self.ctx.state != BridgeState.RUNNING or not self.ctx.failover_enabled:
                                continue
                            src = self.adapters.get(self.ctx.source_provider)
                            sid = self.ctx.source_session_id
                        if not src:
                            continue
                        obs = src.observe(sid)
                        if obs.interrupt_reason is not None:
                            self.handle_interrupt(obs.interrupt_reason)
                    except Exception:
                        pass

            self._watch_thread = threading.Thread(target=_loop, daemon=True, name="continuum-watch")
            self._watch_thread.start()
            self._emit("watcher_started", f"Auto-watch enabled (interval={interval_seconds}s)")
            return True

    def stop_watcher(self) -> bool:
        with self._lock:
            self._watch_stop.set()
            self._watch_thread = None
            self._emit("watcher_stopped", "Auto-watch stopped")
            return False

    def subscribe(self, callback: Callable[[AuditEvent], None]) -> None:
        self._subscribers.append(callback)

    def _emit(
        self,
        event_type: str,
        message: str,
        *,
        actor: str = "supervisor",
        checkpoint_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> AuditEvent:
        ev = AuditEvent(
            checkpoint_id=checkpoint_id or self.ctx.last_checkpoint_id,
            state=self.ctx.state,
            event_type=event_type,
            actor=actor,
            message=message,
            details=details or {},
        )
        saved = self.store.append_event(ev)
        for cb in list(self._subscribers):
            try:
                cb(saved)
            except Exception:
                pass
        return saved

    def _transition(self, new_state: BridgeState, event_type: str, message: str, **details: Any) -> None:
        self.ctx.state = new_state
        self._emit(event_type, message, details=details)

    def suspend(self) -> BridgeState:
        with self._lock:
            self._transition(BridgeState.PAUSED, "bridge_suspended", "Bridge suspended by operator")
            return self.ctx.state

    def set_failover(self, enabled: bool) -> bool:
        with self._lock:
            self.ctx.failover_enabled = enabled
            self._emit(
                "failover_toggled",
                f"Automatic failover {'enabled' if enabled else 'disabled'}",
                details={"failover_enabled": enabled},
            )
            return self.ctx.failover_enabled

    def reconfigure(
        self,
        *,
        source_provider: str,
        target_provider: str,
        adapters: dict[str, AgentAdapter],
        workspace_path: Path | None = None,
    ) -> None:
        """Hot-swap source/target providers, adapters, and optionally workspace from Dashboard."""
        with self._lock:
            self.adapters.update(adapters)
            self.ctx.source_provider = source_provider
            self.ctx.target_provider = target_provider
            self.ctx.active_provider = source_provider
            if workspace_path is not None:
                resolved = workspace_path.resolve()
                self.ctx.workspace_path = resolved
                self.ctx.project_id = resolved.name or self.ctx.project_id
            if self.ctx.state in (BridgeState.BLOCKED, BridgeState.PAUSED, BridgeState.RECOVERY):
                self.ctx.state = BridgeState.RUNNING
            self._emit(
                "config_updated",
                f"Configured source={source_provider}, target={target_provider}, project={self.ctx.project_id}",
                actor="operator",
                details={
                    "source_provider": source_provider,
                    "target_provider": target_provider,
                    "workspace_path": str(self.ctx.workspace_path),
                },
            )

    def resume_from_checkpoint(self, checkpoint_id: str) -> HandoffResult:
        """Resume target execution from a previously saved and verified checkpoint."""
        t0 = time.perf_counter()
        with self._lock:
            manifest = self.store.load_manifest(checkpoint_id)
            if not manifest:
                return HandoffResult(
                    checkpoint_id=checkpoint_id,
                    state=self.ctx.state,
                    error=f"Checkpoint {checkpoint_id} not found",
                )
            if manifest.target not in self.adapters:
                return HandoffResult(
                    checkpoint_id=checkpoint_id,
                    state=self.ctx.state,
                    error=f"Target adapter '{manifest.target}' not configured",
                )
            self.ctx.last_checkpoint_id = checkpoint_id
            self._emit(
                "checkpoint_resume_requested",
                f"Resuming target {manifest.target} from checkpoint {checkpoint_id}",
                actor="operator",
                checkpoint_id=checkpoint_id,
            )
            return self._start_and_verify_target(checkpoint_id, manifest, t0)

    def handle_interrupt(
        self,
        reason: InterruptReason,
        *,
        auto_approve: bool = False,
        artifact_paths: list[str] | None = None,
    ) -> HandoffResult:
        """Execute state machine transition on limit, error, or manual handoff request."""
        t0 = time.perf_counter()
        with self._lock:
            allowed = (BridgeState.RUNNING, BridgeState.PAUSED, BridgeState.RECOVERY)
            if reason == InterruptReason.MANUAL_STOP:
                allowed = (*allowed, BridgeState.BLOCKED)
            if self.ctx.state not in allowed:
                return HandoffResult(
                    checkpoint_id=self.ctx.last_checkpoint_id,
                    state=self.ctx.state,
                    error=f"Transition ignored: bridge already in state {self.ctx.state.value}",
                )

            if not self.ctx.failover_enabled and reason != InterruptReason.MANUAL_STOP:
                self._transition(
                    BridgeState.PAUSED,
                    "failover_disabled",
                    f"Interrupt {reason.value} detected while failover is disabled",
                )
                return HandoffResult(checkpoint_id=self.ctx.last_checkpoint_id, state=self.ctx.state)

            # Temporary network error -> backoff recovery without immediate agent switch
            if reason == InterruptReason.NETWORK_ERROR and self.ctx.network_retries < self.ctx.max_network_retries:
                self.ctx.network_retries += 1
                self._transition(
                    BridgeState.RECOVERY,
                    "network_backoff",
                    f"Temporary network error; backoff retry {self.ctx.network_retries}/{self.ctx.max_network_retries}",
                    attempt=self.ctx.network_retries,
                )
                self._transition(
                    BridgeState.RUNNING,
                    "network_recovered",
                    "Source agent resumed after transient network backoff",
                )
                return HandoffResult(
                    checkpoint_id=self.ctx.last_checkpoint_id,
                    state=self.ctx.state,
                    latency_ms=(time.perf_counter() - t0) * 1000,
                )

            source_adapter = self.adapters.get(self.ctx.source_provider)
            target_adapter = self.adapters.get(self.ctx.target_provider)
            if not source_adapter or not target_adapter:
                self._transition(BridgeState.BLOCKED, "adapter_missing", "Source or target adapter not configured")
                return HandoffResult(
                    checkpoint_id=self.ctx.last_checkpoint_id,
                    state=self.ctx.state,
                    error="Missing adapter",
                )

            target_health = target_adapter.health()
            if not target_health.available:
                self._transition(
                    BridgeState.BLOCKED,
                    "target_unavailable",
                    f"Target {self.ctx.target_provider} unavailable: {target_health.message}",
                )
                return HandoffResult(
                    checkpoint_id=self.ctx.last_checkpoint_id,
                    state=self.ctx.state,
                    error=target_health.message,
                )

            # 1. LIMIT_REACHED
            self._transition(
                BridgeState.LIMIT_REACHED,
                "interrupt_detected",
                f"Detected {reason.value} on {self.ctx.source_provider}",
                trigger=reason.value,
            )

            # 2. QUIESCING + workspace lock
            self._transition(
                BridgeState.QUIESCING,
                "quiescing_source",
                f"Stopping {self.ctx.source_provider} and locking workspace",
            )
            quiesced = source_adapter.stop(self.ctx.source_session_id)
            if not quiesced:
                self._transition(BridgeState.BLOCKED, "quiesce_failed", "Failed to quiesce source agent")
                return HandoffResult(
                    checkpoint_id=self.ctx.last_checkpoint_id,
                    state=self.ctx.state,
                    error="Failed to quiesce source",
                )
            self.store.acquire_workspace_lock(str(self.ctx.workspace_path), "bridge-handoff")

            # 3. SNAPSHOTTING
            cp_id = self.store.next_checkpoint_id()
            self.ctx.last_checkpoint_id = cp_id
            self._transition(
                BridgeState.SNAPSHOTTING,
                "snapshotting",
                f"Capturing workspace, artifacts, and session state into {cp_id}",
                checkpoint_id=cp_id,
            )

            src_snap = source_adapter.snapshot(self.ctx.source_session_id)
            ws_state = capture_workspace_state(self.ctx.workspace_path, lock_owner="bridge-handoff")
            candidate_paths = list(
                dict.fromkeys(
                    [
                        *ws_state.modified_files,
                        *ws_state.untracked_files,
                        *(artifact_paths or []),
                        *self.ctx.extra_artifact_paths,
                    ]
                )
            )
            artifacts = self.store.build_artifact_refs(self.ctx.workspace_path, candidate_paths)
            observed = source_adapter.observe(self.ctx.source_session_id)

            manifest = PortableManifest(
                checkpoint_id=cp_id,
                project_id=self.ctx.project_id,
                session_id=self.ctx.source_session_id,
                source=self.ctx.source_provider,
                target=self.ctx.target_provider,
                trigger=reason,
                goal=src_snap.goal,
                constraints=src_snap.constraints,
                workspace=ws_state,
                completed=src_snap.completed,
                pending=src_snap.pending,
                artifacts=artifacts,
                event_refs=[observed.latest_event] if observed.latest_event else [],
                test_summary=src_snap.test_summary,
                uncertain_actions=src_snap.uncertain_actions,
                source_quiesced=True,
                quota_status={
                    self.ctx.source_provider: source_adapter.health().quota,
                    self.ctx.target_provider: target_health.quota,
                },
            )

            # 4. VALIDATING
            self._transition(BridgeState.VALIDATING, "validating", f"Validating manifest {cp_id} and filtering secrets")
            sanitized, report = validate_manifest(
                manifest,
                self.ctx.workspace_path,
                target_authenticated=target_health.authenticated,
            )
            self.ctx.last_validation = report
            self.store.save_manifest(sanitized)

            if not report.valid:
                self.ctx.last_error = "; ".join(report.blocked_reasons)
                self._transition(
                    BridgeState.BLOCKED,
                    "validation_blocked",
                    f"Validation blocked: {self.ctx.last_error}",
                    blocked_reasons=report.blocked_reasons,
                )
                return HandoffResult(
                    checkpoint_id=cp_id,
                    state=self.ctx.state,
                    validation=report,
                    error=self.ctx.last_error,
                )

            # 5. HANDOFF_READY
            self._transition(
                BridgeState.HANDOFF_READY,
                "handoff_ready",
                f"Checkpoint {cp_id} verified and ready for target {self.ctx.target_provider}",
                requires_approval=report.requires_approval,
                approval_reasons=report.approval_reasons,
            )

            if report.requires_approval and not auto_approve:
                self.ctx.pending_approval_checkpoint = cp_id
                return HandoffResult(
                    checkpoint_id=cp_id,
                    state=self.ctx.state,
                    awaiting_approval=True,
                    validation=report,
                    latency_ms=(time.perf_counter() - t0) * 1000,
                )

            return self._start_and_verify_target(cp_id, sanitized, t0)

    def approve_handoff(self, checkpoint_id: str | None = None) -> HandoffResult:
        """Explicit operator approval to resume target execution from HANDOFF_READY."""
        t0 = time.perf_counter()
        with self._lock:
            cp_id = checkpoint_id or self.ctx.pending_approval_checkpoint or self.ctx.last_checkpoint_id
            if not cp_id:
                return HandoffResult(checkpoint_id=None, state=self.ctx.state, error="No checkpoint to approve")
            manifest = self.store.load_manifest(cp_id)
            if not manifest:
                return HandoffResult(checkpoint_id=cp_id, state=self.ctx.state, error=f"Checkpoint {cp_id} not found")

            self.store.mark_approved(cp_id)
            self.ctx.pending_approval_checkpoint = None
            self._emit("handoff_approved", f"Operator approved handoff for {cp_id}", actor="operator", checkpoint_id=cp_id)
            return self._start_and_verify_target(cp_id, manifest, t0)

    def _start_and_verify_target(
        self, cp_id: str, manifest: PortableManifest, t0: float
    ) -> HandoffResult:
        target_adapter = self.adapters[manifest.target]

        # TARGET_STARTING (read-only verification mode)
        self._transition(
            BridgeState.TARGET_STARTING,
            "target_starting",
            f"Starting {manifest.target} in read-only verification mode",
            checkpoint_id=cp_id,
        )
        probe_prompt = self.compiler.compile_read_only_probe(manifest)
        try:
            probe_session_id = target_adapter.start(
                str(self.ctx.workspace_path),
                probe_prompt,
                read_only=True,
            )
        except Exception as exc:
            self.ctx.last_error = str(exc)
            self._transition(
                BridgeState.RECOVERY,
                "target_start_failed",
                f"Target start failed (checkpoint {cp_id} preserved): {exc}",
                checkpoint_id=cp_id,
            )
            return HandoffResult(
                checkpoint_id=cp_id,
                state=self.ctx.state,
                error=str(exc),
                latency_ms=(time.perf_counter() - t0) * 1000,
            )

        next_step = manifest.pending[0] if manifest.pending else "Verify workspace"
        verified = target_adapter.verify_takeover(probe_session_id, manifest.goal, next_step)
        if not verified:
            self.ctx.last_error = "Target failed read-only takeover verification"
            self._transition(
                BridgeState.BLOCKED,
                "target_verify_failed",
                f"Target {manifest.target} failed takeover verification; checkpoint {cp_id} preserved",
                checkpoint_id=cp_id,
            )
            return HandoffResult(
                checkpoint_id=cp_id,
                state=self.ctx.state,
                error=self.ctx.last_error,
                latency_ms=(time.perf_counter() - t0) * 1000,
            )

        # TARGET_VERIFIED
        self._transition(
            BridgeState.TARGET_VERIFIED,
            "target_verified",
            f"Target {manifest.target} verified goal and next step; enabling execution",
            checkpoint_id=cp_id,
        )

        # Enable execution with full compiled context and transfer workspace lock
        handoff_prompt = self.compiler.compile_handoff_context(manifest)
        target_session_id = target_adapter.start(
            str(self.ctx.workspace_path),
            handoff_prompt,
            read_only=False,
        )
        self.store.acquire_workspace_lock(str(self.ctx.workspace_path), manifest.target)
        self.store.set_target_session_id(cp_id, target_session_id)
        self.ctx.target_session_id = target_session_id
        self.ctx.active_provider = manifest.target
        self.ctx.active_session_id = target_session_id
        self.ctx.last_error = None

        # RUNNING
        self._transition(
            BridgeState.RUNNING,
            "handoff_completed",
            f"Handoff {cp_id} complete: {manifest.target} active on session {target_session_id}",
            checkpoint_id=cp_id,
            target_session_id=target_session_id,
        )
        return HandoffResult(
            checkpoint_id=cp_id,
            state=self.ctx.state,
            target_session_id=target_session_id,
            validation=self.ctx.last_validation,
            latency_ms=(time.perf_counter() - t0) * 1000,
        )

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            ws_state = capture_workspace_state(
                self.ctx.workspace_path,
                lock_owner=(self.store.get_workspace_lock(str(self.ctx.workspace_path)) or {}).get("owner_agent"),
            )
            agents = {name: adapter.health().model_dump() for name, adapter in self.adapters.items()}
            latest_manifest = (
                self.store.load_manifest(self.ctx.last_checkpoint_id)
                if self.ctx.last_checkpoint_id
                else None
            )
            pending_preview = None
            if self.ctx.pending_approval_checkpoint:
                pending_m = self.store.load_manifest(self.ctx.pending_approval_checkpoint)
                if pending_m:
                    pending_preview = self.compiler.compile_handoff_context(pending_m)
            return {
                "project_id": self.ctx.project_id,
                "state": self.ctx.state.value,
                "source_provider": self.ctx.source_provider,
                "target_provider": self.ctx.target_provider,
                "active_provider": self.ctx.active_provider,
                "active_session_id": self.ctx.active_session_id,
                "failover_enabled": self.ctx.failover_enabled,
                "watching": self.is_watching(),
                "last_checkpoint_id": self.ctx.last_checkpoint_id,
                "pending_approval_checkpoint": self.ctx.pending_approval_checkpoint,
                "pending_context_preview": pending_preview,
                "last_error": self.ctx.last_error,
                "workspace": ws_state.model_dump(),
                "agents": agents,
                "latest_manifest": latest_manifest.model_dump() if latest_manifest else None,
            }
