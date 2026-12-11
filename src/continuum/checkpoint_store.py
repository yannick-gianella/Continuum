"""SQLite-backed Checkpoint Store with atomic versioned manifests and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from continuum.models import ArtifactRef, AuditEvent, BridgeState, PortableManifest, utc_now_iso


def compute_sha256(file_path: Path) -> str:
    """Compute SHA-256 hex digest of a file."""
    hasher = hashlib.sha256()
    with file_path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class CheckpointStore:
    """Persists checkpoint manifests, audit journal, and workspace locks in SQLite + local files."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.checkpoints_dir = self.base_dir / "checkpoints"
        self.db_path = self.base_dir / "bridge.db"
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.checkpoints_dir.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS checkpoints (
                    checkpoint_id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    source TEXT NOT NULL,
                    target TEXT NOT NULL,
                    trigger TEXT NOT NULL,
                    schema_version TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    manifest_path TEXT NOT NULL,
                    manifest_sha256 TEXT NOT NULL,
                    approved INTEGER NOT NULL DEFAULT 0,
                    target_session_id TEXT
                );

                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    checkpoint_id TEXT,
                    state TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    message TEXT NOT NULL,
                    details_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workspace_locks (
                    workspace_path TEXT PRIMARY KEY,
                    owner_agent TEXT NOT NULL,
                    locked_at TEXT NOT NULL,
                    read_only_for_others INTEGER NOT NULL DEFAULT 1
                );
                """
            )

    def next_checkpoint_id(self) -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM checkpoints").fetchone()
            seq = (row["cnt"] if row else 0) + 1
            return f"cp-{seq:03d}"

    def save_manifest(self, manifest: PortableManifest) -> Path:
        """Atomically write manifest JSON and index it in SQLite."""
        cp_dir = self.checkpoints_dir / manifest.checkpoint_id
        cp_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = cp_dir / "manifest.json"
        tmp_path = cp_dir / "manifest.json.tmp"

        payload = manifest.model_dump_json(indent=2)
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, manifest_path)
        manifest_sha = compute_sha256(manifest_path)

        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO checkpoints (
                    checkpoint_id, project_id, session_id, source, target,
                    trigger, schema_version, created_at, manifest_path, manifest_sha256
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    manifest.checkpoint_id,
                    manifest.project_id,
                    manifest.session_id,
                    manifest.source,
                    manifest.target,
                    manifest.trigger.value,
                    manifest.schema_version,
                    manifest.created_at,
                    str(manifest_path),
                    manifest_sha,
                ),
            )
        return manifest_path

    def load_manifest(self, checkpoint_id: str) -> PortableManifest | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT manifest_path, manifest_sha256 FROM checkpoints WHERE checkpoint_id = ?",
                (checkpoint_id,),
            ).fetchone()
        if not row:
            return None
        path = Path(row["manifest_path"])
        if not path.exists():
            return None
        actual_sha = compute_sha256(path)
        if actual_sha != row["manifest_sha256"]:
            raise ValueError(
                f"Manifest integrity check failed for {checkpoint_id}: "
                f"expected {row['manifest_sha256']}, got {actual_sha}"
            )
        return PortableManifest.model_validate_json(path.read_text(encoding="utf-8"))

    def list_checkpoints(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM checkpoints ORDER BY created_at DESC, checkpoint_id DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def mark_approved(self, checkpoint_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE checkpoints SET approved = 1 WHERE checkpoint_id = ?",
                (checkpoint_id,),
            )

    def set_target_session_id(self, checkpoint_id: str, target_session_id: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE checkpoints SET target_session_id = ? WHERE checkpoint_id = ?",
                (target_session_id, checkpoint_id),
            )

    def append_event(self, event: AuditEvent) -> AuditEvent:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO audit_events (
                    timestamp, checkpoint_id, state, event_type, actor, message, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event.timestamp,
                    event.checkpoint_id,
                    event.state.value,
                    event.event_type,
                    event.actor,
                    event.message,
                    json.dumps(event.details, ensure_ascii=False),
                ),
            )
            event.id = cur.lastrowid
        return event

    def list_events(self, limit: int = 200) -> list[AuditEvent]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        result: list[AuditEvent] = []
        for r in reversed(rows):
            result.append(
                AuditEvent(
                    id=r["id"],
                    timestamp=r["timestamp"],
                    checkpoint_id=r["checkpoint_id"],
                    state=BridgeState(r["state"]),
                    event_type=r["event_type"],
                    actor=r["actor"],
                    message=r["message"],
                    details=json.loads(r["details_json"]),
                )
            )
        return result

    def acquire_workspace_lock(self, workspace_path: str, owner_agent: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO workspace_locks (
                    workspace_path, owner_agent, locked_at, read_only_for_others
                ) VALUES (?, ?, ?, 1)
                """,
                (str(Path(workspace_path).resolve()), owner_agent, utc_now_iso()),
            )

    def release_workspace_lock(self, workspace_path: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "DELETE FROM workspace_locks WHERE workspace_path = ?",
                (str(Path(workspace_path).resolve()),),
            )

    def get_workspace_lock(self, workspace_path: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM workspace_locks WHERE workspace_path = ?",
                (str(Path(workspace_path).resolve()),),
            ).fetchone()
        return dict(row) if row else None

    @staticmethod
    def build_artifact_refs(workspace_dir: Path, relative_paths: list[str]) -> list[ArtifactRef]:
        refs: list[ArtifactRef] = []
        for rel in relative_paths:
            full_path = workspace_dir / rel
            if full_path.is_file():
                refs.append(
                    ArtifactRef(
                        path=rel.replace("\\", "/"),
                        sha256=compute_sha256(full_path),
                        size_bytes=full_path.stat().st_size,
                        verified=True,
                    )
                )
        return refs

    @staticmethod
    def verify_artifacts(workspace_dir: Path, artifacts: list[ArtifactRef]) -> tuple[bool, list[str]]:
        """Verify all declared artifact SHA-256 hashes exist and match on disk."""
        errors: list[str] = []
        for art in artifacts:
            full_path = workspace_dir / art.path
            if not full_path.is_file():
                errors.append(f"Missing artifact: {art.path}")
                continue
            actual = compute_sha256(full_path)
            if actual != art.sha256:
                errors.append(f"Hash mismatch for {art.path}: expected {art.sha256}, got {actual}")
        return (len(errors) == 0, errors)
