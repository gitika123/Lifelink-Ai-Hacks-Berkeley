"""UCP dataclasses matching the published Universal Commerce Protocol schemas.

Issue 025 — LifeLink exposes blood-unit procurement as a real UCP merchant. This
module defines the spec-conformant data shapes (see https://ucp.dev and the
schema repo at https://github.com/Universal-Commerce-Protocol/ucp):

* ``CheckoutSession`` — the checkout resource (``dev.ucp.shopping.checkout``)
  with the ``incomplete -> ready_for_complete -> completed`` state machine.
* ``LineItem`` / ``Item`` / ``Total`` / ``Buyer`` / ``Link`` — the shopping
  types referenced by the checkout schema.
* ``PaymentInstrument`` / ``Payment`` — the payment configuration submitted at
  complete time and echoed back with the handler-selected instrument.
* ``Order`` / ``OrderConfirmation`` — the order resource created on completion.
* ``Capability`` / ``Service`` / ``PaymentHandler`` / ``UcpMetadata`` — the
  discovery-profile entities served at ``/.well-known/ucp``.

All amounts are integers in the currency's ISO 4217 minor unit, per the UCP
``amount`` schema. LifeLink settles in **FET**; the Fetch.ai chain's native
denom is ``atestfet`` (10^-18 FET), so ``FET_EXPONENT = 18`` and the integer
``amount`` fields carry atestfet. The FET ledger (``adapters.fet_ledger``)
speaks float FET, so :func:`fet_to_minor` / :func:`minor_to_fet` bridge the two
representations. This keeps the wire shape spec-correct while the settlement
rail reuses the existing Issue 012 ledger unchanged.

Where the spec is ambiguous for a B2B (agent-to-agent) context we prefer the
spec's documented shapes and record the decision in code comments. One such
decision: the spec's ``checkout.json`` sets ``additionalProperties: true`` and
describes the status lifecycle in prose ("See Checkout Status lifecycle
documentation"). We surface that lifecycle to agents via an extension field
``next_actions`` (a list of ``NextAction``) so a generic UCP client can drive
the state machine without out-of-band knowledge.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

# --------------------------------------------------------------------------- #
# Currency / amount helpers
# --------------------------------------------------------------------------- #

#: ISO 4217-style currency code for FET settlement. UCP ``currency`` is a string
#: reflecting the merchant's market determination; LifeLink merchants settle in
#: FET, so the checkout currency is ``"FET"``.
FET_CURRENCY = "FET"

#: Minor-unit exponent for FET. The Fetch.ai chain's native denom is
#: ``atestfet`` (10^-18 FET), so UCP integer ``amount`` fields carry atestfet.
#: This matches the on-chain ledger's denom exactly.
FET_EXPONENT = 18


def fet_to_minor(fet: float) -> int:
    """Convert a float FET amount to integer minor units (atestfet)."""
    return int(round(fet * 10**FET_EXPONENT))


def minor_to_fet(minor: int) -> float:
    """Convert integer minor units (atestfet) back to a float FET amount."""
    return minor / 10**FET_EXPONENT


# --------------------------------------------------------------------------- #
# Discovery-profile entities (/.well-known/ucp)
# --------------------------------------------------------------------------- #

#: The checkout capability id, exactly as the UCP spec names it.
CAPABILITY_CHECKOUT = "dev.ucp.shopping.checkout"
#: The shopping service id (REST transport binding).
SERVICE_SHOPPING = "dev.ucp.shopping"
#: LifeLink's FET payment handler id (reverse-domain, UCP-conformant).
PAYMENT_HANDLER_FET = "dev.lifelink.fet"

#: UCP protocol version advertised in discovery + responses (YYYY-MM-DD).
UCP_PROTOCOL_VERSION = "2026-01-01"
#: Capability / service / payment-handler entity versions (YYYY-MM-DD).
UCP_ENTITY_VERSION = "2026-01-01"

#: Well-known discovery path (RFC 8615).
WELL_KNOWN_PATH = "/.well-known/ucp"


@dataclass
class UcpMetadata:
    """Protocol metadata block (the ``ucp`` object on every profile/response).

    Mirrors ``ucp.json#/$defs/base``: a ``version``, optional ``status``, and
    registries for ``services``, ``capabilities``, and ``payment_handlers``,
    each keyed by reverse-domain name.
    """

    version: str = UCP_PROTOCOL_VERSION
    status: str = "success"
    services: dict[str, list[dict]] = field(default_factory=dict)
    capabilities: dict[str, list[dict]] = field(default_factory=dict)
    payment_handlers: dict[str, list[dict]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Link:
    """A link entry (``common/types/link.json``): ``type`` + ``url`` required."""

    type: str
    url: str
    title: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d = {"type": self.type, "url": self.url}
        if self.title is not None:
            d["title"] = self.title
        return d


# --------------------------------------------------------------------------- #
# Shopping types
# --------------------------------------------------------------------------- #


@dataclass
class Item:
    """A catalog item (``shopping/types/item.json``): ``id``, ``title``, ``price``.

    ``price`` is the unit price in the parent object's currency minor units
    (atestfet for FET settlement).
    """

    id: str
    title: str
    price: int
    image_url: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "title": self.title, "price": self.price}
        if self.image_url is not None:
            d["image_url"] = self.image_url
        return d


@dataclass
class Total:
    """A totals entry (``shopping/types/total.json``): ``type`` + ``amount``.

    Well-known ``type`` values: ``subtotal``, ``total``, ``tax``, ``fee``,
    ``discount``, ``fulfillment``. ``amount`` is in minor units.
    """

    type: str
    amount: int
    display_text: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type, "amount": self.amount}
        if self.display_text is not None:
            d["display_text"] = self.display_text
        return d


@dataclass
class LineItem:
    """A line item (``shopping/types/line_item.json``).

    Required: ``id``, ``item``, ``quantity``, ``totals``. The ``totals`` array
    carries the line's subtotal + total in minor units.
    """

    id: str
    item: Item
    quantity: int
    totals: list[Total] = field(default_factory=list)
    parent_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "item": self.item.to_dict(),
            "quantity": self.quantity,
            "totals": [t.to_dict() for t in self.totals],
        }
        if self.parent_id is not None:
            d["parent_id"] = self.parent_id
        return d

    @property
    def subtotal_minor(self) -> int:
        """Line subtotal in minor units (quantity * unit price)."""
        return self.quantity * self.item.price


@dataclass
class Buyer:
    """Buyer info (``shopping/types/buyer.json``). All fields optional."""

    first_name: str | None = None
    last_name: str | None = None
    email: str | None = None
    phone_number: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {}
        if self.first_name is not None:
            d["first_name"] = self.first_name
        if self.last_name is not None:
            d["last_name"] = self.last_name
        if self.email is not None:
            d["email"] = self.email
        if self.phone_number is not None:
            d["phone_number"] = self.phone_number
        return d


@dataclass
class PaymentInstrument:
    """A payment instrument (``shopping/types/payment_instrument.json``).

    Required: ``id``, ``handler_id``, ``type``. ``selected`` marks the
    buyer-chosen instrument (``selected_payment_instrument`` variant).
    """

    id: str
    handler_id: str
    type: str
    selected: bool = False
    display: dict[str, Any] | None = None
    billing_address: dict[str, Any] | None = None
    credential: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "handler_id": self.handler_id,
            "type": self.type,
            "selected": self.selected,
        }
        if self.display is not None:
            d["display"] = self.display
        if self.billing_address is not None:
            d["billing_address"] = self.billing_address
        if self.credential is not None:
            d["credential"] = self.credential
        return d


@dataclass
class Payment:
    """Payment configuration (``shopping/payment.json``): a list of instruments."""

    instruments: list[PaymentInstrument] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"instruments": [i.to_dict() for i in self.instruments]}


@dataclass
class OrderConfirmation:
    """Order confirmation (``shopping/types/order_confirmation.json``).

    Embedded on a completed checkout session under ``order``. Required:
    ``id``, ``permalink_url``.
    """

    id: str
    permalink_url: str
    label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"id": self.id, "permalink_url": self.permalink_url}
        if self.label is not None:
            d["label"] = self.label
        return d


# --------------------------------------------------------------------------- #
# next_actions extension (spec-permitted under additionalProperties: true)
# --------------------------------------------------------------------------- #


@dataclass
class NextAction:
    """The next action a buyer/agent should take for the current checkout state.

    The UCP ``checkout.json`` schema sets ``additionalProperties: true`` and
    describes the status lifecycle in prose. We surface it to agents via this
    extension so a generic UCP client can drive the state machine from the
    response alone. ``type`` is one of: ``update``, ``complete``, ``cancel``,
    ``get_order``, ``none``.
    """

    type: str
    url: str | None = None
    method: str | None = None
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type, "description": self.description}
        if self.url is not None:
            d["url"] = self.url
        if self.method is not None:
            d["method"] = self.method
        return d


# --------------------------------------------------------------------------- #
# Checkout session + Order
# --------------------------------------------------------------------------- #

#: The checkout status enum, exactly as ``checkout.json`` defines it.
STATUS_INCOMPLETE = "incomplete"
STATUS_REQUIRES_ESCALATION = "requires_escalation"
STATUS_READY_FOR_COMPLETE = "ready_for_complete"
STATUS_COMPLETE_IN_PROGRESS = "complete_in_progress"
STATUS_COMPLETED = "completed"
STATUS_CANCELED = "canceled"

#: All valid checkout status values (spec enum).
CHECKOUT_STATUSES: tuple[str, ...] = (
    STATUS_INCOMPLETE,
    STATUS_REQUIRES_ESCALATION,
    STATUS_READY_FOR_COMPLETE,
    STATUS_COMPLETE_IN_PROGRESS,
    STATUS_COMPLETED,
    STATUS_CANCELED,
)


@dataclass
class CheckoutSession:
    """A UCP checkout session (``shopping/checkout.json``).

    Required by the spec: ``ucp``, ``id``, ``line_items``, ``status``,
    ``currency``, ``totals``, ``links``. ``buyer``, ``payment``, ``order``,
    ``expires_at``, ``next_actions`` are optional / server-managed.
    """

    id: str
    line_items: list[LineItem]
    status: str = STATUS_INCOMPLETE
    currency: str = FET_CURRENCY
    totals: list[Total] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    buyer: Buyer | None = None
    payment: Payment | None = None
    order: OrderConfirmation | None = None
    expires_at: str | None = None
    continue_url: str | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)
    next_actions: list[NextAction] = field(default_factory=list)
    # LifeLink integration metadata (not part of the UCP wire shape; carried on
    # the session object so the bridge can map a completed checkout to the
    # existing orchestrator flow). Kept out of to_dict() by the wire serializer.
    center_id: str | None = None
    hospital_id: str | None = None
    blood_type: str | None = None
    fet_total: float = 0.0
    tx_hash: str | None = None
    lifelink_order_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to the spec-conformant wire shape (``checkout.json``)."""
        d: dict[str, Any] = {
            "ucp": _response_checkout_ucp(),
            "id": self.id,
            "line_items": [li.to_dict() for li in self.line_items],
            "status": self.status,
            "currency": self.currency,
            "totals": [t.to_dict() for t in self.totals],
            "links": [ln.to_dict() for ln in self.links],
            "next_actions": [a.to_dict() for a in self.next_actions],
        }
        if self.buyer is not None:
            d["buyer"] = self.buyer.to_dict()
        if self.payment is not None:
            d["payment"] = self.payment.to_dict()
        if self.order is not None:
            d["order"] = self.order.to_dict()
        if self.expires_at is not None:
            d["expires_at"] = self.expires_at
        if self.continue_url is not None:
            d["continue_url"] = self.continue_url
        if self.messages:
            d["messages"] = list(self.messages)
        return d


