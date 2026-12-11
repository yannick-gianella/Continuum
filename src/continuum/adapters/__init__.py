"""Agent adapters package."""

from continuum.adapters.antigravity_adapter import AntigravityAdapter
from continuum.adapters.antigravity_conv_adapter import AntigravityConversationAdapter
from continuum.adapters.base import AgentAdapter, ObservedStatus, UnsupportedOperationError
from continuum.adapters.codex_adapter import CodexAdapter
from continuum.adapters.mock_adapter import MockAgentAdapter, MockSessionState
from continuum.adapters.ollama_adapter import OllamaAdapter
from continuum.adapters.provider_adapter import (
    PROVIDER_CATALOG,
    ExternalProviderAdapter,
    ProviderSpec,
    WebChatAdapter,
    send_jsonrpc_request,
)

__all__ = [
    "AgentAdapter",
    "AntigravityAdapter",
    "AntigravityConversationAdapter",
    "CodexAdapter",
    "ExternalProviderAdapter",
    "MockAgentAdapter",
    "MockSessionState",
    "ObservedStatus",
    "OllamaAdapter",
    "PROVIDER_CATALOG",
    "ProviderSpec",
    "UnsupportedOperationError",
    "WebChatAdapter",
    "send_jsonrpc_request",
]
