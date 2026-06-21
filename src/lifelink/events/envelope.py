"""Stable UI event envelope for the read-only event stream API (Issue 013).

The agent critical path writes append-only ``Event`` records (see
``lifelink.domain.models.Event``) with a free-form ``actor_id`` string and a
``payload`` dict. The dashboard (Issue 014) needs a *stable*, documented shape,
so this module maps the internal ``Event`` to an ``EventEnvelope`` that:

* classifies the raw ``actor_id`` into one of five UI actors:
  ``hospital`` | ``center`` | ``donor`` | ``courier`` | ``orchestrator``;
* derives a human-readable ``summary`` from ``event_type`` + ``payload``;
* lifts optional ``amount`` / ``tx_hash`` out of the payload when present.

This module is pure: it never reads from or writes to any store. It is safe to
import from the dashboard, tests, and the agent path alike.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from lifelink.domain.models import Event

# The five UI actor categories. Kept as a tuple so callers can validate/iterate
# without importing an Enum (the dashboard is TS, not Python).
ACTOR_HOSPITAL = "hospital"
ACTOR_CENTER = "center"
ACTOR_DONOR = "donor"
ACTOR_COURIER = "courier"
ACTOR_ORCHESTRATOR = "orchestrator"
ACTOR_CATEGORIES: tuple[str, ...] = (
    ACTOR_HOSPITAL,
    ACTOR_CENTER,
    ACTOR_DONOR,
    ACTOR_COURIER,
    ACTOR_ORCHESTRATOR,
)

# Unknown / unclassifiable actor ids fall back to the orchestrator bucket: the
# orchestrator owns the workflow, so system-side tool actors (payment-hook,
# custody-agent, ...) are presented as orchestrator activity.
DEFAULT_ACTOR = ACTOR_ORCHESTRATOR


@dataclass(frozen=True)
class EventEnvelope:
    """Stable, documented event shape for the dashboard.

    Fields
    ------
    id
        Stable event id (from the append-only log). The dashboard can use it as
        a dedup cursor when reconnecting a live stream.
    order_id
        The order this event belongs to.
    timestamp
        ISO-8601 string (UTC) as written by the agent path, or ``None`` when the
        writer omitted it.
    actor
        One of ``ACTOR_CATEGORIES`` — the UI-facing role that produced the event.
    actor_id
        The raw actor id from the log (e.g. ``donor-agent-donor-2``). Useful for
        tooltips / debugging; not used for layout.
    type
        The event type (e.g. ``ORDER_CREATED``, ``PAYMENT_CAPTURED``).
    summary
        One-line human-readable description derived from type + payload.
    amount
        Optional monetary amount (USD) when the event carries one (e.g. capture
        / authorize / finalize). ``None`` otherwise.
    tx_hash
        Optional on-chain FET transaction hash when the event carries one.
        ``None`` otherwise.
    payload
        The original payload dict, passed through unchanged for the dashboard
        to render extra detail if it wants to.
    """

    id: str
    order_id: str
    timestamp: str | None
    actor: str
    actor_id: str
    type: str
    summary: str
    amount: float | None = None
    tx_hash: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize to a JSON-friendly dict (for HTTP / SSE responses)."""
        return asdict(self)


def classify_actor(actor_id: str) -> str:
    """Map a raw ``actor_id`` string to one of ``ACTOR_CATEGORIES``.

    The agent path uses ids like ``hospital-agent``, ``orchestrator``,
    ``donor-agent-<id>``, ``center-agent-<id>``, ``payment-hook``,
    ``custody-agent``, and (Issue 012) ``courier-agent-<id>``. Anything we do
    not recognize is bucketed as ``orchestrator`` (the workflow owner).
    """
    if not actor_id:
        return DEFAULT_ACTOR
    aid = actor_id.lower()
    if aid.startswith("hospital"):
        return ACTOR_HOSPITAL
    if aid.startswith("donor"):
        return ACTOR_DONOR
    if aid.startswith("center"):
        return ACTOR_CENTER
    if aid.startswith("courier"):
        return ACTOR_COURIER
    if aid.startswith("orchestrator"):
        return ACTOR_ORCHESTRATOR
    # payment-hook, payment-agent, custody-agent, discovery-agent, ... are all
    # orchestrator-side tool boundaries, so they render as orchestrator.
    return DEFAULT_ACTOR


# Keys in the event payload that may carry a monetary amount, checked in order.
_AMOUNT_KEYS = ("captured", "authorized_amount", "amount", "voided", "captured_amount")
_TX_HASH_KEYS = ("tx_hash", "fet_tx_hash", "hash")


