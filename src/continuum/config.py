"""Bridge configuration persistence, local Ollama model discovery, and adapter factory."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from continuum.adapters import (
    PROVIDER_CATALOG,
    AgentAdapter,
    AntigravityAdapter,
    AntigravityConversationAdapter,
    CodexAdapter,
    ExternalProviderAdapter,
    MockSessionState,
    OllamaAdapter,
    WebChatAdapter,
)
from continuum.models import QuotaStatus


class BridgeConfig(BaseModel):
    source_provider: str = "codex"
    target_provider: str = "ollama/qwen2.5:7b"
    credit_limit: int = 2
    max_tokens: int = 45
    ollama_url: str = "http://127.0.0.1:11434"
    auto_approve: bool = False
    workspace_path: str | None = None


def save_config(state_dir: Path, config: BridgeConfig) -> Path:
    state_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = state_dir / "bridge_config.json"
    cfg_path.write_text(config.model_dump_json(indent=2), encoding="utf-8")
    return cfg_path


def load_config(state_dir: Path) -> BridgeConfig:
    cfg_path = state_dir / "bridge_config.json"
    if cfg_path.is_file():
        return BridgeConfig.model_validate_json(cfg_path.read_text(encoding="utf-8"))
    return BridgeConfig()


def discover_ollama_models(ollama_url: str = "http://127.0.0.1:11434") -> list[str]:
    """Discover installed Ollama models from HTTP API and OLLAMA_MODELS manifest folder."""
    found: list[str] = []
    try:
        req = urllib.request.Request(f"{ollama_url.rstrip('/')}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        for m in data.get("models", []):
            name = str(m.get("name", "")).strip()
            if name and name not in found:
                found.append(name)
    except Exception:
        pass

    models_dir = os.environ.get("OLLAMA_MODELS")
    if models_dir and Path(models_dir).is_dir():
        lib_dir = Path(models_dir) / "manifests" / "registry.ollama.ai" / "library"
        if lib_dir.is_dir():
            for model_dir in sorted(lib_dir.iterdir()):
                if not model_dir.is_dir():
                    continue
                for tag_file in sorted(model_dir.iterdir()):
                    if tag_file.is_file():
                        full = f"{model_dir.name}:{tag_file.name}"
                        if full not in found:
                            found.append(full)
    return found


def list_available_providers(ollama_url: str = "http://127.0.0.1:11434") -> list[dict[str, object]]:
    """Return standardized list of selectable source/target providers for the Dashboard."""
    providers: list[dict[str, object]] = [
        {"id": "codex", "label": "OpenAI — Codex (App Server / CLI)", "kind": "agent", "target_only": False},
        {"id": "antigravity", "label": "Google — Antigravity CLI", "kind": "agent", "target_only": False},
        {"id": "antigravity-conv", "label": "Google — Antigravity (New Conversation)", "kind": "agent", "target_only": True},
        {"id": "web-chat", "label": "Web Chat (DeepSeek / ChatGPT / Claude — Copy Prompt)", "kind": "web", "target_only": True},
    ]
    for spec in PROVIDER_CATALOG.values():
        providers.append({"id": spec.id, "label": spec.label, "kind": spec.kind, "target_only": False})
    for model in discover_ollama_models(ollama_url):
        providers.append(
            {"id": f"ollama/{model}", "label": f"Local Ollama — {model}", "kind": "local-llm", "target_only": False}
        )
    return providers


def discover_local_workspaces(current_workspace: Path | None = None) -> list[dict[str, str]]:
    """Auto-discover local Git repositories (Desktop, Documents, current dir) for easy selection."""
    candidates: list[Path] = []
    if current_workspace and current_workspace.is_dir():
        candidates.append(current_workspace.resolve())

    home = Path.home()
    roots = [Path.cwd(), home / "Desktop", home / "Documents", home / "Projects", home / "dev"]
    for root in roots:
        if not root.is_dir():
            continue
        if (root / ".git").exists():
            candidates.append(root.resolve())
        try:
            for child in root.iterdir():
                if child.is_dir() and not child.name.startswith(".") and (child / ".git").exists():
                    candidates.append(child.resolve())
        except OSError:
            continue

    seen: set[str] = set()
    result: list[dict[str, str]] = []
    for p in candidates:
        sp = str(p)
        if sp not in seen:
            seen.add(sp)
            result.append({"name": p.name or sp, "path": sp})
    return result


def build_adapter(
    provider_id: str,
    workspace_path: Path,
    *,
    session_id: str | None = None,
    config: BridgeConfig | None = None,
) -> AgentAdapter:
    """Instantiate the appropriate AgentAdapter for any standardized provider ID."""
    cfg = config or BridgeConfig()
    if provider_id == "codex":
        adapter: AgentAdapter = CodexAdapter(use_real_cli=True, quota=QuotaStatus.AVAILABLE)
    elif provider_id == "antigravity":
        adapter = AntigravityAdapter(use_real_cli=True, quota=QuotaStatus.AVAILABLE)
    elif provider_id == "antigravity-conv":
        adapter = AntigravityConversationAdapter()
    elif provider_id == "web-chat":
        adapter = WebChatAdapter()
    elif provider_id in PROVIDER_CATALOG:
        adapter = ExternalProviderAdapter(PROVIDER_CATALOG[provider_id], use_real_cli=True)
    elif provider_id.startswith("ollama/"):
        model_name = provider_id.split("/", 1)[1]
        adapter = OllamaAdapter(model=model_name, base_url=cfg.ollama_url)
    else:
        raise ValueError(f"Unsupported provider: {provider_id}")

    if session_id and hasattr(adapter, "register_session"):
        adapter.register_session(  # type: ignore[attr-defined]
            MockSessionState(
                session_id=session_id,
                workspace_path=str(workspace_path.resolve()),
                credit_limit=cfg.credit_limit,
            )
        )
    return adapter
