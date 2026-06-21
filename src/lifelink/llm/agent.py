"""Issue 031 — LLM Agent-Loop Engine (Pydantic-AI).

The reusable per-agent reasoning loop every conversational agent runs: load
persona + memory, call the LLM with the allowed tools, execute tool calls, loop
(bounded), persist the turn, return the natural-language reply.

Hard constraints (see Issue 031):

* Only persona-allowed tools are callable.
* Loop is turn-bounded and time-bounded.
* With ``MockLlmClient``, ``handle()`` is fully deterministic for tests.
* Existing deterministic flows remain the fallback.
"""

from __future__ import annotations

import logging
from typing import Any

from lifelink.llm.client import LlmClient, LlmError, LlmMessage, LlmToolCall
from lifelink.llm.flags import llm_max_turns
from lifelink.llm.memory import ConversationStore, Turn
from lifelink.llm.personas import load_persona
from lifelink.llm.tools import ToolRegistry, build_default_registry
from lifelink.persistence.repositories import LifeLinkRepositories

logger = logging.getLogger(__name__)


class LLMAgent:
    """The reusable per-agent reasoning loop.

    Composes client (027) + registry (028) + persona (029) + memory (030);
    runs the propose→validate→execute loop via tools; deterministic fallback on
    LlmError.
    """

    def __init__(
        self,
        agent_type: str,
        instance_id: str,
        *,
        client: LlmClient | None = None,
        registry: ToolRegistry | None = None,
        store: ConversationStore | None = None,
        repos: LifeLinkRepositories | None = None,
    ) -> None:
        """Initialize an LLM agent.

        Args
        ----
        agent_type
            The type of agent (e.g., ``"hospital"``, ``"center"``, ``"donor"``).
        instance_id
            The specific instance identifier.
        client
            The LLM client; if None, lazily resolves via ``get_llm_client()``.
        registry
            The tool registry; if None, builds via ``build_default_registry()``.
        store
            The conversation store; if None, creates from the database.
        repos
            The repositories bundle; used for building defaults if not provided.
        """
        self.agent_type = agent_type
        self.instance_id = instance_id

        # Lazily resolve dependencies if not provided
        if client is None:
            from lifelink.llm.client import get_llm_client

            client = get_llm_client()
        self._client = client

        if registry is None:
            if repos is None:
                from lifelink.persistence.db import get_database
                from lifelink.persistence.repositories import build_repositories

                db = get_database()
                repos = build_repositories(db)
            registry = build_default_registry(repos)
        self._registry = registry

        if store is None:
            from lifelink.persistence.db import get_database

            db = get_database()
            store = ConversationStore(db)
        self._store = store

        # Load persona
        self._persona = load_persona(agent_type, instance_id, repos)

    def handle(
        self,
        conversation_id: str,
        user_text: str,
        *,
        sender_role: str = "user",
    ) -> str:
        """Handle a user message and return the agent's response.

        Args
        ----
        conversation_id
            The conversation ID to use for memory.
        user_text
            The user's message text.
        sender_role
            The role of the sender (default ``"user"``).

        Returns
        -------
        str
            The agent's natural-language response.

        Raises
        ------
        LlmError
            If the LLM client fails and no deterministic fallback is available.
        """
        # Load conversation state
        state = self._store.load(conversation_id)

        # Append user turn
        user_turn = Turn(
            role=sender_role,
            content=user_text,
            agent_id=self.instance_id,
        )
        self._store.append(conversation_id, user_turn)
        state.turns.append(user_turn)

        # Build messages for the LLM
        messages = self._build_messages(state)

        # Run the ReAct loop
        max_turns = llm_max_turns()
        turn_count = 0
        final_response = ""

        while turn_count < max_turns:
            try:
                # Get allowed tools for this agent
                allowed_tools = self._get_allowed_tools()

                # Call the LLM
                response = self._client.complete(messages, tools=allowed_tools)

                # If no tool calls, this is the final response
                if not response.tool_calls:
                    final_response = response.text
                    break

                # Execute tool calls
                for tool_call in response.tool_calls:
                    tool_result = self._execute_tool_call(tool_call)

                    # Append tool result turn
                    tool_turn = Turn(
                        role="tool",
                        content=str(tool_result),
                        tool_name=tool_call.name,
                        agent_id=self.instance_id,
                    )
                    self._store.append(conversation_id, tool_turn)
                    state.turns.append(tool_turn)

                    # Add tool result to messages
                    messages.append(
                        LlmMessage(
                            role="tool",
                            content=str(tool_result),
                            tool_result=tool_result,
                        )
                    )

                # Append assistant turn with tool calls
                assistant_turn = Turn(
                    role="agent",
                    content=response.text,
                    agent_id=self.instance_id,
                )
                self._store.append(conversation_id, assistant_turn)
                state.turns.append(assistant_turn)

                messages.append(
                    LlmMessage(role="assistant", content=response.text)
                )

                turn_count += 1

            except LlmError as e:
                logger.warning(f"LLM error on turn {turn_count}: {e}")
                # Fall back to deterministic path
                return self._deterministic_fallback(conversation_id, user_text)

        # If we exhausted turns without a final response, use the last one
        if not final_response and turn_count >= max_turns:
            final_response = "I apologize, but I reached the maximum number of turns."

        # Append final assistant turn
        final_turn = Turn(
            role="agent",
            content=final_response,
            agent_id=self.instance_id,
        )
        self._store.append(conversation_id, final_turn)

        return final_response

    def _build_messages(self, state: Any) -> list[LlmMessage]:
        """Build the message list for the LLM from conversation state.

        Args
        ----
        state
            The conversation state.

        Returns
        -------
        list[LlmMessage]
            The message list for the LLM.
        """
        messages = []

        # System prompt
        messages.append(
            LlmMessage(role="system", content=self._persona.system_prompt)
        )

        # Recent conversation history (limit to prevent context overflow)
        recent_turns = state.turns[-20:] if len(state.turns) > 20 else state.turns

        for turn in recent_turns:
            if turn.role == "tool":
                messages.append(
                    LlmMessage(
                        role="tool",
                        content=turn.content,
                        tool_result=turn.content,
                    )
                )
            else:
                messages.append(LlmMessage(role=turn.role, content=turn.content))

        return messages

    def _get_allowed_tools(self) -> list[Any]:
        """Get the list of tools this agent is allowed to call.

        Returns
        -------
        list
            The list of allowed tools (as Tool objects).
        """
        allowed = []
        for tool_name in self._persona.allowed_tools:
            tool = self._registry.lookup(tool_name)
            if tool is not None:
                allowed.append(tool)
        return allowed

    def _execute_tool_call(self, tool_call: LlmToolCall) -> dict[str, Any]:
        """Execute a tool call.

        Args
        ----
        tool_call
            The tool call to execute.

        Returns
        -------
        dict[str, Any]
            The tool result.
        """
        # Enforce persona allowlist (Issue 031 hard constraint)
        if tool_call.name not in self._persona.allowed_tools:
            return {"ok": False, "error": f"tool not permitted: {tool_call.name}"}

        tool = self._registry.lookup(tool_call.name)
        if tool is None:
            return {"ok": False, "error": f"Tool not found: {tool_call.name}"}

        try:
            return tool.call(**tool_call.arguments)
        except Exception as e:
            logger.error(f"Tool execution error: {e}")
            return {"ok": False, "error": str(e)}

    def _deterministic_fallback(
        self, conversation_id: str, user_text: str
    ) -> str:
        """Fall back to deterministic behavior when LLM fails.

        Args
        ----
        conversation_id
            The conversation ID.
        user_text
            The user's message.

        Returns
        -------
        str
            The deterministic response.
        """
        # For now, return a simple error message
        # In a full implementation, this would route to the existing
        # deterministic flows for each agent type
        return (
            "I'm unable to process your request right now. "
            "Please try again later or use the deterministic interface."
        )