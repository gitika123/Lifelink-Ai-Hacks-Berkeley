"""Factories for the networked, chat-protocol agents + a local Bureau runner.

Each agent is a real uAgent whose seed (and therefore address) matches the
seed-derived address book in :mod:`agents.config`, so every agent can resolve
its peers. Two ways to run them:

* **Local Bureau** (``build_networked_bureau``) — all agents in one process with
  an extra "initiator" agent that plays the ASI:One human: it sends the opening
  request to the Hospital and prints every reply. This proves the full
  Hospital -> Discovery -> Center -> Donor chat flow with NO Agentverse.
* **Agentverse mailbox** (``create_networked_*`` with ``LIFELINK_AGENTVERSE_MAILBOX=1``)
  — start each agent in its own process; messages route over Agentverse.
"""

from __future__ import annotations

from datetime import datetime

from uagents import Agent

from .chat_a2a import decode_chat, encode_chat
from .config import (
    CALENDAR_AGENT_PORT,
    CENTER_CONFIGS,
    DISCOVERY_AGENT_PORT,
    DONOR_CONFIGS,
    HOSPITAL_AGENT_PORT,
    SLACK_AGENT_PORT,
    agent_seed,
    agentverse_mailbox_enabled,
    agentverse_publish_details,
    hospital_address,
)
from .networked_chat import (
    build_center_networked_chat,
    build_discovery_networked_chat,
    build_donor_networked_chat,
    build_hospital_networked_chat,
    build_hospital_payment_proto,
)

INITIATOR_PORT = 8040


def _build_agent(
    agent_id: str, role: str, port: int, proto, local: bool = False, extra_protos=None
) -> Agent:
    """Construct a uAgent for ``role`` and attach its protocol(s).

    Uses the seed-derived identity (so the address matches the address book).
    ``local=True`` builds a Bureau member (no own port/endpoint/mailbox — the
    Bureau owns transport). Otherwise the agent uses a Mailbox (Agentverse) when
    enabled, or a local port+endpoint, mirroring the existing agent factories.
    ``extra_protos`` are additional protocols to include (e.g. the payment
    protocol on the hospital).
    """
    kwargs: dict = {"name": f"lifelink-{role}", "seed": agent_seed(role)}
    av_kwargs: dict = {}
    if not local:
        # Each agent binds its own local ASGI port; when the Agentverse mailbox
        # is enabled it ALSO connects to the Agentverse relay (so peers reach it
        # by address) and publishes its details + chat manifest for ASI:One.
        kwargs["port"] = port
        if agentverse_mailbox_enabled():
            av_kwargs = {"mailbox": True, "publish_agent_details": agentverse_publish_details()}
        else:
            kwargs["endpoint"] = f"http://127.0.0.1:{port}/submit"
    agent = Agent(**kwargs, **av_kwargs)
    agent.include(proto, publish_manifest=True)
    for extra in extra_protos or []:
        agent.include(extra, publish_manifest=True)
    return agent


def create_networked_hospital(repos, hospital_id: str = "hosp-1", local: bool = False) -> Agent:
    proto = build_hospital_networked_chat(repos, hospital_id)
    payment_proto = build_hospital_payment_proto(repos)
    return _build_agent(
        "hospital", f"hospital-{hospital_id}", HOSPITAL_AGENT_PORT, proto, local,
        extra_protos=[payment_proto],
    )


def create_networked_discovery(repos, local: bool = False) -> Agent:
    proto = build_discovery_networked_chat(repos)
    return _build_agent("discovery", "discovery", DISCOVERY_AGENT_PORT, proto, local)


def create_networked_center(repos, center_id: str, port: int, local: bool = False) -> Agent:
    proto = build_center_networked_chat(repos, center_id)
    return _build_agent(center_id, f"center-{center_id}", port, proto, local)


def create_networked_donor(repos, donor_id: str, port: int, local: bool = False) -> Agent:
    proto = build_donor_networked_chat(repos, donor_id)
    return _build_agent(donor_id, f"donor-{donor_id}", port, proto, local)


