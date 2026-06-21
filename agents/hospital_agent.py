"""Hospital Personal Agent.

Accepts a blood request (free text or structured dict), normalizes it, checks
hospital stock, and forwards the balance request to the Orchestrator.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator's ``run_normal_order`` handles normalization + stock check inline.

Issue 007: the Hospital Agent is the ASI:One front door. It implements the
uAgents Chat Protocol so a natural-language message from ASI:One is normalized,
routed to the Normal or Emergency flow, and answered with a concise status text.
The chat handler logic lives in ``handle_chat_text`` so it is unit-testable
without uAgents installed.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from lifelink.agent_messages import (
    AllocationResultMessage,
    RequestForwardMessage,
    WeatherEnrichmentRequest,
)
from lifelink.domain.enums import OrderMode
from lifelink.domain.ids import IdGenerator
from lifelink.domain.models import AllocationLine
from lifelink.domain.normalization import (
    NormalizationError,
    normalize_request,
)
from lifelink.persistence.repositories import LifeLinkRepositories
from lifelink.presentation.cards import (
    AllocationLineView,
    render_allocated,
    render_complete,
    render_custody,
    render_negotiating,
    render_partial_escalation,
    render_payment,
    render_payment_link,
    render_received,
)

from .orchestrator_agent import CourierPaymentResult, OrchestratorAgent
from .premade_enrichment import (
    EnrichmentOutcome,
    PremadeEnrichmentConfig,
    render_enrichment_line,
    run_premade_enrichment_over_bus,
)
from .shared import agent_log

if TYPE_CHECKING:
    from lifelink.adapters.fet_ledger import FetLedger
    from lifelink.adapters.payment_gateway import PaymentGateway

    from .broadcast_agent import BroadcastAgent
    from .courier_agent import CourierAgent
    from .lab_agent import LabAgent


class HospitalAgent:
    """Hospital Personal Agent — normalizes requests and forwards to Orchestrator.

    Also acts as the ASI:One front door (Issue 007): ``handle_chat_text`` takes a
    natural-language message, detects Normal vs Emergency mode, runs the full
    orchestration flow, and returns a concise human-readable status reply.
    """

    def __init__(
        self,
        hospital_id: str,
        repos: LifeLinkRepositories,
        gateway: PaymentGateway | None = None,
        courier: CourierAgent | None = None,
        fet_ledger: FetLedger | None = None,
        premade_enrichment: PremadeEnrichmentConfig | None = None,
        lab_agent: LabAgent | None = None,
        broadcast_agent: BroadcastAgent | None = None,
    ) -> None:
        self.hospital_id = hospital_id
        self._repos = repos
        # The Orchestrator is the state authority and owns the multi-agent
        # phases (allocation, donor, custody, payment). The Hospital Agent is
        # the ASI:One front door and delegates orchestration to it.
        self._orchestrator = OrchestratorAgent(repos)
        # Optional payment gateway injected by a LIVE entrypoint (uAgents
        # wrapper, demo script). When ``None`` the stub payment path runs
        # unchanged — this keeps the unit suite (test_hospital_chat.py) green
        # without any gateway/Stripe credentials. Live entrypoints inject
        # ``get_payment_gateway()`` AFTER ``load_env()`` has run.
        self._gateway = gateway
        # Optional Courier agent + FET ledger (Issue 012). When either is None
        # the courier/on-chain-FET phase is skipped — the existing chat suite
        # stays green without any courier wiring. Live entrypoints inject a
        # CourierAgent + get_fet_ledger() AFTER load_env() has run so a real
        # testnet FET transfer (or its labeled simulated fallback) runs at
        # dispatch and surfaces amount + courier + tx hash in the reply.
        self._courier = courier
        self._fet_ledger = fet_ledger
        # Optional premade Agentverse weather-agent enrichment (Issue 018).
        # When ``None`` the enrichment is skipped — the existing chat suite
        # stays green and the demo runs offline. Live entrypoints inject a
        # config built from env vars (``premade_enrichment_config_from_env``)
        # AFTER load_env() has run so a real ``ctx.send`` round-trip to a
        # marketplace weather agent (or its labeled timeout fallback) runs and
        # surfaces a clearly-labeled supplementary line in the reply. The
        # enrichment is OFF the critical path: timeouts/errors are swallowed
        # and the main flow proceeds completely unchanged.
        self._premade_enrichment = premade_enrichment
        # Issue 021 — optional Lab (expedited testing) and Broadcast (emergency
        # RFQ fan-out) FET service agents. When either is None the corresponding
        # phase is skipped — the existing chat suite stays green. Live
        # entrypoints inject a LabAgent / BroadcastAgent + get_fet_ledger() so a
        # real testnet FET transfer (or its labeled simulated fallback) runs and
        # surfaces amount + tx hash in the reply. Both are B2B service payments
        # — NOT donor payments.
        self._lab_agent = lab_agent
        self._broadcast_agent = broadcast_agent

    @property
    def name(self) -> str:
        return "HospitalAgent"

    def normalize_and_forward(
        self,
        raw_request: str | dict,
        now: datetime,
        order_id: str | None = None,
    ) -> RequestForwardMessage:
        """Normalize a raw request and build a forward message for the Orchestrator."""
        request = normalize_request(raw_request, now, self.hospital_id)

        # Check hospital stock.
        hospital = self._repos.hospitals.get(self.hospital_id)
        hospital_stock = 0
        if hospital is not None:
            hospital_stock = hospital.stock.get(request.blood_type.value, 0)

        balance = max(request.units_needed - hospital_stock, 0)
        agent_log(
            self.name,
            f"Normalized: {request.blood_type.value} "
            f"{request.units_needed}u {request.component.value} "
            f"mode={request.mode.value} | stock={hospital_stock} balance={balance}",
        )

        return RequestForwardMessage(
            order_id=order_id or "",
            raw_request=raw_request,
            hospital_id=self.hospital_id,
            now_iso=now.isoformat(),
        )

    def receive_allocation_result(self, msg: AllocationResultMessage) -> None:
        """Receive the final allocation result from the Orchestrator."""
        agent_log(
            self.name,
            f"Order {msg.order_id} status={msg.order_status} "
            f"lines={len(msg.lines)} next_event={msg.next_event}",
        )

    # ------------------------------------------------------------------ #
    # Presentation helpers (Issue 009 — presentation only, no logic)
    # ------------------------------------------------------------------ #

    def _allocation_line_views(
        self,
        order_id: str,
        lines: list[AllocationLine],
    ) -> list[AllocationLineView]:
        """Build renderer-friendly allocation line views with persisted ALC- ids.

        Matches each allocation line to its persisted ``Allocation`` record by
        ``center_id`` so the card can show the traceable ``ALC-`` id (Issue 008)
        next to the center. Falls back to ``"?"`` when no match is found.
        """
        allocations = self._repos.allocations.list({"order_id": order_id})
        by_center: dict[str, str] = {}
        for a in allocations:
            # Keep the most recent allocation id per center (matches the
            # authorize/checkout handoff which uses matching[-1]).
            by_center[a.center_id] = a.id
        views: list[AllocationLineView] = []
        for line in lines:
            eta_minutes = int(round(line.eta_hours * 60)) if line.eta_hours is not None else None
            views.append(
                AllocationLineView(
                    allocation_id=by_center.get(line.center_id, "?"),
                    center_id=line.center_id,
                    units=line.units,
                    sla_tier=line.sla_tier.value,
                    source=line.source.value,
                    price_per_unit=line.price_per_unit,
                    eta_hours=line.eta_hours,
                    eta_minutes=eta_minutes,
                )
            )
        return views

    def _captured_total(self, order_id: str) -> float | None:
        """Sum ``captured_amount`` across the order's payments, or ``None``.

        Returns ``None`` when no captured amount is recorded so the complete
        card degrades gracefully (no money line) instead of showing ``$0.00``.
        """
        payments = self._repos.payments.list({"order_id": order_id})
        total = sum(p.captured_amount for p in payments if p.captured_amount)
        return total or None

    def _order_authorized_total(self, order_id: str) -> float:
        """Sum ``authorized_amount`` across the order's payments (0 when none).

        Used as the amount for the Issue 022 chat payment link so the nurse sees
        and can authorize the full held amount for the order.
        """
        payments = self._repos.payments.list({"order_id": order_id})
        return float(sum(p.authorized_amount for p in payments if p.authorized_amount))

    def _payment_link(self, order_id: str, amount: float) -> str | None:
        """Build a Stripe Checkout / Payment Link URL for the order (Issue 022).

        Uses the injected gateway when present (real Stripe Checkout Session in
        test mode), otherwise a deterministic dry-run demo URL so the chat always
        contains a clickable payment link. The link is the human-visible payment
        slice only — the existing authorize→capture-on-custody logic is
        preserved and runs separately.
        """
        if amount <= 0:
            return None
        if self._gateway is not None and hasattr(self._gateway, "create_payment_link"):
            try:
                return self._gateway.create_payment_link(
                    amount,
                    order_id=order_id,
                    description=f"LifeLink order {order_id}",
                )
            except Exception as exc:  # noqa: BLE001 — link generation is best-effort
                agent_log(self.name, f"payment link generation failed: {exc}")
        # Offline / no-gateway fallback: a clearly-labeled demo checkout URL.
        cents = int(round(amount * 100))
        return f"https://pay.lifelink.demo/checkout/{order_id}?amount={cents}&cur=usd"

    def _payment_status_label(self, order_id: str) -> str:
        """Summarize the order's payment status for the transcript (Issue 022)."""
        payments = self._repos.payments.list({"order_id": order_id})
        if not payments:
            return "none"
        statuses = {p.status.value for p in payments}
        if statuses <= {"captured"}:
            return "captured"
        if "captured" in statuses:
            return "partially captured"
        if statuses <= {"authorized"}:
            return "authorized"
        if "cancelled" in statuses or "voided" in statuses:
            return "cancelled"
        return ", ".join(sorted(statuses))

    # ------------------------------------------------------------------ #
    # ASI:One chat front door (Issue 007)
    # ------------------------------------------------------------------ #

    def handle_chat_text(
        self,
        text: str,
        now: datetime,
        order_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Handle a natural-language message from ASI:One.

        Normalizes the request, detects Normal vs Emergency mode, runs the full
        orchestration flow (allocation -> donor -> custody -> payment capture),
        and returns a concise human-readable status reply.

        This is the testable core of the Chat Protocol handler. The uAgents
        wrapper in ``agents.chat_protocol`` decodes the ``ChatMessage`` envelope,
        calls this method, and wraps the returned string in a ``ChatMessage``
        reply.

        Parameters
        ----------
        text
            Natural-language blood request, e.g.
            ``"Need 5 units B+ whole blood within 72 hours"`` (Normal) or
            ``"EMERGENCY need 5 units O- within 30 minutes"`` (Emergency).
        now
            Reference timestamp for deadline / eligibility calculations.
        order_id
            Optional deterministic order ID. Auto-generated if omitted as a
            human-readable ``ORD-{HOSP}-{YYYYMMDD}-{SEQ}`` id (Issue 008). Each
            chat request gets a distinct order (Issue 010) — the fixed
            ``order-normal``/``order-emergency`` ids are no longer reused.
        idempotency_key
            Optional idempotency key (Issue 010). When set, a retried message
            carrying the same key replays the existing order instead of creating
            a duplicate (and re-authorizing a duplicate payment).

        Returns
        -------
        str
            Concise status text suitable for an ASI:One reply. Covers allocation,
            donor, custody, capture, and escalation outcomes.
        """
        agent_log(self.name, f"ASI:One chat received: {text!r}")

        # Issue 032: Route through LLMAgent when LLM mode is enabled
        try:
            from lifelink.llm.flags import llm_hospital_enabled

            if llm_hospital_enabled():
                return self._handle_chat_with_llm(text, now, order_id, idempotency_key)
        except ImportError:
            # llm module not available, fall through to deterministic path
            pass

        # Step 1: Normalize + detect mode.

        # Step 1: Normalize + detect mode.
        try:
            request = normalize_request(text, now, self.hospital_id)
        except NormalizationError as err:
            agent_log(self.name, f"Normalization failed: {err}")
            return (
                "I could not parse that blood request. Please include blood type, "
                "unit count, and a deadline, e.g. "
                "'Need 5 units B+ whole blood within 72 hours' "
                "or 'EMERGENCY need 5 units O- within 30 minutes'."
            )

        is_emergency = request.mode is OrderMode.EMERGENCY
        # Every chat request gets a distinct persisted order (Issue 010). An
        # explicit ``order_id`` (tests) wins; otherwise a human-readable
        # ``ORD-{HOSP}-{YYYYMMDD}-{SEQ}`` id is generated (Issue 008) so the
        # ASI:One reply and logs show a self-describing, collision-safe id.
        oid = order_id or IdGenerator(self._repos).next_order_id(request.hospital_id, now)
        agent_log(
            self.name,
            f"Normalized: {request.blood_type.value} {request.units_needed}u "
            f"{request.component.value} mode={request.mode.value} -> order {oid}",
        )

        # Step 2: Run the appropriate flow + downstream phases.
        if is_emergency:
            return self._run_emergency_chat(request, text, now, oid, idempotency_key)
        return self._run_normal_chat(request, text, now, oid, idempotency_key)

    def _handle_chat_with_llm(
        self,
        text: str,
        now: datetime,
        order_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> str:
        """Handle chat using LLMAgent when LLM mode is enabled.

        Routes the conversation through the LLM agent while maintaining
        compatibility with the existing deterministic fallback.

        Parameters
        ----------
        text
            The user's message text.
        now
            Reference timestamp for deadline calculations.
        order_id
            Optional order ID.
        idempotency_key
            Optional idempotency key.

        Returns
        -------
        str
            The agent's response.
        """
        try:
            from lifelink.llm import LLMAgent

            # Create a conversation ID from order_id or generate one
            conversation_id = order_id or f"conv-{self.hospital_id}-{now.strftime('%Y%m%d%H%M%S')}"

            # Create LLMAgent instance
            llm_agent = LLMAgent(
                agent_type="hospital",
                instance_id=self.hospital_id,
                repos=self._repos,
            )

            # Handle the conversation through LLM
            response = llm_agent.handle(conversation_id, text)

            agent_log(self.name, f"LLM agent response: {response}")
            return response

        except Exception as e:
            agent_log(self.name, f"LLM agent error, falling back to deterministic: {e}")
            # Fall back to deterministic path on any error
            # Re-run the normalization and flow
            try:
                request = normalize_request(text, now, self.hospital_id)
            except Exception:
                return (
                    "I could not parse that blood request. Please include blood type, "
                    "unit count, and a deadline."
                )

            is_emergency = request.mode is OrderMode.EMERGENCY
            oid = order_id or IdGenerator(self._repos).next_order_id(request.hospital_id, now)

            if is_emergency:
                return self._run_emergency_chat(request, text, now, oid, idempotency_key)
            return self._run_normal_chat(request, text, now, oid, idempotency_key)

    def _run_normal_chat(
        self,
        request,
        text: str,
        now: datetime,
        oid: str,
        idempotency_key: str | None = None,
    ) -> str:
        """Run the full Normal SLA flow and return a branded card reply.

        Delegates orchestration to the Orchestrator Agent (state authority);
        the Hospital Agent only normalizes the request and renders the reply
        via the shared presentation module (Issue 009).
        """
        result = self._orchestrator.run_normal_flow(
            text,
            now,
            hospital_id=self.hospital_id,
            order_id=oid,
            gateway=self._gateway,
            idempotency_key=idempotency_key,
        )

        order = result.order
        mode = order.mode
        cards: list[str] = []

        # Stage 1 — request received.
        cards.append(
            render_received(
                order_id=order.id,
                mode=mode,
                blood_type=request.blood_type.value,
                component=request.component.value,
                units_needed=request.units_needed,
                deadline_iso=request.deadline.isoformat(),
                hospital_stock=result.hospital_stock,
                balance=result.balance,
            )
        )

        # Stage 2 — discovery & negotiation (incl. donor decisions).
        center_ids = [c.center_id for c in result.candidates]
        cards.append(
            render_negotiating(
                order_id=order.id,
                mode=mode,
                center_ids=center_ids,
                donor_decisions=result.donor_decisions,
            )
        )

        # Issue 011: narrate the (networked or local-fallback) Center
        # negotiation handoffs — RFQ -> Offer -> Accept/Reject — into the
        # transcript alongside the branded cards. The Orchestrator stores the
        # last NegotiationOutcome from run_normal_flow Step 2.
        negotiation = self._orchestrator.last_negotiation
        if negotiation is not None and getattr(negotiation, "narration", None):
            narr_lines = ["Negotiation handoffs:"]
            narr_lines.extend(f"  {n}" for n in negotiation.narration)
            chosen = getattr(negotiation.result, "chosen", None)
            if chosen is not None:
                narr_lines.append(
                    f"Chosen center: {chosen.center_id} "
                    f"(${chosen.price_per_unit}/u, ETA {chosen.eta_minutes}min, "
                    f"sla={chosen.sla_tier})."
                )
            mode_label = (
                "networked" if getattr(negotiation, "networked", False) else "local fallback"
            )
            narr_lines.append(f"Negotiation mode: {mode_label}.")
            narr_lines.append("Filled from:")
            for line in result.allocation_lines:
                narr_lines.append(
                    f"- {line.center_id}: {line.units}u {line.source.value} "
                    f"@ ${line.price_per_unit}/u"
                )
            cards.append("\n".join(narr_lines))

        # Stage 3 — allocated (with ALC- ids + money total).
        total_units = sum(ln.units for ln in result.allocation_lines)
        line_views = self._allocation_line_views(order.id, result.allocation_lines)
        cards.append(
            render_allocated(
                order_id=order.id,
                mode=mode,
                total_units=total_units,
                center_count=len(result.allocation_lines),
                lines=line_views,
            )
        )

        # Issue 022 — post a Stripe Checkout / Payment Link into the chat so the
        # nurse can authorize the held funds. The link is the human-visible
        # payment slice; capture still runs after custody verification.
        link_amount = self._order_authorized_total(order.id) or sum(
            ln.units * ln.price_per_unit for ln in result.allocation_lines
        )
        payment_link = self._payment_link(order.id, link_amount)
        if payment_link is not None:
            cards.append(
                render_payment_link(
                    order_id=order.id,
                    mode=mode,
                    amount=link_amount,
                    url=payment_link,
                )
            )

        # Phase 2: lab result -> release reserve (folded in as a status line;
        # not a separate card stage per Issue 009).
        if result.next_event == "LAB_RESULT_RECEIVED":
            lab = self._orchestrator.run_lab_result_phase(order.id, now)
            cards.append(
                f"- 🧪 Lab result: {len(lab.advanced_lifecycles)}u advanced from "
                f"testing, {len(lab.released_reserves)} reserve unit(s) released."
            )

        # Stage 5 — custody dispatch/receive/verify (delegated to Orchestrator).
        verify_results = self._orchestrator.run_custody_phase(order.id, now)
        verify_count = sum(1 for r in verify_results if r.ok)
        cards.append(
            render_custody(
                order_id=order.id,
                mode=mode,
                verified_count=verify_count,
            )
        )

        # Stage 4 — payment capture (delegated to Orchestrator).
        capture_results = self._orchestrator.run_payment_capture_phase(
            order.id,
            gateway=self._gateway,
            now=now,
        )
        captured = sum(1 for r in capture_results if r.status == "captured")
        cancelled = sum(1 for r in capture_results if r.status in ("voided", "cancelled"))
        cards.append(
            render_payment(
                order_id=order.id,
                mode=mode,
                captured=captured,
                cancelled=cancelled,
                captured_amount=self._captured_total(order.id),
                payment_link=payment_link,
                payment_status=self._payment_status_label(order.id),
            )
        )

        # Phase 5: courier transport + on-chain FET payment (Issue 012).
        courier_line = self._run_courier_phase_chat(order.id, now)
        if courier_line is not None:
            cards.append(courier_line)

        # Issue 021 — Lab expedited-testing FET payment (Center pays Lab). Off
        # the critical path: when no lab agent / ledger is wired this is a no-op
        # and the existing chat suite stays unchanged.
        lab_line = self._run_lab_phase_chat(order.id, now)
        if lab_line is not None:
            cards.append(lab_line)

        # Phase 6: premade Agentverse weather-agent enrichment (Issue 018).
        # Off the critical path — a clearly-labeled supplementary line. Timeouts
        # and errors are swallowed; the main flow is unchanged either way.
        enrichment_line = self._run_premade_enrichment_chat(order.id)
        if enrichment_line is not None:
            cards.append(enrichment_line)

        # Stage 6 — complete.
        events = self._repos.events.count({"order_id": order.id})
        receipts = self._repos.receipts.count({"order_id": order.id})
        cards.append(
            render_complete(
                order_id=order.id,
                mode=mode,
                events=events,
                receipts=receipts,
                total_amount=self._captured_total(order.id),
            )
        )

        return "\n\n".join(cards)

    def _run_emergency_chat(
        self,
        request,
        text: str,
        now: datetime,
        oid: str,
        idempotency_key: str | None = None,
    ) -> str:
        """Run the full Emergency QSLA flow and return a branded card reply.

        Delegates orchestration to the Orchestrator Agent (state authority).
        Renders the reply via the shared presentation module (Issue 009).
        """
        result = self._orchestrator.run_emergency_flow(
            text,
            now,
            hospital_id=self.hospital_id,
            order_id=oid,
            gateway=self._gateway,
            idempotency_key=idempotency_key,
        )

        order = result.order
        mode = order.mode
        cards: list[str] = []

        # Stage 1 — request received.
        cards.append(
            render_received(
                order_id=order.id,
                mode=mode,
                blood_type=request.blood_type.value,
                component=request.component.value,
                units_needed=request.units_needed,
                deadline_iso=request.deadline.isoformat(),
                hospital_stock=result.hospital_stock,
                balance=result.balance,
            )
        )

        # Stage 2 — discovery & negotiation (emergency: pre-tested stock only).
        center_ids = [c.center_id for c in result.candidates]
        cards.append(
            render_negotiating(
                order_id=order.id,
                mode=mode,
                center_ids=center_ids,
            )
        )

        # Issue 021 — Broadcast emergency-RFQ FET payment (Hospital pays
        # Broadcast agent to fan out the RFQ to all centers). Runs right after
        # the negotiation/discovery stage so the fan-out is narrated alongside
        # the centers contacted. Off the critical path: when no broadcast agent
        # / ledger is wired this is a no-op and the existing chat suite stays
        # unchanged.
        broadcast_line = self._run_broadcast_phase_chat(order.id, now, center_ids)
        if broadcast_line is not None:
            cards.append(broadcast_line)

        # Stage 3/7 — allocated, or partial fulfillment + escalation.
        line_views = self._allocation_line_views(order.id, result.allocation_lines)
        if result.units_escalated > 0:
            cards.append(
                render_partial_escalation(
                    order_id=order.id,
                    units_filled=result.units_filled,
                    units_escalated=result.units_escalated,
                    lines=line_views,
                )
            )
        else:
            cards.append(
                render_allocated(
                    order_id=order.id,
                    mode=mode,
                    total_units=result.units_filled,
                    center_count=len(result.allocation_lines),
                    lines=line_views,
                )
            )

        # Issue 022 — post a Stripe Checkout / Payment Link into the chat so the
        # nurse can authorize the held funds. The link is the human-visible
        # payment slice; capture still runs after custody verification.
        link_amount = self._order_authorized_total(order.id) or sum(
            ln.units * ln.price_per_unit for ln in result.allocation_lines
        )
        payment_link = self._payment_link(order.id, link_amount)
        if payment_link is not None:
            cards.append(
                render_payment_link(
                    order_id=order.id,
                    mode=mode,
                    amount=link_amount,
                    url=payment_link,
                )
            )

        # Stage 5 — custody dispatch/receive + Stage 4 — payment capture
        # (delegated to the Orchestrator's emergency dispatch phase).
        if result.next_event == "DISPATCH":
            dispatch = self._orchestrator.run_emergency_dispatch_phase(
                order.id,
                now,
                hospital_id=self.hospital_id,
                gateway=self._gateway,
            )
            cards.append(
                render_custody(
                    order_id=order.id,
                    mode=mode,
                    verified_count=len(dispatch.verified_unit_ids),
                )
            )
            captured = len(dispatch.captured_payments)
            cancelled = len(dispatch.cancelled_payments)
            cards.append(
                render_payment(
                    order_id=order.id,
                    mode=mode,
                    captured=captured,
                    cancelled=cancelled,
                    captured_amount=self._captured_total(order.id),
                    payment_link=payment_link,
                    payment_status=self._payment_status_label(order.id),
                )
            )

        # Phase 5: courier transport + on-chain FET payment (Issue 012).
        courier_line = self._run_courier_phase_chat(order.id, now)
        if courier_line is not None:
            cards.append(courier_line)

        # Issue 021 — Lab expedited-testing FET payment (Center pays Lab). Off
        # the critical path: when no lab agent / ledger is wired this is a no-op
        # and the existing chat suite stays unchanged.
        lab_line = self._run_lab_phase_chat(order.id, now)
        if lab_line is not None:
            cards.append(lab_line)

        # Phase 6: premade Agentverse weather-agent enrichment (Issue 018).
        # Off the critical path — a clearly-labeled supplementary line. Timeouts
        # and errors are swallowed; the main flow is unchanged either way.
        enrichment_line = self._run_premade_enrichment_chat(order.id)
        if enrichment_line is not None:
            cards.append(enrichment_line)

        # Stage 6 — complete.
        events = self._repos.events.count({"order_id": order.id})
        receipts = self._repos.receipts.count({"order_id": order.id})
        cards.append(
            render_complete(
                order_id=order.id,
                mode=mode,
                events=events,
                receipts=receipts,
                total_amount=self._captured_total(order.id),
            )
        )

        return "\n\n".join(cards)

    # ------------------------------------------------------------------ #
    # Courier transport + on-chain FET payment (Issue 012)
    # ------------------------------------------------------------------ #

    def _run_courier_phase_chat(self, order_id: str, now: datetime) -> str | None:
        """Run the courier payment phase and render a concise ASI:One line.

        Returns ``None`` when no courier/ledger is wired (the existing chat
        suite stays unchanged). Otherwise runs the phase and returns a single
        line showing the FET amount, courier id, tx hash, and a labeled
        ``simulated`` marker when the on-chain settlement fell back.
        """
        if self._courier is None or self._fet_ledger is None:
            return None
        result: CourierPaymentResult = self._orchestrator.run_courier_payment_phase(
            order_id,
            now,
            courier=self._courier,
            ledger=self._fet_ledger,
            hospital_id=self.hospital_id,
        )
        return _render_courier_line(result)

    # ------------------------------------------------------------------ #
    # Lab + Broadcast FET service agents (Issue 021)
    # ------------------------------------------------------------------ #

    def _run_lab_phase_chat(self, order_id: str, now: datetime) -> str | None:
        """Run the Lab expedited-testing FET payment phase and render a chat line.

        Returns ``None`` when no lab agent / ledger is wired (the existing chat
        suite stays unchanged). Otherwise pays the Lab agent for expedited
        testing of the order's in-testing fresh units and returns a single line
        showing the FET amount, lab id, tx hash, and a labeled ``simulated``
        marker when the on-chain settlement fell back.
        """
        if self._lab_agent is None or self._fet_ledger is None:
            return None
        # Count units currently in testing for this order (fresh donations that
        # would benefit from expedited testing).
        from lifelink.domain.enums import UnitLifecycleState

        lifecycles = self._repos.units_lifecycle.list({"order_id": order_id})
        in_testing = [lc for lc in lifecycles if lc.state is UnitLifecycleState.TESTING]
        if not in_testing:
            return None
        # Attribute the testing units to the first center on the order.
        allocation = self._repos.allocations.get(in_testing[0].allocation_id)
        center_id = allocation.center_id if allocation is not None else "center-1"
        try:
            result = self._lab_agent.pay_for_testing(
                self._repos,
                order_id=order_id,
                center_id=center_id,
                units=len(in_testing),
                now=now,
                ledger=self._fet_ledger,
            )
        except Exception as err:  # noqa: BLE001 — fail-safe: never break the flow
            agent_log(self.name, f"Lab phase failed (swallowed): {err}")
            return None
        if not result.narration:
            return None
        return "\n".join(result.narration)

    def _run_broadcast_phase_chat(
        self,
        order_id: str,
        now: datetime,
        center_ids: list[str],
    ) -> str | None:
        """Run the Broadcast emergency-RFQ FET payment phase and render a chat line.

        Returns ``None`` when no broadcast agent / ledger is wired (the existing
        chat suite stays unchanged), or when there are no centers to fan out to.
        Otherwise pays the Broadcast agent to fan out an emergency RFQ to all
        centers and returns a single line showing the FET amount, broadcast id,
        tx hash, and a labeled ``simulated`` marker when the on-chain settlement
        fell back.
        """
        if self._broadcast_agent is None or self._fet_ledger is None:
            return None
        if not center_ids:
            return None
        try:
            result = self._broadcast_agent.pay_for_broadcast(
                self._repos,
                order_id=order_id,
                hospital_id=self.hospital_id,
                center_ids=center_ids,
                now=now,
                ledger=self._fet_ledger,
            )
        except Exception as err:  # noqa: BLE001 — fail-safe: never break the flow
            agent_log(self.name, f"Broadcast phase failed (swallowed): {err}")
            return None
        if not result.narration:
            return None
        return "\n".join(result.narration)

    # ------------------------------------------------------------------ #
    # Premade Agentverse weather-agent enrichment (Issue 018)
    # ------------------------------------------------------------------ #

    def _run_premade_enrichment_chat(self, order_id: str) -> str | None:
        """Run the premade weather-agent enrichment and render a chat line.

        Returns ``None`` when no enrichment config is wired (the existing chat
        suite stays unchanged), when ``uagents`` is not installed, or when the
        premade agent times out / errors. In every one of those cases the main
        flow proceeds completely unchanged — the enrichment is supplementary
        only and OFF the critical path.

        When the round-trip succeeds, returns a single, clearly-labeled
        ``Supplementary (...)`` line attributing the source premade Agentverse
        agent + protocol.
        """
        config = self._premade_enrichment
        if config is None or not config.target_address:
            return None
        request = WeatherEnrichmentRequest(
            order_id=order_id,
            location=config.location,
        )
        try:
            outcome: EnrichmentOutcome = run_premade_enrichment_over_bus(
                request,
                target_address=config.target_address,
                timeout=config.timeout,
            )
        except ImportError:
            # uagents not installed — offline-safe: drop the enrichment.
            agent_log(self.name, "Premade enrichment skipped: uagents not installed.")
            return None
        except Exception as err:  # noqa: BLE001 — fail-safe: never break the flow
            agent_log(self.name, f"Premade enrichment failed (swallowed): {err}")
            return None
        if outcome.report is None:
            agent_log(
                self.name,
                f"Premade enrichment unavailable: {outcome.fallback_reason}",
            )
            return None
        line = render_enrichment_line(outcome, config)
        return line or None


def _render_courier_line(result: CourierPaymentResult) -> str:
    """Format a courier FET payment result as a single ASI:One chat line.

    Issue 017: also narrates the ETA provenance — whether the courier ETA came
    from the Geo/Maps MCP (``mcp``), the seeded offline fallback (``seeded``),
    or the courier's static default (``static``) — so the ASI:One transcript
    shows the MCP path where it influenced the quoted ETA.
    """
    if result.status == "skipped":
        return "Courier: no units dispatched — no transport fee."
    if result.status == "declined":
        reasons = ", ".join(result.declined_reasons) if result.declined_reasons else ""
        suffix = f" ({reasons})" if reasons else ""
        return f"Courier: {result.courier_id} declined transport{suffix}."
    marker = " [SIMULATED]" if result.simulated else ""
    # Issue 017 — narrate the ETA source. ``mcp`` = real Geo/Maps MCP server
    # over stdio; ``seeded`` = offline fallback; ``static`` = courier default.
    if result.eta_source == "mcp":
        eta_note = f" ETA {result.eta_minutes}min via Geo/Maps MCP"
    elif result.eta_source == "seeded":
        eta_note = f" ETA {result.eta_minutes}min (seeded geo fallback)"
    else:
        eta_note = f" ETA {result.eta_minutes}min"
    return (
        f"Courier: paid {result.amount_fet} FET to {result.courier_id} "
        f"for {result.units}u transport (tx {result.tx_hash}){marker}.{eta_note}"
    )
