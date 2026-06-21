"""Lab / cross-match testing Agent — Issue 021.

A genuine paid B2B service agent that quotes and performs **expedited testing**
of fresh donation units. The **Center** pays the Lab a small testnet FET amount
to fast-track testing / cross-match. This is a LABORATORY service payment — NOT
a donor payment. Blood donation stays free and voluntary; FET only pays the lab.

Reuses the Issue 012 transfer/receipt mechanism:
* :meth:`handle_quote_request` — rule-based quote: ``base_fee + units *
  per_unit_fee`` FET, with a fixed expedited turnaround. Returns a quote id.
* :meth:`handle_confirm` — marks the quoted job confirmed and returns a receipt
  id.
* :meth:`pay_for_testing` — initiates the on-chain FET transfer from the Center's
  paying wallet to the Lab's receiving address via the :mod:`fet_ledger`
  adapter, persists a :class:`FetFee` receipt + an ``FET_FEE_PAID`` event, and
  returns the result (amount, tx hash, simulated flag).

The ledger degrades to a labeled simulated transfer (``0xsim_…``,
``[SIMULATED]``) when unfunded or the chain is unavailable, so the demo never
hard-fails. In direct mode the Orchestrator calls these methods directly; in
uAgents mode the same handlers run as message handlers.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING

from lifelink.domain.constants import (
    LAB_BASE_FEE_FET,
    LAB_EXPEDITED_TURNAROUND_MINUTES,
    LAB_PER_UNIT_FEE_FET,
)
from lifelink.domain.models import Event, FetFee
from lifelink.domain.payments import lab_testing_fee
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.fet_ledger import FetLedger


@dataclass
class LabQuote:
    """Internal record of a lab testing quote issued by the Lab agent."""

    quote_id: str
    order_id: str
    center_id: str
    units: int
    amount_fet: float
    turnaround_minutes: int
    confirmed: bool = False
    receipt_id: str | None = None


@dataclass
class LabPaymentResult:
    """Outcome of a Lab FET payment phase."""

    order_id: str
    center_id: str
    lab_id: str
    units: int = 0
    amount_fet: float = 0.0
    tx_hash: str | None = None
    status: str = "skipped"
    simulated: bool = False
    receipt_id: str | None = None
    declined_reasons: list[str] = field(default_factory=list)
    narration: list[str] = field(default_factory=list)


class LabAgent:
    """Lab / cross-match testing Agent — quotes and performs expedited testing.

    Parameters
    ----------
    lab_id
        Stable id (e.g. ``"lab-1"``). Used as the payee reference in receipts.
    fet_address
        The lab's on-chain receiving address. The Center sends the FET lab fee
        here. May be empty in simulated mode.
    base_fee_fet / per_unit_fee_fet
        Rule-based pricing. Defaults from :mod:`lifelink.domain.constants`.
    turnaround_minutes
        Fixed expedited testing turnaround the lab quotes.
    ledger
        Optional :class:`FetLedger` reference used by :meth:`pay_for_testing`.
    """

    def __init__(
        self,
        lab_id: str,
        fet_address: str = "",
        base_fee_fet: float = LAB_BASE_FEE_FET,
        per_unit_fee_fet: float = LAB_PER_UNIT_FEE_FET,
        turnaround_minutes: int = LAB_EXPEDITED_TURNAROUND_MINUTES,
        ledger: FetLedger | None = None,
    ) -> None:
        self.lab_id = lab_id
        self.fet_address = fet_address
        self._base_fee_fet = base_fee_fet
        self._per_unit_fee_fet = per_unit_fee_fet
        self._turnaround_minutes = turnaround_minutes
        self._ledger = ledger
        self._quotes: dict[str, LabQuote] = {}

    @property
    def name(self) -> str:
        return f"LabAgent({self.lab_id})"

    @property
    def quotes(self) -> dict[str, LabQuote]:
        return self._quotes

    def handle_quote_request(
        self,
        *,
        order_id: str,
        center_id: str,
        units: int,
    ) -> LabQuote:
        """Quote an expedited testing job for ``units`` fresh donation units.

        Rule-based: ``base_fee_fet + units * per_unit_fee_fet``. A zero-unit
        request is declined (no testing needed).
        """
        units = max(units, 0)
        agent_log(self.name, f"Lab quote request: {units}u order={order_id} center={center_id}")
        amount = lab_testing_fee(
            units=units,
            base_fee_fet=self._base_fee_fet,
            per_unit_fee_fet=self._per_unit_fee_fet,
        )
        quote_id = f"lab-q-{uuid.uuid4().hex[:10]}"
        quote = LabQuote(
            quote_id=quote_id,
            order_id=order_id,
            center_id=center_id,
            units=units,
            amount_fet=amount,
            turnaround_minutes=self._turnaround_minutes,
        )
        self._quotes[quote_id] = quote
        agent_log(
            self.name,
            f"Lab quote {quote_id}: {amount} FET for {units}u "
            f"(turnaround={self._turnaround_minutes}min)",
        )
        return quote

    def handle_confirm(self, quote_id: str) -> LabQuote | None:
        """Confirm a quoted lab testing job and stamp a receipt id."""
        quote = self._quotes.get(quote_id)
        if quote is None:
            agent_log(self.name, f"Confirm failed: unknown quote {quote_id}")
            return None
        quote.confirmed = True
        quote.receipt_id = f"lab-receipt-{uuid.uuid4().hex[:8]}"
        agent_log(self.name, f"Lab confirmed {quote_id} receipt={quote.receipt_id}")
        return quote

    def pay_for_testing(
        self,
        repos: LifeLinkRepositories,
        *,
        order_id: str,
        center_id: str,
        units: int,
        now: datetime,
        ledger: FetLedger | None = None,
    ) -> LabPaymentResult:
        """Quote, confirm, and pay the Lab FET fee for expedited testing.

        The Center is the payer. Persists a :class:`FetFee` receipt + an
        ``FET_FEE_PAID`` event with the tx hash and simulated flag. Returns a
        :class:`LabPaymentResult` with narration lines for the chat transcript.
        """
        narration: list[str] = []
        if units <= 0:
            narration.append("Lab: no fresh units to expedite — skipping lab fee.")
            return LabPaymentResult(
                order_id=order_id,
                center_id=center_id,
                lab_id=self.lab_id,
                narration=narration,
            )

        quote = self.handle_quote_request(
            order_id=order_id,
            center_id=center_id,
            units=units,
        )
        confirmed = self.handle_confirm(quote.quote_id)
        if confirmed is None:
            narration.append("Lab: confirm failed — no lab fee charged.")
            return LabPaymentResult(
                order_id=order_id,
                center_id=center_id,
                lab_id=self.lab_id,
                narration=narration,
            )

        active_ledger = ledger or self._ledger
        if active_ledger is None:
            narration.append("Lab: no ledger wired — no lab fee charged.")
            return LabPaymentResult(
                order_id=order_id,
                center_id=center_id,
                lab_id=self.lab_id,
                amount_fet=quote.amount_fet,
                receipt_id=confirmed.receipt_id,
                status="no-ledger",
                narration=narration,
            )

        to_address = self.fet_address or f"lab-{self.lab_id}"
        from_address = f"center-{center_id}"
        transfer = active_ledger.transfer(
            from_address=from_address,
            to_address=to_address,
            amount_fet=quote.amount_fet,
            memo=f"lab expedited testing {order_id} ({units}u) receipt={confirmed.receipt_id}",
        )

        fet_fee = FetFee(
            id=f"fet-lab-{uuid.uuid4().hex[:8]}",
            order_id=order_id,
            center_id=self.lab_id,  # lab id is the payee reference
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
        )
        repos.fet_fees.replace(fet_fee)

        event = Event(
            id=f"evt-{uuid.uuid4().hex[:10]}",
            order_id=order_id,
            event_type="FET_FEE_PAID",
            actor_id=f"lab-agent-{self.lab_id}",
            payload={
                "lab_id": self.lab_id,
                "center_id": center_id,
                "amount_fet": transfer.amount_fet,
                "tx_hash": transfer.tx_hash,
                "units": units,
                "status": transfer.status,
                "receipt_id": confirmed.receipt_id,
                "quote_id": quote.quote_id,
                "simulated": transfer.is_simulated,
                "service": "lab_testing",
                "turnaround_minutes": quote.turnaround_minutes,
            },
            timestamp=now.isoformat(),
        )
        repos.events.insert(event)

        label = "[SIMULATED]" if transfer.is_simulated else "[ON-CHAIN]"
        narration.append(
            f"Lab: {self.lab_id} expedited testing {units}u for {transfer.amount_fet} FET "
            f"tx {transfer.tx_hash} {label}"
        )
        agent_log(
            self.name,
            f"FET payment {transfer.status}: {transfer.amount_fet} FET "
            f"-> {self.lab_id} tx={transfer.tx_hash[:18]}...",
        )
        return LabPaymentResult(
            order_id=order_id,
            center_id=center_id,
            lab_id=self.lab_id,
            units=units,
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
            simulated=transfer.is_simulated,
            receipt_id=confirmed.receipt_id,
            narration=narration,
        )
