"""Issue 018 — premade Agentverse marketplace agent enrichment (off critical path).

LifeLink calls out to a **premade agent from the Agentverse marketplace** to
enrich the cold-chain courier leg with supplementary information. The chosen
agent is a **weather agent**: given a courier pickup ``location``, it returns
current conditions plus a qualitative transport-delay risk. The enrichment is
surfaced in the ASI:One chat reply / dashboard as a clearly-labeled
supplementary line ("weather may delay transport") — it never alters the
allocation, custody, or payment flow.

Chosen premade agent + protocol (documented for hackathon credit)
------------------------------------------------------------------
* **Agent**: a weather agent hosted on the Agentverse Marketplace
  (https://docs.agentverse.ai/documentation/getting-started/agentverse-marketplace).
* **Protocol**: ``lifelink-weather-enrichment`` v0.1.0 — the
  ``WeatherEnrichmentRequest`` -> ``WeatherEnrichmentReport`` round-trip
  defined in :mod:`lifelink.agent_messages`.
* **Address**: the premade agent's Agentverse address is read from the
  ``LIFELINK_PREMADE_WEATHER_AGENT_ADDRESS`` env var. The operator picks a
  weather agent from the Marketplace, copies its address, and sets the env var.
  When unset, the enrichment is disabled and the main flow runs unchanged
  (offline-safe).

Two ways the round-trip runs
----------------------------
1. **Live (real marketplace agent)** — :func:`run_premade_enrichment_over_bus`
   spins a one-shot ``Bureau`` with a caller uAgent that sends a real
   ``WeatherEnrichmentRequest`` to the premade agent's address via ``ctx.send``
   and collects the ``WeatherEnrichmentReport`` reply. This is the genuine
   uAgent-to-uAgent message exchange required by the issue. The caller agent
   needs a mailbox (Agentverse hosting) to reach a hosted marketplace agent;
   that is the operator's live setup.
2. **Mocked responder (tests)** — the caller + a local responder uAgent
   implementing the same protocol run on one ``Bureau``; the caller sends via
   ``ctx.send`` to the responder's address. This is a real uAgent-to-uAgent
   round-trip over the local bus with the responder playing the premade agent's
   protocol (exactly the pattern used by ``agents/negotiation_protocol.py``).

Fail-safe + offline-safe
------------------------
* Timeouts and any error are swallowed — the main flow proceeds completely
  unchanged if the premade agent is unavailable (timeout, error, no network,
  no uagents). The enrichment is supplementary only.
* ``uagents`` is an OPTIONAL dependency, lazy-imported like the other agent
  modules. The core demo runs with no network and no ``uagents`` installed.
  ``dependencies = []`` in ``pyproject.toml`` stays empty.

If ``uagents`` is not installed, the bus runner raises ``ImportError`` — the
caller (Hospital Agent) catches that and treats the enrichment as unavailable.
"""

from __future__ import annotations

import os
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

try:
    from uagents import Agent, Bureau, Context, Protocol
    HAS_UAGENTS = True
except ImportError:  # pragma: no cover - exercised only without uagents
    HAS_UAGENTS = False
    Agent = None  # type: ignore[assignment,misc]
    Bureau = None  # type: ignore[assignment,misc]
    Context = None  # type: ignore[assignment,misc]
    Protocol = None  # type: ignore[assignment,misc]

from lifelink.agent_messages import WeatherEnrichmentReport, WeatherEnrichmentRequest

from .config import agent_seed

if TYPE_CHECKING:
    pass


# Name of the uAgents Protocol used for the weather enrichment round-trip.
PREMADE_WEATHER_PROTOCOL_NAME = "lifelink-weather-enrichment"
PREMADE_WEATHER_PROTOCOL_VERSION = "0.1.0"

# Default courier pickup location used for the enrichment when the operator
# does not override it. The seeded demo centers are Bay Area facilities, so a
# San Francisco pickup is the sensible default weather query.
DEFAULT_ENRICHMENT_LOCATION = "San Francisco, CA"

