"""Branded markdown card renderers — one per orchestration stage (Issue 009).

Every ASI:One reply is built from these renderers. The style is defined once
here and reused by every agent that surfaces a chat reply (today: the Hospital
Personal Agent; later: any agent that needs to render a stage card).

Design rules
------------

* **Presentation only.** Renderers never mutate state, call repos, or run
  orchestration. They take already-computed results and return a string.
* **Degrade gracefully.** Optional fields (ETA, price, allocation id, donor
  decisions, totals) are omitted when missing/``None`` rather than crashing.
* **Stable substrings.** The Hospital reply builder's existing test contract
  (``test_hospital_chat.py``) asserts on substrings like
  ``"Normal SLA order {id} accepted."``, ``"Allocated"``, ``"Custody:"``,
  ``"Payment:"``, ``"Order complete."``, ``"Filled {n}u"``,
  ``"{n}u escalated."``, ``"PARTIAL FULFILLMENT"`` and
  ``"Emergency order complete."``. The renderers below emit those exact
  phrases so wiring them in is a pure presentation swap with no test churn.
* **IDs visible.** Order ids (``ORD-…``) and allocation ids (``ALC-…``) are
  shown in the cards (Issue 008) so judges can trace a reply back to state.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from lifelink.domain.enums import OrderMode
from lifelink.domain.models import AllocationLine
from lifelink.orchestrator.donor_agent import DonorDecision

# --------------------------------------------------------------------------- #
# Shared style constants
# --------------------------------------------------------------------------- #

#: Brand banner shown at the top of every card.
BRAND_BANNER = "🏥 **LifeLink**"

#: Role emojis used across cards (hospital / center / donor / courier).
ROLE_EMOJI = {
    "hospital": "🏥",
    "center": "🩸",
    "donor": "🧑\u200d⚕️",
    "courier": "🚑",
}

#: Stage title shown next to the brand banner, keyed by renderer name.
STAGE_TITLES = {
    "received": "Request received",
    "negotiating": "Discovery & negotiation",
    "allocated": "Allocated",
    "payment": "Payment",
    "custody": "Custody",
    "complete": "Complete",
    "partial_escalation": "Partial fulfillment + escalation",
}

#: Visual separator drawn under the banner line of each card.
_SEPARATOR = "─" * 45


def _mode_label(mode: OrderMode | str) -> str:
    """Return the human-readable mode label (``Normal SLA`` / ``Emergency QSLA``)."""
    if isinstance(mode, str):
        mode = OrderMode(mode)
    return "Normal SLA" if mode is OrderMode.NORMAL else "Emergency QSLA"


def _mode_verb(mode: OrderMode | str) -> str:
    """Return the order-acceptance verb phrase used by the received card.

    Kept verbatim to preserve the ``test_hospital_chat.py`` substring contract:
    ``"Normal SLA order … accepted."`` and ``"EMERGENCY QSLA order … accepted."``.
    """
    if isinstance(mode, str):
        mode = OrderMode(mode)
    return "Normal SLA order" if mode is OrderMode.NORMAL else "EMERGENCY QSLA order"


def _header(stage: str, mode: OrderMode | str) -> list[str]:
    """Build the standard two-line branded header for a card."""
    title = STAGE_TITLES.get(stage, stage)
    return [f"{BRAND_BANNER} · {title} ┃ {_mode_label(mode)}", _SEPARATOR]


def _money(value: float | int | None) -> str:
    """Format a money value; returns ``"—"`` when missing."""
    if value is None:
        return "—"
    return f"${float(value):,.2f}"


def _eta_hours(eta_hours: float | None) -> str:
    """Format an ETA in hours; returns ``"—"`` when missing."""
    if eta_hours is None:
        return "—"
    return f"{float(eta_hours):.1f}h"


def _eta_minutes(eta_minutes: float | int | None) -> str:
    """Format an ETA in minutes; returns ``"—"`` when missing."""
    if eta_minutes is None:
        return "—"
    return f"{int(eta_minutes)}min"


# --------------------------------------------------------------------------- #
# Stage renderers
# --------------------------------------------------------------------------- #


def render_received(
    *,
    order_id: str,
    mode: OrderMode | str,
    blood_type: str,
    component: str,
    units_needed: int,
    deadline_iso: str | None = None,
    hospital_stock: int = 0,
    balance: int = 0,
) -> str:
    """Render the *request received* card.

    Emits the ``"{Normal SLA|EMERGENCY QSLA} order {id} accepted."`` line that
    the chat test contract asserts on.
    """
    lines = _header("received", mode)
    lines.append(f"{_mode_verb(mode)} {order_id} accepted.")
    lines.append(
        f"- {ROLE_EMOJI['center']} Blood type: **{blood_type}** · {units_needed}u {component}"
    )
    lines.append(
        f"- {ROLE_EMOJI['hospital']} Hospital stock: {hospital_stock} | "
        f"External balance: {balance}."
    )
    if deadline_iso:
        lines.append(f"- 📅 Deadline: {deadline_iso}")
    return "\n".join(lines)


def render_negotiating(
    *,
    order_id: str,
    mode: OrderMode | str,
    center_ids: Sequence[str] = (),
    donor_decisions: Sequence[DonorDecision] = (),
) -> str:
    """Render the *discovery & negotiation* card.

    Lists the candidate centers contacted and any donor personal-agent
    decisions observed during fresh-donation matching (Normal flow).
    """
    lines = _header("negotiating", mode)
    lines.append(f"- 🩸 Order `{order_id}`")
    if center_ids:
        lines.append(f"- {ROLE_EMOJI['center']} Center Agents contacted: " + ", ".join(center_ids))
    else:
        lines.append(f"- {ROLE_EMOJI['center']} Contacting Center Agents…")
    if donor_decisions:
        for dd in donor_decisions:
            status = "ACCEPTED" if dd.auto_accepted else "DECLINED"
            reasons = f" ({', '.join(dd.reasons)})" if dd.reasons else ""
            lines.append(f"- {ROLE_EMOJI['donor']} Donor {dd.donor_id}: {status}{reasons}")
    return "\n".join(lines)


@dataclass(frozen=True)
class AllocationLineView:
    """A flat, renderer-friendly view of one allocation line.

    Carries the persisted allocation id (``ALC-…``, Issue 008) alongside the
    line facts so the card can show both the center and the traceable id.
    """

    allocation_id: str
    center_id: str
    units: int
    sla_tier: str
    source: str
    price_per_unit: float | None = None
    eta_hours: float | None = None
    eta_minutes: float | int | None = None


def render_allocated(
    *,
    order_id: str,
    mode: OrderMode | str,
    total_units: int,
    center_count: int,
    lines: Sequence[AllocationLineView | AllocationLine],
    allocation_ids: Sequence[str] | None = None,
) -> str:
    """Render the *allocated* card.

    Shows the ``"Allocated {n}u across {m} center(s)."`` summary line (kept
    verbatim for the chat test contract) followed by one bullet per allocation
    line including its ``ALC-`` id, units, source, price and ETA. A money total
    is appended when price information is available.
    """
    out = _header("allocated", mode)
    out.append(f"Allocated {total_units}u across {center_count} center(s).")

    # Backfill allocation ids when the caller passed plain AllocationLine objs
    # without ids (AllocationLine has no id field).
    id_iter: Iterable[str | None] = (
        iter(allocation_ids) if allocation_ids is not None else iter([None] * len(lines))
    )
    total_amount = 0.0
    has_price = False
    for line, aid in zip(lines, id_iter, strict=False):
        if isinstance(line, AllocationLineView):
            aid = line.allocation_id
            units = line.units
            source = line.source
            price = line.price_per_unit
            eta_h = line.eta_hours
            eta_m = line.eta_minutes
        else:
            units = line.units
            source = line.source.value
            price = line.price_per_unit
            eta_h = line.eta_hours
            eta_m = None

        eta_bits = []
        if eta_h is not None:
            eta_bits.append(f"eta {_eta_hours(eta_h)}")
        elif eta_m is not None:
            eta_bits.append(f"eta {_eta_minutes(eta_m)}")
        eta_str = (" " + " ".join(eta_bits)) if eta_bits else ""

        id_str = f"{aid} · " if aid else ""
        price_str = f" @ {_money(price)}/u" if price is not None else ""
        center_id = line.center_id
        out.append(
            f"- {ROLE_EMOJI['center']} {id_str}{center_id}: {units}u {source}{price_str}{eta_str}"
        )
        if price is not None:
            has_price = True
            total_amount += units * float(price)

    if has_price:
        out.append(f"- 💵 Order total: {_money(total_amount)}")
    return "\n".join(out)


def render_payment(
    *,
    order_id: str,
    mode: OrderMode | str,
    captured: int,
    cancelled: int,
    authorized_amount: float | None = None,
    captured_amount: float | None = None,
    payment_link: str | None = None,
    payment_status: str | None = None,
) -> str:
    """Render the *payment* card.

    Emits the ``"Payment: {n} allocation(s) captured, {m} cancelled."`` line
    (kept verbatim for the chat test contract) plus an optional money summary.

    Issue 022 — when ``payment_link`` is provided, the card also surfaces the
    clickable Stripe Checkout URL the nurse can authorize against, and reflects
    the current payment ``status`` (e.g. ``authorized`` / ``captured``) so the
    transcript shows the paid/captured state.
    """
    out = _header("payment", mode)
    out.append(f"Payment: {captured} allocation(s) captured, {cancelled} cancelled.")
    if authorized_amount is not None or captured_amount is not None:
        out.append(
            f"- 💳 Authorized: {_money(authorized_amount)} · Captured: {_money(captured_amount)}"
        )
    if payment_link:
        out.append(f"- 🔗 Payment link: {payment_link}")
    if payment_status:
        out.append(f"- 📌 Payment status: {payment_status}")
    return "\n".join(out)


def render_payment_link(
    *,
    order_id: str,
    mode: OrderMode | str,
    amount: float,
    url: str,
) -> str:
    """Render the *payment link* card (Issue 022).

    Posts a clickable Stripe Checkout / Payment Link into the order chat so the
    nurse can authorize the held funds. The actual capture still occurs after
    custody verification (the existing authorize→capture-on-custody logic is
    preserved); this card is the human-visible payment slice only.
    """
    out = _header("payment", mode)
    out.append(f"💳 Authorize {_money(amount)} for order `{order_id}`:")
    out.append(f"- 🔗 {url}")
    out.append("- Funds held on checkout; captured after custody verification.")
    return "\n".join(out)


def render_custody(
    *,
    order_id: str,
    mode: OrderMode | str,
    verified_count: int,
    dispatched_count: int | None = None,
) -> str:
    """Render the *custody* card.

    Emits the ``"Custody: {n} unit(s) dispatched, received, verified."`` line
    (kept verbatim for the chat test contract).
    """
    out = _header("custody", mode)
    out.append(f"Custody: {verified_count} unit(s) dispatched, received, verified.")
    out.append(
        f"- {ROLE_EMOJI['courier']} Dispatch → {ROLE_EMOJI['hospital']} Receive → ✅ Verify chain"
    )
    if dispatched_count is not None and dispatched_count != verified_count:
        out.append(f"- 📦 Dispatched units: {dispatched_count} · Verified: {verified_count}")
    return "\n".join(out)


def render_complete(
    *,
    order_id: str,
    mode: OrderMode | str,
    events: int,
    receipts: int,
    total_amount: float | None = None,
) -> str:
    """Render the *complete* card.

    Emits the ``"Order complete."`` (Normal) or ``"Emergency order complete."``
    (Emergency) line kept verbatim for the chat test contract.
    """
    out = _header("complete", mode)
    if isinstance(mode, str):
        mode = OrderMode(mode)
    if mode is OrderMode.NORMAL:
        out.append("Order complete.")
    else:
        out.append("Emergency order complete.")
    out.append(f"- 📋 Audit: {events} events, {receipts} custody receipts recorded.")
    if total_amount is not None:
        out.append(f"- 💵 Captured total: {_money(total_amount)}")
    return "\n".join(out)


def render_partial_escalation(
    *,
    order_id: str,
    units_filled: int,
    units_escalated: int,
    lines: Sequence[AllocationLineView | AllocationLine] = (),
    allocation_ids: Sequence[str] | None = None,
) -> str:
    """Render the *partial fulfillment + escalation* card (Emergency QSLA).

    Emits the ``"Filled {n}u (pre-tested stock, fastest-first), {m}u escalated."``
    summary and the ``"PARTIAL FULFILLMENT: … escalated …"`` block, both kept
    verbatim for the chat test contract.
    """
    out = _header("partial_escalation", OrderMode.EMERGENCY)
    out.append(
        f"Filled {units_filled}u (pre-tested stock, fastest-first), {units_escalated}u escalated."
    )
    if lines:
        out.append(f"- 🩸 Allocated: {units_filled}u across {len(lines)} center(s).")
        id_iter: Iterable[str | None] = (
            iter(allocation_ids) if allocation_ids is not None else iter([None] * len(lines))
        )
        for line, aid in zip(lines, id_iter, strict=False):
            if isinstance(line, AllocationLineView):
                aid = line.allocation_id
                units = line.units
                sla = line.sla_tier
                eta_m = line.eta_minutes
            else:
                units = line.units
                sla = line.sla_tier.value
                eta_m = None
            id_str = f"{aid} · " if aid else ""
            center_id = line.center_id
            eta_str = f" eta={_eta_minutes(eta_m)}" if eta_m is not None else ""
            out.append(f"  - {id_str}{center_id}: {units}u {sla}{eta_str}")
    out.append(
        f"PARTIAL FULFILLMENT: {units_escalated}u UNFILLED — "
        "shortage escalated to regional blood network + hospital blood "
        "bank administrator (same-day fresh donation cannot close gap)."
    )
    return "\n".join(out)
