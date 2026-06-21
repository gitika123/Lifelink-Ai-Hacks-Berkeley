"""LLM-native agent support (Issue 026 / Wave 1).

This subpackage holds the shared LLM contract used by the conversational agents
introduced in Phase 4. Issue 027 owns this ``client`` module; sibling modules
(``tools``, ``personas``, ``memory``, ``agent``) are implemented by their own
issues and intentionally not imported here so this package stays importable with
only the client present.

``pydantic-ai`` is an OPTIONAL, lazily-imported dependency (the ``[llm]`` extra).
Importing :mod:`lifelink.llm.client` (and therefore this package) MUST NOT raise
when ``pydantic-ai`` is absent — :func:`lifelink.llm.client.get_llm_client` simply
returns the deterministic :class:`MockLlmClient` in that case.
"""

from __future__ import annotations

from .agent import LLMAgent
from .client import (
    Asi1LlmClient,
    LlmClient,
    LlmError,
    LlmMessage,
    LlmResponse,
    LlmToolCall,
    MockLlmClient,
    get_llm_client,
)
from .conversation import ConversationManager, run_agent_conversation
from .flags import (
    llm_agents_enabled,
    llm_center_enabled,
    llm_donor_enabled,
    llm_hospital_enabled,
    llm_max_turns,
    llm_token_budget,
)
from .memory import ConversationState, ConversationStore, Turn
from .personas import Persona, load_persona, seed_instance_profiles
from .tools import PydanticAiToolAdapter, Tool, ToolRegistry, build_default_registry

__all__ = [
    "Asi1LlmClient",
    "ConversationManager",
    "ConversationState",
    "ConversationStore",
    "LlmClient",
    "LlmError",
    "LLMAgent",
    "LlmMessage",
    "LlmResponse",
    "LlmToolCall",
    "MockLlmClient",
    "Persona",
    "PydanticAiToolAdapter",
    "Tool",
    "ToolRegistry",
    "Turn",
    "build_default_registry",
    "get_llm_client",
    "llm_agents_enabled",
    "llm_center_enabled",
    "llm_donor_enabled",
    "llm_hospital_enabled",
    "llm_max_turns",
    "llm_token_budget",
    "load_persona",
    "run_agent_conversation",
    "seed_instance_profiles",
]