# Default round-trip timeout (seconds). Kept short so a slow/unavailable
# premade agent never visibly stalls the ASI:One reply.
DEFAULT_ENRICHMENT_TIMEOUT = 8.0


def _check_uagents() -> None:
    if not HAS_UAGENTS:
        raise ImportError(
            "uagents is not installed. Install with: pip install uagents\n"
            "Or leave the premade-agent enrichment disabled (the main flow "
            "runs unchanged without it)."
        )


# --------------------------------------------------------------------------- #
# Config + outcome
# --------------------------------------------------------------------------- #


@dataclass
class PremadeEnrichmentConfig:
    """Configuration for the premade Agentverse weather-agent call-out.

    Attributes
    ----------
    target_address
        The premade agent's uAgents/Agentverse address. When empty the
        enrichment is disabled (offline-safe default).
    location
        The courier pickup location to query (free text or ``"lat,lng"``).
    timeout
        Round-trip timeout in seconds. On timeout the enrichment is dropped and
        the main flow proceeds unchanged.
    agent_label
        Human-readable label for the source agent, shown in the chat reply so
        the enrichment is clearly attributed.
    """

    target_address: str = ""
    location: str = DEFAULT_ENRICHMENT_LOCATION
    timeout: float = DEFAULT_ENRICHMENT_TIMEOUT
    agent_label: str = "Agentverse weather agent"


@dataclass
class EnrichmentOutcome:
    """Result of a premade-agent enrichment call-out.

    ``report`` is ``None`` when the premade agent did not answer (timeout,
    error, or uagents unavailable). The caller treats ``None`` as "no
    enrichment" and omits the supplementary line — the main flow is unaffected.
    """

    report: WeatherEnrichmentReport | None = None
    narration: list[str] = field(default_factory=list)
    networked: bool = False
    fallback_reason: str | None = None


def premade_enrichment_config_from_env() -> PremadeEnrichmentConfig | None:
    """Build the enrichment config from env vars, or ``None`` when disabled.

    Enabled when ``LIFELINK_PREMADE_WEATHER_AGENT_ADDRESS`` is set to a non-empty
    value. The location, timeout, and label are overridable via
    ``LIFELINK_PREMADE_WEATHER_LOCATION``, ``LIFELINK_PREMADE_WEATHER_TIMEOUT``,
    and ``LIFELINK_PREMADE_WEATHER_LABEL``. Returns ``None`` when the address is
    unset so the demo stays offline by default and the main flow is unchanged.
    """
    address = os.environ.get("LIFELINK_PREMADE_WEATHER_AGENT_ADDRESS", "").strip()
    if not address:
        return None
    location = os.environ.get(
        "LIFELINK_PREMADE_WEATHER_LOCATION", DEFAULT_ENRICHMENT_LOCATION
    ).strip() or DEFAULT_ENRICHMENT_LOCATION
    timeout_raw = os.environ.get(
        "LIFELINK_PREMADE_WEATHER_TIMEOUT", str(DEFAULT_ENRICHMENT_TIMEOUT)
    ).strip()
    try:
        timeout = float(timeout_raw)
    except ValueError:
        timeout = DEFAULT_ENRICHMENT_TIMEOUT
    label = os.environ.get(
        "LIFELINK_PREMADE_WEATHER_LABEL", "Agentverse weather agent"
    ).strip() or "Agentverse weather agent"
    return PremadeEnrichmentConfig(
        target_address=address, location=location, timeout=timeout, agent_label=label,
    )


# --------------------------------------------------------------------------- #
# Responder-side protocol (used by the mocked responder in tests; also a
# reference implementation an operator could host locally as a stand-in)
# --------------------------------------------------------------------------- #


