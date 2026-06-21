"""Emergency Broadcast / Network Coordinator Agent — Issue 021.

A genuine paid B2B service agent that fans out an **emergency RFQ** to all
centers on the Hospital's behalf. The **Hospital** pays the Broadcast agent a
small testnet FET amount for the network coordination service. This is a
NETWORK COORDINATION service payment — NOT a donor payment. Blood donation stays
free and voluntary; FET only pays the broadcast service.

Reuses the Issue 012 transfer/receipt mechanism:
* :meth:`handle_quote_request` — rule-based quote: ``base_fee + center_count *
  per_center_fee`` FET. Returns a quote id.
* :meth:`handle_confirm` — marks the quoted broadcast job confirmed, records the
  fanned-out center list, and returns a receipt id.
* :meth:`pay_for_broadcast` — initiates the on-chain FET transfer from the
  Hospital's paying wallet to the Broadcast agent's receiving address via the
  :mod:`fet_ledger` adapter, persists a :class:`FetFee` receipt + an
  ``FET_FEE_PAID`` event, and returns the result (amount, tx hash, simulated
  flag, fanned-out centers).

The ledger degrades to a labeled simulated transfer (``0xsim_…``,
``[SIMULATED]``) when unfunded or the chain is unavailable, so the demo never
hard-fails.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from lifelink.domain.constants import (
    BROADCAST_BASE_FEE_FET,
    BROADCAST_PER_CENTER_FEE_FET,
)
from lifelink.domain.models import Event, FetFee
from lifelink.domain.payments import broadcast_fee
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.fet_ledger import FetLedger


@dataclass
class BroadcastQuote:
    """Internal record of a broadcast quote issued by the Broadcast agent."""

    quote_id: str
    order_id: str
    hospital_id: str
    center_ids: list[str]
    amount_fet: float
    confirmed: bool = False
    receipt_id: str | None = None


@dataclass
class BroadcastPaymentResult:
    """Outcome of a Broadcast FET payment phase."""

    order_id: str
    hospital_id: str
    broadcast_id: str
    center_ids: list[str] = field(default_factory=list)
    amount_fet: float = 0.0
    tx_hash: str | None = None
    status: str = "skipped"
    simulated: bool = False
    receipt_id: str | None = None
    narration: list[str] = field(default_factory=list)


class BroadcastAgent:
    """Emergency Broadcast / Network Coordinator Agent.

    Parameters
    ----------
    broadcast_id
        Stable id (e.g. ``"broadcast-1"``). Used as the payee reference.
    fet_address
        The broadcast agent's on-chain receiving address. The Hospital sends the
        FET broadcast fee here. May be empty in simulated mode.
    base_fee_fet / per_center_fee_fet
        Rule-based pricing. Defaults from :mod:`lifelink.domain.constants`.
    ledger
        Optional :class:`FetLedger` reference used by :meth:`pay_for_broadcast`.
    """

    def __init__(
        self,
        broadcast_id: str,
        fet_address: str = "",
        base_fee_fet: float = BROADCAST_BASE_FEE_FET,
        per_center_fee_fet: float = BROADCAST_PER_CENTER_FEE_FET,
        ledger: FetLedger | None = None,
    ) -> None:
        self.broadcast_id = broadcast_id
        self.fet_address = fet_address
        self._base_fee_fet = base_fee_fet
        self._per_center_fee_fet = per_center_fee_fet
        self._ledger = ledger
        self._quotes: dict[str, BroadcastQuote] = {}

    @property
    def name(self) -> str:
        return f"BroadcastAgent({self.broadcast_id})"

    @property
    def quotes(self) -> dict[str, BroadcastQuote]:
        return self._quotes

    def handle_quote_request(
        self,
        *,
        order_id: str,
        hospital_id: str,
        center_ids: list[str],
    ) -> BroadcastQuote:
        """Quote an emergency RFQ fan-out to ``center_ids`` centers.

        Rule-based: ``base_fee_fet + center_count * per_center_fee_fet``. A
        zero-center fan-out is declined (no one to broadcast to).
        """
        centers = list(center_ids)
        agent_log(
            self.name,
            f"Broadcast quote request: {len(centers)} centers "
            f"order={order_id} hospital={hospital_id}",
        )
        amount = broadcast_fee(
            center_count=len(centers),
            base_fee_fet=self._base_fee_fet,
            per_center_fee_fet=self._per_center_fee_fet,
        )
        quote_id = f"bcast-q-{uuid.uuid4().hex[:10]}"
        quote = BroadcastQuote(
            quote_id=quote_id,
            order_id=order_id,
            hospital_id=hospital_id,
            center_ids=centers,
            amount_fet=amount,
        )
        self._quotes[quote_id] = quote
        agent_log(self.name, f"Broadcast quote {quote_id}: {amount} FET for {len(centers)} centers")
        return quote

    def handle_confirm(self, quote_id: str) -> BroadcastQuote | None:
        """Confirm a quoted broadcast job and stamp a receipt id."""
        quote = self._quotes.get(quote_id)
        if quote is None:
            agent_log(self.name, f"Confirm failed: unknown quote {quote_id}")
            return None
        quote.confirmed = True
        quote.receipt_id = f"bcast-receipt-{uuid.uuid4().hex[:8]}"
        agent_log(
            self.name,
            f"Broadcast confirmed {quote_id} receipt={quote.receipt_id} "
            f"-> {len(quote.center_ids)} centers",
        )
        return quote

    def pay_for_broadcast(
        self,
        repos: LifeLinkRepositories,
        *,
        order_id: str,
        hospital_id: str,
        center_ids: list[str],
        now: datetime,
        ledger: FetLedger | None = None,
    ) -> BroadcastPaymentResult:
        """Quote, confirm, and pay the Broadcast FET fee to fan out an emergency
        RFQ to all centers.

        The Hospital is the payer. Persists a :class:`FetFee` receipt + an
        ``FET_FEE_PAID`` event with the tx hash, simulated flag, and fanned-out
        center list. Returns a :class:`BroadcastPaymentResult` with narration
        lines for the chat transcript.
        """
        narration: list[str] = []
        if not center_ids:
            narration.append("Broadcast: no centers to fan out — skipping broadcast fee.")
            return BroadcastPaymentResult(
                order_id=order_id,
                hospital_id=hospital_id,
                broadcast_id=self.broadcast_id,
                narration=narration,
            )

        quote = self.handle_quote_request(
            order_id=order_id,
            hospital_id=hospital_id,
            center_ids=center_ids,
        )
        confirmed = self.handle_confirm(quote.quote_id)
        if confirmed is None:
            narration.append("Broadcast: confirm failed — no broadcast fee charged.")
            return BroadcastPaymentResult(
                order_id=order_id,
                hospital_id=hospital_id,
                broadcast_id=self.broadcast_id,
                narration=narration,
            )

        active_ledger = ledger or self._ledger
        if active_ledger is None:
            narration.append("Broadcast: no ledger wired — no broadcast fee charged.")
            return BroadcastPaymentResult(
                order_id=order_id,
                hospital_id=hospital_id,
                broadcast_id=self.broadcast_id,
                center_ids=center_ids,
                amount_fet=quote.amount_fet,
                receipt_id=confirmed.receipt_id,
                status="no-ledger",
                narration=narration,
            )

        to_address = self.fet_address or f"broadcast-{self.broadcast_id}"
        from_address = f"hospital-{hospital_id}"
        transfer = active_ledger.transfer(
            from_address=from_address,
            to_address=to_address,
            amount_fet=quote.amount_fet,
            memo=f"emergency broadcast {order_id} ({len(center_ids)} centers) "
            f"receipt={confirmed.receipt_id}",
        )

        fet_fee = FetFee(
            id=f"fet-bcast-{uuid.uuid4().hex[:8]}",
            order_id=order_id,
            center_id=self.broadcast_id,  # broadcast id is the payee reference
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
        )
        repos.fet_fees.replace(fet_fee)

        event = Event(
            id=f"evt-{uuid.uuid4().hex[:10]}",
            order_id=order_id,
            event_type="FET_FEE_PAID",
            actor_id=f"broadcast-agent-{self.broadcast_id}",
            payload={
                "broadcast_id": self.broadcast_id,
                "hospital_id": hospital_id,
                "amount_fet": transfer.amount_fet,
                "tx_hash": transfer.tx_hash,
                "center_count": len(center_ids),
                "center_ids": list(center_ids),
                "status": transfer.status,
                "receipt_id": confirmed.receipt_id,
                "quote_id": quote.quote_id,
                "simulated": transfer.is_simulated,
                "service": "emergency_broadcast",
            },
            timestamp=now.isoformat(),
        )
        repos.events.insert(event)

        label = "[SIMULATED]" if transfer.is_simulated else "[ON-CHAIN]"
        narration.append(
            f"Broadcast: {self.broadcast_id} fanned emergency RFQ to "
            f"{len(center_ids)} centers for {transfer.amount_fet} FET "
            f"tx {transfer.tx_hash} {label}"
        )
        agent_log(
            self.name,
            f"FET payment {transfer.status}: {transfer.amount_fet} FET "
            f"-> {self.broadcast_id} tx={transfer.tx_hash[:18]}...",
        )
        return BroadcastPaymentResult(
            order_id=order_id,
            hospital_id=hospital_id,
            broadcast_id=self.broadcast_id,
            center_ids=center_ids,
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
            simulated=transfer.is_simulated,
            receipt_id=confirmed.receipt_id,
            narration=narration,
        )
