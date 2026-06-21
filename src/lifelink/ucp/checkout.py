"""UCP checkout session store + state machine (Issue 025).

Implements the spec's checkout lifecycle
``incomplete -> ready_for_complete -> completed`` (plus ``canceled``) with
validation, illegal-transition rejection, totals computation, and
``next_actions``. Sessions are persisted as :class:`lifelink.domain.models.UcpCheckout`
records through the existing repository bundle so a completed checkout is
auditable alongside the rest of the LifeLink state.

The catalog is built from a Blood Center's **available tested inventory**
(reusing the same inventory repository the orchestrator reads), quoted in FET
minor units (atestfet). A completed checkout is turned into a real LifeLink
order by :mod:`lifelink.ucp.bridge` — this module only owns the UCP state
machine, not the LifeLink allocation (that stays in the orchestrator).
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from lifelink.domain.enums import InventoryState
from lifelink.domain.models import UcpCheckout
from lifelink.persistence.repositories import LifeLinkRepositories

from .models import (
    FET_CURRENCY,
    STATUS_CANCELED,
    STATUS_COMPLETED,
    STATUS_INCOMPLETE,
    STATUS_READY_FOR_COMPLETE,
    Buyer,
    CheckoutSession,
    Item,
    LineItem,
    Link,
    NextAction,
    OrderConfirmation,
    Payment,
    PaymentInstrument,
    Total,
    fet_to_minor,
    minor_to_fet,
)

#: Default per-unit FET price for the UCP catalog (float FET). The center's
#: ``sla_config`` prices are in USD; the UCP binding settles in FET, so the
#: catalog quotes a FET price. Override with the ``LIFELINK_UCP_FET_PRICE_PER_UNIT``
#: env var. This is a demo rate — a real deployment would source a FET/USD quote.
DEFAULT_FET_PRICE_PER_UNIT = 1.0

#: Default checkout TTL (seconds) — the spec default is 6 hours.
DEFAULT_SESSION_TTL_SECONDS = 6 * 3600


class CheckoutError(ValueError):
    """Raised on an illegal checkout transition or invalid request."""


class CheckoutNotFound(KeyError):
    """Raised when a checkout session id does not exist."""


@dataclass(frozen=True)
class CatalogEntry:
    """One buyable UCP line for a center: a SKU + available units + FET price."""

    sku: str
    blood_type: str
    units_available: int
    price_per_unit_fet: float
    tested: bool
    title: str

    def to_item(self) -> Item:
        return Item(
            id=self.sku,
            title=self.title,
            price=fet_to_minor(self.price_per_unit_fet),
        )


def _fet_price_per_unit() -> float:
    raw = os.environ.get("LIFELINK_UCP_FET_PRICE_PER_UNIT")
    if raw is None:
        return DEFAULT_FET_PRICE_PER_UNIT
    try:
        return float(raw)
    except ValueError:
        return DEFAULT_FET_PRICE_PER_UNIT


def build_catalog(
    repos: LifeLinkRepositories,
    center_id: str,
    blood_type: str | None = None,
    *,
    price_per_unit_fet: float | None = None,
) -> list[CatalogEntry]:
    """Build the UCP catalog for a center from its available tested inventory.

    One :class:`CatalogEntry` per ``(blood_type)`` pool of AVAILABLE tested
    stock owned by the center. When ``blood_type`` is given, only that type is
    returned. Prices are in FET (float); the wire shape converts to atestfet
    minor units via :func:`fet_to_minor`.
    """
    price = price_per_unit_fet if price_per_unit_fet is not None else _fet_price_per_unit()
    entries: list[CatalogEntry] = []
    for unit in repos.inventory.list({"owner_id": center_id}):
        if unit.state is not InventoryState.AVAILABLE:
            continue
        if not unit.tested:
            continue
        bt = unit.blood_type.value
        if blood_type is not None and bt != blood_type:
            continue
        sku = f"{center_id}-normal-{bt}"
        # Merge pools with the same SKU (same center + blood type).
        existing = next((e for e in entries if e.sku == sku), None)
        if existing is None:
            entries.append(CatalogEntry(
                sku=sku,
                blood_type=bt,
                units_available=unit.units,
                price_per_unit_fet=price,
                tested=True,
                title=f"{bt} tested whole blood (Normal SLA) — {center_id}",
            ))
        else:
            # Replace with a merged entry (frozen dataclass).
            entries[entries.index(existing)] = CatalogEntry(
                sku=sku,
                blood_type=bt,
                units_available=existing.units_available + unit.units,
                price_per_unit_fet=price,
                tested=True,
                title=existing.title,
            )
    return entries


def _line_total(line: LineItem) -> list[Total]:
    """Totals for one line item: a single ``subtotal`` == ``total`` entry."""
    sub = line.subtotal_minor
    return [
        Total(type="subtotal", amount=sub, display_text="Line subtotal"),
        Total(type="total", amount=sub, display_text="Line total"),
    ]


def _session_totals(lines: list[LineItem]) -> list[Total]:
    """Checkout totals: exactly one ``subtotal`` and one ``total`` (spec requires)."""
    subtotal = sum(li.subtotal_minor for li in lines)
    return [
        Total(type="subtotal", amount=subtotal, display_text="Subtotal"),
        Total(type="total", amount=subtotal, display_text="Total"),
    ]


def _default_links(base_url: str) -> list[Link]:
    return [
        Link(type="privacy_policy", url=f"{base_url.rstrip('/')}/privacy"),
        Link(type="terms_of_service", url=f"{base_url.rstrip('/')}/terms"),
    ]


def _next_actions(
    status: str, base_url: str, session_id: str, order_id: str | None
) -> list[NextAction]:
    """Compute the ``next_actions`` extension for a checkout status."""
    root = base_url.rstrip("/")
    base = f"{root}/ucp/checkout-sessions/{session_id}"
    if status == STATUS_INCOMPLETE:
        return [NextAction(
            type="update", url=base, method="PUT",
            description="Add buyer + payment to ready the session for completion.",
        )]
    if status == STATUS_READY_FOR_COMPLETE:
        return [NextAction(
            type="complete", url=f"{base}/complete", method="POST",
            description="Complete the checkout to place the order and settle FET.",
        )]
    if status == STATUS_COMPLETED and order_id:
        return [NextAction(
            type="get_order", url=f"{root}/ucp/orders/{order_id}", method="GET",
            description="Retrieve the created order.",
        )]
    if status == STATUS_CANCELED:
        return [NextAction(type="none", description="Checkout session canceled.")]
    return [NextAction(type="none", description="No further action.")]


def _refresh_dynamic(session: CheckoutSession, base_url: str) -> CheckoutSession:
    """Recompute totals + next_actions on the session (mutates + returns)."""
    session.totals = _session_totals(session.line_items)
    session.next_actions = _next_actions(
        session.status, base_url, session.id, session.lifelink_order_id
    )
    session.fet_total = minor_to_fet(sum(li.subtotal_minor for li in session.line_items))
    return session


class CheckoutStore:
    """In-memory checkout session store backed by the UcpCheckout repository.

    The in-memory map is the source of truth for the live state machine; the
    repository mirror makes sessions auditable alongside the rest of LifeLink
    state (and survives an in-process restart of the test/demo store).
    """

    def __init__(
        self,
        repos: LifeLinkRepositories,
        base_url: str = "http://127.0.0.1:8090",
    ) -> None:
        self._repos = repos
        self._base_url = base_url
        self._sessions: dict[str, CheckoutSession] = {}

    # -- catalog -------------------------------------------------------------

    def catalog(
        self,
        center_id: str,
        blood_type: str | None = None,
        *,
        price_per_unit_fet: float | None = None,
    ) -> list[dict[str, Any]]:
        """Return the catalog as spec-shaped ``Item`` dicts (for a catalog endpoint)."""
        entries = build_catalog(
            self._repos, center_id, blood_type, price_per_unit_fet=price_per_unit_fet
        )
        return [
            {
                "ucp": {"version": "2026-01-01", "status": "success"},
                "id": e.sku,
                "title": e.title,
                "price": fet_to_minor(e.price_per_unit_fet),
                "currency": FET_CURRENCY,
                "blood_type": e.blood_type,
                "units_available": e.units_available,
                "tested": e.tested,
            }
            for e in entries
        ]

    # -- create --------------------------------------------------------------

    def create(
        self,
        center_id: str,
        line_items: list[dict[str, Any]],
        *,
        hospital_id: str | None = None,
        buyer: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> CheckoutSession:
        """Create a new checkout session in ``incomplete`` status.

        ``line_items`` is the spec's create-request shape: a list of
        ``{"item": {"id": <sku>, "title": ...}, "quantity": N}``. The item id
        must reference a catalog SKU for ``center_id``; quantities are validated
        against available units.
        """
        catalog = {e.sku: e for e in build_catalog(self._repos, center_id)}
        lines: list[LineItem] = []
        for idx, raw in enumerate(line_items):
            item_raw = raw.get("item") or {}
            sku = item_raw.get("id") or raw.get("id")
            if not sku or sku not in catalog:
                raise CheckoutError(f"unknown or unavailable item id: {sku!r}")
            entry = catalog[sku]
            qty = int(raw.get("quantity", 0))
            if qty < 1:
                raise CheckoutError(f"quantity must be >= 1 (line {idx})")
            if qty > entry.units_available:
                raise CheckoutError(
                    f"requested {qty} units of {sku} but only "
                    f"{entry.units_available} available"
                )
            item = Item(
                id=entry.sku,
                title=item_raw.get("title") or entry.title,
                price=fet_to_minor(entry.price_per_unit_fet),
            )
            li = LineItem(
                id=f"li_{uuid.uuid4().hex[:10]}",
                item=item,
                quantity=qty,
                totals=_line_total(LineItem(id="x", item=item, quantity=qty)),
            )
            lines.append(li)

        if not lines:
            raise CheckoutError("checkout requires at least one line item")

        # Derive the (single) blood type for the LifeLink order mapping.
        blood_type = lines[0].item.id.split("-")[-1]

        sid = session_id or f"chk_{uuid.uuid4().hex[:16]}"
        now = datetime.now(timezone.utc)
        session = CheckoutSession(
            id=sid,
            line_items=lines,
            status=STATUS_INCOMPLETE,
            currency=FET_CURRENCY,
            links=_default_links(self._base_url),
            buyer=Buyer(**buyer) if buyer else None,
            expires_at=(now.replace(microsecond=0).isoformat()
                        if False else _expiry_iso(now)),
            center_id=center_id,
            hospital_id=hospital_id,
            blood_type=blood_type,
        )
        _refresh_dynamic(session, self._base_url)
        self._sessions[sid] = session
        self._persist(session)
        return session

    # -- read ----------------------------------------------------------------

    def get(self, session_id: str) -> CheckoutSession:
        session = self._sessions.get(session_id)
        if session is None:
            raise CheckoutNotFound(session_id)
        return session

    # -- update --------------------------------------------------------------

    def update(
        self,
        session_id: str,
        *,
        line_items: list[dict[str, Any]] | None = None,
        buyer: dict[str, Any] | None = None,
        payment: dict[str, Any] | None = None,
    ) -> CheckoutSession:
        """Update a session. Provided fields fully replace the current value.

        Transition rule: when ``buyer`` AND a selected payment instrument are
        present, the session moves to ``ready_for_complete``. Updating a
        ``completed`` or ``canceled`` session is rejected.
        """
        session = self.get(session_id)
        if session.status in (STATUS_COMPLETED, STATUS_CANCELED):
            raise CheckoutError(
                f"cannot update a {session.status} checkout session"
            )

        if line_items is not None:
            catalog = {e.sku: e for e in build_catalog(self._repos, session.center_id)}
            lines: list[LineItem] = []
            for raw in line_items:
                item_raw = raw.get("item") or {}
                sku = item_raw.get("id") or raw.get("id")
                if not sku or sku not in catalog:
                    raise CheckoutError(f"unknown or unavailable item id: {sku!r}")
                entry = catalog[sku]
                qty = int(raw.get("quantity", 0))
                if qty < 1 or qty > entry.units_available:
                    raise CheckoutError(f"invalid quantity {qty} for {sku}")
                item = Item(
                    id=entry.sku,
                    title=item_raw.get("title") or entry.title,
                    price=fet_to_minor(entry.price_per_unit_fet),
                )
                lines.append(LineItem(
                    id=f"li_{uuid.uuid4().hex[:10]}",
                    item=item,
                    quantity=qty,
                    totals=_line_total(LineItem(id="x", item=item, quantity=qty)),
                ))
            if lines:
                session.line_items = lines
                session.blood_type = lines[0].item.id.split("-")[-1]

        if buyer is not None:
            session.buyer = Buyer(**buyer)

        if payment is not None:
            session.payment = _build_payment(payment)

        # State transition: ready when buyer + selected instrument are present.
        if session.buyer is not None and _has_selected_instrument(session.payment):
            session.status = STATUS_READY_FOR_COMPLETE
        else:
            session.status = STATUS_INCOMPLETE

        _refresh_dynamic(session, self._base_url)
        self._persist(session)
        return session

    # -- complete ------------------------------------------------------------

    def mark_complete_in_progress(self, session_id: str) -> CheckoutSession:
        """Move a ``ready_for_complete`` session to ``complete_in_progress``.

        Called by the bridge before settlement so a concurrent duplicate
        complete request is rejected. This is an internal transition not
        exposed over HTTP directly.
        """
        session = self.get(session_id)
        if session.status != STATUS_READY_FOR_COMPLETE:
            raise CheckoutError(
                f"complete requires {STATUS_READY_FOR_COMPLETE}, got {session.status}"
            )
        session.status = "complete_in_progress"
        _refresh_dynamic(session, self._base_url)
        self._persist(session)
        return session

    def mark_completed(
        self, session_id: str, order: OrderConfirmation, tx_hash: str, lifelink_order_id: str
    ) -> CheckoutSession:
        """Finalize a session as ``completed`` with its order + FET tx hash."""
        session = self.get(session_id)
        session.status = STATUS_COMPLETED
        session.order = order
        session.tx_hash = tx_hash
        session.lifelink_order_id = lifelink_order_id
        _refresh_dynamic(session, self._base_url)
        self._persist(session)
        return session

    # -- cancel --------------------------------------------------------------

    def cancel(self, session_id: str) -> CheckoutSession:
        """Cancel a session. Terminal once canceled."""
        session = self.get(session_id)
        if session.status in (STATUS_COMPLETED, STATUS_CANCELED):
            raise CheckoutError(
                f"cannot cancel a {session.status} checkout session"
            )
        session.status = STATUS_CANCELED
        _refresh_dynamic(session, self._base_url)
        self._persist(session)
        return session

    # -- persistence ---------------------------------------------------------

    def _persist(self, session: CheckoutSession) -> None:
        """Mirror the session into the UcpCheckout repository (auditable)."""
        receipt: dict[str, Any] = {
            "status": session.status,
            "tx_hash": session.tx_hash,
            "lifelink_order_id": session.lifelink_order_id,
            "order": session.order.to_dict() if session.order else None,
            "fet_total": session.fet_total,
        }
        record = UcpCheckout(
            id=session.id,
            order_id=session.lifelink_order_id or "",
            center_id=session.center_id or "",
            checkout_request={
                "line_items": [li.to_dict() for li in session.line_items],
                "buyer": session.buyer.to_dict() if session.buyer else None,
                "hospital_id": session.hospital_id,
                "blood_type": session.blood_type,
                "center_id": session.center_id,
            },
            checkout_receipt=receipt,
            status=session.status,
        )
        self._repos.ucp_checkouts.replace(record)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _expiry_iso(now: datetime) -> str:
    from datetime import timedelta
    return (now + timedelta(seconds=DEFAULT_SESSION_TTL_SECONDS)).isoformat()


def _build_payment(payment: dict[str, Any]) -> Payment:
    instruments: list[PaymentInstrument] = []
    for raw in payment.get("instruments", []):
        instruments.append(PaymentInstrument(
            id=str(raw.get("id") or f"pi_{uuid.uuid4().hex[:10]}"),
            handler_id=str(raw.get("handler_id", "")),
            type=str(raw.get("type", "fet")),
            selected=bool(raw.get("selected", False)),
            display=raw.get("display"),
            billing_address=raw.get("billing_address"),
            credential=raw.get("credential"),
        ))
    return Payment(instruments=instruments)


def _has_selected_instrument(payment: Payment | None) -> bool:
    if payment is None:
        return False
    return any(inst.selected for inst in payment.instruments)


__all__ = [
    "CatalogEntry",
    "CheckoutError",
    "CheckoutNotFound",
    "CheckoutStore",
    "DEFAULT_FET_PRICE_PER_UNIT",
    "DEFAULT_SESSION_TTL_SECONDS",
    "build_catalog",
]