def create_networked_slack(local: bool = False) -> Agent:
    """Slack donor-outreach side agent as a seed-derived networked uAgent.

    Reuses the standalone module's Chat Protocol so the SAME code runs whether
    hosted on Agentverse or mailbox-registered here. Stateless (no ``repos``);
    its Slack transport is read from the environment at message time.
    """
    from .slack_agent import build_chat_proto

    return _build_agent("slack", "slack", SLACK_AGENT_PORT, build_chat_proto(), local)


def create_networked_calendar(local: bool = False) -> Agent:
    """Calendar donor-invite side agent as a seed-derived networked uAgent.

    Reuses the standalone module's Chat Protocol. Stateless (no ``repos``); its
    Google Calendar credentials are read from the environment at message time.
    """
    from .calendar_invite_agent import build_chat_proto

    return _build_agent("calendar", "calendar", CALENDAR_AGENT_PORT, build_chat_proto(), local)


def create_networked_initiator(
    request_text: str, hospital_id: str = "hosp-1", local: bool = False
) -> Agent:
    """A stand-in for the ASI:One human: sends the opening request and prints replies."""
    from uagents import Context, Protocol
    from uagents_core.contrib.protocols.chat import (
        ChatAcknowledgement,
        ChatMessage,
        chat_protocol_spec,
    )

    init_kwargs: dict = {"name": "lifelink-initiator", "seed": agent_seed("initiator")}
    if not local:
        init_kwargs["port"] = INITIATOR_PORT
        init_kwargs["endpoint"] = f"http://127.0.0.1:{INITIATOR_PORT}/submit"
    agent = Agent(**init_kwargs)
    proto = Protocol(spec=chat_protocol_spec, name="lifelink-initiator-chat")

    @agent.on_event("startup")
    async def _kickoff(ctx: Context) -> None:
        ctx.logger.info(f"[initiator] sending request to hospital: {request_text!r}")
        await ctx.send(hospital_address(hospital_id), encode_chat(request_text))

    @proto.on_message(ChatMessage)
    async def _on_reply(ctx: Context, sender: str, msg: ChatMessage) -> None:
        await ctx.send(
            sender,
            ChatAcknowledgement(timestamp=datetime.utcnow(), acknowledged_msg_id=msg.msg_id),
        )
        text, _ = decode_chat(msg)
        ctx.logger.info(f"[initiator] reply from hospital: {text}")

    @proto.on_message(ChatAcknowledgement)
    async def _on_ack(ctx: Context, sender: str, msg: ChatAcknowledgement) -> None:
        pass

    agent.include(proto)
    return agent


def build_all_networked_agents(repos, local: bool = False) -> list[Agent]:
    """Build the hospital, discovery, all centers, and all donors as uAgents."""
    agents = [
        create_networked_hospital(repos, local=local),
        create_networked_discovery(repos, local=local),
    ]
    agents += [
        create_networked_center(repos, c["center_id"], c["port"], local=local)
        for c in CENTER_CONFIGS
    ]
    agents += [
        create_networked_donor(repos, d["donor_id"], d["port"], local=local)
        for d in DONOR_CONFIGS
    ]
    # Side agents (donor outreach) — first-class networked members so the Center
    # can reach them by seed-derived address with no env wiring.
    agents += [
        create_networked_slack(local=local),
        create_networked_calendar(local=local),
    ]
    return agents


def build_networked_bureau(repos, request_text: str, hospital_id: str = "hosp-1"):
    """Build a local Bureau with all agents + an initiator that drives the flow.

    Bureau members are built ``local=True`` so they share the Bureau's transport
    (no per-agent port binding, no Agentverse mailbox) and resolve each other
    in-process by their seed-derived addresses.
    """
    from uagents import Bureau

    bureau = Bureau(
        port=HOSPITAL_AGENT_PORT, endpoint=f"http://127.0.0.1:{HOSPITAL_AGENT_PORT}/submit"
    )
    for agent in build_all_networked_agents(repos, local=True):
        bureau.add(agent)
    bureau.add(create_networked_initiator(request_text, hospital_id, local=True))
    return bureau
