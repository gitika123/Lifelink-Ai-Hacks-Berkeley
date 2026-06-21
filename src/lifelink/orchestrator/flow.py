"""Normal SLA and Emergency QSLA orchestration flows for LifeLink.

``run_normal_order`` is the primary Normal demo path:

1. Normalize the request (free text or structured dict).
2. Check hospital stock and compute the external balance.
3. Discover candidate centers and build inventory snapshots.
4. Run ``allocate_normal`` (feasibility filter + cheapest-first).
5. For fresh-donation lines: ask the Donor Personal Agent to accept.
6. Create equal tested-stock reserve hedges (AVAILABLE -> RESERVED).
7. Write allocations, unit lifecycles, events, and notifications to repos.
8. Authorize stub payment per allocation.
9. Return a structured result with the next required event.

``handle_lab_result`` advances fresh-donation units through testing dwell when
``LAB_RESULT_RECEIVED`` is emitted, releasing the reserve hedge and preparing
for dispatch/receive (Issue 004 custody hooks).

``run_emergency_order`` is the Emergency Quick SLA demo path (Issue 006):

1. Normalize the request (typed fallback always works; voice is optional).
2. Check hospital stock and compute the external balance.
3. Discover candidate centers and build inventory snapshots.
4. Run ``allocate_emergency`` (fastest-first by Quick SLA ETA, pre-tested stock
   only, price ignored). Fresh donation is NEVER used.
5. Partial fulfillment: dispatch whatever is available immediately.
6. Escalation state + clear logging for any unfilled units.
7. Authorize stub payment per filled allocation.
8. Return a structured result with the next required event (DISPATCH).

``handle_emergency_dispatch`` runs custody dispatch/receive for delivered units
and finalizes payment capture — reusing the existing custody + payment boundary,
not duplicating it.

All state reads/writes go through the repository layer. No direct MongoDB,
Stripe, ASI:One, or Agentverse calls are made.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from dataclasses import replace as dataclass_replace
from datetime import datetime
from typing import TYPE_CHECKING

from lifelink.domain.allocation import allocate_emergency, allocate_normal
from lifelink.domain.custody import dispatch_unit, receive_unit, verify_chain
from lifelink.domain.enums import (
    AllocationSource,
    AllocationStatus,
    BloodType,
    InventoryState,
    OrderMode,
    OrderStatus,
    ReserveEvent,
    UnitLifecycleState,
)
from lifelink.domain.ids import IdGenerator
from lifelink.domain.models import (
    Allocation,
    AllocationLine,
    BloodRequest,
    CenterCandidate,
    CustodyReceipt,
    Event,
    Order,
    Payment,
    ReserveHedge,
    UnitLifecycle,
)
from lifelink.domain.normalization import normalize_request
from lifelink.domain.reserve import apply_reserve_event
from lifelink.persistence.repositories import LifeLinkRepositories

from .center_offers import build_candidates
from .donor_agent import DonorDecision, find_eligible_donor_for_center
from .inventory_claim import claim_inventory_atomic
from .payment_hook import authorize_allocation, cancel_payment, finalize_capture

if TYPE_CHECKING:
    from lifelink.adapters.payment_gateway import PaymentGateway

# --------------------------------------------------------------------------- #
# Logging
# --------------------------------------------------------------------------- #

def _log(actor: str, message: str) -> None:
    """Print a visible workflow log line for the multi-agent demo."""
    print(f"  [{actor}] {message}")


# --------------------------------------------------------------------------- #
# Result types
# --------------------------------------------------------------------------- #


@dataclass
class NormalOrderResult:
    """Observable outcome of ``run_normal_order``."""

    order: Order
    request: BloodRequest
    hospital_stock: int
    balance: int
    candidates: list[CenterCandidate]
    allocation_lines: list[AllocationLine]
    reserves: list[ReserveHedge]
    donor_decisions: list[DonorDecision]
    payments: list[Payment]
    events: list[Event] = field(default_factory=list)
    next_event: str | None = None


@dataclass
class LabResultResult:
    """Observable outcome of ``handle_lab_result``."""

    order_id: str
    advanced_lifecycles: list[UnitLifecycle]
    released_reserves: list[str]  # inventory unit IDs
    events: list[Event] = field(default_factory=list)
    next_event: str | None = None


@dataclass
class EmergencyOrderResult:
    """Observable outcome of ``run_emergency_order``.

    Emergency QSLA uses pre-tested stock only, sorted fastest-first by Quick SLA
    ETA. Fresh donation is never used. Partial fulfillment is allowed; any
    unfilled units are escalated.
    """

    order: Order
    request: BloodRequest
    hospital_stock: int
    balance: int
    candidates: list[CenterCandidate]
    allocation_lines: list[AllocationLine]
    payments: list[Payment]
    units_filled: int
    units_escalated: int
    events: list[Event] = field(default_factory=list)
    next_event: str | None = None

    @property
    def is_partial(self) -> bool:
        return self.units_filled > 0 and self.units_escalated > 0

    @property
    def escalated(self) -> bool:
        return self.units_escalated > 0


@dataclass
class EmergencyDispatchResult:
    """Observable outcome of ``handle_emergency_dispatch``.

    Custody dispatch/receive receipts are produced for each delivered unit, then
    payment capture is finalized for verified received units (and cancelled for
    any allocation with no received units). Reuses the shared custody + payment
    boundary — does not duplicate it.
    """

    order_id: str
    dispatch_receipts: list[CustodyReceipt]
    receive_receipts: list[CustodyReceipt]
    received_lifecycles: list[UnitLifecycle]
    verified_unit_ids: list[str]
    captured_payments: list[Payment]
    cancelled_payments: list[Payment]
    events: list[Event] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _gen_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def _blood_key(bt: BloodType) -> str:
    return bt.value


def _hospital_stock(repos: LifeLinkRepositories, hospital_id: str, blood_type: BloodType) -> int:
    """Read hospital on-hand stock for a blood type."""
    hospital = repos.hospitals.get(hospital_id)
    if hospital is None:
        return 0
    return hospital.stock.get(_blood_key(blood_type), 0)


# --------------------------------------------------------------------------- #
# Idempotency replay (Issue 010)
# --------------------------------------------------------------------------- #


def _existing_order_for_key(
    repos: LifeLinkRepositories, idempotency_key: str
) -> Order | None:
    """Return the persisted order for an idempotency key, if any."""
    matches = repos.orders.list({"idempotency_key": idempotency_key})
    return matches[0] if matches else None


def _replay_normal_order(
    repos: LifeLinkRepositories, idempotency_key: str, now: datetime
) -> NormalOrderResult | None:
    """Rebuild a NormalOrderResult from a previously-persisted idempotent order.

    No new orders, allocations, or payments are written. Returns ``None`` when no
    order exists for ``idempotency_key`` (so the caller proceeds with creation).
    """
    order = _existing_order_for_key(repos, idempotency_key)
    if order is None:
        return None

    allocations = repos.allocations.list({"order_id": order.id})
    allocation_lines = [
        AllocationLine(
            center_id=a.center_id,
            units=a.units,
            sla_tier=a.sla_tier,
            source=a.source,
            price_per_unit=a.rate,
            eta_hours=0.0,
            status=a.status,
        )
        for a in allocations
    ]
    payments = repos.payments.list({"order_id": order.id})
    reserves = [
        ReserveHedge(center_id=a.center_id, units=a.units, for_order_id=order.id)
        for a in allocations
        if a.source is AllocationSource.FRESH
    ]
    request = BloodRequest(
        hospital_id=order.hospital_id,
        blood_type=order.blood_type,
        component=order.component,
        units_needed=order.units_needed,
        deadline=order.deadline,
        mode=order.mode,
    )
    return NormalOrderResult(
        order=order,
        request=request,
        hospital_stock=0,
        balance=order.units_needed,
        candidates=[],
        allocation_lines=allocation_lines,
        reserves=reserves,
        donor_decisions=[],
        payments=payments,
        events=[],
        next_event=None,
    )


def _replay_emergency_order(
    repos: LifeLinkRepositories, idempotency_key: str, now: datetime
) -> EmergencyOrderResult | None:
    """Rebuild an EmergencyOrderResult from a previously-persisted idempotent order."""
    order = _existing_order_for_key(repos, idempotency_key)
    if order is None:
        return None

    allocations = repos.allocations.list({"order_id": order.id})
    allocation_lines = [
        AllocationLine(
            center_id=a.center_id,
            units=a.units,
            sla_tier=a.sla_tier,
            source=a.source,
            price_per_unit=a.rate,
            eta_hours=0.0,
            status=a.status,
        )
        for a in allocations
    ]
    payments = repos.payments.list({"order_id": order.id})
    units_filled = sum(a.units for a in allocations)
    request = BloodRequest(
        hospital_id=order.hospital_id,
        blood_type=order.blood_type,
        component=order.component,
        units_needed=order.units_needed,
        deadline=order.deadline,
        mode=order.mode,
    )
    return EmergencyOrderResult(
        order=order,
        request=request,
        hospital_stock=0,
        balance=order.units_needed,
        candidates=[],
        allocation_lines=allocation_lines,
        payments=payments,
        units_filled=units_filled,
        units_escalated=max(order.units_needed - units_filled, 0),
        events=[],
        next_event=None,
    )


# --------------------------------------------------------------------------- #
# Main flow
# --------------------------------------------------------------------------- #


def run_normal_order(
    repos: LifeLinkRepositories,
    raw_request: str | dict,
    now: datetime,
    hospital_id: str | None = None,
    order_id: str | None = None,
    gateway: PaymentGateway | None = None,
    idempotency_key: str | None = None,
) -> NormalOrderResult:
    """Run the full Normal SLA fresh-donation orchestration flow.

    Parameters
    ----------
    repos
        Repository bundle (dry-run or MongoDB-backed).
    raw_request
        Free-text request or structured dict (see ``normalize_request``).
    now
        Reference timestamp for deadline / eligibility calculations.
    hospital_id
        Required when ``raw_request`` is free text.
    order_id
        Optional order ID (auto-generated if omitted).
    gateway
        Optional :class:`PaymentGateway`. When supplied, ``authorize_allocation``
        creates a real manual-capture PaymentIntent hold and stores the
        PaymentIntent ID on each ``Payment``. When ``None`` (the default, used by
        tests) the stub path runs with ``payment_intent_id=None``. The gateway is
        injected here — never imported or created inside this module.
    idempotency_key
        Optional idempotency key (Issue 010). When set and an order already
        exists for this key, the existing order is replayed (no duplicate order,
        allocation, or payment is written). A retried chat message carrying the
        same key therefore yields one order/charge, not two.
    """
    events: list[Event] = []

    # -- Idempotency guard: replay an existing order instead of double-charging. #
    if idempotency_key is not None:
        replayed = _replay_normal_order(repos, idempotency_key, now)
        if replayed is not None:
            _log("Orchestrator", f"Idempotent replay for key={idempotency_key} "
                f"-> order {replayed.order.id} (no duplicate writes).")
            return replayed

    # -- Step 1: Normalize request ------------------------------------------ #
    request = normalize_request(raw_request, now, hospital_id)
    _log("HospitalAgent", f"Normalized request: {request.blood_type.value} "
        f"{request.units_needed}u {request.component.value} "
        f"mode={request.mode.value} deadline={request.deadline.isoformat()}")

    # Order id: an explicit id wins (tests / deterministic fixtures). Otherwise
    # generate a human-readable ORD-{HOSP}-{YYYYMMDD}-{SEQ} id (Issue 008). The
    # generator scans persisted orders so repeated requests get a monotonically
    # increasing, collision-safe sequence.
    id_gen = IdGenerator(repos)
    oid = order_id or id_gen.next_order_id(request.hospital_id, now)

    # -- Step 2: Hospital stock check --------------------------------------- #
    hospital_stock = _hospital_stock(repos, request.hospital_id, request.blood_type)
    balance = max(request.units_needed - hospital_stock, 0)
    _log("HospitalAgent", f"On-hand stock: {hospital_stock} | External balance needed: {balance}")

    if balance <= 0:
        _log("HospitalAgent", "Hospital stock covers the request — no external order needed.")
        order = Order(
            id=oid,
            hospital_id=request.hospital_id,
            blood_type=request.blood_type,
            units_needed=request.units_needed,
            deadline=request.deadline,
            mode=request.mode,
            status=OrderStatus.FULFILLED,
            idempotency_key=idempotency_key,
        )
        repos.orders.replace(order)
        events.append(_evt(oid, "ORDER_FULFILLED_FROM_STOCK", "hospital-agent", now))
        repos.events.insert(events[-1])
        return NormalOrderResult(
            order=order,
            request=request,
            hospital_stock=hospital_stock,
            balance=0,
            candidates=[],
            allocation_lines=[],
            reserves=[],
            donor_decisions=[],
            payments=[],
            events=events,
            next_event=None,
        )

    # -- Step 3: Create order ----------------------------------------------- #
    order = Order(
        id=oid,
        hospital_id=request.hospital_id,
        blood_type=request.blood_type,
        units_needed=balance,
        deadline=request.deadline,
        mode=request.mode,
        status=OrderStatus.CREATED,
        idempotency_key=idempotency_key,
    )
    repos.orders.replace(order)
    events.append(_evt(oid, "ORDER_CREATED", "hospital-agent", now, {"balance": balance}))
    repos.events.insert(events[-1])
    _log("Orchestrator", f"Order {oid} created for {balance}u {request.blood_type.value}")

    # -- Step 4: Discover centers & build candidates ------------------------ #
    candidates = build_candidates(repos, request, now)
    for c in candidates:
        _log("Orchestrator", f"Center {c.center_id}: "
            f"stock={c.normal_units_available} "
            f"price={c.normal_price_per_unit} "
            f"eta={c.normal_eta_hours}h "
            f"donor={'yes' if c.has_eligible_donor else 'no'} "
            f"fresh_price={c.fresh_price()}")

    # -- Step 5: Allocate --------------------------------------------------- #
    # Build a balance-adjusted request so allocation targets only the external
    # shortfall, not the original full request amount.
    balance_request = dataclass_replace(request, units_needed=balance)
    alloc_result = allocate_normal(balance_request, candidates, now)
    _log("Orchestrator", f"Allocation: filled={alloc_result.units_filled} "
        f"unfilled={alloc_result.units_unfilled} "
        f"lines={len(alloc_result.lines)} "
        f"reserves={len(alloc_result.reserves)}")

    order.status = OrderStatus.ALLOCATED
    repos.orders.replace(order)
    events.append(_evt(oid, "ORDER_ALLOCATED", "orchestrator", now, {
        "lines": len(alloc_result.lines),
        "units_filled": alloc_result.units_filled,
    }))
    repos.events.insert(events[-1])

    # -- Step 6: Process each allocation line ------------------------------- #
    donor_decisions: list[DonorDecision] = []
    payments: list[Payment] = []

    for line in alloc_result.lines:
        allocation_id = id_gen.next_allocation_id(oid, line.center_id)
        allocation = Allocation(
            id=allocation_id,
            order_id=oid,
            center_id=line.center_id,
            units=line.units,
            sla_tier=line.sla_tier,
            source=line.source,
            rate=line.price_per_unit,
            status=AllocationStatus.PROPOSED,
        )
        repos.allocations.replace(allocation)
        events.append(_evt(oid, "ALLOCATION_PROPOSED", "orchestrator", now, {
            "allocation_id": allocation_id,
            "center_id": line.center_id,
            "units": line.units,
            "source": line.source.value,
        }))
        repos.events.insert(events[-1])
        _log("Orchestrator", f"Allocation {allocation_id} -> center={line.center_id} "
            f"units={line.units} source={line.source.value} "
            f"price={line.price_per_unit}/u")

        if line.source is AllocationSource.FRESH:
            # Ask the Donor Personal Agent to accept.
            agent, prior_decisions = find_eligible_donor_for_center(
                repos, line.center_id, request, now
            )
            donor_decisions.extend(prior_decisions)

            if agent is not None:
                decision = agent.request_accept(request, oid, now, repos)
                donor_decisions.append(decision)
                _log(f"DonorAgent({decision.donor_id})",
                    f"eligible={decision.eligible} "
                    f"auto_accepted={decision.auto_accepted}")
                if not decision.auto_accepted:
                    _log(f"DonorAgent({decision.donor_id})",
                        f"Rejected: {', '.join(decision.reasons)}")
            else:
                _log("Orchestrator", f"No eligible donor at {line.center_id} "
                    f"— fresh line cannot proceed, will need stock fallback.")

            # Create unit lifecycles for each fresh unit.
            for _ in range(line.units):
                lc_id = _gen_id("unit")
                lc = UnitLifecycle(
                    id=lc_id,
                    order_id=oid,
                    allocation_id=allocation_id,
                    state=UnitLifecycleState.DONOR_INVITED,
                    donor_id=agent.donor_id if agent else None,
                    timestamps={"DONOR_INVITED": now.isoformat()},
                )
                repos.units_lifecycle.replace(lc)

            # Advance lifecycle: DONOR_INVITED -> DONOR_ACCEPTED -> IN_TESTING
            if agent is not None and donor_decisions[-1].auto_accepted:
                lifecycles = repos.units_lifecycle.list({
                    "order_id": oid,
                    "allocation_id": allocation_id,
                })
                for lc in lifecycles:
                    lc.state = UnitLifecycleState.DONOR_ACCEPTED
                    lc.timestamps["DONOR_ACCEPTED"] = now.isoformat()
                    repos.units_lifecycle.replace(lc)
                events.append(_evt(oid, "DONOR_ACCEPTED", f"donor-agent-{agent.donor_id}", now, {
                    "allocation_id": allocation_id,
                    "units": line.units,
                }))
                repos.events.insert(events[-1])
                _log(f"DonorAgent({agent.donor_id})",
                    f"Auto-accepted {line.units}u fresh donation invite.")

                # Advance to IN_TESTING (donor donated + lab testing begins).
                for lc in lifecycles:
                    lc.state = UnitLifecycleState.IN_TESTING
                    lc.timestamps["IN_TESTING"] = now.isoformat()
                    repos.units_lifecycle.replace(lc)
                events.append(_evt(oid, "UNITS_IN_TESTING", "orchestrator", now, {
                    "allocation_id": allocation_id,
                    "units": line.units,
                }))
                repos.events.insert(events[-1])
                _log("Orchestrator", f"{line.units}u in testing at {line.center_id}.")

            # Create reserve hedge: atomically claim tested stock as a fallback
            # for the fresh-donation line (AVAILABLE -> RESERVED). The atomic
            # claim means a concurrent order cannot double-reserve the same unit.
            reserved_units = claim_inventory_atomic(
                repos, line.center_id, request.blood_type, line.units, oid,
                reserve=True,
            )
            if reserved_units < line.units:
                _log("Orchestrator", f"Reserve hedge partial: claimed {reserved_units}/"
                    f"{line.units}u at {line.center_id} (contention).")
            else:
                _log("Orchestrator", f"Reserve hedge: {reserved_units}u "
                    f"AVAILABLE -> RESERVED for order {oid} at {line.center_id}")
            events.append(_evt(oid, "RESERVE_HEDGE_CREATED", "orchestrator", now, {
                "center_id": line.center_id,
                "units": reserved_units,
                "requested": line.units,
            }))
            repos.events.insert(events[-1])

        else:
            # Stock allocation: atomically claim tested stock (AVAILABLE ->
            # COMMITTED) so two concurrent orders cannot reserve the same unit,
            # then create one lifecycle per claimed unit.
            claimed_units = claim_inventory_atomic(
                repos, line.center_id, request.blood_type, line.units, oid,
                reserve=False,
            )
            if claimed_units < line.units:
                _log("Orchestrator", f"Stock claim partial: claimed {claimed_units}/"
                    f"{line.units}u at {line.center_id} (contention).")
            else:
                _log("Orchestrator", f"{claimed_units}u stock committed from {line.center_id}.")
            for _ in range(claimed_units):
                lc_id = _gen_id("unit")
                lc = UnitLifecycle(
                    id=lc_id,
                    order_id=oid,
                    allocation_id=allocation_id,
                    state=UnitLifecycleState.COMMITTED,
                    timestamps={"COMMITTED": now.isoformat()},
                )
                repos.units_lifecycle.replace(lc)

        # -- Step 7: Authorize payment -------------------------------------- #
        payment = authorize_allocation(repos, oid, allocation_id, line, gateway=gateway)
        payments.append(payment)
        _log("PaymentHook", f"Authorized ${payment.authorized_amount} "
            f"for allocation {allocation_id} (status={payment.status.value})")
        events.append(_evt(oid, "PAYMENT_AUTHORIZED", "payment-hook", now, {
            "allocation_id": allocation_id,
            "amount": payment.authorized_amount,
        }))
        repos.events.insert(events[-1])

        # Update allocation status to AUTHORIZED.
        allocation.status = AllocationStatus.AUTHORIZED
        repos.allocations.replace(allocation)

    # -- Step 8: Determine next event --------------------------------------- #
    has_fresh = any(line.source is AllocationSource.FRESH for line in alloc_result.lines)
    next_event = "LAB_RESULT_RECEIVED" if has_fresh else "DISPATCH"

    events.append(_evt(oid, "AWAITING_EVENT", "orchestrator", now, {"next_event": next_event}))
    repos.events.insert(events[-1])
    _log("Orchestrator", f"Next required event: {next_event}")

    return NormalOrderResult(
        order=order,
        request=request,
        hospital_stock=hospital_stock,
        balance=balance,
        candidates=candidates,
        allocation_lines=alloc_result.lines,
        reserves=alloc_result.reserves,
        donor_decisions=donor_decisions,
        payments=payments,
        events=events,
        next_event=next_event,
    )


# --------------------------------------------------------------------------- #
# LAB_RESULT_RECEIVED event handler
# --------------------------------------------------------------------------- #


def handle_lab_result(
    repos: LifeLinkRepositories,
    order_id: str,
    now: datetime,
    event: ReserveEvent = ReserveEvent.LAB_RESULT_RECEIVED,
) -> LabResultResult:
    """Handle a lab-result event for fresh-donation units of an order.

    On ``LAB_RESULT_RECEIVED`` (donor success):
    - Advance unit lifecycles IN_TESTING -> TESTED.
    - Release reserve hedges: RESERVED -> AVAILABLE.

    On ``LAB_RESULT_FAILED`` (optional, after success path is stable):
    - Advance unit lifecycles IN_TESTING -> COMMITTED (reserve takes over).
    - Transition reserve hedges: RESERVED -> COMMITTED.
    """
    events: list[Event] = []
    advanced: list[UnitLifecycle] = []
    released: list[str] = []

    lifecycles = repos.units_lifecycle.list({"order_id": order_id})
    testing_lifecycles = [
        lc for lc in lifecycles if lc.state is UnitLifecycleState.IN_TESTING
    ]

    if not testing_lifecycles:
        _log("Orchestrator", f"No units in testing for order {order_id}.")
        return LabResultResult(order_id=order_id, advanced_lifecycles=[], released_reserves=[])

    _log("Orchestrator", f"Handling {event.value} for {len(testing_lifecycles)} "
        f"units in testing on order {order_id}.")

    # Advance lifecycle states.
    for lc in testing_lifecycles:
        if event is ReserveEvent.LAB_RESULT_RECEIVED:
            lc.state = UnitLifecycleState.TESTED
            lc.timestamps["LAB_RESULT_RECEIVED"] = now.isoformat()
        else:
            lc.state = UnitLifecycleState.COMMITTED
            lc.timestamps["LAB_RESULT_FAILED"] = now.isoformat()
        repos.units_lifecycle.replace(lc)
        advanced.append(lc)

    events.append(_evt(order_id, event.value, "orchestrator", now, {
        "units_advanced": len(advanced),
    }))
    repos.events.insert(events[-1])

    # Resolve reserve hedges.
    inventory = repos.inventory.list({"reserved_for_order_id": order_id})
    reserved_units = [u for u in inventory if u.state is InventoryState.RESERVED]

    for inv in reserved_units:
        new_state = apply_reserve_event(inv.state, event)
        inv.state = new_state
        if event is ReserveEvent.LAB_RESULT_RECEIVED:
            inv.reserved_for_order_id = None
        repos.inventory.replace(inv)
        released.append(inv.id)
        _log("Orchestrator", f"Reserve {inv.id}: RESERVED -> {new_state.value}")

    events.append(_evt(order_id, "RESERVE_RESOLVED", "orchestrator", now, {
        "event": event.value,
        "inventory_ids": released,
    }))
    repos.events.insert(events[-1])

    next_event = "DISPATCH" if event is ReserveEvent.LAB_RESULT_RECEIVED else None
    _log("Orchestrator", f"Next required event: {next_event}")

    return LabResultResult(
        order_id=order_id,
        advanced_lifecycles=advanced,
        released_reserves=released,
        events=events,
        next_event=next_event,
    )


# --------------------------------------------------------------------------- #
# Event helper
# --------------------------------------------------------------------------- #


def _evt(
    order_id: str,
    event_type: str,
    actor_id: str,
    now: datetime,
    payload: dict | None = None,
) -> Event:
    return Event(
        id=_gen_id("evt"),
        order_id=order_id,
        event_type=event_type,
        actor_id=actor_id,
        payload=payload or {},
        timestamp=now.isoformat(),
    )


# --------------------------------------------------------------------------- #
# Emergency QSLA flow (Issue 006)
# --------------------------------------------------------------------------- #


def run_emergency_order(
    repos: LifeLinkRepositories,
    raw_request: str | dict,
    now: datetime,
    hospital_id: str | None = None,
    order_id: str | None = None,
    gateway: PaymentGateway | None = None,
    idempotency_key: str | None = None,
) -> EmergencyOrderResult:
    """Run the Emergency Quick SLA orchestration flow.

    Mirrors ``run_normal_order``'s shape and logging style, but uses the
    Emergency allocation rules: pre-tested stock only, fastest-first by Quick
    SLA ETA, price ignored, fresh donation NEVER used. Partial fulfillment is
    allowed; unfilled units are escalated.

    ``gateway`` is an optional :class:`PaymentGateway` injected by the
    entrypoint. When supplied, real manual-capture PaymentIntent holds are
    created on authorize; when ``None`` the stub path runs (tests default).

    Parameters
    ----------
    repos
        Repository bundle (dry-run or MongoDB-backed).
    raw_request
        Free-text request or structured dict (see ``normalize_request``). The
        typed/structured request must always work; voice (free text) is optional.
    now
        Reference timestamp for deadline calculations.
    hospital_id
        Required when ``raw_request`` is free text.
    order_id
        Optional order ID (auto-generated if omitted).
    idempotency_key
        Optional idempotency key (Issue 010). When set and an order already
        exists for this key, the existing order is replayed (no duplicate order
        or payment is written).
    """
    events: list[Event] = []

    # -- Idempotency guard: replay an existing order instead of double-charging. #
    if idempotency_key is not None:
        replayed = _replay_emergency_order(repos, idempotency_key, now)
        if replayed is not None:
            _log("Orchestrator", f"Idempotent replay for key={idempotency_key} "
                f"-> order {replayed.order.id} (no duplicate writes).")
            return replayed

    # -- Step 1: Normalize request (typed fallback always works) ------------ #
    request = normalize_request(raw_request, now, hospital_id)
    _log("HospitalAgent", f"Normalized EMERGENCY request: {request.blood_type.value} "
        f"{request.units_needed}u {request.component.value} "
        f"mode={request.mode.value} deadline={request.deadline.isoformat()}")
    if request.mode is not OrderMode.EMERGENCY:
        _log("HospitalAgent", f"Coercing mode to emergency for QSLA routing "
            f"(received mode={request.mode.value}).")

    # Emergency timelines require pre-tested stock: fresh donation is excluded.
    _log("Orchestrator", "Fresh donation EXCLUDED for emergency — "
        "timelines require pre-tested stock only (no donor agents, no reserve hedge).")

    # Order id: an explicit id wins (tests / deterministic fixtures). Otherwise
    # generate a human-readable ORD-{HOSP}-{YYYYMMDD}-{SEQ} id (Issue 008).
    id_gen = IdGenerator(repos)
    oid = order_id or id_gen.next_order_id(request.hospital_id, now)

    # -- Step 2: Hospital stock check --------------------------------------- #
    hospital_stock = _hospital_stock(repos, request.hospital_id, request.blood_type)
    balance = max(request.units_needed - hospital_stock, 0)
    _log("HospitalAgent", f"On-hand stock: {hospital_stock} | External balance needed: {balance}")

    if balance <= 0:
        _log("HospitalAgent", "Hospital stock covers the emergency request — "
            "no external order needed.")
        order = Order(
            id=oid,
            hospital_id=request.hospital_id,
            blood_type=request.blood_type,
            units_needed=request.units_needed,
            deadline=request.deadline,
            mode=request.mode,
            status=OrderStatus.FULFILLED,
            idempotency_key=idempotency_key,
        )
        repos.orders.replace(order)
        events.append(_evt(oid, "ORDER_FULFILLED_FROM_STOCK", "hospital-agent", now))
        repos.events.insert(events[-1])
        return EmergencyOrderResult(
            order=order,
            request=request,
            hospital_stock=hospital_stock,
            balance=0,
            candidates=[],
            allocation_lines=[],
            payments=[],
            units_filled=0,
            units_escalated=0,
            events=events,
            next_event=None,
        )

    # -- Step 3: Create order ----------------------------------------------- #
    order = Order(
        id=oid,
        hospital_id=request.hospital_id,
        blood_type=request.blood_type,
        units_needed=balance,
        deadline=request.deadline,
        mode=request.mode,
        status=OrderStatus.CREATED,
        idempotency_key=idempotency_key,
    )
    repos.orders.replace(order)
    events.append(_evt(oid, "ORDER_CREATED", "hospital-agent", now, {
        "balance": balance, "mode": "emergency",
    }))
    repos.events.insert(events[-1])
    _log("Orchestrator", f"Emergency order {oid} created for {balance}u {request.blood_type.value}")

    # -- Step 4: Discover centers & build Quick SLA candidates -------------- #
    candidates = build_candidates(repos, request, now)
    _log("Orchestrator", "Quick SLA candidate offers (price ignored for emergency):")
    for c in candidates:
        _log("Orchestrator", f"  Center {c.center_id}: "
            f"quick_stock={c.quick_units_available} "
            f"eta={c.quick_eta_minutes}min "
            f"price={c.quick_price_per_unit}/u (ignored)")

    # -- Step 5: Allocate — fastest-first, pre-tested stock only ------------ #
    balance_request = dataclass_replace(request, units_needed=balance)
    alloc_result = allocate_emergency(balance_request, candidates)
    _log("Orchestrator", f"Emergency allocation: filled={alloc_result.units_filled} "
        f"escalated={alloc_result.units_escalated} "
        f"lines={len(alloc_result.lines)}")

    # -- Step 6: Process each allocation line ------------------------------- #
    payments: list[Payment] = []
    actual_lines: list[AllocationLine] = []
    actual_filled = 0
    # Start from the planner's escalated count; add any units we fail to claim
    # under contention so the final escalation reflects reality.
    actual_escalated = alloc_result.units_escalated

    for line in alloc_result.lines:
        # Atomically claim pre-tested stock (AVAILABLE -> COMMITTED). Under
        # contention this may return fewer units than planned; the shortfall is
        # re-routed to escalation. Two concurrent orders cannot both claim the
        # same unit because the claim is a single conditional update.
        claimed = claim_inventory_atomic(
            repos, line.center_id, request.blood_type, line.units, oid,
            reserve=False,
        )
        if claimed == 0:
            actual_escalated += line.units
            _log("Orchestrator", f"Stock claim lost at {line.center_id}: "
                f"{line.units}u re-routed to escalation (contention).")
            continue
        if claimed < line.units:
            actual_escalated += line.units - claimed
            _log("Orchestrator", f"Stock claim partial at {line.center_id}: "
                f"claimed {claimed}/{line.units}u (contention).")

        actual_line = dataclass_replace(line, units=claimed)
        actual_lines.append(actual_line)
        actual_filled += claimed

        allocation_id = id_gen.next_allocation_id(oid, line.center_id)
        allocation = Allocation(
            id=allocation_id,
            order_id=oid,
            center_id=line.center_id,
            units=claimed,
            sla_tier=line.sla_tier,
            source=line.source,
            rate=line.price_per_unit,
            status=AllocationStatus.PROPOSED,
        )
        repos.allocations.replace(allocation)
        events.append(_evt(oid, "ALLOCATION_PROPOSED", "orchestrator", now, {
            "allocation_id": allocation_id,
            "center_id": line.center_id,
            "units": claimed,
            "sla_tier": line.sla_tier.value,
            "eta_minutes": int(line.eta_hours * 60),
        }))
        repos.events.insert(events[-1])
        _log("Orchestrator", f"Allocation {allocation_id} -> center={line.center_id} "
            f"units={claimed} sla={line.sla_tier.value} "
            f"eta={int(line.eta_hours * 60)}min (pre-tested stock)")

        # Pre-tested stock: create lifecycles at COMMITTED (no testing dwell).
        for _ in range(claimed):
            lc_id = _gen_id("unit")
            lc = UnitLifecycle(
                id=lc_id,
                order_id=oid,
                allocation_id=allocation_id,
                state=UnitLifecycleState.COMMITTED,
                timestamps={"COMMITTED": now.isoformat()},
            )
            repos.units_lifecycle.replace(lc)
        _log("Orchestrator", f"{claimed}u pre-tested stock committed from {line.center_id} "
            f"— ready for immediate dispatch.")

        # Authorize stub payment (same boundary as Normal flow).
        payment = authorize_allocation(repos, oid, allocation_id, actual_line, gateway=gateway)
        payments.append(payment)
        _log("PaymentHook", f"Authorized ${payment.authorized_amount} "
            f"for allocation {allocation_id} (status={payment.status.value})")
        events.append(_evt(oid, "PAYMENT_AUTHORIZED", "payment-hook", now, {
            "allocation_id": allocation_id,
            "amount": payment.authorized_amount,
        }))
        repos.events.insert(events[-1])

        allocation.status = AllocationStatus.AUTHORIZED
        repos.allocations.replace(allocation)

    # -- Step 7: Escalation state + logging for unfilled units -------------- #
    if actual_escalated > 0:
        order.status = (
            OrderStatus.PARTIALLY_FULFILLED if actual_filled > 0
            else OrderStatus.ESCALATED
        )
        repos.orders.replace(order)
        events.append(_evt(oid, "SHORTAGE_ESCALATED", "orchestrator", now, {
            "units_filled": actual_filled,
            "units_escalated": actual_escalated,
            "blood_type": request.blood_type.value,
        }))
        repos.events.insert(events[-1])
        _log("Orchestrator", f"PARTIAL FULFILLMENT: {actual_filled}u dispatched now, "
            f"{actual_escalated}u UNFILLED — ESCALATING shortage for "
            f"{request.blood_type.value}.")
        _log("Orchestrator", "Escalation: notify regional blood network + hospital blood bank "
            "administrator — same-day fresh donation cannot close this gap.")
    else:
        order.status = OrderStatus.ALLOCATED
        repos.orders.replace(order)
        events.append(_evt(oid, "ORDER_ALLOCATED", "orchestrator", now, {
            "lines": len(actual_lines),
            "units_filled": actual_filled,
        }))
        repos.events.insert(events[-1])
        _log("Orchestrator", f"Emergency order fully allocated: {actual_filled}u.")

    # -- Step 8: Determine next event --------------------------------------- #
    next_event = "DISPATCH" if actual_filled > 0 else None
    events.append(_evt(oid, "AWAITING_EVENT", "orchestrator", now, {"next_event": next_event}))
    repos.events.insert(events[-1])
    _log("Orchestrator", f"Next required event: {next_event}")

    return EmergencyOrderResult(
        order=order,
        request=request,
        hospital_stock=hospital_stock,
        balance=balance,
        candidates=candidates,
        allocation_lines=actual_lines,
        payments=payments,
        units_filled=actual_filled,
        units_escalated=actual_escalated,
        events=events,
        next_event=next_event,
    )


def handle_emergency_dispatch(
    repos: LifeLinkRepositories,
    order_id: str,
    now: datetime,
    hospital_id: str = "hosp-1",
    gateway: PaymentGateway | None = None,
) -> EmergencyDispatchResult:
    """Run custody dispatch/receive + payment capture for an emergency order.

    For each COMMITTED pre-tested unit on the order:
    - Center signs DISPATCH (genesis custody receipt).
    - Hospital signs RECEIVE (chained custody receipt).
    - Verify the chain.
    - Advance the lifecycle to RECEIVED.

    Then for each allocation: finalize capture for verified received units, or
    cancel the payment if no units were received. Reuses the shared custody
    (``dispatch_unit`` / ``receive_unit`` / ``verify_chain``) and payment
    (``finalize_capture`` / ``cancel_payment``) boundaries — does not duplicate them.

    When a ``gateway`` is supplied and the allocation's ``Payment`` carries a
    ``payment_intent_id``, capture is routed through
    ``adapters.finalization.finalize_allocation_payment`` — the custody-gated real
    capture/void (capture verified units once, auto-release the remainder).
    Otherwise the ``finalize_capture`` stub path runs unchanged.
    """
    events: list[Event] = []
    ts = now.isoformat()

    lifecycles = repos.units_lifecycle.list({"order_id": order_id})
    committed = [lc for lc in lifecycles if lc.state is UnitLifecycleState.COMMITTED]

    dispatch_receipts: list[CustodyReceipt] = []
    receive_receipts: list[CustodyReceipt] = []
    received_lifecycles: list[UnitLifecycle] = []
    verified_unit_ids: list[str] = []

    _log("CustodyAgent", f"Emergency dispatch/receive for {len(committed)} "
        f"pre-tested units on order {order_id}.")

    for lc in committed:
        allocation = repos.allocations.get(lc.allocation_id)
        center_id = allocation.center_id if allocation else "unknown"

        # Dispatch from center (genesis receipt).
        dispatch_receipt = dispatch_unit(
            unit_id=lc.id,
            order_id=order_id,
            signer_id=center_id,
            timestamp=ts,
        )
        repos.receipts.insert(dispatch_receipt)
        dispatch_receipts.append(dispatch_receipt)
        _log("CustodyAgent", f"Dispatch {lc.id} from {center_id}: "
            f"hash={dispatch_receipt.hash[:16]}...")

        # Receive at hospital (chained receipt).
        receive_receipt = receive_unit(
            dispatch_receipt=dispatch_receipt,
            signer_id=hospital_id,
            timestamp=ts,
        )
        repos.receipts.insert(receive_receipt)
        receive_receipts.append(receive_receipt)
        _log("CustodyAgent", f"Receive {lc.id} at {hospital_id}: "
            f"hash={receive_receipt.hash[:16]}... "
            f"chained to {receive_receipt.previous_hash[:16]}...")

        # Verify the chain.
        unit_receipts = repos.receipts.list({"unit_id": lc.id, "order_id": order_id})
        verification = verify_chain(unit_receipts)
        if not verification.ok:
            _log("CustodyAgent", f"Chain verification FAILED for {lc.id}: {verification.reason}")
            continue
        verified_unit_ids.append(lc.id)
        _log("CustodyAgent", f"Chain verified OK for {lc.id}.")

        # Advance lifecycle to RECEIVED.
        lc.state = UnitLifecycleState.RECEIVED
        lc.timestamps["DISPATCHED"] = ts
        lc.timestamps["RECEIVED"] = ts
        repos.units_lifecycle.replace(lc)
        received_lifecycles.append(lc)

    events.append(_evt(order_id, "CUSTODY_DISPATCH_RECEIVE", "custody-agent", now, {
        "units_dispatched": len(dispatch_receipts),
        "units_received": len(received_lifecycles),
        "units_verified": len(verified_unit_ids),
    }))
    repos.events.insert(events[-1])

    # Payment capture: finalize for verified received units, cancel otherwise.
    captured_payments: list[Payment] = []
    cancelled_payments: list[Payment] = []
    allocations = repos.allocations.list({"order_id": order_id})

    _log("PaymentHook", f"Finalizing capture for {len(allocations)} emergency allocations.")
    for allocation in allocations:
        alloc_lifecycles = repos.units_lifecycle.list({
            "order_id": order_id,
            "allocation_id": allocation.id,
        })
        received_count = sum(
            1 for lc in alloc_lifecycles if lc.state is UnitLifecycleState.RECEIVED
        )

        if received_count > 0:
            existing = repos.payments.get(f"pay-{allocation.id}")
            if gateway is not None and existing is not None and existing.payment_intent_id:
                # Real custody-gated capture/void: capture verified units once,
                # auto-release (void) the undelivered remainder via the gateway.
                from lifelink.adapters.custody_service import CustodyService
                from lifelink.adapters.finalization import finalize_allocation_payment

                custody = CustodyService(repos)
                unit_ids = [lc.id for lc in alloc_lifecycles]
                finalize_allocation_payment(
                    repos,
                    gateway,
                    custody,
                    order_id=order_id,
                    allocation_id=allocation.id,
                    payment_intent_id=existing.payment_intent_id,
                    allocation_units=allocation.units,
                    price_per_unit=allocation.rate,
                    unit_ids=unit_ids,
                    now=now,
                )
                payment = repos.payments.get(f"pay-{allocation.id}")
            else:
                payment = finalize_capture(repos, order_id, allocation.id, received_count)
            captured_payments.append(payment)
            _log("PaymentHook", f"Captured ${payment.captured_amount} for {received_count}u "
                f"at {allocation.center_id} (status={payment.status.value}).")
            events.append(_evt(order_id, "PAYMENT_CAPTURED", "payment-hook", now, {
                "allocation_id": allocation.id,
                "captured_amount": payment.captured_amount,
                "received_units": received_count,
            }))
            repos.events.insert(events[-1])
            allocation.status = AllocationStatus.FINALIZED
            repos.allocations.replace(allocation)
        else:
            payment = cancel_payment(repos, order_id, allocation.id)
            cancelled_payments.append(payment)
            _log("PaymentHook", f"Cancelled payment for {allocation.center_id} "
                f"(no received units, status={payment.status.value}).")
            events.append(_evt(order_id, "PAYMENT_CANCELLED", "payment-hook", now, {
                "allocation_id": allocation.id,
            }))
            repos.events.insert(events[-1])
            allocation.status = AllocationStatus.CANCELLED
            repos.allocations.replace(allocation)

    return EmergencyDispatchResult(
        order_id=order_id,
        dispatch_receipts=dispatch_receipts,
        receive_receipts=receive_receipts,
        received_lifecycles=received_lifecycles,
        verified_unit_ids=verified_unit_ids,
        captured_payments=captured_payments,
        cancelled_payments=cancelled_payments,
        events=events,
    )
