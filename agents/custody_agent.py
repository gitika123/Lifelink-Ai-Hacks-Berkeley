"""Custody / AEVS Agent.

Owns dispatch / receive / verify through messages. Calls the existing
boundary functions in ``lifelink.domain.custody`` — does NOT reimplement them.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator calls the same methods directly.
"""

from __future__ import annotations

from lifelink.agent_messages import (
    CustodyReceiptMessage,
    DispatchUnitMessage,
    ReceiveUnitMessage,
    VerifyChainMessage,
    VerifyChainResultMessage,
)
from lifelink.domain.custody import (
    dispatch_unit,
    receive_unit,
    verify_chain,
)
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log


class CustodyAgent:
    """Custody / AEVS Agent — owns dispatch/receive/verify via hash-chained receipts."""

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos

    @property
    def name(self) -> str:
        return "CustodyAgent"

    def handle_dispatch(self, msg: DispatchUnitMessage) -> CustodyReceiptMessage:
        """Create a dispatch (genesis) custody receipt."""
        agent_log(self.name, f"Dispatching unit {msg.unit_id} from {msg.signer_id}")

        receipt = dispatch_unit(
            unit_id=msg.unit_id,
            order_id=msg.order_id,
            signer_id=msg.signer_id,
            timestamp=msg.timestamp,
        )
        self._repos.receipts.insert(receipt)
        agent_log(self.name, f"Dispatch receipt: hash={receipt.hash[:16]}...")

        return CustodyReceiptMessage(
            unit_id=receipt.unit_id,
            order_id=receipt.order_id,
            stage=receipt.stage.value,
            signer_id=receipt.signer_id,
            timestamp=receipt.timestamp,
            previous_hash=receipt.previous_hash,
            hash=receipt.hash,
            aevs_reference_id=receipt.aevs_reference_id,
        )

    def handle_receive(self, msg: ReceiveUnitMessage) -> CustodyReceiptMessage:
        """Create a receive receipt chained to the dispatch receipt."""
        agent_log(self.name, f"Receiving unit {msg.unit_id} at {msg.signer_id}")

        # Find the dispatch receipt for this unit.
        dispatch_receipts = self._repos.receipts.list({
            "unit_id": msg.unit_id,
            "order_id": msg.order_id,
        })
        dispatch_receipts = [r for r in dispatch_receipts if r.stage.value == "dispatch"]
        if not dispatch_receipts:
            agent_log(self.name, f"ERROR: No dispatch receipt found for unit {msg.unit_id}")
            return CustodyReceiptMessage(unit_id=msg.unit_id, order_id=msg.order_id)

        dispatch_receipt = dispatch_receipts[0]
        receipt = receive_unit(
            dispatch_receipt=dispatch_receipt,
            signer_id=msg.signer_id,
            timestamp=msg.timestamp,
        )
        self._repos.receipts.insert(receipt)
        agent_log(self.name, f"Receive receipt: hash={receipt.hash[:16]}... "
                f"chained to {receipt.previous_hash[:16]}...")

        return CustodyReceiptMessage(
            unit_id=receipt.unit_id,
            order_id=receipt.order_id,
            stage=receipt.stage.value,
            signer_id=receipt.signer_id,
            timestamp=receipt.timestamp,
            previous_hash=receipt.previous_hash,
            hash=receipt.hash,
            aevs_reference_id=receipt.aevs_reference_id,
        )

    def handle_verify_chain(self, msg: VerifyChainMessage) -> VerifyChainResultMessage:
        """Verify the custody chain for a unit."""
        agent_log(self.name, f"Verifying chain for unit {msg.unit_id}")

        receipts = self._repos.receipts.list({
            "unit_id": msg.unit_id,
            "order_id": msg.order_id,
        })
        result = verify_chain(receipts)

        status = "OK" if result.ok else f"FAIL: {result.reason}"
        agent_log(self.name, f"Chain verification: {status}")

        return VerifyChainResultMessage(
            unit_id=msg.unit_id,
            order_id=msg.order_id,
            ok=result.ok,
            reason=result.reason,
        )