def _extract_amount(payload: dict[str, Any]) -> float | None:
    for key in _AMOUNT_KEYS:
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
    # Some events nest the amount under e.g. {"payment": {"captured": ...}}.
    for nested in payload.values():
        if isinstance(nested, dict):
            amount = _extract_amount(nested)
            if amount is not None:
                return amount
    return None


def _extract_tx_hash(payload: dict[str, Any]) -> str | None:
    for key in _TX_HASH_KEYS:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    for nested in payload.values():
        if isinstance(nested, dict):
            tx = _extract_tx_hash(nested)
            if tx is not None:
                return tx
    return None


def build_summary(event_type: str, payload: dict[str, Any]) -> str:
    """Derive a one-line human-readable summary from type + payload.

    Intentionally rule-based (no LLM): the dashboard needs deterministic text.
    Falls back to a prettified event type when there is nothing specific to say.
    """
    et = event_type or ""
    p = payload or {}

    if et == "ORDER_CREATED":
        balance = p.get("balance")
        return "Order created" + (f" (balance {balance} units)" if balance else "")
    if et == "ORDER_FULFILLED_FROM_STOCK":
        return "Order fulfilled from hospital stock"
    if et == "ORDER_ALLOCATED":
        units = p.get("units")
        center = p.get("center_id")
        parts = ["Order allocated"]
        if units is not None:
            parts.append(f"{units} units")
        if center:
            parts.append(f"from {center}")
        return " ".join(parts)
    if et == "ALLOCATION_PROPOSED":
        center = p.get("center_id")
        units = p.get("units")
        return f"Allocation proposed: {units} units from {center}" if center and units else et
    if et == "DONOR_ACCEPTED":
        donor = p.get("donor_id")
        return f"Donor {donor} accepted" if donor else "Donor accepted"
    if et == "UNITS_IN_TESTING":
        return "Units entered testing dwell"
    if et == "RESERVE_HEDGE_CREATED":
        return "Reserve hedge created (equal tested stock held)"
    if et == "RESERVE_RESOLVED":
        event = p.get("event")
        return f"Reserve resolved ({event})" if event else "Reserve resolved"
    if et == "PAYMENT_AUTHORIZED":
        amt = _extract_amount(p)
        return f"Payment authorized ${amt:.2f}" if amt is not None else "Payment authorized"
    if et == "PAYMENT_CAPTURED":
        amt = _extract_amount(p)
        return f"Payment captured ${amt:.2f}" if amt is not None else "Payment captured"
    if et == "PAYMENT_CANCELLED":
        amt = _extract_amount(p)
        return f"Payment cancelled ${amt:.2f}" if amt is not None else "Payment cancelled"
    if et == "PAYMENT_FINALIZED":
        verified = p.get("verified_units")
        total = p.get("allocation_units")
        return f"Payment finalized (verified {verified}/{total})" if verified is not None else et
    if et == "CUSTODY_DISPATCH_RECEIVE":
        return "Custody dispatch + receive verified"
    if et == "SHORTAGE_ESCALATED":
        return "Shortage escalated (partial fulfillment)"
    if et == "FET_FEE_PAID":
        courier = p.get("courier_id")
        amt = p.get("amount_fet")
        simulated = p.get("simulated")
        parts = ["Courier paid"]
        if amt is not None:
            parts.append(f"{amt} FET")
        if courier:
            parts.append(f"to {courier}")
        if simulated:
            parts.append("(simulated)")
        return " ".join(parts) if len(parts) > 1 else "Courier FET payment"
    if et == "AWAITING_EVENT":
        nxt = p.get("next_event")
        return f"Awaiting event: {nxt}" if nxt else "Awaiting next event"

    # Generic fallback: prettify the event type (ORDER_CREATED -> Order created).
    pretty = et.replace("_", " ").capitalize() if et else "Event"
    return pretty


def event_to_envelope(event: Event) -> EventEnvelope:
    """Map an internal append-only ``Event`` to a stable ``EventEnvelope``."""
    payload = dict(event.payload or {})
    return EventEnvelope(
        id=event.id,
        order_id=event.order_id,
        timestamp=event.timestamp,
        actor=classify_actor(event.actor_id),
        actor_id=event.actor_id,
        type=event.event_type,
        summary=build_summary(event.event_type, payload),
        amount=_extract_amount(payload),
        tx_hash=_extract_tx_hash(payload),
        payload=payload,
    )


def events_to_envelopes(events: list[Event]) -> list[EventEnvelope]:
    """Map a list of events to envelopes, preserving order."""
    return [event_to_envelope(e) for e in events]
