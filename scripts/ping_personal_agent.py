"""One-shot tester: message the operator's personal ASI:One agent (e.g. "Dave").

Sends a single natural-language Chat-Protocol message to a target agent address
through an Agentverse mailbox, then prints the acknowledgement and any reply.
Use it to confirm that the personal-agent surrogate-donor wiring can actually
reach your agent before relying on it in the live demo.

Prereqs (in ``.env``):
    LIFELINK_AGENTVERSE_MAILBOX=1
    AGENTVERSE_API_KEY=...            (so the sender can route OUT to Agentverse)

Usage::

    # address from the PERSONAL_AGENT_ADDRESS env var:
    python scripts/ping_personal_agent.py

    # or pass it explicitly (the long agent1q... string, NOT the @handle):
    python scripts/ping_personal_agent.py --address agent1q...

    # custom message:
    python scripts/ping_personal_agent.py --address agent1q... --text "Test from LifeLink"

Leave it running for a few seconds; press Ctrl+C once you see the ACK / reply.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone
from uuid import uuid4


def main() -> None:
    parser = argparse.ArgumentParser(description="Ping a personal ASI:One agent over the Chat Protocol.")
    parser.add_argument(
        "--address",
        default="",
        help="Target agent address (agent1q...). Defaults to PERSONAL_AGENT_ADDRESS.",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8123,
        help="Local port for the sender agent's server (must be free). Default 8123.",
    )
    parser.add_argument(
        "--text",
        default=(
            "Hi Dave! This is the LifeLink Blood Center. We need 1 unit of A- to "
            "replenish stock for a hospital order. As our matched donor, can you come "
            "donate before the deadline? Reply YES to book your slot."
        ),
        help="Message text to send.",
    )
    args = parser.parse_args()

    try:
        from lifelink.runtime import load_env

        load_env()
    except Exception:  # noqa: BLE001 - .env is optional
        pass

    target = (args.address or os.environ.get("PERSONAL_AGENT_ADDRESS", "")).strip()
    if not target:
        print("ERROR: no target address. Pass --address agent1q... or set PERSONAL_AGENT_ADDRESS.")
        sys.exit(1)
    if target.startswith("@") or not target.startswith("agent1q"):
        print(
            f"ERROR: {target!r} looks like a handle, not an agent address.\n"
            "Open the agent's Agentverse page and copy the full address (starts with 'agent1q')."
        )
        sys.exit(1)

    if not os.environ.get("AGENTVERSE_API_KEY"):
        print(
            "WARNING: AGENTVERSE_API_KEY is not set. A local sender cannot route to a remote\n"
            "Agentverse agent. Set AGENTVERSE_API_KEY (and LIFELINK_AGENTVERSE_MAILBOX=1) in .env."
        )

    from uagents import Agent, Context, Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement,
        ChatMessage,
        TextContent,
        chat_protocol_spec,
    )

    sender = Agent(
        name="lifelink-personal-pinger",
        seed="lifelink-personal-pinger-seed",
        port=args.port,
        mailbox=True,
    )
    proto = Protocol(spec=chat_protocol_spec, name="lifelink-personal-pinger-chat")

    @sender.on_event("startup")
    async def _startup(ctx: Context) -> None:
        ctx.logger.info(f"Pinger address: {sender.address}")
        ctx.logger.info(f"Sending to {target}: {args.text!r}")
        status = await ctx.send(
            target,
            ChatMessage(
                timestamp=datetime.now(timezone.utc),
                msg_id=uuid4(),
                content=[TextContent(type="text", text=args.text)],
            ),
        )
        # ``status`` is a MsgStatus: DELIVERED / SENT means it left for Dave;
        # FAILED means the address could not be resolved/reached.
        print("\n" + "=" * 72)
        print(f"SEND STATUS -> {getattr(status, 'status', status)}")
        if getattr(status, "detail", ""):
            print(f"detail: {status.detail}")
        print("=" * 72 + "\n")
        ctx.logger.info("Waiting for ACK / reply... (Ctrl+C to exit)")

    @proto.on_message(ChatMessage)
    async def _reply(ctx: Context, sender_addr: str, msg: ChatMessage) -> None:
        reply = "".join(item.text for item in msg.content if isinstance(item, TextContent))
        print("\n" + "=" * 72)
        print(f"REPLY from {sender_addr}:")
        print(reply)
        print("=" * 72 + "\n")

    @proto.on_message(ChatAcknowledgement)
    async def _ack(ctx: Context, sender_addr: str, msg: ChatAcknowledgement) -> None:
        print(f"[ACK] delivered — {sender_addr} acknowledged msg {msg.acknowledged_msg_id}")

    sender.include(proto)
    sender.run()


if __name__ == "__main__":
    main()
