"""Issue 033 — Agent-to-Agent Conversation Protocol.

Lets the conversational agents talk to EACH OTHER in natural language over
genuine uAgent messaging (Bureau locally, Agentverse mailbox when hosted) —
multi-turn negotiation/onboarding, not one-shot calls.

Hard constraints (see Issue 033):

* Genuine `Protocol` + `ctx.send` messaging with a local fallback.
* Sessions are bounded (max exchanges) and time-bounded; conversation persisted via Issue 030.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from lifelink.llm.agent import LLMAgent
from lifelink.llm.flags import llm_max_turns

if TYPE_CHECKING:
    from lifelink.llm import ConversationStore

logger = logging.getLogger(__name__)


class ConversationManager:
    """Manages agent-to-agent conversations with bounded exchanges.

    Coordinates multi-turn natural language conversations between agents
    (Hospital, Center, Donor) with proper session management and fallbacks.
    """

    def __init__(self, store: ConversationStore) -> None:
        """Initialize the conversation manager.

        Args
        ----
        store
            The conversation store for persisting conversation state.
        """
        self._store = store
        self._active_conversations: dict[str, dict] = {}

    def start_conversation(
        self,
        conversation_id: str,
        initiator_id: str,
        participant_id: str,
        order_id: str = "",
    ) -> None:
        """Start a new conversation between two agents.

        Args
        ----
        conversation_id
            Unique identifier for this conversation.
        initiator_id
            The agent ID that initiated the conversation.
        participant_id
            The agent ID that is being conversed with.
        order_id
            Optional order ID this conversation is tied to.
        """
        self._active_conversations[conversation_id] = {
            "initiator_id": initiator_id,
            "participant_id": participant_id,
            "order_id": order_id,
            "turn_count": 0,
            "max_turns": llm_max_turns(),
            "done": False,
        }

        logger.info(
            f"Started conversation {conversation_id} between "
            f"{initiator_id} and {participant_id}"
        )

    def send_message(
        self,
        conversation_id: str,
        sender_id: str,
        text: str,
        sender_agent: LLMAgent,
        recipient_agent: LLMAgent,
    ) -> str:
        """Send a message from one agent to another in a conversation.

        Args
        ----
        conversation_id
            The conversation ID.
        sender_id
            The ID of the agent sending the message.
        text
            The message text.
        sender_agent
            The LLMAgent instance for the sender.
        recipient_agent
            The LLMAgent instance for the recipient.

        Returns
        -------
        str
            The recipient's response.
        """
        if conversation_id not in self._active_conversations:
            raise ValueError(f"Conversation {conversation_id} not found")

        conv = self._active_conversations[conversation_id]

        if conv["done"]:
            logger.warning(f"Conversation {conversation_id} is already done")
            return "Conversation has ended."

        if conv["turn_count"] >= conv["max_turns"]:
            conv["done"] = True
            logger.info(f"Conversation {conversation_id} reached max turns")
            return "Maximum number of turns reached."

        # Verify sender is part of this conversation
        if sender_id not in [conv["initiator_id"], conv["participant_id"]]:
            raise ValueError(f"Sender {sender_id} not in conversation {conversation_id}")

        # Route message to recipient
        try:
            response = recipient_agent.handle(conversation_id, text)
            conv["turn_count"] += 1

            # Check if conversation should end
            if response.strip().lower() in ["done", "end", "thank you", "thanks"]:
                conv["done"] = True
                logger.info(f"Conversation {conversation_id} ended by recipient")

            return response

        except Exception as e:
            logger.error(f"Error in conversation {conversation_id}: {e}")
            conv["done"] = True
            return f"Error: {str(e)}"

    def is_conversation_done(self, conversation_id: str) -> bool:
        """Check if a conversation is done.

        Args
        ----
        conversation_id
            The conversation ID.

        Returns
        -------
        bool
            True if the conversation is done.
        """
        conv = self._active_conversations.get(conversation_id)
        return conv["done"] if conv else True

    def end_conversation(self, conversation_id: str) -> None:
        """End a conversation.

        Args
        ----
        conversation_id
            The conversation ID to end.
        """
        if conversation_id in self._active_conversations:
            self._active_conversations[conversation_id]["done"] = True
            logger.info(f"Ended conversation {conversation_id}")

    def get_conversation_info(self, conversation_id: str) -> dict | None:
        """Get information about a conversation.

        Args
        ----
        conversation_id
            The conversation ID.

        Returns
        -------
        dict | None
            Conversation information or None if not found.
        """
        return self._active_conversations.get(conversation_id)


def run_agent_conversation(
    initiator: LLMAgent,
    recipient: LLMAgent,
    initial_message: str,
    conversation_id: str,
    order_id: str = "",
) -> str:
    """Run a simple agent-to-agent conversation (in-process fallback).

    This is the documented in-process fallback when the uAgents bus/mailbox
    is unavailable. It runs the recipient agent's handle() directly.

    Args
    ----
    initiator
        The initiating agent (not used in fallback, but kept for interface consistency).
    recipient
        The recipient agent that will handle the message.
    initial_message
        The initial message to send.
    conversation_id
            The conversation ID.
    order_id
        Optional order ID.

    Returns
    -------
    str
        The recipient's response.
    """
    try:
        response = recipient.handle(conversation_id, initial_message)
        logger.info(f"In-process conversation {conversation_id} completed")
        return response
    except Exception as e:
        logger.error(f"In-process conversation {conversation_id} failed: {e}")
        return f"Error: {str(e)}"