@dataclass
class Order:
    """A UCP order (``shopping/order.json``).

    Required: ``ucp``, ``id``, ``checkout_id``, ``permalink_url``,
    ``line_items``, ``fulfillment``, ``currency``, ``totals``.
    """

    id: str
    checkout_id: str
    permalink_url: str
    line_items: list[LineItem]
    currency: str = FET_CURRENCY
    totals: list[Total] = field(default_factory=list)
    fulfillment: dict[str, Any] = field(default_factory=dict)
    adjustments: list[dict[str, Any]] = field(default_factory=list)
    label: str | None = None
    messages: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "ucp": _response_order_ucp(),
            "id": self.id,
            "checkout_id": self.checkout_id,
            "permalink_url": self.permalink_url,
            "line_items": [li.to_dict() for li in self.line_items],
            "fulfillment": dict(self.fulfillment),
            "currency": self.currency,
            "totals": [t.to_dict() for t in self.totals],
        }
        if self.label is not None:
            d["label"] = self.label
        if self.adjustments:
            d["adjustments"] = list(self.adjustments)
        if self.messages:
            d["messages"] = list(self.messages)
        return d


# --------------------------------------------------------------------------- #
# UCP metadata blocks for responses
# --------------------------------------------------------------------------- #


def _response_checkout_ucp() -> dict[str, Any]:
    """The ``ucp`` block for a checkout response (``response_checkout_schema``).

    Echoes the active checkout capability + the FET payment handler so a client
    can confirm what it is transacting with.
    """
    return UcpMetadata(
        version=UCP_PROTOCOL_VERSION,
        status="success",
        capabilities={
            CAPABILITY_CHECKOUT: [
                {"version": UCP_ENTITY_VERSION, "id": CAPABILITY_CHECKOUT}
            ]
        },
        payment_handlers={
            PAYMENT_HANDLER_FET: [
                {
                    "version": UCP_ENTITY_VERSION,
                    "id": PAYMENT_HANDLER_FET,
                    "available_instruments": [{"type": "fet"}],
                }
            ]
        },
    ).to_dict()


