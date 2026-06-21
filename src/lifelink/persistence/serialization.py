"""Mappers between domain dataclasses and MongoDB-style documents.

Documents are plain JSON-serializable dicts: enums are stored as their ``.value``
strings, datetimes as ISO-8601 strings, and ``None`` is preserved. This keeps the
JSON-backed dry-run store and the real MongoDB store byte-compatible and lets us
unit-test serialization without a live database.
"""

from __future__ import annotations

from datetime import datetime

from lifelink.domain.enums import (
    AllocationSource,
    AllocationStatus,
    BloodType,
    Component,
    InventoryState,
    OrderMode,
    OrderStatus,
    PaymentStatus,
    ReceiptStage,
    SLATier,
    UnitLifecycleState,
)
from lifelink.domain.models import (
    Allocation,
    Center,
    CustodyReceipt,
    Donor,
    Event,
    FetFee,
    Hospital,
    InventoryUnit,
    Notification,
    Order,
    Payment,
    UcpCheckout,
    UnitLifecycle,
)


def _dt(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _parse_dt(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


# --------------------------------------------------------------------------- #
# Hospital
# --------------------------------------------------------------------------- #


def hospital_to_doc(h: Hospital) -> dict:
    doc = {
        "id": h.id,
        "name": h.name,
        "location": h.location,
        "par_levels": dict(h.par_levels),
        "stock": dict(h.stock),
    }
    # Issue 017 — optional coordinates (location {lat,lng}). Omitted when
    # ``None`` so pre-017 documents stay byte-compatible.
    if h.lat is not None:
        doc["lat"] = h.lat
    if h.lng is not None:
        doc["lng"] = h.lng
    return doc


def hospital_from_doc(d: dict) -> Hospital:
    return Hospital(
        id=d["id"],
        name=d["name"],
        location=d["location"],
        par_levels=dict(d.get("par_levels", {})),
        stock=dict(d.get("stock", {})),
        lat=d.get("lat"),
        lng=d.get("lng"),
    )


# --------------------------------------------------------------------------- #
# Center
# --------------------------------------------------------------------------- #


def center_to_doc(c: Center) -> dict:
    doc = {
        "id": c.id,
        "name": c.name,
        "location": c.location,
        "donor_ids": list(c.donor_ids),
        "merchant_config": dict(c.merchant_config),
        "sla_config": dict(c.sla_config),
    }
    # Issue 017 — optional coordinates (location {lat,lng}). Omitted when
    # ``None`` so pre-017 documents stay byte-compatible.
    if c.lat is not None:
        doc["lat"] = c.lat
    if c.lng is not None:
        doc["lng"] = c.lng
    return doc


def center_from_doc(d: dict) -> Center:
    return Center(
        id=d["id"],
        name=d["name"],
        location=d["location"],
        donor_ids=list(d.get("donor_ids", [])),
        merchant_config=dict(d.get("merchant_config", {})),
        sla_config=dict(d.get("sla_config", {})),
        lat=d.get("lat"),
        lng=d.get("lng"),
    )


# --------------------------------------------------------------------------- #
# Donor
# --------------------------------------------------------------------------- #


def donor_to_doc(donor: Donor) -> dict:
    return {
        "id": donor.id,
        "blood_type": donor.blood_type.value,
        "last_donation": _dt(donor.last_donation),
        "deferrals": list(donor.deferrals),
        "available": donor.available,
        "max_distance_miles": donor.max_distance_miles,
        "emergency_optin": donor.emergency_optin,
        "auto_accept": donor.auto_accept,
    }


def donor_from_doc(d: dict) -> Donor:
    return Donor(
        id=d["id"],
        blood_type=BloodType(d["blood_type"]),
        last_donation=_parse_dt(d.get("last_donation")),
        deferrals=list(d.get("deferrals", [])),
        available=d.get("available", True),
        max_distance_miles=d.get("max_distance_miles", 10.0),
        emergency_optin=d.get("emergency_optin", False),
        auto_accept=d.get("auto_accept", True),
    )


# --------------------------------------------------------------------------- #
# Inventory
# --------------------------------------------------------------------------- #


def inventory_to_doc(u: InventoryUnit) -> dict:
    return {
        "id": u.id,
        "owner_type": u.owner_type,
        "owner_id": u.owner_id,
        "blood_type": u.blood_type.value,
        "units": u.units,
        "state": u.state.value,
        "component": u.component.value,
        "tested": u.tested,
        "reserved_for_order_id": u.reserved_for_order_id,
        "expiry": _dt(u.expiry),
    }


def inventory_from_doc(d: dict) -> InventoryUnit:
    return InventoryUnit(
        id=d["id"],
        owner_type=d["owner_type"],
        owner_id=d["owner_id"],
        blood_type=BloodType(d["blood_type"]),
        units=d["units"],
        state=InventoryState(d.get("state", "AVAILABLE")),
        component=Component(d.get("component", "whole")),
        tested=d.get("tested", True),
        reserved_for_order_id=d.get("reserved_for_order_id"),
        expiry=_parse_dt(d.get("expiry")),
    )


# --------------------------------------------------------------------------- #
# Order
# --------------------------------------------------------------------------- #


def order_to_doc(o: Order) -> dict:
    return {
        "id": o.id,
        "hospital_id": o.hospital_id,
        "blood_type": o.blood_type.value,
        "units_needed": o.units_needed,
        "deadline": _dt(o.deadline),
        "mode": o.mode.value,
        "component": o.component.value,
        "status": o.status.value,
        "idempotency_key": o.idempotency_key,
    }


def order_from_doc(d: dict) -> Order:
    return Order(
        id=d["id"],
        hospital_id=d["hospital_id"],
        blood_type=BloodType(d["blood_type"]),
        units_needed=d["units_needed"],
        deadline=_parse_dt(d["deadline"]),
        mode=OrderMode(d["mode"]),
        component=Component(d.get("component", "whole")),
        status=OrderStatus(d.get("status", "created")),
        idempotency_key=d.get("idempotency_key"),
    )


# --------------------------------------------------------------------------- #
# Allocation
# --------------------------------------------------------------------------- #


def allocation_to_doc(a: Allocation) -> dict:
    return {
        "id": a.id,
        "order_id": a.order_id,
        "center_id": a.center_id,
        "units": a.units,
        "sla_tier": a.sla_tier.value,
        "source": a.source.value,
        "rate": a.rate,
        "status": a.status.value,
    }


def allocation_from_doc(d: dict) -> Allocation:
    return Allocation(
        id=d["id"],
        order_id=d["order_id"],
        center_id=d["center_id"],
        units=d["units"],
        sla_tier=SLATier(d["sla_tier"]),
        source=AllocationSource(d["source"]),
        rate=d["rate"],
        status=AllocationStatus(d.get("status", "proposed")),
    )


# --------------------------------------------------------------------------- #
# UCP checkout
# --------------------------------------------------------------------------- #


def ucp_checkout_to_doc(c: UcpCheckout) -> dict:
    return {
        "id": c.id,
        "order_id": c.order_id,
        "center_id": c.center_id,
        "checkout_request": dict(c.checkout_request),
        "checkout_receipt": dict(c.checkout_receipt),
        "status": c.status,
    }


def ucp_checkout_from_doc(d: dict) -> UcpCheckout:
    return UcpCheckout(
        id=d["id"],
        order_id=d["order_id"],
        center_id=d["center_id"],
        checkout_request=dict(d.get("checkout_request", {})),
        checkout_receipt=dict(d.get("checkout_receipt", {})),
        status=d.get("status", "pending"),
    )


# --------------------------------------------------------------------------- #
# Unit lifecycle
# --------------------------------------------------------------------------- #


def unit_lifecycle_to_doc(u: UnitLifecycle) -> dict:
    return {
        "id": u.id,
        "order_id": u.order_id,
        "allocation_id": u.allocation_id,
        "state": u.state.value,
        "donor_id": u.donor_id,
        "timestamps": dict(u.timestamps),
    }


def unit_lifecycle_from_doc(d: dict) -> UnitLifecycle:
    return UnitLifecycle(
        id=d["id"],
        order_id=d["order_id"],
        allocation_id=d["allocation_id"],
        state=UnitLifecycleState(d.get("state", "DONOR_INVITED")),
        donor_id=d.get("donor_id"),
        timestamps=dict(d.get("timestamps", {})),
    )


# --------------------------------------------------------------------------- #
# Custody receipt (id field is the hash)
# --------------------------------------------------------------------------- #


def receipt_to_doc(r: CustodyReceipt) -> dict:
    return {
        "unit_id": r.unit_id,
        "order_id": r.order_id,
        "stage": r.stage.value,
        "signer_id": r.signer_id,
        "timestamp": r.timestamp,
        "previous_hash": r.previous_hash,
        "hash": r.hash,
        "aevs_reference_id": r.aevs_reference_id,
    }


def receipt_from_doc(d: dict) -> CustodyReceipt:
    return CustodyReceipt(
        unit_id=d["unit_id"],
        order_id=d["order_id"],
        stage=ReceiptStage(d["stage"]),
        signer_id=d["signer_id"],
        timestamp=d["timestamp"],
        previous_hash=d.get("previous_hash"),
        hash=d["hash"],
        aevs_reference_id=d.get("aevs_reference_id"),
    )


# --------------------------------------------------------------------------- #
# Payment
# --------------------------------------------------------------------------- #


def payment_to_doc(p: Payment) -> dict:
    return {
        "id": p.id,
        "order_id": p.order_id,
        "allocation_id": p.allocation_id,
        "authorized_amount": p.authorized_amount,
        "captured_amount": p.captured_amount,
        "payment_intent_id": p.payment_intent_id,
        "status": p.status.value,
    }


def payment_from_doc(d: dict) -> Payment:
    return Payment(
        id=d["id"],
        order_id=d["order_id"],
        allocation_id=d["allocation_id"],
        authorized_amount=d["authorized_amount"],
        captured_amount=d.get("captured_amount", 0.0),
        payment_intent_id=d.get("payment_intent_id"),
        status=PaymentStatus(d.get("status", "authorized")),
    )


# --------------------------------------------------------------------------- #
# FET fee
# --------------------------------------------------------------------------- #


def fet_fee_to_doc(f: FetFee) -> dict:
    return {
        "id": f.id,
        "order_id": f.order_id,
        "center_id": f.center_id,
        "amount_fet": f.amount_fet,
        "tx_hash": f.tx_hash,
        "status": f.status,
    }


def fet_fee_from_doc(d: dict) -> FetFee:
    return FetFee(
        id=d["id"],
        order_id=d["order_id"],
        center_id=d["center_id"],
        amount_fet=d["amount_fet"],
        tx_hash=d.get("tx_hash"),
        status=d.get("status", "recorded"),
    )


# --------------------------------------------------------------------------- #
# Notification
# --------------------------------------------------------------------------- #


def notification_to_doc(n: Notification) -> dict:
    return {
        "id": n.id,
        "donor_id": n.donor_id,
        "type": n.type,
        "payload": dict(n.payload),
        "timestamp": n.timestamp,
    }


def notification_from_doc(d: dict) -> Notification:
    return Notification(
        id=d["id"],
        donor_id=d["donor_id"],
        type=d["type"],
        payload=dict(d.get("payload", {})),
        timestamp=d.get("timestamp"),
    )


# --------------------------------------------------------------------------- #
# Event
# --------------------------------------------------------------------------- #


def event_to_doc(e: Event) -> dict:
    return {
        "id": e.id,
        "order_id": e.order_id,
        "event_type": e.event_type,
        "actor_id": e.actor_id,
        "payload": dict(e.payload),
        "timestamp": e.timestamp,
    }


def event_from_doc(d: dict) -> Event:
    return Event(
        id=d["id"],
        order_id=d["order_id"],
        event_type=d["event_type"],
        actor_id=d["actor_id"],
        payload=dict(d.get("payload", {})),
        timestamp=d.get("timestamp"),
    )
