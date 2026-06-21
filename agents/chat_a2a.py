"""Shared Chat-Protocol agent-to-agent (A2A) envelope helpers.

Every LifeLink agent (Hospital, Discovery, Center, Donor) talks to every other
agent over the **official Fetch.ai Chat Protocol** so each hop is visible and
chattable in Agentverse / ASI:One. Agent-to-agent messages are natural language
PLUS an optional small embedded JSON block (a fenced ```lifelink-json``` code
block) so the receiving agent can parse the structured intent reliably while a
human reading the Agentverse chat still sees plain language.

The embedded JSON is gated behind ``LIFELINK_CHAT_DEBUG_JSON`` (default on) so it
can be toggled OFF later to show pure natural-language chats. ``decode_chat``
still tolerantly recovers a bare ``{...}`` object if one is present, so the
receiving side degrades gracefully.

This module only contains the thin text<->envelope codec. If ``uagents`` /
``uagents_core`` is not installed, importing the symbols that need them raises a
clear ImportError (the direct-mode demo does not import this module).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

try:
    from uagents_core.contrib.protocols.chat import (
        ChatMessage,
        EndSessionContent,
        TextContent,
    )
    HAS_CHAT_PROTOCOL = True
except ImportError:  # pragma: no cover - exercised only without uagents
    HAS_CHAT_PROTOCOL = False
    ChatMessage = None  # type: ignore[assignment,misc]
    EndSessionContent = None  # type: ignore[assignment,misc]
    TextContent = None  # type: ignore[assignment,misc]

# Fenced code-block language tag used to carry the machine-readable payload.
_JSON_FENCE = "lifelink-json"
_FENCE_RE = re.compile(r"```lifelink-json\s*\n(.*?)\n```", re.DOTALL)


def chat_debug_json_enabled() -> bool:
    """True when A2A chat messages should embed a machine-readable JSON block."""
    return os.environ.get("LIFELINK_CHAT_DEBUG_JSON", "1").strip() in {
        "1",
        "true",
        "True",
        "yes",
        "YES",
    }


def _check() -> None:
    if not HAS_CHAT_PROTOCOL:
        raise ImportError(
            "uagents / uagents_core is not installed. Install with: pip install uagents"
        )


def encode_chat(
    text: str,
    payload: dict[str, Any] | None = None,
    *,
    end_session: bool = False,
    for_human: bool = False,
) -> ChatMessage:
    """Build a ChatMessage carrying ``text`` and an optional embedded payload.

    When ``payload`` is provided and ``LIFELINK_CHAT_DEBUG_JSON`` is enabled, the
    payload is appended as a fenced ``lifelink-json`` block so the receiver can
    parse it deterministically. ``end_session`` appends an EndSessionContent
    marker (used for the final reply back to a human/ASI:One turn).

    Set ``for_human=True`` for replies shown to a clinician in ASI:One: the
    machine payload is then NOT embedded (no JSON noise in the chat). Agent-to-
    agent messages leave it ``False`` so the receiver still gets the payload.
    """
    _check()
    body = text
    if payload is not None and not for_human and chat_debug_json_enabled():
        body = f"{text}\n\n```{_JSON_FENCE}\n{json.dumps(payload)}\n```"
    content: list = [TextContent(type="text", text=body)]
    if end_session:
        content.append(EndSessionContent(type="end-session"))
    return ChatMessage(timestamp=datetime.now(timezone.utc), msg_id=uuid4(), content=content)


def extract_text(msg: ChatMessage) -> str:
    """Concatenate all TextContent chunks from an inbound ChatMessage."""
    _check()
    out = ""
    for item in msg.content:
        if isinstance(item, TextContent):
            out += item.text
    return out


def decode_chat(msg: ChatMessage) -> tuple[str, dict[str, Any] | None]:
    """Return ``(human_text, payload)`` from an inbound ChatMessage.

    Strips the fenced ``lifelink-json`` block from the human-readable text and
    parses it as the payload. Falls back to a tolerant bare ``{...}`` scan when
    the fence is absent (e.g. when embedded JSON was disabled upstream).
    """
    raw = extract_text(msg)
    payload: dict[str, Any] | None = None
    human = raw

    match = _FENCE_RE.search(raw)
    if match:
        try:
            parsed = json.loads(match.group(1))
            payload = parsed if isinstance(parsed, dict) else None
        except (ValueError, TypeError):
            payload = None
        human = (raw[: match.start()] + raw[match.end() :]).strip()

    if payload is None:
        bare = re.search(r"\{.*\}", raw, re.DOTALL)
        if bare:
            try:
                parsed = json.loads(bare.group(0))
                payload = parsed if isinstance(parsed, dict) else None
            except (ValueError, TypeError):
                payload = None

    return human, payload
