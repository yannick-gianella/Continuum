"""Lightweight 1-click desktop window launcher for Continuum Control Center."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import uvicorn  # noqa: E402

from continuum.checkpoint_store import CheckpointStore  # noqa: E402
from continuum.config import build_adapter, load_config  # noqa: E402
from continuum.dashboard_api import create_app  # noqa: E402
from continuum.supervisor import BridgeContext, Supervisor  # noqa: E402
from continuum.tray_app import run_windows_tray  # noqa: E402


def _find_app_browser() -> str | None:
    """Find Edge or Chrome for standalone --app window mode."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return str(c)
    return None


def open_app_window(url: str) -> None:
    """Open Continuum in a dedicated desktop window without browser tabs or address bar."""
    exe = _find_app_browser()
    if not exe:
        raise RuntimeError(f"No desktop WebView/Edge/Chrome runtime found to open {url}")
    subprocess.Popen(
        [exe, f"--app={url}", "--window-size=1180,680", "--window-position=120,70"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def main() -> None:
    cfg_state = Path(os.environ.get("BRIDGE_STATE_DIR", str(ROOT / ".bridge_state"))).resolve()
    cfg = load_config(cfg_state)
    default_ws = cfg.workspace_path or str(ROOT / "examples" / "sentence_analysis_ws")
    workspace = Path(os.environ.get("BRIDGE_WORKSPACE", default_ws)).resolve()
    host = os.environ.get("BRIDGE_HOST", "127.0.0.1")
    port = int(os.environ.get("BRIDGE_PORT", "8765"))
    use_tray = "--tray" in sys.argv

    store = CheckpointStore(cfg_state)
    session_id = "session-001"
    adapters = {
        cfg.source_provider: build_adapter(cfg.source_provider, workspace, session_id=session_id, config=cfg),
        cfg.target_provider: build_adapter(cfg.target_provider, workspace, config=cfg),
    }
    # If a partial Qwen output exists in the workspace, register it as the active source session
    partial_qwen = workspace / "qwen_partial_output.txt"
    src_adapter = adapters[cfg.source_provider]
    if cfg.source_provider.startswith("ollama/") and partial_qwen.is_file() and hasattr(src_adapter, "sessions"):
        from continuum.adapters.ollama_adapter import OllamaSessionRecord
        src_adapter.sessions[session_id] = OllamaSessionRecord(  # type: ignore[attr-defined]
            session_id=session_id,
            workspace_path=str(workspace),
            prompt="Analyze the 4 documents in docs/*.txt in Italian JSON and explain the main themes.",
            response_text=partial_qwen.read_text(encoding="utf-8"),
            read_only=False,
            eval_count=10,
            done_reason="length",
            goal="Complete Qwen 7B's interrupted answer (truncated at 10 tokens in qwen_partial_output.txt).",
            constraints=["Continue from qwen_partial_output.txt without restarting from scratch"],
            completed=["Qwen 2.5 7B generated first 10 tokens"],
            pending=["Finish the full analysis of docs/doc1.txt..doc4.txt in JSON"],
        )
    ctx = BridgeContext(
        project_id=workspace.name,
        workspace_path=workspace,
        source_provider=cfg.source_provider,
        target_provider=cfg.target_provider,
        source_session_id=session_id,
    )
    sup = Supervisor(store=store, adapters=adapters, context=ctx)
    app = create_app(sup)

    url = f"http://{host}:{port}"
    if use_tray:
        run_windows_tray(url)
    else:
        threading.Timer(1.0, lambda: open_app_window(url)).start()
    print(f"Continuum Control Center running at {url}")
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
