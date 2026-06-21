"""Custody hash-chain receipts and verification.

Custody proof is a two-signature handoff per unit:

* Center signs ``DISPATCHED`` -> receipt #1 (genesis, ``previous_hash`` empty).
* Hospital signs ``RECEIVED`` -> receipt #2, chained to receipt #1's hash.

``verify_chain`` recomputes every hash and validates the linkage, rejecting
missing, mismatched, or tampered receipt chains. Real AEVS signing can later wrap
the same ``dispatch_unit`` / ``receive_unit`` calls; ``aevs_reference_id`` stays
``None`` until then (no fake reference IDs).
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from .enums import ReceiptStage
from .models import CustodyReceipt

_GENESIS = ""


def compute_receipt_hash(
    unit_id: str,
    order_id: str,
    stage: ReceiptStage,
    signer_id: str,
    timestamp: str,
    previous_hash: str | None,
) -> str:
    """Deterministic SHA-256 over the receipt's canonical fields + previous hash."""
    payload = "|".join(
        [
            unit_id,
            order_id,
            stage.value,
            signer_id,
            timestamp,
            previous_hash or _GENESIS,
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def dispatch_unit(
    unit_id: str,
    order_id: str,
    signer_id: str,
    timestamp: str,
    aevs_reference_id: str | None = None,
) -> CustodyReceipt:
    """Create the genesis (dispatch) receipt signed by the center."""
    h = compute_receipt_hash(
        unit_id, order_id, ReceiptStage.DISPATCH, signer_id, timestamp, _GENESIS
    )
    return CustodyReceipt(
        unit_id=unit_id,
        order_id=order_id,
        stage=ReceiptStage.DISPATCH,
        signer_id=signer_id,
        timestamp=timestamp,
        previous_hash=None,
        hash=h,
        aevs_reference_id=aevs_reference_id,
    )


def receive_unit(
    dispatch_receipt: CustodyReceipt,
    signer_id: str,
    timestamp: str,
    aevs_reference_id: str | None = None,
) -> CustodyReceipt:
    """Create the receive receipt chained to a dispatch receipt."""
    if dispatch_receipt.stage is not ReceiptStage.DISPATCH:
        raise ValueError("receive_unit requires a DISPATCH receipt to chain from")
    h = compute_receipt_hash(
        dispatch_receipt.unit_id,
        dispatch_receipt.order_id,
        ReceiptStage.RECEIVE,
        signer_id,
        timestamp,
        dispatch_receipt.hash,
    )
    return CustodyReceipt(
        unit_id=dispatch_receipt.unit_id,
        order_id=dispatch_receipt.order_id,
        stage=ReceiptStage.RECEIVE,
        signer_id=signer_id,
        timestamp=timestamp,
        previous_hash=dispatch_receipt.hash,
        hash=h,
        aevs_reference_id=aevs_reference_id,
    )


@dataclass(frozen=True)
class VerificationResult:
    ok: bool
    reason: str | None = None


# Stable reason codes.
REASON_MISSING_DISPATCH = "missing_dispatch"
REASON_MISSING_RECEIVE = "missing_receive"
REASON_UNIT_MISMATCH = "unit_id_mismatch"
REASON_ORDER_MISMATCH = "order_id_mismatch"
REASON_TAMPERED_DISPATCH = "tampered_dispatch_hash"
REASON_TAMPERED_RECEIVE = "tampered_receive_hash"
REASON_BROKEN_CHAIN = "broken_chain_link"


def verify_chain(receipts: list[CustodyReceipt]) -> VerificationResult:
    """Verify a per-unit dispatch -> receive custody chain.

    Rejects: missing dispatch, missing receive, mismatched unit/order IDs between
    the two receipts, a tampered hash on either receipt, or a broken chain link
    (receive not pointing at the dispatch hash).
    """
    dispatches = [r for r in receipts if r.stage is ReceiptStage.DISPATCH]
    receives = [r for r in receipts if r.stage is ReceiptStage.RECEIVE]

    if not dispatches:
        return VerificationResult(False, REASON_MISSING_DISPATCH)
    if not receives:
        return VerificationResult(False, REASON_MISSING_RECEIVE)

    dispatch = dispatches[0]
    receive = receives[0]

    if dispatch.unit_id != receive.unit_id:
        return VerificationResult(False, REASON_UNIT_MISMATCH)
    if dispatch.order_id != receive.order_id:
        return VerificationResult(False, REASON_ORDER_MISMATCH)

    expected_dispatch = compute_receipt_hash(
        dispatch.unit_id,
        dispatch.order_id,
        ReceiptStage.DISPATCH,
        dispatch.signer_id,
        dispatch.timestamp,
        _GENESIS,
    )
    if dispatch.hash != expected_dispatch:
        return VerificationResult(False, REASON_TAMPERED_DISPATCH)

    if receive.previous_hash != dispatch.hash:
        return VerificationResult(False, REASON_BROKEN_CHAIN)

    expected_receive = compute_receipt_hash(
        receive.unit_id,
        receive.order_id,
        ReceiptStage.RECEIVE,
        receive.signer_id,
        receive.timestamp,
        dispatch.hash,
    )
    if receive.hash != expected_receive:
        return VerificationResult(False, REASON_TAMPERED_RECEIVE)

    return VerificationResult(True, None)
