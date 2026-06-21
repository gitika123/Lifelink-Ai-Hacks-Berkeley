"""Issue 030 — Conversation Memory Store (MongoDB).

Durable, simple conversation memory in MongoDB: each agent loads prior turns +
structured state by ``conversation_id`` and appends new turns. Keep it minimal
(per the vision) and upgrade-friendly.

Hard constraints (see Issue 030):

* Mongo when ``MONGODB_URI`` set, else dry-run JSON (offline-safe, no import-time DB).
* Window trimming so prompts stay bounded.
* Concurrency-safe append for multiple live agents (use existing repo write patterns).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from lifelink.persistence.db import Database

logger = logging.getLogger(__name__)


@dataclass
class Turn:
    """A single conversation turn.

    Attributes
    ----------
    role
        One of ``"user"``, ``"agent"``, or ``"tool"``.
    content
        The turn text.
    tool_name
        For ``role="tool"``: the name of the tool that was called. ``None`` otherwise.
    ts
        The timestamp of the turn (UTC).
    agent_id
        The agent identifier that produced this turn.
    """

    role: str
    content: str
    tool_name: str | None = None
    ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    agent_id: str = ""


@dataclass
class ConversationState:
    """The state of a conversation.

    Attributes
    ----------
    conversation_id
        Unique identifier for this conversation.
    order_id
        Optional order ID if this conversation is tied to an order.
    participants
        List of agent IDs participating in this conversation.
    turns
        List of turns in this conversation.
    scratch
        Arbitrary scratch space for agent-specific state.
    """

    conversation_id: str
    order_id: str | None = None
    participants: list[str] = field(default_factory=list)
    turns: list[Turn] = field(default_factory=list)
    scratch: dict[str, Any] = field(default_factory=dict)


class ConversationStore:
    """Conversation memory store backed by MongoDB or dry-run JSON.

    Provides load/append/set_state/recent operations for conversation state.
    """

    def __init__(self, db: Database) -> None:
        """Initialize the conversation store.

        Args
        ----
        db
            The database backend (MongoDB or dry-run).
        """
        self._collection = db.collection("conversations")

    def load(self, conversation_id: str) -> ConversationState:
        """Load a conversation state by ID.

        Args
        ----
        conversation_id
            The conversation ID to load.

        Returns
        -------
        ConversationState
            The loaded conversation state, or a new empty state if not found.
        """
        doc = self._collection.find_one({"conversation_id": conversation_id})
        if doc is None:
            return ConversationState(conversation_id=conversation_id)

        # Convert turns from dicts to Turn objects
        turns = [
            Turn(
                role=t.get("role", ""),
                content=t.get("content", ""),
                tool_name=t.get("tool_name"),
                ts=datetime.fromisoformat(t["ts"]) if t.get("ts") else None,
                agent_id=t.get("agent_id", ""),
            )
            for t in doc.get("turns", [])
        ]

        return ConversationState(
            conversation_id=doc["conversation_id"],
            order_id=doc.get("order_id"),
            participants=doc.get("participants", []),
            turns=turns,
            scratch=doc.get("scratch", {}),
        )

    def append(self, conversation_id: str, turn: Turn) -> None:
        """Append a turn to a conversation.

        Args
        ----
        conversation_id
            The conversation ID to append to.
        turn
            The turn to append.
        """
        turn_dict = {
            "role": turn.role,
            "content": turn.content,
            "tool_name": turn.tool_name,
            "ts": turn.ts.isoformat() if turn.ts else None,
            "agent_id": turn.agent_id,
        }

        # Check if conversation exists
        existing = self._collection.find_one({"conversation_id": conversation_id})

        if existing:
            # Use find_one_and_update for concurrency-safe append
            self._collection.find_one_and_update(
                {"conversation_id": conversation_id},
                {"$push": {"turns": turn_dict}},
            )
        else:
            # Create new conversation with the turn
            doc = {
                "conversation_id": conversation_id,
                "order_id": None,
                "participants": [],
                "turns": [turn_dict],
                "scratch": {},
            }
            self._collection.insert_one(doc)

    def set_state(self, conversation_id: str, **fields: Any) -> None:
        """Set specific fields on a conversation state.

        Args
        ----
        conversation_id
            The conversation ID to update.
        **fields
            Field names and values to set (e.g., ``order_id="order-123"``).
        """
        if not fields:
            return

        update = {"$set": fields}
        self._collection.find_one_and_update(
            {"conversation_id": conversation_id}, update
        )

    def recent(self, conversation_id: str, limit: int = 10) -> list[Turn]:
        """Get the most recent turns from a conversation.

        Args
        ----
        conversation_id
            The conversation ID to query.
        limit
            Maximum number of turns to return (default 10).

        Returns
        -------
        list[Turn]
            The most recent turns, up to the limit.
        """
        state = self.load(conversation_id)
        return state.turns[-limit:] if state.turns else []

    def save_state(self, state: ConversationState) -> None:
        """Save a complete conversation state.

        Args
        ----
        state
            The conversation state to save.
        """
        doc = {
            "conversation_id": state.conversation_id,
            "order_id": state.order_id,
            "participants": state.participants,
            "turns": [
                {
                    "role": t.role,
                    "content": t.content,
                    "tool_name": t.tool_name,
                    "ts": t.ts.isoformat() if t.ts else None,
                    "agent_id": t.agent_id,
                }
                for t in state.turns
            ],
            "scratch": state.scratch,
        }

        self._collection.replace_one(
            {"conversation_id": state.conversation_id}, doc, upsert=True
        )