def build_weather_responder_protocol(
    report_factory: Callable[[WeatherEnrichmentRequest], WeatherEnrichmentReport],
    *,
    source_agent: str = "premade-weather-agent",
) -> Protocol:
    """Build the weather enrichment Protocol for a responder agent.

    The responder replies to every ``WeatherEnrichmentRequest`` with a
    ``WeatherEnrichmentReport`` produced by ``report_factory``. Tests pass a
    deterministic factory so the round-trip is verifiable; a real premade
    marketplace weather agent implements this same protocol natively.
    """
    _check_uagents()
    from .uagents_models import (
        WeatherEnrichmentRequestModel,
        weather_enrichment_report_to_model,
        weather_enrichment_request_from_model,
    )

    proto = Protocol(
        name=PREMADE_WEATHER_PROTOCOL_NAME,
        version=PREMADE_WEATHER_PROTOCOL_VERSION,
    )

    @proto.on_message(WeatherEnrichmentRequestModel)
    async def _on_request(
        ctx: Context, sender: str, msg: WeatherEnrichmentRequestModel
    ) -> None:
        req = weather_enrichment_request_from_model(msg)
        ctx.logger.info(
            f"Weather responder received request: location={req.location} "
            f"order={req.order_id}"
        )
        report = report_factory(req)
        if not report.source_agent:
            report.source_agent = source_agent
        if not report.order_id:
            report.order_id = req.order_id
        if not report.location:
            report.location = req.location
        await ctx.send(sender, weather_enrichment_report_to_model(report))

    return proto


def create_mock_weather_responder_agent(
    report_factory: Callable[[WeatherEnrichmentRequest], WeatherEnrichmentReport],
    *,
    source_agent: str = "premade-weather-agent",
    port: int = 0,
) -> Agent:
    """Create a local uAgent that mocks the premade weather agent's protocol.

    Used by the integration test: it runs on the same one-shot Bureau as the
    caller so the ``ctx.send`` round-trip is a genuine uAgent-to-uAgent message
    exchange over the local bus. The seed is derived from the global
    ``agent_seed`` helper so the address is deterministic per operator.
    """
    _check_uagents()
    agent = Agent(
        name="lifelink-premade-weather-responder",
        seed=agent_seed("lifelink-premade-weather-responder"),
        port=port,
    )
    proto = build_weather_responder_protocol(
        report_factory, source_agent=source_agent
    )
    agent.include(proto, publish_manifest=True)
    return agent


# --------------------------------------------------------------------------- #
# Caller-side bus runner (real ctx.send round-trip, fail-safe)
# --------------------------------------------------------------------------- #


