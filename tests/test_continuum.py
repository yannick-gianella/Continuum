"""End-to-end verification tests for Continuum."""

from __future__ import annotations

import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from continuum.adapters import (
    PROVIDER_CATALOG,
    AntigravityAdapter,
    AntigravityConversationAdapter,
    CodexAdapter,
    ExternalProviderAdapter,
    MockSessionState,
    OllamaAdapter,
)
from continuum.checkpoint_store import CheckpointStore
from continuum.dashboard_api import create_app
from continuum.diagnostics import run_diagnostics
from continuum.experiment import run_sentence_experiment
from continuum.models import BridgeState, InterruptReason, QuotaStatus
from continuum.policy import redact_secrets
from continuum.security import protect_local_bytes, unprotect_local_bytes
from continuum.supervisor import BridgeContext, Supervisor


def _init_git_workspace(tmp_path: Path) -> Path:
    ws = tmp_path / "repo"
    ws.mkdir()
    subprocess.run(["git", "init"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=ws, check=True, capture_output=True)
    (ws / "app.py").write_text("print('v1')\n", encoding="utf-8")
    subprocess.run(["git", "add", "app.py"], cwd=ws, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=ws, check=True, capture_output=True)
    # Dirty modification + test artifact
    (ws / "app.py").write_text("print('v2')\n", encoding="utf-8")
    (ws / "test.log").write_text("7 passed, 2 failed\n", encoding="utf-8")
    return ws


def _make_supervisor(
    tmp_path: Path,
    *,
    goal: str = "Implementare API REST",
    target_auth: bool | None = True,
    fail_on_start: bool = False,
) -> Supervisor:
    ws = _init_git_workspace(tmp_path)
    store = CheckpointStore(tmp_path / "state")
    codex = CodexAdapter(use_real_cli=False, quota=QuotaStatus.AVAILABLE)
    agy = AntigravityAdapter(
        use_real_cli=False,
        authenticated=target_auth,
        quota=QuotaStatus.AVAILABLE,
        fail_on_start=fail_on_start,
    )
    codex.register_session(
        MockSessionState(
            session_id="codex-1",
            workspace_path=str(ws.resolve()),
            goal=goal,
        )
    )
    ctx = BridgeContext(
        project_id="demo-repo",
        workspace_path=ws.resolve(),
        source_provider="codex",
        target_provider="antigravity",
        source_session_id="codex-1",
        extra_artifact_paths=["test.log"],
    )
    return Supervisor(store=store, adapters={"codex": codex, "antigravity": agy}, context=ctx)


def test_diagnostics_runs() -> None:
    diag = run_diagnostics()
    assert "python" in diag
    assert "git" in diag
    assert diag["codex"]["provider"] == "codex"
    assert diag["antigravity"]["provider"] == "antigravity"


def test_secret_redaction() -> None:
    raw = "Use sk-1234567890abcdef1234567890 and Bearer abcdef1234567890xyz with api_key=supersecret99"
    clean, kinds = redact_secrets(raw)
    assert "sk-1234567890" not in clean
    assert "abcdef1234567890xyz" not in clean
    assert "supersecret99" not in clean
    assert "openai_key" in kinds
    assert "bearer_token" in kinds
    assert "kv_secret" in kinds


def test_quota_exhausted_handoff_with_approval_and_integrity(tmp_path: Path) -> None:
    sup = _make_supervisor(
        tmp_path,
        goal="Implementare API REST con token sk-secret1234567890abcdef",
    )
    res = sup.handle_interrupt(InterruptReason.QUOTA_EXHAUSTED, auto_approve=False)

    assert res.checkpoint_id == "cp-001"
    assert res.state == BridgeState.HANDOFF_READY
    assert res.awaiting_approval is True

    # Duplicate trigger while awaiting approval must be ignored (single transition)
    dup = sup.handle_interrupt(InterruptReason.QUOTA_EXHAUSTED)
    assert dup.error is not None
    assert sup.ctx.state == BridgeState.HANDOFF_READY

    # Verify manifest integrity & secret redaction
    manifest = sup.store.load_manifest("cp-001")
    assert manifest is not None
    assert "sk-secret1234567890abcdef" not in manifest.goal
    assert manifest.source_quiesced is True
    assert manifest.workspace.dirty is True
    assert any(a.path == "test.log" and a.verified for a in manifest.artifacts)

    # Approve handoff -> TARGET_STARTING -> TARGET_VERIFIED -> RUNNING
    approved = sup.approve_handoff("cp-001")
    assert approved.state == BridgeState.RUNNING
    assert approved.target_session_id is not None
    assert sup.ctx.active_provider == "antigravity"
    lock = sup.store.get_workspace_lock(str(sup.ctx.workspace_path))
    assert lock is not None and lock["owner_agent"] == "antigravity"


def test_network_error_backoff_does_not_switch_agent(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    res = sup.handle_interrupt(InterruptReason.NETWORK_ERROR)
    assert res.state == BridgeState.RUNNING
    assert sup.ctx.active_provider == "codex"
    assert sup.ctx.network_retries == 1


def test_target_unauthenticated_blocks_handoff(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path, target_auth=False)
    res = sup.handle_interrupt(InterruptReason.MANUAL_STOP)
    assert res.state == BridgeState.BLOCKED
    assert res.error is not None


def test_target_start_failure_enters_recovery_preserving_checkpoint(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path, fail_on_start=True)
    res = sup.handle_interrupt(InterruptReason.QUOTA_EXHAUSTED, auto_approve=True)
    assert res.state == BridgeState.RECOVERY
    assert res.checkpoint_id == "cp-001"
    assert sup.store.load_manifest("cp-001") is not None


def test_dashboard_api_endpoints(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    assert client.get("/").status_code == 200
    st = client.get("/api/status").json()
    assert st["state"] == "RUNNING"

    trig = client.post("/api/handoff/trigger", json={"reason": "quota_exhausted", "auto_approve": False}).json()
    assert trig["state"] == "HANDOFF_READY"
    assert trig["awaiting_approval"] is True

    cp = client.get(f"/api/checkpoints/{trig['checkpoint_id']}").json()
    assert cp["checkpoint_id"] == trig["checkpoint_id"]

    app_res = client.post("/api/handoff/approve").json()
    assert app_res["state"] == "RUNNING"

    audit = client.get("/api/audit/export").json()
    assert len(audit["events"]) >= 5
    assert len(audit["checkpoints"]) == 1

    assert client.post("/api/control/failover", json={"enabled": False}).json()["failover_enabled"] is False
    assert client.post("/api/control/suspend").json()["state"] == "PAUSED"


def test_credit_limit_x_and_sentence_experiment_simulated(tmp_path: Path) -> None:
    ws = tmp_path / "sentence_ws"
    (ws / "docs").mkdir(parents=True)
    for i in range(1, 5):
        (ws / "docs" / f"doc{i}.txt").write_text(f"Frase di test numero {i}.", encoding="utf-8")

    result = run_sentence_experiment(
        ws,
        tmp_path / "exp_state",
        credit_limit=2,
        target_model="qwen2.5:7b",
        use_ollama=False,
    )
    assert result["credit_limit_x"] == 2
    assert result["credits_used"] == 2
    assert len(result["completed_by_source"]) == 2
    assert len(result["pending_for_target"]) == 2
    assert result["bridge_state"] == "RUNNING"
    assert result["error"] is None


def test_ollama_adapter_with_mocked_http(monkeypatch: object) -> None:
    import io
    import json

    adapter = OllamaAdapter(model="qwen2.5:7b")

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=5):
        if req.full_url.endswith("/api/tags"):
            return _FakeResp({"models": [{"name": "qwen2.5:7b"}]})
        return _FakeResp({"response": "Obiettivo confermato: analizzo doc3.txt e doc4.txt."})

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)  # type: ignore[attr-defined]
    h = adapter.health()
    assert h.available is True
    assert h.version == "qwen2.5:7b"
    sid = adapter.start(".", "Verifica obiettivo", read_only=True)
    assert adapter.verify_takeover(sid, "Analizzare", "doc3.txt") is True


def test_ollama_token_limit_to_antigravity_conversation(monkeypatch: object, tmp_path: Path) -> None:
    import io
    import json

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=5):
        if req.full_url.endswith("/api/tags"):
            return _FakeResp({"models": [{"name": "qwen2.5:7b"}]})
        if req.full_url.endswith("/api/generate"):
            return _FakeResp({"response": '{"doc1.txt": {"sentiment": "pos', "eval_count": 45, "done_reason": "length"})
        if req.full_url.endswith("/CreateConversation"):
            return _FakeResp({"conversation": {"id": "conv-new-123"}})
        raise AssertionError(f"Unexpected URL: {req.full_url}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)  # type: ignore[attr-defined]

    qwen = OllamaAdapter(model="qwen2.5:7b")
    sid = qwen.start(
        str(tmp_path),
        "Analizza 4 doc",
        read_only=False,
        num_predict=45,
        goal="Completare analisi 4 doc",
        pending=["Completare analisi"],
    )
    obs = qwen.observe(sid)
    assert obs.interrupt_reason == InterruptReason.QUOTA_EXHAUSTED
    snap = qwen.snapshot(sid)
    assert snap.raw_metadata["done_reason"] == "length"

    agy_conv = AntigravityConversationAdapter(ls_address="127.0.0.1:9999", csrf_token="tok", project_id="proj-1")
    assert agy_conv.health().available is True
    probe_id = agy_conv.start(str(tmp_path), "Completare analisi 4 doc -> Completare analisi", read_only=True)
    assert agy_conv.verify_takeover(probe_id, "Completare analisi 4 doc", "Completare analisi") is True
    new_conv_id = agy_conv.start(str(tmp_path), "Handoff context", read_only=False)
    assert new_conv_id == "conv-new-123"


def test_dashboard_model_config_api(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    models_res = client.get("/api/models")
    assert models_res.status_code == 200
    provider_ids = [p["id"] for p in models_res.json()["providers"]]
    for expected in (
        "codex",
        "antigravity",
        "antigravity-conv",
        "claude-code",
        "anthropic-api",
        "openai-api",
        "gemini-api",
        "deepseek-api",
        "mistral-api",
    ):
        assert expected in provider_ids

    upd = client.post(
        "/api/config",
        json={
            "source_provider": "claude-code",
            "target_provider": "openai-api",
            "credit_limit": 3,
            "max_tokens": 60,
            "auto_approve": True,
        },
    )
    assert upd.status_code == 200
    assert upd.json()["config"]["credit_limit"] == 3

    st = client.get("/api/status").json()
    assert st["source_provider"] == "claude-code"
    assert st["target_provider"] == "openai-api"
    assert st["config"]["max_tokens"] == 60


def test_dpapi_protection_roundtrip() -> None:
    secret = b"bridge-local-metadata-payload"
    token = protect_local_bytes(secret)
    assert unprotect_local_bytes(token) == secret


def test_external_provider_live_api_styles(monkeypatch: object) -> None:
    import io
    import json

    class _FakeResp:
        def __init__(self, payload: dict) -> None:
            self._buf = io.BytesIO(json.dumps(payload).encode("utf-8"))

        def read(self) -> bytes:
            return self._buf.read()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def _fake_urlopen(req, timeout=60):
        if "anthropic.com" in req.full_url:
            return _FakeResp({"content": [{"text": "Claude confirmed"}]})
        if "generativelanguage" in req.full_url:
            return _FakeResp({"candidates": [{"content": {"parts": [{"text": "Gemini confirmed"}]}}]})
        return _FakeResp({"choices": [{"message": {"content": "OpenAI confirmed"}}]})

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)  # type: ignore[attr-defined]
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-1")  # type: ignore[attr-defined]
    monkeypatch.setenv("OPENAI_API_KEY", "test-key-2")  # type: ignore[attr-defined]
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-3")  # type: ignore[attr-defined]

    claude = ExternalProviderAdapter(PROVIDER_CATALOG["anthropic-api"], use_real_cli=False)
    assert claude.health().mode == "api-live"
    sid1 = claude.start(".", "Hello", read_only=False)
    assert claude.responses[sid1] == "Claude confirmed"

    gpt = ExternalProviderAdapter(PROVIDER_CATALOG["openai-api"], use_real_cli=False)
    sid2 = gpt.start(".", "Hello", read_only=False)
    assert gpt.responses[sid2] == "OpenAI confirmed"

    gem = ExternalProviderAdapter(PROVIDER_CATALOG["gemini-api"], use_real_cli=False)
    sid3 = gem.start(".", "Hello", read_only=False)
    assert gem.responses[sid3] == "Gemini confirmed"


def test_resume_from_checkpoint_api(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    trig = client.post("/api/handoff/trigger", json={"reason": "quota_exhausted", "auto_approve": True}).json()
    cp_id = trig["checkpoint_id"]
    assert trig["state"] == "RUNNING"

    resumed = client.post(f"/api/checkpoints/{cp_id}/resume")
    assert resumed.status_code == 200
    assert resumed.json()["checkpoint_id"] == cp_id
    assert resumed.json()["state"] == "RUNNING"


def test_dashboard_run_task_endpoint(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    res = client.post("/api/task/run", json={"goal": "Riassumi i file docs/", "auto_approve": True})
    assert res.status_code == 200
    data = res.json()
    assert data["state"] == "RUNNING"
    assert data["checkpoint_id"] == "cp-001"
    assert data["target_session_id"] is not None


def test_conversations_list_and_selected_source_handoff(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    convs = client.get("/api/conversations").json()["conversations"]
    assert any(c["id"] == "codex-1" for c in convs)

    trig = client.post(
        "/api/handoff/trigger",
        json={"reason": "manual_stop", "auto_approve": True, "source_session_id": "custom-conv-42"},
    ).json()
    assert trig["state"] == "RUNNING"
    cp = client.get(f"/api/checkpoints/{trig['checkpoint_id']}").json()
    assert cp["session_id"] == "custom-conv-42"


def test_pending_context_preview_and_auto_watch_api(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    # Trigger manual handoff without auto_approve -> HANDOFF_READY + pending_context_preview
    trig = client.post("/api/handoff/trigger", json={"reason": "manual_stop", "auto_approve": False}).json()
    assert trig["state"] == "HANDOFF_READY"
    st = client.get("/api/status").json()
    assert st["pending_context_preview"] is not None
    assert "HANDOFF (SCHEMA v0.1)" in st["pending_context_preview"]

    # Toggle Auto-watch on and off
    w_on = client.post("/api/control/watch", json={"enabled": True}).json()
    assert w_on["watching"] is True
    w_off = client.post("/api/control/watch", json={"enabled": False}).json()
    assert w_off["watching"] is False


def test_web_chat_clipboard_handoff_and_prompt_endpoint(tmp_path: Path) -> None:
    sup = _make_supervisor(tmp_path)
    app = create_app(sup)
    client = TestClient(app)

    client.post(
        "/api/config",
        json={
            "source_provider": "codex",
            "target_provider": "web-chat",
            "auto_approve": True,
        },
    ).raise_for_status()

    trig = client.post("/api/handoff/trigger", json={"reason": "manual_stop", "auto_approve": True}).json()
    assert trig["state"] == "RUNNING"
    cp_id = trig["checkpoint_id"]

    prompt_res = client.get(f"/api/checkpoints/{cp_id}/prompt")
    assert prompt_res.status_code == 200
    assert "HANDOFF (SCHEMA v0.1)" in prompt_res.json()["prompt"]
