"""CLI entry point for Continuum (diagnostics, demo handoff, dashboard)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import uvicorn

from continuum.adapters import AntigravityAdapter, CodexAdapter, MockSessionState
from continuum.checkpoint_store import CheckpointStore
from continuum.dashboard_api import create_app
from continuum.diagnostics import run_diagnostics
from continuum.experiment import run_reverse_experiment, run_sentence_experiment
from continuum.models import InterruptReason
from continuum.supervisor import BridgeContext, Supervisor


def build_default_supervisor(workspace: Path, state_dir: Path) -> Supervisor:
    store = CheckpointStore(state_dir)
    codex = CodexAdapter(use_real_cli=True)
    agy = AntigravityAdapter(use_real_cli=True)

    codex.register_session(
        MockSessionState(
            session_id="codex-sess-001",
            workspace_path=str(workspace.resolve()),
        )
    )

    ctx = BridgeContext(
        project_id=workspace.resolve().name or "demo",
        workspace_path=workspace.resolve(),
        source_provider="codex",
        target_provider="antigravity",
        source_session_id="codex-sess-001",
    )
    return Supervisor(
        store=store,
        adapters={"codex": codex, "antigravity": agy},
        context=ctx,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="continuum", description="Continuum CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("diagnostics", help="Run Phase 0 environment & agent diagnostics")

    dash_p = sub.add_parser("dashboard", help="Start local FastAPI Control Center on 127.0.0.1")
    dash_p.add_argument("--workspace", default=".", help="Workspace directory path")
    dash_p.add_argument("--state-dir", default=".bridge_state", help="Bridge SQLite/checkpoint directory")
    dash_p.add_argument("--host", default="127.0.0.1", help="Bind host (loopback recommended)")
    dash_p.add_argument("--port", type=int, default=8765, help="Bind port")

    demo_p = sub.add_parser("simulate-handoff", help="Run an end-to-end simulated Codex -> Antigravity handoff")
    demo_p.add_argument("--workspace", default=".", help="Workspace directory path")
    demo_p.add_argument("--state-dir", default=".bridge_state", help="Bridge SQLite/checkpoint directory")
    demo_p.add_argument(
        "--reason",
        default=InterruptReason.QUOTA_EXHAUSTED.value,
        choices=[r.value for r in InterruptReason],
    )

    exp_p = sub.add_parser("experiment", help="Run small sentence-analysis experiment with credit limit X -> Qwen 7B")
    exp_p.add_argument("--workspace", default="examples/sentence_analysis_ws", help="Sentence workspace path")
    exp_p.add_argument("--state-dir", default=".bridge_experiment_state", help="Bridge state directory")
    exp_p.add_argument("-x", "--credit-limit", type=int, default=2, help="Simulated credit limit X for source agent")
    exp_p.add_argument("--model", default="qwen2.5:7b", help="Local Ollama model name")
    exp_p.add_argument("--ollama-url", default="http://127.0.0.1:11434", help="Local Ollama base URL")
    exp_p.add_argument("--simulate-target", action="store_true", help="Simulate target instead of calling local Ollama")

    rev_p = sub.add_parser(
        "reverse-experiment",
        help="Start on Qwen 7B until token limit, then hand off to a new Antigravity conversation",
    )
    rev_p.add_argument("--workspace", default="examples/sentence_analysis_ws", help="Sentence workspace path")
    rev_p.add_argument("--state-dir", default=".bridge_experiment_state", help="Bridge state directory")
    rev_p.add_argument("-t", "--max-tokens", type=int, default=45, help="Max tokens for Qwen 7B before cutoff")
    rev_p.add_argument("--source-model", default="qwen2.5:7b", help="Local Ollama source model name")
    rev_p.add_argument("--ollama-url", default="http://127.0.0.1:11434", help="Local Ollama base URL")
    rev_p.add_argument("--target-model", default="flash", help="Antigravity model tier for new conversation")
    rev_p.add_argument("--simulate-target", action="store_true", help="Simulate Antigravity ConversationService")

    args = parser.parse_args(argv)

    if args.command == "diagnostics":
        print(json.dumps(run_diagnostics(), indent=2, ensure_ascii=False))
        return 0

    if args.command == "dashboard":
        sup = build_default_supervisor(Path(args.workspace), Path(args.state_dir))
        app = create_app(sup)
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "simulate-handoff":
        sup = build_default_supervisor(Path(args.workspace), Path(args.state_dir))
        res = sup.handle_interrupt(InterruptReason(args.reason), auto_approve=False)
        if res.awaiting_approval:
            res = sup.approve_handoff(res.checkpoint_id)
        print(
            json.dumps(
                {
                    "checkpoint_id": res.checkpoint_id,
                    "state": res.state.value,
                    "target_session_id": res.target_session_id,
                    "latency_ms": round(res.latency_ms, 2),
                    "error": res.error,
                },
                indent=2,
            )
        )
        return 0 if not res.error else 1

    if args.command == "experiment":
        result = run_sentence_experiment(
            Path(args.workspace),
            Path(args.state_dir),
            credit_limit=args.credit_limit,
            target_model=args.model,
            ollama_url=args.ollama_url,
            use_ollama=not args.simulate_target,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if not result.get("error") else 1

    if args.command == "reverse-experiment":
        result = run_reverse_experiment(
            Path(args.workspace),
            Path(args.state_dir),
            max_tokens=args.max_tokens,
            source_model=args.source_model,
            ollama_url=args.ollama_url,
            target_model=args.target_model,
            simulate_target=args.simulate_target,
        )
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if not result.get("error") else 1

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
