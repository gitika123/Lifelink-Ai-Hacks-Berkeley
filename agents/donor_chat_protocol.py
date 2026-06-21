"""ASI:One Chat Protocol wiring for the Donor Personal Agent (Issue 015).

This module attaches the official uAgents Chat Protocol
(``uagents_core.contrib.protocols.chat``) to the Donor Personal Agent so it
can receive natural-language messages from ASI:One and reply with concise
status text.

The chat handler logic itself lives in ``DonorOnboardingAgent.handle_chat_text``
so it is unit-testable without uAgents. This module only contains the thin
envelope decoder/encoder required by the Chat Protocol.

If ``uagents`` / ``uagents_core`` is not installed, ``build_donor_chat_protocol``
raises ``ImportError`` with a clear message — the direct-mode demo does not
import this module.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

try:
    from uagents import Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement,
        ChatMessage,
        EndSessionContent,
        TextContent,
        chat_protocol_spec,
    )
    HAS_CHAT_PROTOCOL = True
except ImportError:
    HAS_CHAT_PROTOCOL = False
    Protocol = None  # type: ignore[assignment,misc]
    ChatAcknowledgement = None  # type: ignore[assignment,misc]
    ChatMessage = None  # type: ignore[assignment,misc]
    EndSessionContent = None  # type: ignore[assignment,misc]
    TextContent = None  # type: ignore[assignment,misc]
    chat_protocol_spec = None  # type: ignore[assignment,misc]

from .donor_onboarding_agent import DonorOnboardingAgent


def _check_chat_protocol() -> None:
    if not HAS_CHAT_PROTOCOL:
        raise ImportError(
            "uagents / uagents_core is not installed. Install with: "
            "pip install uagents\n"
            "Or run the demo in direct mode: python scripts/run_agent_demo.py --direct"
        )


def create_text_chat(text: str, end_session: bool = True) -> ChatMessage:
    """Build a ChatMessage reply containing a single text content block.

    When ``end_session`` is True (default) an ``EndSessionContent`` marker is
    appended so ASI:One knows the turn is complete and no prior history is
    being retained.
    """
    _check_chat_protocol()
    content: list = [TextContent(type="text", text=text)]
    if end_session:
        content.append(EndSessionContent(type="end-session"))
    return ChatMessage(
        timestamp=datetime.utcnow(),
        msg_id=uuid4(),
        content=content,
    )


def build_donor_chat_protocol(
    donor_agent: DonorOnboardingAgent,
    reference_time: datetime | None = None,
    before_request=None,
):
    """Build the uAgents Chat Protocol wired to the Donor Personal Agent.

    Returns a ``Protocol(spec=chat_protocol_spec)`` with handlers for
    ``ChatMessage`` and ``ChatAcknowledgement``. The Donor Agent includes
    this protocol via ``agent.include(chat_proto, publish_manifest=True)`` so
    ASI:One can discover and message it.

    ``reference_time`` is the business-logic ``now`` passed to the onboarding
    flow. It MUST match the timezone convention of the seeded data (tz-aware
    UTC); the live agent passes the fixed ``DEMO_NOW`` so the seeded demo
    scenarios stay deterministic. When omitted it falls back to the current
    tz-aware UTC time.

    ``before_request`` is an optional zero-arg callable invoked just before each
    request is processed. The hook is retained for optional pre-request
    instrumentation only.
    """
    _check_chat_protocol()
    chat_proto = Protocol(spec=chat_protocol_spec)

    @chat_proto.on_message(ChatMessage)
    async def handle_message(ctx, sender: str, msg: ChatMessage) -> None:  # type: ignore[valid-type]
        # Acknowledge receipt immediately so ASI:One sees the request was received.
        await ctx.send(
            sender,
            ChatAcknowledgement(
                timestamp=datetime.utcnow(), acknowledged_msg_id=msg.msg_id,
            ),
        )

        # Collect text content chunks from the inbound ChatMessage.
        text = ""
        for item in msg.content:
            if isinstance(item, TextContent):
                text += item.text

        ctx.logger.info(f"[DonorOnboardingAgent] ASI:One chat received from {sender}: {text!r}")

        # Run the testable chat handler core.
        try:
            if before_request is not None:
                before_request()
            now = reference_time if reference_time is not None else datetime.now(timezone.utc)
            # Use the ChatMessage id as the session key so multi-turn intake works
            # within a single ASI:One conversation.
            session_id = f"chat:{msg.msg_id}"
            reply_text = donor_agent.handle_chat_text(text, now, session_id=session_id)
        except Exception as err:  # pragma: no cover - defensive boundary
            ctx.logger.exception(f"[DonorOnboardingAgent] chat handler error: {err}")
            reply_text = (
                "LifeLink hit an internal error processing that request. "
                "Please retry, or contact support."
            )

        # Reply with the status text and end the session.
        await ctx.send(sender, create_text_chat(reply_text, end_session=True))

    @chat_proto.on_message(ChatAcknowledgement)
    async def handle_ack(ctx, sender: str, msg: ChatAcknowledgement) -> None:  # type: ignore[valid-type]
        # Acknowledgements are read receipts — no action needed for the demo.
        ctx.logger.info(f"[DonorOnboardingAgent] chat ack from {sender}: {msg.acknowledged_msg_id}")

    return chat_proto