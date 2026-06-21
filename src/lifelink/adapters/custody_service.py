"""Custody service: wraps the pure hash-chain functions and persists receipts.

The pure custody logic (``dispatch_unit`` / ``receive_unit`` / ``verify_chain``)
lives in :mod:`lifelink.domain.custody`. This service is the IO layer: it stores
each receipt through ``repos.receipts`` (keyed by hash) and reads them back for
verification. Real AEVS signing can later wrap the same calls; until then
``aevs_reference_id`` stays ``None`` (no fake reference IDs).
"""

from __future__ import annotations

from lifelink.domain.custody import (
    VerificationResult,
    dispatch_unit,
    receive_unit,
    verify_chain,
)
from lifelink.domain.enums import ReceiptStage
from lifelink.domain.models import CustodyReceipt
from lifelink.persistence.repositories import LifeLinkRepositories


class CustodyService:
    """Two-signature custody handoff persisted through the repository layer."""

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos

    def dispatch(
        self, unit_id: str, order_id: str, signer_id: str, timestamp: str
    ) -> CustodyReceipt:
        """Center signs DISPATCHED — genesis receipt for ``unit_id``."""
        receipt = dispatch_unit(unit_id, order_id, signer_id, timestamp)
        self._repos.receipts.insert(receipt)
        print(
            f"  [CustodyMCP] DISPATCH unit={unit_id} order={order_id} "
            f"signer={signer_id} hash={receipt.hash[:12]}"
        )
        return receipt

    def receive(
        self, unit_id: str, order_id: str, signer_id: str, timestamp: str
    ) -> CustodyReceipt:
        """Hospital signs RECEIVED — chained to the unit's dispatch receipt."""
        dispatches = [
            r
            for r in self._repos.receipts.list({"unit_id": unit_id})
            if r.stage is ReceiptStage.DISPATCH
        ]
        if not dispatches:
            raise ValueError(f"no dispatch receipt found for unit {unit_id}")
        receipt = receive_unit(dispatches[0], signer_id, timestamp)
        self._repos.receipts.insert(receipt)
        print(
            f"  [CustodyMCP] RECEIVE unit={unit_id} order={order_id} "
            f"signer={signer_id} hash={receipt.hash[:12]}"
        )
        return receipt

    def verify(self, unit_id: str) -> VerificationResult:
        """Verify the full dispatch -> receive chain for ``unit_id``."""
        receipts = self._repos.receipts.list({"unit_id": unit_id})
        result = verify_chain(receipts)
        status = "OK" if result.ok else f"REJECTED ({result.reason})"
        print(f"  [CustodyMCP] VERIFY unit={unit_id} -> {status}")
        return result
