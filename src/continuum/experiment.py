"""Configurable simulated credit-limit (X) experiment with small sentence-analysis documents."""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from continuum.adapters import (
    AntigravityConversationAdapter,
    CodexAdapter,
    MockAgentAdapter,
    MockSessionState,
    OllamaAdapter,
)
from continuum.checkpoint_store import CheckpointStore
from continuum.models import InterruptReason, QuotaStatus
from continuum.supervisor import BridgeContext, Supervisor


def _ensure_git_repo(workspace: Path) -> None:
    if not (workspace / ".git").exists():
        subprocess.run(["git", "init"], cwd=workspace, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.email", "bridge@local"], cwd=workspace, check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Continuum"], cwd=workspace, check=True, capture_output=True)
        subprocess.run(["git", "add", "docs"], cwd=workspace, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "Initial sentence docs"], cwd=workspace, check=True, capture_output=True)


@contextmanager
def _null_url(url: str) -> Iterator[str]:
    yield url


@contextmanager
def _ensure_ollama_endpoint(target_model: str, ollama_url: str) -> Iterator[str]:
    """Use configured ollama_url, or spin up a temporary local server if OLLAMA_MODELS is set."""
    probe = OllamaAdapter(model=target_model, base_url=ollama_url).health()
    if probe.available:
        yield ollama_url
        return

    models_dir = os.environ.get("OLLAMA_MODELS") or (
        r"D:\Ollama_Models" if Path(r"D:\Ollama_Models").is_dir() else None
    )
    if not models_dir or ollama_url != "http://127.0.0.1:11434":
        yield ollama_url
        return

    temp_url = "http://127.0.0.1:11435"
    env = os.environ.copy()
    env["OLLAMA_MODELS"] = models_dir
    env["OLLAMA_HOST"] = "127.0.0.1:11435"
    proc = subprocess.Popen(
        ["ollama", "serve"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(25):
            try:
                urllib.request.urlopen(f"{temp_url}/api/tags", timeout=1).close()
                break
            except Exception:
                time.sleep(0.4)
        yield temp_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def run_sentence_experiment(
    workspace: Path,
    state_dir: Path,
    *,
    credit_limit: int = 2,
    target_model: str = "qwen2.5:7b",
    ollama_url: str = "http://127.0.0.1:11434",
    use_ollama: bool = True,
    auto_approve: bool = True,
) -> dict[str, Any]:
    """Run a fast credit-limited (X) source session and hand off remaining docs to Qwen 7B."""
    workspace = workspace.resolve()
    _ensure_git_repo(workspace)

    doc_files = sorted((workspace / "docs").glob("*.txt"))
    doc_names = [f"docs/{p.name}" for p in doc_files]

    codex = CodexAdapter(use_real_cli=False, quota=QuotaStatus.AVAILABLE)
    session_id = "codex-sentence-001"
    codex.register_session(
        MockSessionState(
            session_id=session_id,
            workspace_path=str(workspace),
            goal=(
                "Analizzare sentiment (positivo/neutro/negativo) e tema principale "
                "di ciascun documento in docs/*.txt in formato JSON conciso."
            ),
            constraints=[
                "Non ri-analizzare i documenti già completati",
                "Rispondere in italiano in formato JSON compatto",
            ],
            completed=[],
            pending=[f"Analizzare {name}" for name in doc_names],
            credit_limit=credit_limit,
        )
    )

    # Source agent processes up to `credit_limit` (X) documents before hitting quota
    partial_results: list[dict[str, str]] = []
    quota_hit = False
    for name in doc_names:
        if quota_hit:
            break
        text = (workspace / name).read_text(encoding="utf-8").strip()
        partial_results.append(
            {
                "file": name,
                "sentiment": "positivo" if "veloce" in text else "neutro/problema",
                "summary": text.splitlines()[0][:80],
                "analyzed_by": "codex (simulated)",
            }
        )
        quota_hit = codex.consume_credit(session_id, completed_step=f"Analizzare {name}")

    partial_path = workspace / "partial_analysis.json"
    partial_path.write_text(json.dumps(partial_results, indent=2, ensure_ascii=False), encoding="utf-8")

    # Include content of pending documents in constraints/context so small local Qwen 7B has them directly
    sess = codex.sessions[session_id]
    pending_docs_text: list[str] = []
    for task in sess.pending:
        rel = task.replace("Analizzare ", "").strip()
        p = workspace / rel
        if p.is_file():
            pending_docs_text.append(f"{rel}: {p.read_text(encoding='utf-8').strip()}")
    if pending_docs_text:
        sess.constraints.append("Contenuto documenti pendenti -> " + " | ".join(pending_docs_text))

    with _ensure_ollama_endpoint(target_model, ollama_url) if use_ollama else _null_url(ollama_url) as active_url:
        target_adapter: OllamaAdapter | MockAgentAdapter
        if use_ollama:
            target_adapter = OllamaAdapter(model=target_model, base_url=active_url)
            target_name = target_adapter.provider_name
        else:
            target_adapter = MockAgentAdapter(provider_name=f"simulated/{target_model}")
            target_name = target_adapter.provider_name

        store = CheckpointStore(state_dir)
        ctx = BridgeContext(
            project_id=workspace.name,
            workspace_path=workspace,
            source_provider="codex",
            target_provider=target_name,
            source_session_id=session_id,
            extra_artifact_paths=["partial_analysis.json", *doc_names],
        )
        sup = Supervisor(
            store=store,
            adapters={"codex": codex, target_name: target_adapter},
            context=ctx,
        )

        reason = InterruptReason.QUOTA_EXHAUSTED if quota_hit else InterruptReason.MANUAL_STOP
        res = sup.handle_interrupt(reason, auto_approve=auto_approve)

        target_output = ""
        if res.target_session_id and isinstance(target_adapter, OllamaAdapter):
            target_output = target_adapter.get_response(res.target_session_id)

        return {
            "credit_limit_x": credit_limit,
            "credits_used": sess.credits_used,
            "completed_by_source": sess.completed,
            "pending_for_target": sess.pending,
            "checkpoint_id": res.checkpoint_id,
            "bridge_state": res.state.value,
            "target_provider": target_name,
            "target_session_id": res.target_session_id,
            "latency_ms": round(res.latency_ms, 2),
            "error": res.error,
            "target_output": target_output,
        }


def run_reverse_experiment(
    workspace: Path,
    state_dir: Path,
    *,
    max_tokens: int = 45,
    source_model: str = "qwen2.5:7b",
    ollama_url: str = "http://127.0.0.1:11434",
    target_model: str = "flash",
    simulate_target: bool = False,
    auto_approve: bool = True,
) -> dict[str, Any]:
    """Start on local Qwen 7B with a tight token limit, then hand off to a new Antigravity conversation."""
    workspace = workspace.resolve()
    _ensure_git_repo(workspace)

    doc_files = sorted((workspace / "docs").glob("*.txt"))
    doc_names = [f"docs/{p.name}" for p in doc_files]
    docs_block = "\n".join(
        f"- {name}: {(workspace / name).read_text(encoding='utf-8').strip()}" for name in doc_names
    )

    goal = (
        "Completare l'analisi sentiment e tema principale di tutti i 4 documenti in docs/*.txt "
        "in formato JSON e salvare il risultato finale in final_analysis.json."
    )
    prompt = (
        f"Analizza i seguenti 4 documenti in italiano e restituisci un JSON con sentiment e tema:\n{docs_block}"
    )

    with _ensure_ollama_endpoint(source_model, ollama_url) as active_url:
        qwen = OllamaAdapter(model=source_model, base_url=active_url)
        source_session_id = qwen.start(
            str(workspace),
            prompt,
            read_only=False,
            num_predict=max_tokens,
            goal=goal,
            constraints=[
                "Non ripetere l'analisi già iniziata da Qwen in qwen_partial_output.txt",
                f"Workspace: {workspace}",
            ],
            completed=[f"Avviata analisi su Qwen 7B (troncata a {max_tokens} token)"],
            pending=["Completare l'analisi dei documenti mancanti e scrivere final_analysis.json"],
        )
        observed = qwen.observe(source_session_id)
        rec = qwen.sessions[source_session_id]

        partial_file = workspace / "qwen_partial_output.txt"
        partial_file.write_text(rec.response_text, encoding="utf-8")

    target_adapter: AntigravityConversationAdapter | MockAgentAdapter
    if simulate_target:
        target_adapter = MockAgentAdapter(provider_name="antigravity-conv")
    else:
        target_adapter = AntigravityConversationAdapter(model=target_model)

    store = CheckpointStore(state_dir)
    ctx = BridgeContext(
        project_id=workspace.name,
        workspace_path=workspace,
        source_provider=qwen.provider_name,
        target_provider=target_adapter.provider_name,
        source_session_id=source_session_id,
        extra_artifact_paths=["qwen_partial_output.txt", *doc_names],
    )
    sup = Supervisor(
        store=store,
        adapters={qwen.provider_name: qwen, target_adapter.provider_name: target_adapter},
        context=ctx,
    )

    reason = observed.interrupt_reason or InterruptReason.QUOTA_EXHAUSTED
    res = sup.handle_interrupt(reason, auto_approve=auto_approve)

    return {
        "source_provider": qwen.provider_name,
        "max_tokens": max_tokens,
        "qwen_eval_count": rec.eval_count,
        "qwen_done_reason": rec.done_reason,
        "qwen_partial_output": rec.response_text,
        "trigger_reason": reason.value,
        "checkpoint_id": res.checkpoint_id,
        "bridge_state": res.state.value,
        "target_provider": target_adapter.provider_name,
        "new_conversation_id": res.target_session_id,
        "latency_ms": round(res.latency_ms, 2),
        "error": res.error,
    }
