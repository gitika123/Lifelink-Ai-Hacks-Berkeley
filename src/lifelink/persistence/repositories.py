"""Repository layer over the database abstraction.

A generic ``Repository`` maps one collection to one domain dataclass via explicit
``to_doc`` / ``from_doc`` mappers (no reflection/``getattr`` tricks).
``LifeLinkRepositories`` bundles one repository per collection; the Orchestrator
is the intended owner of mutable writes. The ``events`` repository is append-only.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Generic, TypeVar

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

from . import serialization as ser
from .db import CollectionLike, Database

T = TypeVar("T")


class AppendOnlyViolation(RuntimeError):
    """Raised when an append-only collection is mutated/deleted in place."""


class Repository(Generic[T]):
    """CRUD over one collection using explicit document mappers."""

    def __init__(
        self,
        collection: CollectionLike,
        to_doc: Callable[[T], dict],
        from_doc: Callable[[dict], T],
        id_field: str = "id",
        append_only: bool = False,
    ) -> None:
        self._collection = collection
        self._to_doc = to_doc
        self._from_doc = from_doc
        self._id_field = id_field
        self._append_only = append_only

    def insert(self, entity: T) -> T:
        self._collection.insert_one(self._to_doc(entity))
        return entity

    def get(self, entity_id: str) -> T | None:
        doc = self._collection.find_one({self._id_field: entity_id})
        return self._from_doc(doc) if doc is not None else None

    def list(self, query: dict | None = None) -> list[T]:
        return [self._from_doc(doc) for doc in self._collection.find(query or {})]

    def count(self, query: dict | None = None) -> int:
        return self._collection.count_documents(query or {})

    def find_one_and_update(self, query: dict, update: dict) -> T | None:
        """Atomically find one matching entity, apply a ``$set`` update, return it.

        Backed by the collection's ``find_one_and_update`` primitive so the
        read-then-write is a single atomic step (optimistic lock). Returns the
        updated entity, or ``None`` when nothing matched.
        """
        doc = self._collection.find_one_and_update(query or {}, update)
        return self._from_doc(doc) if doc is not None else None

    def replace(self, entity: T) -> T:
        if self._append_only:
            raise AppendOnlyViolation("This collection is append-only")
        doc = self._to_doc(entity)
        self._collection.replace_one({self._id_field: doc[self._id_field]}, doc, upsert=True)
        return entity

    def upsert(self, entity: T) -> T:
        doc = self._to_doc(entity)
        if self._append_only:
            raise AppendOnlyViolation("This collection is append-only")
        self._collection.replace_one({self._id_field: doc[self._id_field]}, doc, upsert=True)
        return entity

    def delete(self, entity_id: str) -> None:
        if self._append_only:
            raise AppendOnlyViolation("This collection is append-only")
        self._collection.delete_many({self._id_field: entity_id})


@dataclass
class LifeLinkRepositories:
    """All LifeLink repositories, one per MongoDB collection."""

    hospitals: Repository[Hospital]
    centers: Repository[Center]
    donors: Repository[Donor]
    inventory: Repository[InventoryUnit]
    orders: Repository[Order]
    allocations: Repository[Allocation]
    ucp_checkouts: Repository[UcpCheckout]
    units_lifecycle: Repository[UnitLifecycle]
    receipts: Repository[CustodyReceipt]
    payments: Repository[Payment]
    fet_fees: Repository[FetFee]
    notifications: Repository[Notification]
    events: Repository[Event]


def build_repositories(db: Database) -> LifeLinkRepositories:
    """Wire every repository to its collection on ``db``."""
    return LifeLinkRepositories(
        hospitals=Repository(
            db.collection("hospitals"), ser.hospital_to_doc, ser.hospital_from_doc
        ),
        centers=Repository(db.collection("centers"), ser.center_to_doc, ser.center_from_doc),
        donors=Repository(db.collection("donors"), ser.donor_to_doc, ser.donor_from_doc),
        inventory=Repository(
            db.collection("inventory"), ser.inventory_to_doc, ser.inventory_from_doc
        ),
        orders=Repository(db.collection("orders"), ser.order_to_doc, ser.order_from_doc),
        allocations=Repository(
            db.collection("allocations"), ser.allocation_to_doc, ser.allocation_from_doc
        ),
        ucp_checkouts=Repository(
            db.collection("ucp_checkouts"),
            ser.ucp_checkout_to_doc,
            ser.ucp_checkout_from_doc,
        ),
        units_lifecycle=Repository(
            db.collection("units_lifecycle"),
            ser.unit_lifecycle_to_doc,
            ser.unit_lifecycle_from_doc,
        ),
        receipts=Repository(
            db.collection("receipts"),
            ser.receipt_to_doc,
            ser.receipt_from_doc,
            id_field="hash",
        ),
        payments=Repository(db.collection("payments"), ser.payment_to_doc, ser.payment_from_doc),
        fet_fees=Repository(db.collection("fet_fees"), ser.fet_fee_to_doc, ser.fet_fee_from_doc),
        notifications=Repository(
            db.collection("notifications"),
            ser.notification_to_doc,
            ser.notification_from_doc,
        ),
        events=Repository(
            db.collection("events"),
            ser.event_to_doc,
            ser.event_from_doc,
            append_only=True,
        ),
    )