def _response_order_ucp() -> dict[str, Any]:
    """The ``ucp`` block for an order response (``response_order_schema``)."""
    return UcpMetadata(
        version=UCP_PROTOCOL_VERSION,
        status="success",
        capabilities={
            CAPABILITY_CHECKOUT: [
                {"version": UCP_ENTITY_VERSION, "id": CAPABILITY_CHECKOUT}
            ]
        },
    ).to_dict()


__all__ = [
    "CAPABILITY_CHECKOUT",
    "CHECKOUT_STATUSES",
    "FET_CURRENCY",
    "FET_EXPONENT",
    "PAYMENT_HANDLER_FET",
    "SERVICE_SHOPPING",
    "STATUS_CANCELED",
    "STATUS_COMPLETE_IN_PROGRESS",
    "STATUS_COMPLETED",
    "STATUS_INCOMPLETE",
    "STATUS_READY_FOR_COMPLETE",
    "STATUS_REQUIRES_ESCALATION",
    "UCP_ENTITY_VERSION",
    "UCP_PROTOCOL_VERSION",
    "WELL_KNOWN_PATH",
    "Buyer",
    "CheckoutSession",
    "Item",
    "LineItem",
    "Link",
    "NextAction",
    "Order",
    "OrderConfirmation",
    "Payment",
    "PaymentInstrument",
    "Total",
    "UcpMetadata",
    "fet_to_minor",
    "minor_to_fet",
]
