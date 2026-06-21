"""LifeLink local Orchestrator — Normal SLA and Emergency QSLA flows.

The Orchestrator is the authority for MCP calls, mutable state writes, allocation,
reservation, and final order state. This package implements:
- Issue 003: ``run_normal_order`` and ``handle_lab_result`` (Normal SLA).
- Issue 006: ``run_emergency_order`` and ``handle_emergency_dispatch`` (Emergency
  QSLA — pre-tested stock only, fastest-first, partial fulfillment + escalation).

Both flows use the domain layer (Issue 001) and repository layer (Issue 002)
without touching Stripe, Agentverse, or ASI:One.
"""

from __future__ import annotations

from .center_offers import FRESH_DISCOUNT_FACTOR, build_candidates
from .donor_agent import DonorDecision, DonorPersonalAgent, find_eligible_donor_for_center
from .flow import (
    EmergencyDispatchResult,
    EmergencyOrderResult,
    LabResultResult,
    NormalOrderResult,
    handle_emergency_dispatch,
    handle_lab_result,
    run_emergency_order,
    run_normal_order,
)
from .inventory_claim import claim_inventory_atomic
from .negotiation import NegotiationResult, select_offers
from .payment_hook import authorize_allocation, cancel_payment, finalize_capture

__all__ = [
    "run_normal_order",
    "handle_lab_result",
    "NormalOrderResult",
    "LabResultResult",
    "run_emergency_order",
    "handle_emergency_dispatch",
    "EmergencyOrderResult",
    "EmergencyDispatchResult",
    "build_candidates",
    "FRESH_DISCOUNT_FACTOR",
    "DonorPersonalAgent",
    "DonorDecision",
    "find_eligible_donor_for_center",
    "authorize_allocation",
    "finalize_capture",
    "cancel_payment",
    "claim_inventory_atomic",
    "select_offers",
    "NegotiationResult",
]
