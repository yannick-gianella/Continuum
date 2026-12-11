"""Adapter SDK interface: discover, observe, snapshot, stop, start, health, capabilities."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from continuum.models import (
    AgentCapabilities,
    AgentHealth,
    AgentSessionSnapshot,
    EventRef,
    InterruptReason,
)


class UnsupportedOperationError(NotImplementedError):
    """Raised when an adapter does not support a given SDK method."""


@dataclass
class ObservedStatus:
    active: bool
    interrupt_reason: InterruptReason | None = None
    latest_event: EventRef | None = None
    message: str = ""


class AgentAdapter(ABC):
    """Base Adapter SDK for AI coding agents."""

    provider_name: str = "base"

    @abstractmethod
    def capabilities(self) -> AgentCapabilities:
        """Declare which SDK operations this adapter supports."""

    @abstractmethod
    def health(self) -> AgentHealth:
        """Return availability, auth status, version, and quota (UNKNOWN if unavailable)."""

    @abstractmethod
    def discover(self, workspace_path: str) -> list[str]:
        """Discover accessible session IDs for the given workspace."""

    @abstractmethod
    def observe(self, session_id: str) -> ObservedStatus:
        """Inspect current session state and detect limits or interruptions."""

    @abstractmethod
    def snapshot(self, session_id: str) -> AgentSessionSnapshot:
        """Capture accessible transcript, goal, constraints, completed/pending items, and tests."""

    @abstractmethod
    def stop(self, session_id: str) -> bool:
        """Safely quiesce/stop the source session and confirm it can no longer write."""

    @abstractmethod
    def start(
        self,
        workspace_path: str,
        prompt: str,
        *,
        read_only: bool = True,
    ) -> str:
        """Start a target session (initially read-only when supported) and return new session_id."""

    @abstractmethod
    def verify_takeover(self, session_id: str, expected_goal: str, expected_next_step: str) -> bool:
        """Verify that the target agent understood goal, constraints, and next step."""
