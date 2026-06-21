"""FET payment handler for UCP checkout completion (Issue 025).

Wraps :func:`lifelink.adapters.fet_ledger.get_fet_ledger` — the SAME ledger the
Issue 012 courier payment uses — so UCP checkout completion settles in **real
on-chain FET** when ``FET_MNEMONIC`` is set, and the project's standard
labeled-simulated fallback otherwise. A real :class:`FetTransferResult` with a
non-empty ``tx_hash`` is always returned; a fake tx hash is never hardcoded.

The handler is decoupled from the ledger construction: it receives an
injected ``FetLedger`` (so tests pass a ``DryRunFetLedger``), reads the paying
+ receiving addresses from env/config, and returns the transfer result. The
bridge (:mod:`lifelink.ucp.bridge`) persists the ``FetFee`` record and emits
the ``FET_FEE_PAID`` event, mirroring the Issue 012 pattern exactly so the
event stream / dashboard surface UCP settlements the same way as courier
settlements.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from lifelink.adapters.fet_ledger import (
    DryRunFetLedger,
    FetLedger,
    FetTransferResult,
    get_fet_ledger,
)

#: Default paying wallet label (the hospital/buyer agent). The real testnet
#: wallet is the one configured on the ledger via ``FET_MNEMONIC``.
DEFAULT_FROM_ADDRESS = "hospital-ucp-buyer"

#: Default receiving wallet (the blood center merchant). Override with
#: ``FET_MERCHANT_ADDRESS``. Falls back to a center-keyed placeholder so the
#: dry-run ledger still moves simulated balances deterministically.
DEFAULT_TO_ADDRESS = "merchant-fet-address"


@dataclass(frozen=True)
class SettlementResult:
    """Outcome of settling a UCP checkout in FET."""

    transfer: FetTransferResult
    from_address: str
    to_address: str
    amount_fet: float

    @property
    def tx_hash(self) -> str:
        return self.transfer.tx_hash

    @property
    def status(self) -> str:
        return self.transfer.status

    @property
    def is_simulated(self) -> bool:
        return self.transfer.is_simulated


class FetPaymentHandler:
    """Settles a UCP checkout total in FET via the shared FET ledger.

    The ledger is injected (or resolved from env via :func:`get_fet_ledger`)
    so the handler itself has no network code and is unit-testable with a
    :class:`DryRunFetLedger`.
    """

    def __init__(
        self,
        ledger: FetLedger | None = None,
        *,
        from_address: str | None = None,
        to_address: str | None = None,
    ) -> None:
        self._ledger = ledger if ledger is not None else get_fet_ledger()
        self._from_address = (
            from_address
            or os.environ.get("LIFELINK_UCP_FET_FROM_ADDRESS", "")
            or DEFAULT_FROM_ADDRESS
        )
        self._to_address = (
            to_address
            or os.environ.get("FET_MERCHANT_ADDRESS", "")
            or os.environ.get("LIFELINK_UCP_FET_TO_ADDRESS", "")
            or DEFAULT_TO_ADDRESS
        )

    @property
    def ledger(self) -> FetLedger:
        return self._ledger

    @property
    def backend(self) -> str:
        return getattr(self._ledger, "backend", "dryrun")

    def settle(
        self,
        amount_fet: float,
        *,
        order_id: str = "",
        center_id: str = "",
        from_address: str | None = None,
        to_address: str | None = None,
    ) -> SettlementResult:
        """Transfer ``amount_fet`` FET from the buyer to the center merchant.

        Returns a :class:`SettlementResult` carrying the real
        :class:`FetTransferResult` (with ``tx_hash``). Never raises on
        simulated fallback — the ledger's own fallback rule guarantees a
        labeled simulated result.
        """
        if amount_fet <= 0:
            raise ValueError("settlement amount must be > 0")
        payer = from_address or self._from_address
        payee = to_address or self._to_address
        memo = f"ucp checkout {order_id} center={center_id} amount={amount_fet}FET"
        transfer = self._ledger.transfer(
            from_address=payer,
            to_address=payee,
            amount_fet=amount_fet,
            memo=memo,
        )
        return SettlementResult(
            transfer=transfer,
            from_address=payer,
            to_address=payee,
            amount_fet=transfer.amount_fet,
        )


def dry_run_handler() -> FetPaymentHandler:
    """Build a handler backed by a fresh :class:`DryRunFetLedger (for tests/demo)."""
    ledger = DryRunFetLedger()
    return FetPaymentHandler(ledger=ledger)


__all__ = [
    "DEFAULT_FROM_ADDRESS",
    "DEFAULT_TO_ADDRESS",
    "FetPaymentHandler",
    "SettlementResult",
    "dry_run_handler",
]
