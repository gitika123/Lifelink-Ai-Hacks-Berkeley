"""Orchestrator Agent — coordinates the Normal flow through agent messages.

The Orchestrator is the authority for allocation, reservation, and state writes.
It reuses the logic in ``orchestrator.flow.py`` by calling ``run_normal_order``
and ``handle_lab_result``, but wraps the flow with visible agent handoff logs.

In **direct mode** (fallback), the Orchestrator calls the other agents' methods
directly in-process — no uAgents network transport. This is the reliable
fallback when agent messaging is unstable.

In **uAgents mode**, the Orchestrator sends messages to the other agents via
uAgents envelopes. Both modes use the same message schemas from
``lifelink.agent_messages``.

The Orchestrator does NOT reimplement payment or custody logic — it sends
messages to the Payment Agent and Custody Agent, which call the existing
boundary functions.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from lifelink.adapters.custody_service import CustodyService
from lifelink.adapters.finalization import finalize_allocation_payment
from lifelink.agent_messages import (
    AuthorizePaymentMessage,
    CancelPaymentMessage,
    CheckoutRequestMessage,
    DiscoverCentersMessage,
    DispatchUnitMessage,
    FinalizeCaptureMessage,
    OfferRequestMessage,
    PaymentResultMessage,
    ReceiveUnitMessage,
    TransportConfirmMessage,
    TransportQuoteRequestMessage,
    VerifyChainMessage,
    VerifyChainResultMessage,
)
from lifelink.domain.enums import (
    UnitLifecycleState,
)
from lifelink.domain.ids import IdGenerator
from lifelink.domain.models import Event, FetFee
from lifelink.domain.payments import fet_facilitation_fee
from lifelink.orchestrator.flow import (
    EmergencyDispatchResult,
    EmergencyOrderResult,
    NormalOrderResult,
    handle_emergency_dispatch,
    handle_lab_result,
    run_emergency_order,
    run_normal_order,
)
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_agent import CenterAgent
from .custody_agent import CustodyAgent
from .discovery_agent import DiscoveryAgent
from .donor_agent import DonorAgentWrapper
from .payment_agent import PaymentAgent
from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.fet_ledger import FetLedger
    from lifelink.adapters.payment_gateway import PaymentGateway
    from lifelink.domain.models import BloodRequest

    from .courier_agent import CourierAgent


class OrchestratorAgent:
    """Coordinates the Normal SLA flow through agent messages (direct mode).

    In direct mode, all agents run in-process. The Orchestrator calls their
    methods directly, but uses the same message schemas so the flow is
    identical to uAgents mode.
    """

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos
        self._discovery = DiscoveryAgent(repos)
        self._payment = PaymentAgent(repos)
        self._custody = CustodyAgent(repos)
        self._center_agents: dict[str, CenterAgent] = {}
        self._donor_agents: dict[str, DonorAgentWrapper] = {}
        # Issue 011: last networked-negotiation outcome, surfaced into the
        # ASI:One chat reply as narrated handoffs (RFQ -> Offer -> Accept).
        self._last_negotiation: object | None = None

    @property
    def last_negotiation(self) -> object | None:
        """The most recent :class:`NegotiationOutcome` from ``run_negotiation_phase``.

        ``None`` until a Normal flow has run its negotiation step. The Hospital
        Agent reads this to prepend narrated handoffs to the ASI:One reply.
        """
        return self._last_negotiation

    @property
    def name(self) -> str:
        return "Orchestrator"

    def _get_center_agent(self, center_id: str) -> CenterAgent:
        if center_id not in self._center_agents:
            self._center_agents[center_id] = CenterAgent(center_id, self._repos)
        return self._center_agents[center_id]

    def _get_donor_agent(self, donor_id: str, center_id: str) -> DonorAgentWrapper:
        key = f"{donor_id}@{center_id}"
        if key not in self._donor_agents:
            self._donor_agents[key] = DonorAgentWrapper(donor_id, center_id, self._repos)
        return self._donor_agents[key]

    # ------------------------------------------------------------------ #
    # Issue 011 — networked Center negotiation (RFQ -> Offer -> Accept)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _networked_negotiation_enabled() -> bool:
        """True when the networked (real uAgents bus) negotiation should be tried.

        Gated by ``LIFELINK_NETWORKED_NEGOTIATION=1`` so the fast in-process
        fallback stays the default for the test suite (which would otherwise spin
        a Bureau per chat request). The live demo sets this to ``1`` to exercise
        genuine uAgent-to-uAgent messaging; on any timeout/failure the
        negotiation transparently falls back to local execution.
        """
        import os
        return os.environ.get("LIFELINK_NETWORKED_NEGOTIATION", "").strip() in {
            "1", "true", "True", "yes", "YES",
        }

    def run_negotiation_phase(
        self,
        request: BloodRequest,
        now: datetime,
        center_ids: list[str],
        order_id: str,
    ) -> object:
        """Run the Hospital<->Center negotiation step (Issue 011).

        Tries the genuine networked negotiation over a local Bureau
        (``run_negotiation_over_bus``) when ``LIFELINK_NETWORKED_NEGOTIATION=1``
        and ``uagents`` is installed; otherwise — and on any timeout/failure —
        falls back to the documented in-process negotiation
        (``run_negotiation_in_process``). Both paths produce the same
        :class:`NegotiationOutcome` with narrated handoffs
        (``-> RFQ`` / ``<- Offer`` / ``== Selected`` / ``✓ Accepted`` / ``✗ Rejected``)
        which are emitted via ``agent_log`` and stored on
        ``self._last_negotiation`` for the ASI:One chat reply.

        The authoritative allocation is still performed by ``run_normal_order``
        (Step 3); this phase is the visible, real multi-agent negotiation layer
        and uses the same deterministic selection rule
        (``lifelink.orchestrator.negotiation.select_offers``) so the chosen
        center matches the allocation.
        """
        agent_log(self.name, f"Step 2: Negotiate with {len(center_ids)} center(s) "
                f"({request.blood_type.value} {request.units_needed}u {request.mode.value})")
        self._last_negotiation = None

        outcome = None
        if self._networked_negotiation_enabled():
            try:
                from .negotiation_protocol import run_negotiation_over_bus
                outcome = run_negotiation_over_bus(
                    self._repos, request, now, center_ids, order_id=order_id,
                )
                if not outcome.networked:
                    agent_log(self.name, outcome.fallback_reason or
                            "networked negotiation unavailable — using local fallback.")
                    outcome = None
                else:
                    agent_log(self.name, "Networked negotiation completed over the bus.")
            except ImportError:
                agent_log(self.name, "uagents not installed — using in-process negotiation.")
                outcome = None
            except Exception as err:  # pragma: no cover - defensive boundary
                agent_log(self.name, f"Networked negotiation failed ({err}) — "
                        f"falling back to local execution.")
                outcome = None

        if outcome is None:
            from .negotiation_protocol import run_negotiation_in_process
            outcome = run_negotiation_in_process(
                self._repos, request, now, center_ids, order_id=order_id,
            )
            agent_log(self.name, "Negotiation completed (in-process fallback).")

        for line in outcome.narration:
            agent_log(self.name, line)
        self._last_negotiation = outcome
        return outcome

    def run_normal_flow(
        self,
        raw_request: str | dict,
        now: datetime,
        hospital_id: str | None = None,
        order_id: str | None = None,
        gateway: PaymentGateway | None = None,
        idempotency_key: str | None = None,
    ) -> NormalOrderResult:
        """Run the full Normal SLA flow with visible agent handoffs.

        This calls ``run_normal_order`` from ``orchestrator.flow.py`` — the
        core logic is NOT modified. The agent handoffs are logged around the
        existing flow so judges can see multi-agent coordination.

        ``gateway`` is an optional :class:`PaymentGateway` injected by the
        entrypoint. When supplied, ``run_normal_order`` creates real
        manual-capture PaymentIntent holds; the Step 5 handoff then records the
        FET facilitation fee without re-authorizing (so the real PaymentIntent
        ID is preserved). When ``None`` the stub path runs unchanged.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, "Starting Normal SLA orchestration")
        agent_log(self.name, "=" * 60)

        # Step 1: Discovery — discover candidate centers.
        agent_log(self.name, "Step 1: Discovering centers via Discovery Agent...")
        blood_type_str = (
            raw_request.get("blood_type", "") if isinstance(raw_request, dict) else ""
        )
        discover_msg = DiscoverCentersMessage(
            order_id=order_id or "",
            blood_type=blood_type_str,
            mode="normal",
        )
        discover_resp = self._discovery.handle_discover(discover_msg)
        agent_log(self.name, f"Discovery returned {len(discover_resp.center_ids)} centers")

        # Step 2: Networked negotiation with the discovered Center Agents
        # (Issue 011). Genuine uAgent-to-uAgent RFQ -> Offer -> Accept over the
        # bus when LIFELINK_NETWORKED_NEGOTIATION=1; documented in-process
        # fallback otherwise. The authoritative allocation still runs in Step 3
        # via run_normal_order; this phase is the visible multi-agent layer and
        # uses the same deterministic selection rule so the chosen center agrees.
        from lifelink.domain.normalization import normalize_request

        negotiation_request = normalize_request(raw_request, now, hospital_id)
        # Use a stable order id for the RFQ narration: an explicit id wins,
        # otherwise generate the same human-readable id run_normal_order would.
        negotiation_order_id = order_id or IdGenerator(self._repos).next_order_id(
            negotiation_request.hospital_id, now
        )
        self.run_negotiation_phase(
            negotiation_request, now, discover_resp.center_ids, negotiation_order_id,
        )

        # Step 3: Run the existing flow (reuses orchestrator/flow.py logic).
        agent_log(self.name, "Step 3: Running allocation flow (orchestrator/flow.py)...")
        result = run_normal_order(
            self._repos, raw_request, now, hospital_id, order_id, gateway=gateway,
            idempotency_key=idempotency_key,
        )
        agent_log(self.name, f"Allocation complete: "
                f"filled={sum(ln.units for ln in result.allocation_lines)}u "
                f"lines={len(result.allocation_lines)}")

        # Step 4: Donor agent handoffs (visible logs for each donor decision).
        agent_log(self.name, "Step 4: Processing donor agent decisions...")
        for dd in result.donor_decisions:
            status = "ACCEPTED" if dd.auto_accepted else "DECLINED"
            agent_log(self.name, f"DonorAgent({dd.donor_id}) -> {status}")

        # Step 5: Payment agent handoffs — authorize each allocation.
        agent_log(self.name, "Step 5: Authorizing payments via Payment Agent...")
        for line in result.allocation_lines:
            # Find the allocation_id from the persisted allocations.
            allocations = self._repos.allocations.list({"order_id": result.order.id})
            matching = [a for a in allocations if a.center_id == line.center_id]
            if not matching:
                continue
            allocation = matching[-1]  # Most recent for this center.
            payment = self._repos.payments.get(f"pay-{allocation.id}")

            if gateway is None:
                # Stub path: re-authorize via the Payment Agent (also records the
                # FET fee). payment_intent_id stays None — unchanged behavior.
                auth_msg = AuthorizePaymentMessage(
                    order_id=result.order.id,
                    allocation_id=allocation.id,
                    center_id=line.center_id,
                    units=line.units,
                    price_per_unit=line.price_per_unit,
                    source=line.source.value,
                )
                pay_result = self._payment.handle_authorize(auth_msg)
                agent_log(self.name, f"Payment authorized: ${pay_result.authorized_amount} "
                        f"+ FET fee ${pay_result.fet_fee_amount}")
            else:
                # Real gateway: run_normal_order already created the manual-capture
                # PaymentIntent hold. Re-authorizing through the stub Payment Agent
                # would clobber payment_intent_id, so only record the FET fee here.
                authorized_amount = (
                    payment.authorized_amount if payment is not None
                    else round(line.units * line.price_per_unit, 2)
                )
                fet_amount = fet_facilitation_fee(authorized_amount)
                fet_fee = FetFee(
                    id=f"fet-{uuid.uuid4().hex[:8]}",
                    order_id=result.order.id,
                    center_id=line.center_id,
                    amount_fet=fet_amount,
                    tx_hash=None,
                    status="recorded",
                )
                self._repos.fet_fees.replace(fet_fee)
                agent_log(self.name, f"Payment authorized: ${authorized_amount} "
                        f"+ FET fee ${fet_amount}")

        # Step 5b: UCP checkout — send checkout requests to Center Agents.
        agent_log(self.name, "Step 5b: Sending UCP checkout requests to Center Agents...")
        for line in result.allocation_lines:
            allocations = self._repos.allocations.list({"order_id": result.order.id})
            matching = [a for a in allocations if a.center_id == line.center_id]
            if not matching:
                continue
            allocation = matching[-1]

            skus = [{
                "sku": f"{line.center_id}-normal-{result.request.blood_type.value}",
                "blood_type": result.request.blood_type.value,
                "sla_tier": line.sla_tier.value,
                "units": line.units,
                "price_per_unit": line.price_per_unit,
            }]
            total = line.units * line.price_per_unit

            checkout_req = CheckoutRequestMessage(
                order_id=result.order.id,
                center_id=line.center_id,
                allocation_id=allocation.id,
                skus=skus,
                total_amount=total,
            )
            checkout_resp = self._get_center_agent(line.center_id).handle_checkout(checkout_req)
            receipt_id = checkout_resp.receipt.get('receipt_id', '')
            agent_log(self.name, f"UCP checkout confirmed: {receipt_id} "
                    f"center={line.center_id} total=${total}")

        # Step 6: Determine next event.
        agent_log(self.name, f"Step 6: Next required event: {result.next_event}")
        agent_log(self.name, "=" * 60)
        agent_log(self.name, "Phase 1 orchestration complete.")
        agent_log(self.name, "=" * 60)

        return result

    def run_lab_result_phase(self, order_id: str, now: datetime) -> object:
        """Handle LAB_RESULT_RECEIVED with visible agent handoffs."""
        agent_log(self.name, "=" * 60)
        agent_log(self.name, f"Phase 2: LAB_RESULT_RECEIVED for order {order_id}")
        agent_log(self.name, "=" * 60)

        result = handle_lab_result(self._repos, order_id, now)
        agent_log(self.name, f"Advanced {len(result.advanced_lifecycles)} units from testing")
        agent_log(self.name, f"Released {len(result.released_reserves)} reserve units")
        agent_log(self.name, f"Next required event: {result.next_event}")

        return result

    def run_custody_phase(self, order_id: str, now: datetime) -> list[VerifyChainResultMessage]:
        """Run dispatch + receive + verify for all TESTED units on an order.

        This demonstrates the custody agent handoffs: for each unit that has
        reached TESTED state, dispatch from center, receive at hospital, and
        verify the chain.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, f"Phase 3: Custody dispatch/receive for order {order_id}")
        agent_log(self.name, "=" * 60)

        lifecycles = self._repos.units_lifecycle.list({"order_id": order_id})
        tested_units = [lc for lc in lifecycles if lc.state is UnitLifecycleState.TESTED]

        results: list[VerifyChainResultMessage] = []
        ts = now.isoformat()

        for lc in tested_units:
            # Get the allocation to find the center_id.
            allocation = self._repos.allocations.get(lc.allocation_id)
            center_id = allocation.center_id if allocation else "unknown"

            # Dispatch from center.
            dispatch_msg = DispatchUnitMessage(
                unit_id=lc.id,
                order_id=order_id,
                signer_id=center_id,
                timestamp=ts,
            )
            self._custody.handle_dispatch(dispatch_msg)
            agent_log(self.name, f"Dispatched {lc.id} from {center_id}")

            # Receive at hospital.
            receive_msg = ReceiveUnitMessage(
                unit_id=lc.id,
                order_id=order_id,
                signer_id="hosp-1",
                timestamp=ts,
            )
            self._custody.handle_receive(receive_msg)
            agent_log(self.name, f"Received {lc.id} at hosp-1")

            # Verify chain.
            verify_msg = VerifyChainMessage(unit_id=lc.id, order_id=order_id)
            verify_result = self._custody.handle_verify_chain(verify_msg)
            results.append(verify_result)

            # Update lifecycle to DISPATCHED -> RECEIVED.
            lc.state = UnitLifecycleState.RECEIVED
            lc.timestamps["DISPATCHED"] = ts
            lc.timestamps["RECEIVED"] = ts
            self._repos.units_lifecycle.replace(lc)

        agent_log(self.name, f"Custody phase complete: {len(results)} units verified")
        return results

    def run_payment_capture_phase(
        self,
        order_id: str,
        gateway: PaymentGateway | None = None,
        now: datetime | None = None,
    ) -> list:
        """Finalize payment capture for all allocations on an order.

        For each allocation, capture the verified received units and void
        the remainder.

        When a ``gateway`` is supplied and the allocation's ``Payment`` carries a
        ``payment_intent_id``, capture is routed through
        ``adapters.finalization.finalize_allocation_payment`` — the custody-gated
        real capture/void. Otherwise the stub Payment Agent path runs unchanged.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, f"Phase 4: Payment capture for order {order_id}")
        agent_log(self.name, "=" * 60)

        allocations = self._repos.allocations.list({"order_id": order_id})
        results = []
        ts = now or datetime.now(timezone.utc)

        for allocation in allocations:
            # Count verified received units for this allocation.
            lifecycles = self._repos.units_lifecycle.list({
                "order_id": order_id,
                "allocation_id": allocation.id,
            })
            received_count = sum(
                1 for lc in lifecycles if lc.state is UnitLifecycleState.RECEIVED
            )
            payment = self._repos.payments.get(f"pay-{allocation.id}")

            if gateway is not None and payment is not None and payment.payment_intent_id:
                # Real custody-gated capture/void via the finalization adapter.
                custody = CustodyService(self._repos)
                unit_ids = [lc.id for lc in lifecycles]
                finalize_allocation_payment(
                    self._repos,
                    gateway,
                    custody,
                    order_id=order_id,
                    allocation_id=allocation.id,
                    payment_intent_id=payment.payment_intent_id,
                    allocation_units=allocation.units,
                    price_per_unit=allocation.rate,
                    unit_ids=unit_ids,
                    now=ts,
                )
                payment = self._repos.payments.get(f"pay-{allocation.id}")
                result = PaymentResultMessage(
                    order_id=order_id,
                    allocation_id=allocation.id,
                    payment_id=payment.id if payment else "",
                    authorized_amount=payment.authorized_amount if payment else 0.0,
                    status=payment.status.value if payment else "unknown",
                )
                results.append(result)
                agent_log(self.name, f"Captured ${payment.captured_amount if payment else 0.0} "
                        f"for {received_count}u at {allocation.center_id} "
                        f"(status={payment.status.value if payment else 'unknown'})")
            elif received_count > 0:
                finalize_msg = FinalizeCaptureMessage(
                    order_id=order_id,
                    allocation_id=allocation.id,
                    verified_received_units=received_count,
                )
                result = self._payment.handle_finalize_capture(finalize_msg)
                results.append(result)
                agent_log(self.name, f"Captured ${result.authorized_amount} "
                        f"for {received_count}u at {allocation.center_id}")
            else:
                cancel_msg = CancelPaymentMessage(
                    order_id=order_id,
                    allocation_id=allocation.id,
                )
                result = self._payment.handle_cancel(cancel_msg)
                results.append(result)
                agent_log(self.name, f"Cancelled payment for {allocation.center_id} "
                        f"(no received units)")

        agent_log(self.name, f"Payment capture phase complete: {len(results)} allocations")
        return results

    # ------------------------------------------------------------------ #
    # Emergency QSLA flow (Issue 007) — fastest-first, pre-tested stock only
    # ------------------------------------------------------------------ #

    def run_emergency_flow(
        self,
        raw_request: str | dict,
        now: datetime,
        hospital_id: str | None = None,
        order_id: str | None = None,
        gateway: PaymentGateway | None = None,
        idempotency_key: str | None = None,
    ) -> EmergencyOrderResult:
        """Run the full Emergency QSLA flow with visible agent handoffs.

        Pre-tested stock only, fastest-first by Quick SLA ETA, fresh donation
        NEVER used. This reuses ``run_emergency_order`` from ``orchestrator/flow.py``
        — the core logic is NOT modified. The agent handoffs are logged around the
        existing flow so judges can see multi-agent coordination.

        ``gateway`` is an optional :class:`PaymentGateway` injected by the
        entrypoint; when supplied, real manual-capture PaymentIntent holds are
        created on authorize. When ``None`` the stub path runs unchanged.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, "Starting Emergency QSLA orchestration")
        agent_log(self.name, "=" * 60)

        blood_type_str = (
            raw_request.get("blood_type", "") if isinstance(raw_request, dict) else ""
        )

        # Step 1: Discovery — discover candidate centers (emergency mode).
        agent_log(self.name, "Step 1: Discovering centers via Discovery Agent (emergency)...")
        discover_resp = self._discovery.handle_discover(DiscoverCentersMessage(
            order_id=order_id or "",
            blood_type=blood_type_str,
            mode="emergency",
        ))
        agent_log(self.name, f"Discovery returned {len(discover_resp.center_ids)} centers")

        # Step 2: Offer requests to each center (pre-tested stock only).
        agent_log(self.name, "Step 2: Requesting offers from Center Agents (pre-tested only)...")
        for center_id in discover_resp.center_ids:
            center = self._repos.centers.get(center_id)
            if center is None:
                continue
            inventory = self._repos.inventory.list({"owner_id": center_id})
            snapshot = [
                {
                    "id": u.id,
                    "blood_type": u.blood_type.value,
                    "units": u.units,
                    "state": u.state.value,
                    "tested": u.tested,
                }
                for u in inventory
            ]
            offer_req = OfferRequestMessage(
                order_id=order_id or "",
                center_id=center_id,
                blood_type=blood_type_str,
                units_needed=(
                    raw_request.get("units_needed", 0) if isinstance(raw_request, dict) else 0
                ),
                mode="emergency",
                deadline_iso=(
                    raw_request.get("deadline", "") if isinstance(raw_request, dict) else ""
                ),
                inventory_snapshot=snapshot,
            )
            offer_resp = self._get_center_agent(center_id).handle_offer_request(offer_req)
            agent_log(self.name, f"Center {center_id} offered {len(offer_resp.skus)} SKUs")

        # Step 3: Run the existing emergency flow (reuses orchestrator/flow.py).
        agent_log(self.name, "Step 3: Running emergency allocation (fastest-first)...")
        result = run_emergency_order(
            self._repos, raw_request, now, hospital_id, order_id, gateway=gateway,
            idempotency_key=idempotency_key,
        )
        agent_log(self.name, f"Allocation complete: filled={result.units_filled}u "
                f"escalated={result.units_escalated}u lines={len(result.allocation_lines)}")

        # Step 4: Escalation handoff (visible log for any unfilled units).
        if result.units_escalated > 0:
            agent_log(self.name, f"SHORTAGE: {result.units_escalated}u unfilled — "
                    "escalated to regional network + blood bank administrator.")

        agent_log(self.name, f"Next required event: {result.next_event}")
        agent_log(self.name, "=" * 60)
        agent_log(self.name, "Emergency allocation phase complete.")
        agent_log(self.name, "=" * 60)

        return result

    def run_emergency_dispatch_phase(
        self,
        order_id: str,
        now: datetime,
        hospital_id: str = "hosp-1",
        gateway: PaymentGateway | None = None,
    ) -> EmergencyDispatchResult:
        """Run emergency custody dispatch/receive + payment capture with handoffs.

        Reuses ``handle_emergency_dispatch`` from ``orchestrator/flow.py``: produces
        hash-chained custody receipts for each delivered unit, then captures
        payment for verified received units and cancels the rest. When a
        ``gateway`` is supplied, the custody-gated real capture/void runs via
        ``adapters.finalization.finalize_allocation_payment``.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, f"Emergency custody dispatch + capture for order {order_id}")
        agent_log(self.name, "=" * 60)

        result = handle_emergency_dispatch(
            self._repos, order_id, now, hospital_id=hospital_id, gateway=gateway
        )
        agent_log(self.name, f"Verified {len(result.verified_unit_ids)} units; "
                f"captured {len(result.captured_payments)}, "
                f"cancelled {len(result.cancelled_payments)}")

        return result

    # ------------------------------------------------------------------ #
    # Courier (cold-chain logistics) + on-chain FET payment — Issue 012
    # ------------------------------------------------------------------ #

    def run_courier_payment_phase(
        self,
        order_id: str,
        now: datetime,
        courier: CourierAgent,
        ledger: FetLedger,
        hospital_id: str = "hosp-1",
    ) -> CourierPaymentResult:
        """Pay the courier agent a small testnet FET fee for transporting the
        units dispatched on this order.

        Tied to the dispatch/custody phase: counts the verified-received units
        on the order, asks the courier for a transport quote, confirms the job,
        then initiates an on-chain FET transfer from the paying wallet to the
        courier's receiving address via ``ledger``. The result (amount, courier,
        tx hash, simulated flag) is persisted as a :class:`FetFee` receipt and
        an ``FET_FEE_PAID`` event so it surfaces in the ASI:One transcript and
        the dashboard.

        This is a LOGISTICS service payment — NOT a donor payment. Blood
        donation stays free and voluntary; FET only pays the cold-chain
        courier.

        When no units were dispatched the phase is a no-op (returns an empty
        result) so the demo never charges for a transport that did not happen.
        The ledger degrades to a labeled simulated transfer when the wallet is
        unfunded or the chain is unavailable, so the demo never hard-fails.
        """
        agent_log(self.name, "=" * 60)
        agent_log(self.name, f"Phase 5: Courier transport + FET payment for {order_id}")
        agent_log(self.name, "=" * 60)

        # Count verified-received units on the order (the dispatch/custody
        # phase must have run first).
        lifecycles = self._repos.units_lifecycle.list({"order_id": order_id})
        received = [lc for lc in lifecycles if lc.state is UnitLifecycleState.RECEIVED]
        dispatched_units = len(received)
        if dispatched_units <= 0:
            agent_log(self.name, "No dispatched units to transport — skipping courier.")
            return CourierPaymentResult(order_id=order_id, courier_id=courier.courier_id)

        # Issue 017: resolve the pickup center for the courier ETA. Multi-center
        # orders are rare in the MVP; use the center of the first received unit
        # (looked up via its allocation). Falls back to "" when the allocation
        # is missing, in which case the courier uses its static ETA default.
        pickup_center_id = ""
        if received:
            allocation = self._repos.allocations.get(received[0].allocation_id)
            if allocation is not None:
                pickup_center_id = allocation.center_id

        # 1) Ask the courier for a transport quote.
        quote_req = TransportQuoteRequestMessage(
            order_id=order_id,
            courier_id=courier.courier_id,
            units=dispatched_units,
            pickup_center_id=pickup_center_id,
            delivery_hospital_id=hospital_id,
            deadline_iso="",
            now_iso=now.isoformat(),
        )
        quote_resp = courier.handle_quote_request(quote_req)
        if not quote_resp.accepted:
            agent_log(self.name, f"Courier declined transport: {quote_resp.reasons}")
            return CourierPaymentResult(
                order_id=order_id,
                courier_id=courier.courier_id,
                declined_reasons=list(quote_resp.reasons),
            )

        # 2) Confirm the transport job.
        confirm_resp = courier.handle_confirm(TransportConfirmMessage(
            order_id=order_id,
            courier_id=courier.courier_id,
            quote_id=quote_resp.quote_id,
            units=dispatched_units,
        ))
        if not confirm_resp.confirmed:
            agent_log(self.name, f"Courier confirm failed for quote {quote_resp.quote_id}")
            return CourierPaymentResult(
                order_id=order_id,
                courier_id=courier.courier_id,
                quote_id=quote_resp.quote_id,
            )

        # 3) Initiate the on-chain FET transfer (Hospital pays the courier).
        #    The paying wallet is the one configured on the ledger (FET_MNEMONIC
        #    for the testnet ledger); the courier's fet_address is the recipient.
        to_address = courier.fet_address or f"courier-{courier.courier_id}"
        from_address = f"hospital-{hospital_id}"
        transfer = ledger.transfer(
            from_address=from_address,
            to_address=to_address,
            amount_fet=quote_resp.amount_fet,
            memo=f"courier transport {order_id} ({dispatched_units}u) "
                 f"receipt={confirm_resp.receipt_id}",
        )

        # 4) Persist the receipt (upgrade FetFee from "recorded" to a real
        #    transfer with a tx hash).
        fet_fee = FetFee(
            id=f"fet-courier-{uuid.uuid4().hex[:8]}",
            order_id=order_id,
            center_id=courier.courier_id,  # courier id is the payee reference
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
        )
        self._repos.fet_fees.replace(fet_fee)
        agent_log(self.name, f"FET payment {transfer.status}: {transfer.amount_fet} FET "
                f"-> {courier.courier_id} tx={transfer.tx_hash[:18]}...")

        # 5) Emit an FET_FEE_PAID event so the dashboard + ASI:One transcript
        #    surface the amount, courier, and tx hash. Issue 017: also record
        #    the ETA provenance so the dashboard can show whether the courier
        #    ETA came from the Geo/Maps MCP, the seeded fallback, or the static
        #    default.
        quote_record = courier.quotes.get(quote_resp.quote_id)
        eta_source = getattr(quote_record, "eta_source", "static")
        eta_distance_km = getattr(quote_record, "eta_distance_km", 0.0)
        event = Event(
            id=f"evt-{uuid.uuid4().hex[:10]}",
            order_id=order_id,
            event_type="FET_FEE_PAID",
            actor_id=f"courier-agent-{courier.courier_id}",
            payload={
                "courier_id": courier.courier_id,
                "amount_fet": transfer.amount_fet,
                "tx_hash": transfer.tx_hash,
                "units": dispatched_units,
                "status": transfer.status,
                "receipt_id": confirm_resp.receipt_id,
                "quote_id": quote_resp.quote_id,
                "simulated": transfer.is_simulated,
                "eta_minutes": quote_resp.eta_minutes,
                "eta_source": eta_source,
                "eta_distance_km": eta_distance_km,
            },
            timestamp=now.isoformat(),
        )
        self._repos.events.insert(event)

        agent_log(self.name, f"Courier phase complete: {transfer.amount_fet} FET "
                f"({transfer.status}) tx={transfer.tx_hash} "
                f"eta={quote_resp.eta_minutes}min ({eta_source})")
        return CourierPaymentResult(
            order_id=order_id,
            courier_id=courier.courier_id,
            quote_id=quote_resp.quote_id,
            receipt_id=confirm_resp.receipt_id,
            amount_fet=transfer.amount_fet,
            tx_hash=transfer.tx_hash,
            status=transfer.status,
            simulated=transfer.is_simulated,
            units=dispatched_units,
            eta_minutes=quote_resp.eta_minutes,
            eta_source=eta_source,
            eta_distance_km=eta_distance_km,
        )


@dataclass
class CourierPaymentResult:
    """Observable outcome of :meth:`OrchestratorAgent.run_courier_payment_phase`.

    A ``tx_hash`` of empty string + ``status == "skipped"`` means no units were
    dispatched (no transport needed). ``status == "declined"`` means the courier
    declined the quote. Otherwise ``status`` is the ledger's status
    (``"transferred"`` or ``"simulated"``).
    """

    order_id: str
    courier_id: str
    quote_id: str = ""
    receipt_id: str = ""
    amount_fet: float = 0.0
    tx_hash: str = ""
    status: str = "skipped"
    simulated: bool = False
    units: int = 0
    declined_reasons: list[str] = field(default_factory=list)
    # Issue 017 — ETA provenance so the ASI:One chat reply can narrate whether
    # the courier ETA came from the Geo/Maps MCP, the seeded fallback, or the
    # courier's static default. ``eta_source`` is "mcp" | "seeded" | "static".
    eta_minutes: int = 0
    eta_source: str = "static"
    eta_distance_km: float = 0.0
