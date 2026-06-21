"""Courier (cold-chain logistics) Agent — Issue 012.

A genuine uAgent that quotes and confirms transport jobs for allocated blood
units, and is paid in testnet FET for the logistics service. This is a B2B
logistics payment — NOT a donor payment. Blood donation stays free and
voluntary; FET only pays the cold-chain courier.

The agent exposes two message handlers:

* :meth:`handle_quote_request` — rule-based quote: ``base_fee + units *
  per_unit_fee`` FET, with a fixed ETA. Returns a quote id the caller echoes
  back on confirm.
* :meth:`handle_confirm` — marks the quoted job confirmed and returns a
  receipt id. The actual FET transfer is initiated by the Hospital/
  Orchestrator via the :mod:`fet_ledger` adapter (the courier is the
  recipient); the courier does not move its own funds.

In uAgents mode this runs as a standalone agent. In direct mode the
Orchestrator calls the same methods directly. Both modes use the same message
schemas from :mod:`lifelink.agent_messages`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lifelink.adapters.geo_maps_client import (
    GeoClient,
    GeoResult,
    center_coordinates,
    get_geo_client,
    hospital_coordinates,
)
from lifelink.agent_messages import (
    TransportConfirmedMessage,
    TransportConfirmMessage,
    TransportQuoteRequestMessage,
    TransportQuoteResponseMessage,
)
from lifelink.domain.constants import (
    COURIER_BASE_FEE_FET,
    COURIER_DEFAULT_ETA_MINUTES,
    COURIER_PER_UNIT_FEE_FET,
)
from lifelink.domain.payments import courier_transport_fee

from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.fet_ledger import FetLedger
    from lifelink.persistence.repositories import LifeLinkRepositories


@dataclass
class CourierQuote:
    """Internal record of a quote issued by the courier agent."""

    quote_id: str
    order_id: str
    units: int
    amount_fet: float
    eta_minutes: int
    confirmed: bool = False
    receipt_id: str | None = None
    # Issue 017 — provenance of the ETA so the chat/orchestrator can narrate
    # whether it came from the Geo/Maps MCP, the seeded fallback, or the
    # courier's static default.
    eta_source: str = "static"  # "mcp" | "seeded" | "static"
    eta_distance_km: float = 0.0


class CourierAgent:
    """Cold-chain Courier Agent — quotes and confirms transport jobs.

    Parameters
    ----------
    courier_id
        Stable id (e.g. ``"courier-1"``). Used as the recipient reference in
        receipts and chat output.
    fet_address
        The courier's on-chain receiving address. The Hospital sends the FET
        logistics fee here. May be empty in simulated mode.
    base_fee_fet / per_unit_fee_fet
        Rule-based pricing. Defaults come from :mod:`lifelink.domain.constants`.
    eta_minutes
        Fixed ETA the courier quotes for a cold-chain transport. Used as the
        fallback when the Geo/Maps MCP client cannot compute a live ETA (no
        coordinates, no ``mcp`` SDK, or the MCP server spawn fails).
    ledger
        Optional :class:`FetLedger` reference. The courier does NOT initiate the
        transfer (the Hospital pays the courier), but it can expose its balance
        for diagnostics. When ``None`` the courier is quote/confirm only.
    repos
        Optional :class:`LifeLinkRepositories` reference. When supplied along
        with ``geo_client``, the courier looks up the pickup center / delivery
        hospital coordinates and computes a live ETA via the Geo/Maps MCP
        (Issue 017). When ``None`` the courier uses the static ``eta_minutes``.
    geo_client
        Optional :class:`GeoClient` (Issue 017). Defaults to
        :func:`get_geo_client` when ``repos`` is supplied — a
        :class:`McpGeoClient` (real MCP server over stdio) when the ``mcp`` SDK
        is installed, otherwise a :class:`SeededGeoClient` (offline fallback).
    """

    def __init__(
        self,
        courier_id: str,
        fet_address: str = "",
        base_fee_fet: float = COURIER_BASE_FEE_FET,
        per_unit_fee_fet: float = COURIER_PER_UNIT_FEE_FET,
        eta_minutes: int = COURIER_DEFAULT_ETA_MINUTES,
        ledger: FetLedger | None = None,
        repos: LifeLinkRepositories | None = None,
        geo_client: GeoClient | None = None,
    ) -> None:
        self.courier_id = courier_id
        self.fet_address = fet_address
        self._base_fee_fet = base_fee_fet
        self._per_unit_fee_fet = per_unit_fee_fet
        self._eta_minutes = eta_minutes
        self._ledger = ledger
        self._repos = repos
        # Only construct the geo client when we have repos to look up
        # coordinates from. When repos is None the courier is quote/confirm
        # only with the static ETA — preserves the pre-017 contract.
        self._geo_client = geo_client if geo_client is not None else (
            get_geo_client() if repos is not None else None
        )
        self._quotes: dict[str, CourierQuote] = {}

    @property
    def name(self) -> str:
        return f"CourierAgent({self.courier_id})"

    @property
    def quotes(self) -> dict[str, CourierQuote]:
        """Issued quotes keyed by quote id (test/diagnostics access)."""
        return self._quotes

    def handle_quote_request(
        self, msg: TransportQuoteRequestMessage
    ) -> TransportQuoteResponseMessage:
        """Quote a cold-chain transport job for ``msg.units`` allocated units.

        Rule-based: ``base_fee_fet + units * per_unit_fee_fet``. A zero-unit
        request is declined (no transport needed). Negative units are treated as
        zero and declined.

        Issue 017: when ``repos`` + ``geo_client`` are wired and the pickup
        center / delivery hospital both carry coordinates, the ETA is computed
        via the Geo/Maps MCP client (real MCP server over stdio when the ``mcp``
        SDK is installed, seeded offline fallback otherwise). The MCP call is
        narrated via ``agent_log`` so the ASI:One transcript shows whether the
        ETA came from the MCP, the seeded fallback, or the courier's static
        default. When coordinates or the client are unavailable, the static
        ``eta_minutes`` fallback is used — the pre-017 contract is preserved.
        """
        units = max(msg.units, 0)
        agent_log(self.name, f"Quote request: {units}u order={msg.order_id} "
                f"pickup={msg.pickup_center_id} -> {msg.delivery_hospital_id}")

        if units <= 0:
            agent_log(self.name, "Declining quote: no units to transport.")
            return TransportQuoteResponseMessage(
                order_id=msg.order_id,
                courier_id=self.courier_id,
                accepted=False,
                reasons=["no_units_to_transport"],
            )

        amount = courier_transport_fee(
            units=units,
            base_fee_fet=self._base_fee_fet,
            per_unit_fee_fet=self._per_unit_fee_fet,
        )
        quote_id = f"q-{uuid.uuid4().hex[:10]}"

        eta_minutes, eta_source, eta_distance_km = self._compute_eta(msg)
        self._quotes[quote_id] = CourierQuote(
            quote_id=quote_id,
            order_id=msg.order_id,
            units=units,
            amount_fet=amount,
            eta_minutes=eta_minutes,
            eta_source=eta_source,
            eta_distance_km=eta_distance_km,
        )
        agent_log(self.name, f"Quote {quote_id}: {amount} FET for {units}u "
                f"(eta={eta_minutes}min, source={eta_source}"
                f"{f' {eta_distance_km:.1f}km' if eta_distance_km else ''})")
        return TransportQuoteResponseMessage(
            order_id=msg.order_id,
            courier_id=self.courier_id,
            quote_id=quote_id,
            amount_fet=amount,
            eta_minutes=eta_minutes,
            accepted=True,
        )

    def _compute_eta(
        self, msg: TransportQuoteRequestMessage
    ) -> tuple[int, str, float]:
        """Resolve the ETA for a quote: Geo/Maps MCP when available, else static.

        Returns ``(eta_minutes, source, distance_km)``. ``source`` is
        ``"mcp"`` when the value came back over the MCP protocol, ``"seeded"``
        for the in-process offline fallback, or ``"static"`` for the courier's
        fixed default (no coordinates / no client wired).
        """
        if self._geo_client is None or self._repos is None:
            return self._eta_minutes, "static", 0.0
        if not msg.pickup_center_id or not msg.delivery_hospital_id:
            return self._eta_minutes, "static", 0.0

        center = self._repos.centers.get(msg.pickup_center_id)
        hospital = self._repos.hospitals.get(msg.delivery_hospital_id)
        center_coords = center_coordinates(center) if center is not None else None
        hospital_coords = hospital_coordinates(hospital) if hospital is not None else None
        if center_coords is None or hospital_coords is None:
            return self._eta_minutes, "static", 0.0

        result: GeoResult = self._geo_client.eta(
            hospital_coords[0], hospital_coords[1],
            center_coords[0], center_coords[1],
        )
        # Narrate the MCP call where it influences the quoted ETA.
        if result.used_mcp:
            agent_log(self.name, f"Geo/Maps MCP eta() -> {result.eta_minutes}min "
                    f"({result.distance_km}km, provider={result.provider_source})")
        else:
            agent_log(self.name, f"Geo/Maps seeded eta() -> {result.eta_minutes}min "
                    f"({result.distance_km}km) [offline fallback]")
        # Clamp to a positive int for the quote response (ETA is in whole
        # minutes on the wire); keep at least 1 minute so a same-site transport
        # still quotes a non-zero cold-chain window.
        eta_int = max(1, int(round(result.eta_minutes)))
        return eta_int, result.source, result.distance_km

    def handle_confirm(
        self, msg: TransportConfirmMessage
    ) -> TransportConfirmedMessage:
        """Confirm a previously-quoted transport job and return a receipt id."""
        quote = self._quotes.get(msg.quote_id)
        if quote is None:
            agent_log(self.name, f"Confirm FAILED: unknown quote {msg.quote_id}")
            return TransportConfirmedMessage(
                order_id=msg.order_id,
                courier_id=self.courier_id,
                quote_id=msg.quote_id,
                confirmed=False,
            )
        if quote.confirmed:
            # Idempotent re-confirm: return the existing receipt id.
            agent_log(self.name, f"Re-confirm {msg.quote_id} (already confirmed)")
            return TransportConfirmedMessage(
                order_id=msg.order_id,
                courier_id=self.courier_id,
                quote_id=msg.quote_id,
                confirmed=True,
                receipt_id=quote.receipt_id or "",
            )

        quote.confirmed = True
        quote.receipt_id = f"courier-receipt-{uuid.uuid4().hex[:10]}"
        agent_log(self.name, f"Confirmed {msg.quote_id} -> receipt "
                f"{quote.receipt_id} ({quote.units}u, {quote.amount_fet} FET)")
        return TransportConfirmedMessage(
            order_id=msg.order_id,
            courier_id=self.courier_id,
            quote_id=msg.quote_id,
            confirmed=True,
            receipt_id=quote.receipt_id,
        )

    def balance_fet(self) -> float:
        """Diagnostic: this courier's FET balance (0.0 when no ledger)."""
        if self._ledger is None or not self.fet_address:
            return 0.0
        return self._ledger.balance(self.fet_address)
