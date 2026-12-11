"""Policy validation, secret redaction, and integrity checks before handoff resume."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from continuum.checkpoint_store import CheckpointStore
from continuum.models import PermissionPolicy, PortableManifest

SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{16,}\b")),
    ("private_key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----")),
    (
        "kv_secret",
        re.compile(r"(?i)\b(api_key|secret|token|password|cookie)\s*[:=]\s*['\"]?([^\s'\"]{8,})['\"]?"),
    ),
]


def redact_secrets(text: str) -> tuple[str, list[str]]:
    """Redact known secret patterns from text; returns (sanitized_text, matched_kinds)."""
    if not text:
        return text, []
    found: list[str] = []
    sanitized = text
    for kind, pattern in SECRET_PATTERNS:
        if pattern.search(sanitized):
            found.append(kind)
            if kind == "kv_secret":
                sanitized = pattern.sub(r"\1=[REDACTED]", sanitized)
            else:
                sanitized = pattern.sub("[REDACTED]", sanitized)
    return sanitized, found


def sanitize_manifest(manifest: PortableManifest) -> tuple[PortableManifest, list[str]]:
    """Return a copy of the manifest with secrets redacted from text fields."""
    redacted_kinds: list[str] = []
    data = manifest.model_copy(deep=True)

    data.goal, k = redact_secrets(data.goal)
    redacted_kinds.extend(k)

    new_constraints: list[str] = []
    for c in data.constraints:
        sc, k = redact_secrets(c)
        redacted_kinds.extend(k)
        new_constraints.append(sc)
    data.constraints = new_constraints

    new_completed: list[str] = []
    for item in data.completed:
        si, k = redact_secrets(item)
        redacted_kinds.extend(k)
        new_completed.append(si)
    data.completed = new_completed

    new_pending: list[str] = []
    for item in data.pending:
        si, k = redact_secrets(item)
        redacted_kinds.extend(k)
        new_pending.append(si)
    data.pending = new_pending

    data.workspace.diff_summary, k = redact_secrets(data.workspace.diff_summary)
    redacted_kinds.extend(k)

    data.test_summary.output_excerpt, k = redact_secrets(data.test_summary.output_excerpt)
    redacted_kinds.extend(k)

    for ev in data.event_refs:
        ev.summary, k = redact_secrets(ev.summary)
        redacted_kinds.extend(k)

    return data, sorted(set(redacted_kinds))


@dataclass
class ValidationReport:
    valid: bool
    requires_approval: bool = False
    approval_reasons: list[str] = field(default_factory=list)
    blocked_reasons: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    redacted_secret_kinds: list[str] = field(default_factory=list)


def validate_manifest(
    manifest: PortableManifest,
    workspace_dir: Path,
    target_authenticated: bool | None = None,
) -> tuple[PortableManifest, ValidationReport]:
    """Sanitize secrets, verify artifact SHA-256 hashes, and evaluate permission policies."""
    sanitized, redacted = sanitize_manifest(manifest)
    report = ValidationReport(valid=True, redacted_secret_kinds=redacted)

    if redacted:
        report.warnings.append(f"Redacted secret patterns: {', '.join(redacted)}")

    if not sanitized.source_quiesced:
        report.valid = False
        report.blocked_reasons.append("Source agent is not quiesced; workspace write safety unverified.")

    ok_hashes, hash_errors = CheckpointStore.verify_artifacts(workspace_dir, sanitized.artifacts)
    if not ok_hashes:
        report.valid = False
        report.blocked_reasons.extend(hash_errors)

    if target_authenticated is False:
        report.valid = False
        report.blocked_reasons.append(f"Target agent '{sanitized.target}' is not authenticated.")
    elif target_authenticated is None:
        report.warnings.append(f"Target agent '{sanitized.target}' authentication status is unknown.")

    for perm, policy in sanitized.permissions.items():
        if policy == PermissionPolicy.REQUIRES_APPROVAL.value:
            report.requires_approval = True
            report.approval_reasons.append(f"Permission '{perm}' requires explicit user approval.")
        elif policy == PermissionPolicy.DENIED.value:
            report.warnings.append(f"Permission '{perm}' is denied for target.")

    if sanitized.uncertain_actions:
        report.requires_approval = True
        report.approval_reasons.append(
            f"Uncertain external actions detected ({len(sanitized.uncertain_actions)}); reconcile before retry."
        )

    return sanitized, report
