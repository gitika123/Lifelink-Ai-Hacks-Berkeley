"""FET ledger adapters: dry-run (simulated) and Fetch.ai testnet (real transfer).

Issue 012 — the Hospital pays the Courier agent a small testnet FET amount for
the cold-chain logistics service that transports allocated blood units. This is
a LOGISTICS service payment, NOT a donor payment — blood donation stays free and
voluntary.

Two backends, mirroring the :mod:`payment_gateway` pattern:

* :class:`DryRunFetLedger` — in-memory, no network. Returns a deterministic
  simulated tx hash with ``status="simulated"`` so the demo never hard-fails
  and tests stay offline.
* :class:`TestnetFetLedger` — real on-chain FET transfer on the Fetch.ai
  dorado-1 testnet using ``cosmpy`` (Fetch.ai's Python Cosmos SDK client). It
  lazy-imports ``cosmpy`` and degrades to a clearly-labeled simulated transfer
  when the library is missing, the wallet is unfunded, or the broadcast fails.

Use :func:`get_fet_ledger` to pick the backend from environment variables; it
returns a :class:`TestnetFetLedger` only when ``FET_MNEMONIC`` is set and
``cosmpy`` is importable, otherwise a :class:`DryRunFetLedger`.

See ``docs/FET_TESTNET_FUNDING.md`` for testnet wallet funding steps.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Status values written to ``FetFee.status`` and event payloads.
STATUS_TRANSFERRED = "transferred"
STATUS_SIMULATED = "simulated"


@dataclass(frozen=True)
class FetTransferResult:
    """Outcome of an FET transfer request.

    Fields
    ------
    tx_hash
        The on-chain transaction hash when ``status == "transferred"``, or a
        deterministic simulated id (``0xsim_...``) when ``status ==
        "simulated"``. Never empty.
    amount_fet
        The FET amount that was (or would have been) transferred.
    from_address
        The paying agent's wallet address (or a placeholder in simulated mode).
    to_address
        The receiving courier agent's wallet address (or a placeholder).
    status
        ``"transferred"`` for a real on-chain settlement, ``"simulated"`` for
        the labeled fallback.
    memo
        Free-text note. For the simulated fallback this explains WHY the real
        transfer did not happen (e.g. ``"cosmpy not installed"``).
    """

    tx_hash: str
    amount_fet: float
    from_address: str
    to_address: str
    status: str
    memo: str = ""

    @property
    def is_simulated(self) -> bool:
        return self.status == STATUS_SIMULATED


@runtime_checkable
class FetLedger(Protocol):
    """FET ledger boundary used by the Hospital/Orchestrator to pay couriers."""

    backend: str

    def transfer(
        self,
        from_address: str,
        to_address: str,
        amount_fet: float,
        memo: str = "",
    ) -> FetTransferResult: ...

    def balance(self, address: str) -> float: ...


# --------------------------------------------------------------------------- #
# Dry-run ledger (simulated, no network)
# --------------------------------------------------------------------------- #


class DryRunFetLedger:
    """In-memory FET ledger for credential-free demos and tests.

    Always returns a labeled simulated transfer (``status="simulated"``) with a
    deterministic-looking tx hash so downstream code (receipts, chat replies,
    dashboard) sees the same shape as a real transfer.
    """

    backend = "dryrun"

    def __init__(self) -> None:
        self._balances: dict[str, float] = {}

    def fund(self, address: str, amount_fet: float) -> None:
        """Credit a simulated wallet (test helper / demo bootstrap)."""
        if amount_fet < 0:
            raise ValueError("amount_fet must be >= 0")
        self._balances[address] = round(self._balances.get(address, 0.0) + amount_fet, 6)

    def balance(self, address: str) -> float:
        return self._balances.get(address, 0.0)

    def transfer(
        self,
        from_address: str,
        to_address: str,
        amount_fet: float,
        memo: str = "",
    ) -> FetTransferResult:
        if amount_fet < 0:
            raise ValueError("amount_fet must be >= 0")
        tx_hash = f"0xsim_{uuid.uuid4().hex[:32]}"
        # Move simulated balances so repeated runs reflect a real ledger.
        self._balances[from_address] = round(
            self._balances.get(from_address, 0.0) - amount_fet, 6
        )
        self._balances[to_address] = round(
            self._balances.get(to_address, 0.0) + amount_fet, 6
        )
        print(
            f"  [FetLedger:dryrun] SIMULATED TRANSFER {tx_hash} "
            f"{amount_fet} FET {from_address} -> {to_address}"
        )
        return FetTransferResult(
            tx_hash=tx_hash,
            amount_fet=round(amount_fet, 6),
            from_address=from_address,
            to_address=to_address,
            status=STATUS_SIMULATED,
            memo=memo or "dry-run simulated transfer (no on-chain settlement)",
        )


# --------------------------------------------------------------------------- #
# Fetch.ai testnet ledger (real on-chain FET transfer via cosmpy)
# --------------------------------------------------------------------------- #


# Fetch.ai dorado-1 testnet LCD/REST endpoint. Override with FET_LCD_URL for a
# different testnet. See docs/FET_TESTNET_FUNDING.md for faucet + chain details.
_DEFAULT_FET_LCD_URL = "https://rest-dorado.fetch.ai"
_DEFAULT_FET_CHAIN_ID = "dorado-1"
_DEFAULT_FET_DENOM = "atestfet"


class TestnetFetLedger:
    """Real Fetch.ai testnet FET ledger backed by ``cosmpy``.

    ``cosmpy`` is Fetch.ai's official Python client for the Fetch.ai/Cosmos
    chain. It is lazy-imported so the demo and tests run without it. When the
    library is missing, the wallet mnemonic is unset, or the broadcast fails,
    :meth:`transfer` degrades to a clearly-labeled simulated transfer instead
    of raising — the demo never hard-fails (per the Issue 012 fallback rule).

    Wallet funding steps are documented in
    ``docs/FET_TESTNET_FUNDING.md``. The paying wallet (``FET_MNEMONIC``) must
    be funded from the dorado faucet; the courier receiving address is read
    from ``FET_COURIER_ADDRESS`` (or per-call ``to_address``).
    """

    backend = "testnet"

    def __init__(
        self,
        mnemonic: str | None = None,
        lcd_url: str | None = None,
        chain_id: str | None = None,
        denom: str | None = None,
    ) -> None:
        self._mnemonic = (
            mnemonic or os.environ.get("FET_MNEMONIC", "").strip()
        )
        self._lcd_url = (
            lcd_url or os.environ.get("FET_LCD_URL", "").strip()
            or _DEFAULT_FET_LCD_URL
        )
        self._chain_id = (
            chain_id or os.environ.get("FET_CHAIN_ID", "").strip()
            or _DEFAULT_FET_CHAIN_ID
        )
        self._denom = (
            denom or os.environ.get("FET_DENOM", "").strip()
            or _DEFAULT_FET_DENOM
        )
        self._client = None  # lazy cosmpy client
        self._own_address: str | None = None

    def _simulated(
        self,
        from_address: str,
        to_address: str,
        amount_fet: float,
        reason: str,
    ) -> FetTransferResult:
        tx_hash = f"0xsim_{uuid.uuid4().hex[:32]}"
        print(
            f"  [FetLedger:testnet] SIMULATED FALLBACK {tx_hash} "
            f"{amount_fet} FET {from_address} -> {to_address} ({reason})"
        )
        return FetTransferResult(
            tx_hash=tx_hash,
            amount_fet=round(amount_fet, 6),
            from_address=from_address,
            to_address=to_address,
            status=STATUS_SIMULATED,
            memo=f"simulated fallback: {reason}",
        )

    def _ensure_client(self):
        """Lazy-build the cosmpy signing client. Returns ``None`` on any failure."""
        if self._client is not None:
            return self._client
        if not self._mnemonic:
            return None
        try:
            # cosmpy is an optional dependency; import lazily.
            from cosmpy.aerial.client import LedgerClient, NetworkConfig
            from cosmpy.aerial.wallet import LocalWallet
        except ImportError:
            return None
        try:
            cfg = NetworkConfig(
                chain_id=self._chain_id,
                url=self._lcd_url,
                fee_minimum_gas_price=1,
                fee_denomination=self._denom,
                staking_denomination=self._denom,
            )
            client = LedgerClient(cfg)
            wallet = LocalWallet.from_mnemonic(self._mnemonic)
            self._own_address = str(wallet.address())
            self._client = (client, wallet)
            return self._client
        except Exception as err:  # pragma: no cover - depends on optional dep
            print(f"  [FetLedger:testnet] client init failed: {err}")
            return None

    def balance(self, address: str) -> float:
        """Return the testnet FET balance for ``address``, or 0.0 when unavailable."""
        client = self._ensure_client()
        if client is None:
            return 0.0
        try:
            ledger, _wallet = client
            # cosmpy returns amounts in the chain's base denom (atestfet).
            # 1 FET == 1e18 atestfet (Fetch.ai uses 18 decimals).
            resp = ledger.query_bank_balance(address)
            return float(resp) / 1e18
        except Exception:  # pragma: no cover - depends on optional dep
            return 0.0

    def transfer(
        self,
        from_address: str,
        to_address: str,
        amount_fet: float,
        memo: str = "",
    ) -> FetTransferResult:
        """Transfer ``amount_fet`` from the funded wallet to ``to_address``.

        Degrades to a labeled simulated transfer when:
        - ``cosmpy`` is not installed,
        - ``FET_MNEMONIC`` is unset,
        - the paying wallet is unfunded (balance < amount),
        - or the broadcast raises any exception.

        The ``from_address`` argument is informational; the actual signer is the
        wallet derived from ``FET_MNEMONIC``. When ``from_address`` does not
        match that wallet's address, the simulated fallback records the
        requested ``from_address`` for display.
        """
        if amount_fet < 0:
            raise ValueError("amount_fet must be >= 0")
        client = self._ensure_client()
        if client is None:
            return self._simulated(
                from_address, to_address, amount_fet,
                "cosmpy not installed or FET_MNEMONIC unset",
            )
        try:
            ledger, wallet = client
            signer_address = self._own_address or str(wallet.address())
            # Check funding before broadcasting so an unfunded wallet degrades
            # gracefully instead of raising mid-broadcast.
            available = self.balance(signer_address)
            if available < amount_fet:
                return self._simulated(
                    from_address or signer_address, to_address, amount_fet,
                    f"wallet unfunded (have {available} FET, need {amount_fet})",
                )
            amount_base = int(round(amount_fet * 1e18))
            from cosmpy.aerial.tx import Transaction  # noqa: E402
            tx = Transaction()
            tx.add_transfer(signer_address, to_address, amount_base, self._denom)
            tx.fee = 0  # let cosmpy estimate; aerial sets a sane default
            signed = tx.sign()
            tx_hash = ledger.broadcast_tx(signed)
            tx_hash_str = (
                tx_hash.hex() if isinstance(tx_hash, (bytes, bytearray))
                else str(tx_hash)
            )
            print(
                f"  [FetLedger:testnet] TRANSFER {tx_hash_str} "
                f"{amount_fet} FET {signer_address} -> {to_address}"
            )
            return FetTransferResult(
                tx_hash=tx_hash_str,
                amount_fet=round(amount_fet, 6),
                from_address=signer_address,
                to_address=to_address,
                status=STATUS_TRANSFERRED,
                memo=memo,
            )
        except Exception as err:  # pragma: no cover - depends on optional dep
            return self._simulated(
                from_address, to_address, amount_fet,
                f"broadcast failed: {err}",
            )


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def get_fet_ledger() -> FetLedger:
    """Return a :class:`TestnetFetLedger` when ``LIFELINK_FET_ONCHAIN`` is enabled,
    ``FET_MNEMONIC`` is set, and ``cosmpy`` is importable, otherwise a
    :class:`DryRunFetLedger` so demos and tests run without credentials or network access.

    The testnet ledger still degrades to a labeled simulated transfer per-call
    when the wallet is unfunded or the broadcast fails, so the demo never
    hard-fails even when a real ledger is selected.

    Issue 040: The LIFELINK_FET_ONCHAIN flag (default 0 = simulated) controls
    whether real on-chain transfers are attempted. When the flag is off or
    credentials are missing, the dry-run simulated backend is used.
    """
    # Check if on-chain mode is enabled via flag
    onchain_enabled = os.environ.get("LIFELINK_FET_ONCHAIN", "").strip() in {
        "1",
        "true",
        "True",
        "yes",
        "YES",
    }

    mnemonic = os.environ.get("FET_MNEMONIC", "").strip()
    if onchain_enabled and mnemonic:
        try:
            import cosmpy  # noqa: F401
        except ImportError:
            pass
        else:
            return TestnetFetLedger(mnemonic=mnemonic)
    return DryRunFetLedger()
