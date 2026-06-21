"""Adapter (IO) layer for LifeLink.

Wraps the pure domain logic with the integration concerns Issue 004 needs:

* :mod:`payment_gateway` — manual-capture PaymentIntents (dry-run + Stripe).
* :mod:`custody_service` — hash-chained dispatch/receive receipts via repositories.
* :mod:`finalization` — custody-gated capture / void.
* :mod:`fet_ledger` — on-chain FET transfers for the courier logistics fee
  (Issue 012); dry-run simulated + Fetch.ai testnet backends.
"""

from __future__ import annotations

from .custody_service import CustodyService
from .fet_ledger import (
    DryRunFetLedger,
    FetLedger,
    FetTransferResult,
    TestnetFetLedger,
    get_fet_ledger,
)
from .finalization import FinalizeResult, finalize_allocation_payment
from .payment_gateway import (
    CaptureResult,
    DryRunPaymentGateway,
    PaymentGateway,
    StripePaymentGateway,
    get_payment_gateway,
)

__all__ = [
    "PaymentGateway",
    "DryRunPaymentGateway",
    "StripePaymentGateway",
    "CaptureResult",
    "get_payment_gateway",
    "CustodyService",
    "finalize_allocation_payment",
    "FinalizeResult",
    "FetLedger",
    "DryRunFetLedger",
    "TestnetFetLedger",
    "FetTransferResult",
    "get_fet_ledger",
]
