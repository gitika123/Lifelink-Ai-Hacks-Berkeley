"""Enumerations for the LifeLink domain.

All enums subclass ``str`` so values serialize cleanly to JSON/MongoDB and match
the document-model field values described in the PRD data model.
"""

from __future__ import annotations

from enum import Enum


class BloodType(str, Enum):
    O_NEG = "O-"
    O_POS = "O+"
    A_NEG = "A-"
    A_POS = "A+"
    B_NEG = "B-"
    B_POS = "B+"
    AB_NEG = "AB-"
    AB_POS = "AB+"


class Component(str, Enum):
    # MVP supports whole blood only; kept as an enum for future plasma/platelets.
    WHOLE = "whole"


class OrderMode(str, Enum):
    NORMAL = "normal"
    EMERGENCY = "emergency"


class SLATier(str, Enum):
    NORMAL = "normal"
    QUICK = "quick"


class AllocationSource(str, Enum):
    STOCK = "stock"
    FRESH = "fresh"


class InventoryState(str, Enum):
    AVAILABLE = "AVAILABLE"
    RESERVED = "RESERVED"
    COMMITTED = "COMMITTED"


class UnitLifecycleState(str, Enum):
    DONOR_INVITED = "DONOR_INVITED"
    DONOR_ACCEPTED = "DONOR_ACCEPTED"
    DONOR_DONATED = "DONOR_DONATED"
    IN_TESTING = "IN_TESTING"
    TESTED = "TESTED"
    COMMITTED = "COMMITTED"
    DISPATCHED = "DISPATCHED"
    RECEIVED = "RECEIVED"
    CAPTURED = "CAPTURED"


class ReserveEvent(str, Enum):
    LAB_RESULT_RECEIVED = "LAB_RESULT_RECEIVED"
    LAB_RESULT_FAILED = "LAB_RESULT_FAILED"


class ReceiptStage(str, Enum):
    DISPATCH = "dispatch"
    RECEIVE = "receive"


class PaymentStatus(str, Enum):
    AUTHORIZED = "authorized"
    CAPTURED = "captured"
    VOIDED = "voided"
    CANCELLED = "cancelled"


class OrderStatus(str, Enum):
    CREATED = "created"
    ALLOCATED = "allocated"
    PARTIALLY_FULFILLED = "partially_fulfilled"
    FULFILLED = "fulfilled"
    ESCALATED = "escalated"


class AllocationStatus(str, Enum):
    PROPOSED = "proposed"
    AUTHORIZED = "authorized"
    FINALIZED = "finalized"
    CANCELLED = "cancelled"
