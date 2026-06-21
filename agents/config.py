"""Agent configuration: which centers, donors, and hospital are running.

This module makes it clear which 3 centers and 3 donors are live. All agents
share the same repository bundle (dry-run or MongoDB) so state stays consistent.

Issue 007 adds Agentverse hosting readiness: each agent can be registered on
Agentverse via a Mailbox when ``LIFELINK_AGENTVERSE_MAILBOX=1`` (and an
``AGENTVERSE_API_KEY`` is present). No secrets are hardcoded — all hosting
config is env-var gated so the local-only demo remains the default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

# ---------------------------------------------------------------------------
# Agent identity config
# ---------------------------------------------------------------------------

# Hospital agents — multiple instances from one class (Issue 019).
HOSPITAL_AGENT_BASE_PORT = 8000
HOSPITAL_CONFIGS = [
    {
        "hospital_id": "hosp-1",
        "name": "UCSF Medical Center",
        "location": "San Francisco, CA",
        "port": 8000,
    },
    {
        "hospital_id": "hosp-2",
        "name": "Stanford Medical Center",
        "location": "Stanford, CA",
        "port": 8001,
    },
]

# Legacy single-hospital config for backward compatibility.
HOSPITAL_AGENT_NAME = "lifelink-hospital"
HOSPITAL_AGENT_PORT = 8000

ORCHESTRATOR_AGENT_NAME = "lifelink-orchestrator"
ORCHESTRATOR_AGENT_PORT = 8001

DISCOVERY_AGENT_NAME = "lifelink-discovery"
DISCOVERY_AGENT_PORT = 8002

PAYMENT_AGENT_NAME = "lifelink-payment"
PAYMENT_AGENT_PORT = 8003

CUSTODY_AGENT_NAME = "lifelink-custody"
CUSTODY_AGENT_PORT = 8004

# Courier (cold-chain logistics) agent — Issue 012.
COURIER_AGENT_NAME = "lifelink-courier"
COURIER_AGENT_PORT = 8005
# The courier's on-chain receiving address. Set FET_COURIER_ADDRESS in .env to
# the funded testnet address; empty by default so the simulated fallback runs.
COURIER_CONFIGS = [
    {"courier_id": "courier-1", "name": "ColdChain Courier One", "port": 8005},
]

# Center agents — 3 instances from one class.
CENTER_AGENT_BASE_PORT = 8010
CENTER_CONFIGS = [
    {"center_id": "center-1", "name": "Bay Area Blood Center", "port": 8010},
    {"center_id": "center-2", "name": "Golden Gate Blood Bank", "port": 8011},
    {"center_id": "center-3", "name": "Pacific Donor Center", "port": 8012},
]

# Donor personal agents — 3 instances from one class.
DONOR_AGENT_BASE_PORT = 8020
DONOR_CONFIGS = [
    {"donor_id": "donor-1", "center_id": "center-1", "port": 8020},
    {"donor_id": "donor-2", "center_id": "center-2", "port": 8021},
    {"donor_id": "donor-3", "center_id": "center-3", "port": 8022},
]

# Donor Personal Agent for self-service onboarding (Issue 015).
DONOR_PERSONAL_AGENT_NAME = "lifelink-donor-personal"
DONOR_PERSONAL_AGENT_PORT = 8030

# Side agents — donor outreach over the Chat Protocol (Slack + Calendar). These
# are first-class networked agents (seed-derived addresses, mailbox + manifest)
# that the Center messages with order facts; each writes its own message
# (agentically via ASI:One) and delivers via its own transport.
SLACK_AGENT_NAME = "lifelink-slack"
SLACK_AGENT_PORT = 8050
CALENDAR_AGENT_NAME = "lifelink-calendar"
CALENDAR_AGENT_PORT = 8051


# ---------------------------------------------------------------------------
# Agentverse hosting readiness (Issue 007) — env-var gated, no hardcoded keys
# ---------------------------------------------------------------------------


def _env_truthy(name: str) -> bool:
    return os.environ.get(name, "").strip() in {"1", "true", "True", "yes", "YES"}


def agent_seed(role: str) -> str:
    """Return the uAgents seed for a given agent ``role``.

    The seed deterministically derives the agent's identity/address, so it must
    be unique per operator (a shared seed collides on Agentverse). The prefix is
    read from ``LIFELINK_SEED_PREFIX`` (set a unique, private value in ``.env``);
    it defaults to ``"lifelink"`` for local/offline use. Keeping the same prefix
    across restarts keeps each agent's address stable.
    """
    prefix = os.environ.get("LIFELINK_SEED_PREFIX", "").strip() or "lifelink"
    return f"{prefix}-{role}-seed"


# ---------------------------------------------------------------------------
# Address book — derive each agent's Agentverse address from its seed (Issue:
# networked chat A2A). Because uAgents derives an Agent's address from its seed
# (``Identity.from_seed(seed, 0)``), every agent can resolve its peers' addresses
# WITHOUT a discovery service — purely from the shared seed prefix. An explicit
# ``LIFELINK_ADDR_<ROLE>`` env var overrides the derived value when set.
# ---------------------------------------------------------------------------

_ADDRESS_CACHE: dict[str, str] = {}


def agent_address(role: str) -> str:
    """Return the uAgents address for ``role``, derived from its seed.

    The role string MUST match the one passed to :func:`agent_seed` when the
    agent is created (e.g. ``"center-center-1"``, ``"donor-donor-1"``,
    ``"discovery"``, ``"hospital-hosp-1"``). Prefer the typed helpers below.
    """
    env_key = f"LIFELINK_ADDR_{role.upper().replace('-', '_')}"
    override = os.environ.get(env_key, "").strip()
    if override:
        return override
    if role in _ADDRESS_CACHE:
        return _ADDRESS_CACHE[role]
    from uagents.crypto import Identity  # lazy: uagents is an optional dep

    address = Identity.from_seed(agent_seed(role), 0).address
    _ADDRESS_CACHE[role] = address
    return address


def hospital_address(hospital_id: str) -> str:
    """Address of the Hospital Personal Agent for ``hospital_id``."""
    return agent_address(f"hospital-{hospital_id}")


def center_address(center_id: str) -> str:
    """Address of the Center Agent for ``center_id``."""
    return agent_address(f"center-{center_id}")


def donor_address(donor_id: str) -> str:
    """Address of the Donor Personal Agent for ``donor_id``."""
    return agent_address(f"donor-{donor_id}")


def discovery_address() -> str:
    """Address of the Discovery Agent."""
    return agent_address("discovery")


def slack_agent_address() -> str:
    """Address of the Slack donor-outreach agent (seed-derived, like discovery).

    Resolves from the shared seed (role ``"slack"``) so the Center can reach it
    without any env wiring. An explicit ``LIFELINK_ADDR_SLACK`` override (handled
    by :func:`agent_address`) still wins for a hosted/externally-registered agent.
    """
    return agent_address("slack")


def calendar_agent_address() -> str:
    """Address of the Calendar donor-invite agent (seed-derived, like discovery).

    Resolves from the shared seed (role ``"calendar"``). An explicit
    ``LIFELINK_ADDR_CALENDAR`` override (handled by :func:`agent_address`) still
    wins for a hosted/externally-registered agent.
    """
    return agent_address("calendar")


def agentverse_mailbox_enabled() -> bool:
    """True when agents should register an Agentverse Mailbox.

    Enabled when ``LIFELINK_AGENTVERSE_MAILBOX=1`` AND an
    ``AGENTVERSE_API_KEY`` is present. Without the key the uAgents mailbox
    client cannot acquire an access token, so we keep the agent local-only
    rather than failing at startup.
    """
    return _env_truthy("LIFELINK_AGENTVERSE_MAILBOX") and bool(
        os.environ.get("AGENTVERSE_API_KEY")
    )


def agentverse_publish_details() -> bool:
    """True when agent details + manifests should be published to Agentverse."""
    return _env_truthy("LIFELINK_AGENTVERSE_PUBLISH") or agentverse_mailbox_enabled()


def agentverse_hosted_agents() -> set[str]:
    """Return the set of agent ids that should be hosted on Agentverse.

    Controlled by ``LIFELINK_AGENTVERSE_HOSTED`` (comma-separated agent ids,
    e.g. ``"hospital,center-1,center-2,center-3"``). When the mailbox is
    enabled and this is unset, the Hospital + all Center + all Donor agents are
    hosted by default so the full conversational flow runs on Agentverse. The
    Orchestrator always stays local (state authority).

    When ``LIFELINK_SIDE_AGENTS=1``, the side agents (email, calendar, message)
    are also hosted on Agentverse.
    """
    raw = os.environ.get("LIFELINK_AGENTVERSE_HOSTED", "")
    if raw.strip():
        return {part.strip() for part in raw.split(",") if part.strip()}
    if agentverse_mailbox_enabled():
        hosted = {"hospital"}
        hosted.update(f"hospital-{h['hospital_id']}" for h in HOSPITAL_CONFIGS)
        hosted.update(c["center_id"] for c in CENTER_CONFIGS)
        # Host the Donor Personal Agents too (key matches create_donor_agent's
        # ``agentverse_agent_kwargs(f"donor-{donor_id}")`` lookup).
        hosted.update(f"donor-{d['donor_id']}" for d in DONOR_CONFIGS)
        # Add side agents when the flag is enabled (Issue 041)
        if _env_truthy("LIFELINK_SIDE_AGENTS"):
            hosted.update({"email", "calendar", "message"})
        return hosted
    return set()


def agentverse_agent_kwargs(agent_id: str) -> dict:
    """Build uAgents ``Agent(...)`` kwargs for Agentverse hosting of one agent.

    Returns a dict with ``mailbox`` and ``publish_agent_details`` set when this
    agent is in the hosted set, otherwise an empty dict (local-only). The
    Orchestrator is ALWAYS local (state authority) — it is never given a
    mailbox even if listed, so hosted/local architecture keeps state
    centralized per the PRD.
    """
    if agent_id == "orchestrator":
        return {}  # Orchestrator stays local and remains the state authority.
    hosted = agentverse_hosted_agents()
    if agent_id not in hosted:
        return {}
    if not agentverse_mailbox_enabled():
        return {}
    return {
        "mailbox": True,
        "publish_agent_details": agentverse_publish_details(),
    }


def side_agents_enabled() -> bool:
    """True when side agents (Email/Calendar/Message) should be used.

    Controlled by ``LIFELINK_SIDE_AGENTS`` flag. When enabled, side agents
    are hosted on Agentverse and can be called for notifications. When disabled,
    the existing in-process notifications path is used.
    """
    return _env_truthy("LIFELINK_SIDE_AGENTS")


def premade_agentverse_agent_address() -> str:
    """Return the address of a pre-made Agentverse agent (Issue 041).

    Read from ``LIFELINK_PREMADE_AGENTVERSE_AGENT_ADDRESS`` env var.
    When unset, returns an empty string (no pre-made agent integration).
    """
    return os.environ.get("LIFELINK_PREMADE_AGENTVERSE_AGENT_ADDRESS", "").strip()


def geo_distance_agent_address() -> str:
    """Address of the pre-made Agentverse geo/distance agent (fire-and-forget probe).

    Read from ``GEO_DISTANCE_AGENT_ADDRESS`` (falls back to the generic
    ``LIFELINK_PREMADE_AGENTVERSE_AGENT_ADDRESS``). Empty when unset, so the probe
    is simply skipped and the flow never depends on this agent being reachable.
    """
    addr = os.environ.get("GEO_DISTANCE_AGENT_ADDRESS", "").strip()
    if addr:
        return addr
    return os.environ.get("LIFELINK_PREMADE_AGENTVERSE_AGENT_ADDRESS", "").strip()


def stripe_embedded_enabled() -> bool:
    """True when the Hospital should use EMBEDDED Stripe checkout (inline card UI).

    Gated by ``LIFELINK_STRIPE_EMBEDDED=1``. When off (default), the Hospital uses
    the hosted Checkout URL + background poll exactly as before, so existing demos
    are unaffected. When on, it sends a ``RequestPayment`` carrying the embedded
    ``client_secret`` so a compatible UI (ASI:One/Agentverse) renders the card inline.
    """
    return _env_truthy("LIFELINK_STRIPE_EMBEDDED")


def personal_agent_address() -> str:
    """Address of the operator's personal ASI:One agent (e.g. "Dave").

    Read from ``PERSONAL_AGENT_ADDRESS``. When set, the Center also sends a
    natural-language donation invite here as a surrogate donor, so the outreach
    lands directly in the operator's FetchAI/ASI:One chat. Empty -> skipped, so
    the procurement flow never depends on it.
    """
    return os.environ.get("PERSONAL_AGENT_ADDRESS", "").strip()


@dataclass
class AgentTopology:
    """Snapshot of all running agent addresses for routing."""

    hospital_addresses: dict[str, str] = field(default_factory=dict)
    orchestrator_address: str = ""
    discovery_address: str = ""
    payment_address: str = ""
    custody_address: str = ""
    courier_address: str = ""
    donor_personal_address: str = ""
    center_addresses: dict[str, str] = field(default_factory=dict)
    donor_addresses: dict[str, str] = field(default_factory=dict)

    @property
    def hospital_address(self) -> str:
        """Backward-compatible: return the first hospital address (hosp-1)."""
        return self.hospital_addresses.get("hosp-1", "")


def build_topology() -> AgentTopology:
    """Build the agent address topology for local uAgents routing.

    uAgents addresses are derived from the agent name + port. In local mode
    all agents run on ``localhost``.
    """
    return AgentTopology(
        hospital_addresses={
            h["hospital_id"]: f"agent1qhospital-{h['hospital_id']}@http://127.0.0.1:{h['port']}"
            for h in HOSPITAL_CONFIGS
        },
        orchestrator_address=f"agent1q{ORCHESTRATOR_AGENT_NAME}@http://127.0.0.1:{ORCHESTRATOR_AGENT_PORT}",
        discovery_address=f"agent1q{DISCOVERY_AGENT_NAME}@http://127.0.0.1:{DISCOVERY_AGENT_PORT}",
        payment_address=f"agent1q{PAYMENT_AGENT_NAME}@http://127.0.0.1:{PAYMENT_AGENT_PORT}",
        custody_address=f"agent1q{CUSTODY_AGENT_NAME}@http://127.0.0.1:{CUSTODY_AGENT_PORT}",
        courier_address=f"agent1q{COURIER_AGENT_NAME}@http://127.0.0.1:{COURIER_AGENT_PORT}",
        donor_personal_address=f"agent1q{DONOR_PERSONAL_AGENT_NAME}@http://127.0.0.1:{DONOR_PERSONAL_AGENT_PORT}",
        center_addresses={
            c["center_id"]: f"agent1qcenter-{c['center_id']}@http://127.0.0.1:{c['port']}"
            for c in CENTER_CONFIGS
        },
        donor_addresses={
            d["donor_id"]: f"agent1qdonor-{d['donor_id']}@http://127.0.0.1:{d['port']}"
            for d in DONOR_CONFIGS
        },
    )