def _free_port() -> int:
    """Pick an ephemeral free TCP port for the one-shot Bureau."""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def run_premade_enrichment_over_bus(
    request: WeatherEnrichmentRequest,
    *,
    target_address: str = "",
    responder_agent: Agent | None = None,
    timeout: float = DEFAULT_ENRICHMENT_TIMEOUT,
) -> EnrichmentOutcome:
    """Send a real ``WeatherEnrichmentRequest`` to a premade weather agent.

    Spins a one-shot ``Bureau`` with a caller uAgent that sends the request to
    ``target_address`` via ``ctx.send`` and collects the
    ``WeatherEnrichmentReport`` reply. Two modes:

    * ``responder_agent`` provided (tests) — the responder is included on the
      same Bureau and its address is used as the target. This is a real
      uAgent-to-uAgent round-trip over the local bus with the responder
      playing the premade agent's protocol.
    * ``responder_agent`` is ``None`` (live) — the caller sends to
      ``target_address`` (a hosted Agentverse marketplace agent). The caller
      agent needs a mailbox to reach a hosted agent; that is the operator's
      live setup.

    Fail-safe: on timeout or any failure the outcome carries ``report=None``
    and a ``fallback_reason``; the caller drops the enrichment and the main
    flow proceeds unchanged. ``uagents`` must be installed (otherwise
    ``ImportError`` — the Hospital Agent catches that).
    """
    _check_uagents()
    from .uagents_models import (
        WeatherEnrichmentReportModel,
        weather_enrichment_report_from_model,
        weather_enrichment_request_to_model,
    )

    narration: list[str] = [
        f"-> Weather enrichment request: location={request.location} "
        f"order={request.order_id}"
    ]

    # Resolve the target address. When a mocked responder is provided, include
    # it on the Bureau and target its address.
    bureau_agents: list[Agent] = []
    if responder_agent is not None:
        bureau_agents.append(responder_agent)
        target_address = responder_agent.address
        narration.append(f"-> Target: mocked responder {target_address}")
    elif not target_address:
        return EnrichmentOutcome(
            narration=narration + ["!! No target address — enrichment disabled."],
            networked=False,
            fallback_reason="no target address configured",
        )
    else:
        narration.append(f"-> Target: premade agent {target_address}")

    store: dict = {"report": None}
    store_lock = threading.Lock()
    state: dict = {"sent": False, "start": None}

    caller = Agent(
        name="lifelink-weather-enrichment-caller",
        seed=agent_seed("lifelink-weather-enrichment-caller"),
        port=0,
    )

    @caller.on_event("startup")
    async def _startup(ctx: Context) -> None:
        state["start"] = time.monotonic()
        ctx.logger.info(
            f"Caller sending weather request to {target_address} "
            f"(location={request.location})"
        )
        await ctx.send(target_address, weather_enrichment_request_to_model(request))
        state["sent"] = True

    @caller.on_message(WeatherEnrichmentReportModel)
    async def _on_report(
        ctx: Context, sender: str, msg: WeatherEnrichmentReportModel
    ) -> None:
        report = weather_enrichment_report_from_model(msg)
        ctx.logger.info(
            f"<- Weather report from {sender}: {report.conditions} "
            f"delay_risk={report.delay_risk}"
        )
        with store_lock:
            store["report"] = report

    # Run the Bureau in a daemon thread on an ephemeral port with a fresh
    # asyncio event loop so back-to-back calls don't reuse a closed loop.
    import asyncio

    port = _free_port()
    fresh_loop = asyncio.new_event_loop()
    bureau = Bureau(
        agents=bureau_agents + [caller],
        port=port,
        loop=fresh_loop,
    )
    thread = threading.Thread(target=bureau.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with store_lock:
            if store["report"] is not None:
                report: WeatherEnrichmentReport = store["report"]
                narration.append(
                    f"<- Weather report: {report.conditions}, "
                    f"{report.temperature_c}°C, wind {report.wind_kph} kph, "
                    f"delay_risk={report.delay_risk}"
                )
                return EnrichmentOutcome(
                    report=report, narration=narration, networked=True,
                )
        time.sleep(0.05)

    # Timed out — fail safe.
    narration.append(
        f"!! Weather enrichment timed out after {timeout}s — dropping enrichment."
    )
    return EnrichmentOutcome(
        narration=narration,
        networked=False,
        fallback_reason=f"weather enrichment timed out after {timeout}s",
    )


# --------------------------------------------------------------------------- #
# Presentation helper (used by the Hospital Agent chat reply builder)
# --------------------------------------------------------------------------- #


def render_enrichment_line(
    outcome: EnrichmentOutcome, config: PremadeEnrichmentConfig
) -> str:
    """Render the enrichment as a single, clearly-labeled ASI:One chat line.

    The line is prefixed with ``Supplementary`` and names the source agent
    (address + protocol) so judges can see the enrichment came from a premade
    Agentverse marketplace agent. It never asserts anything about the main
    flow — it is informational only.
    """
    report = outcome.report
    if report is None:
        return ""
    parts = [
        f"Supplementary ({config.agent_label}, "
        f"protocol {PREMADE_WEATHER_PROTOCOL_NAME} v{PREMADE_WEATHER_PROTOCOL_VERSION}):",
        f"{report.location} — {report.conditions}, "
        f"{report.temperature_c}°C, wind {report.wind_kph} kph, "
        f"precipitation {report.precipitation_mm} mm.",
        f"Courier transport delay risk: {report.delay_risk}.",
    ]
    if report.source_agent:
        parts.append(f"Source agent: {report.source_agent}.")
    return " ".join(parts)
