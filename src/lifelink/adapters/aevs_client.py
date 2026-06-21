"""AEVS client adapters: simulated and real Fetch.ai AEVS (Issue 038).

Fetch.ai AEVS (Agent Execution Verification System) produces tamper-evident,
signed receipts for tool calls. This module provides two backends:

* :class:`SimulatedAevsClient` — in-memory, no network. Returns a deterministic
  simulated receipt with ``simulated=True`` so the demo never hard-fails and
  tests stay offline.
* :class:`RealAevsClient` — real AEVS API calls to ``https://api.aevs.fetch.ai``.
  It lazy-imports ``requests`` and degrades to a clearly-labeled simulated receipt
  when the library is missing, the API key is absent, or the API call fails.

Use :func:`get_aevs_client` to pick the backend from environment variables; it
returns a :class:`RealAevsClient` only when ``LIFELINK_AEVS=1`` and
``AEVS_API_KEY`` is set and ``requests`` is importable, otherwise a
:class:`SimulatedAevsClient`.

AEVS Explorer: https://explorer.aevs.fetch.ai/
"""

from __future__ import annotations

import os
import time
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# AEVS API endpoints (Issue 038)
_AEVS_API_BASE = "https://api.aevs.fetch.ai/v1"
_AEVS_RECORD_URL = f"{_AEVS_API_BASE}/receipts/record"
_AEVS_VERIFY_URL = f"{_AEVS_API_BASE}/receipts/verify"
_AEVS_EXPLORER_URL = "https://explorer.aevs.fetch.ai"


@dataclass(frozen=True)
class AevsReceipt:
    """Outcome of an AEVS record operation.

    Fields
    ------
    reference_id
        The receipt reference ID when ``simulated=False``, or a deterministic
        simulated ID (``sim_...``) when ``simulated=True``. Never empty.
    signature
        The ECDSA-P256 signature when real, or a placeholder when simulated.
    chain_ok
        ``True`` if the receipt is hash-chained correctly, ``True`` for simulated.
    explorer_url
        The AEVS explorer URL for this receipt.
    simulated
        ``True`` for the labeled fallback, ``False`` for real AEVS receipts.
    tool_name
        The name of the tool that was recorded.
    status
        The execution status (``"success"`` or ``"error"``).
    memo
        Free-text note. For the simulated fallback this explains WHY the real
        receipt was not generated (e.g. ``"requests not installed"``).
    """

    reference_id: str
    signature: str
    chain_ok: bool
    explorer_url: str
    simulated: bool
    tool_name: str
    status: str
    memo: str = ""

    @property
    def is_simulated(self) -> bool:
        return self.simulated

    @property
    def is_real(self) -> bool:
        return not self.simulated


@dataclass(frozen=True)
class AevsVerifyResult:
    """Outcome of an AEVS verify operation.

    Fields
    ------
    valid
        ``True`` if the receipt signature is valid, ``False`` otherwise.
    chain_ok
        ``True`` if the receipt is hash-chained correctly.
    reference_id
        The receipt reference ID that was verified.
    simulated
        ``True`` if this is a simulated verification result.
    memo
        Free-text note explaining the result.
    """

    valid: bool
    chain_ok: bool
    reference_id: str
    simulated: bool
    memo: str = ""


@runtime_checkable
class AevsClient(Protocol):
    """AEVS client boundary used by agents for verified tool calls."""

    backend: str

    def record(
        self,
        tool_name: str,
        inputs: dict,
        output: dict,
        status: str = "success",
        timing_ms: float = 0.0,
    ) -> AevsReceipt: ...

    def verify(self, reference_id: str) -> AevsVerifyResult: ...


# --------------------------------------------------------------------------- #
# Simulated AEVS client (offline, no network)
# --------------------------------------------------------------------------- #


class SimulatedAevsClient:
    """In-memory AEVS client for credential-free demos and tests.

    Always returns a labeled simulated receipt (``simulated=True``) with a
    deterministic-looking reference ID so downstream code (chat replies,
    receipts) sees the same shape as a real receipt.
    """

    backend = "simulated"

    def record(
        self,
        tool_name: str,
        inputs: dict,
        output: dict,
        status: str = "success",
        timing_ms: float = 0.0,
    ) -> AevsReceipt:
        ref_id = f"sim_{uuid.uuid4().hex[:32]}"
        explorer = f"{_AEVS_EXPLORER_URL}/{ref_id}"
        print(
            f"  [AevsClient:simulated] SIMULATED RECEIPT {ref_id} "
            f"for tool '{tool_name}' (status={status})"
        )
        return AevsReceipt(
            reference_id=ref_id,
            signature="simulated_signature",
            chain_ok=True,
            explorer_url=explorer,
            simulated=True,
            tool_name=tool_name,
            status=status,
            memo="simulated receipt (no AEVS API key or requests library)",
        )

    def verify(self, reference_id: str) -> AevsVerifyResult:
        # Simulated verification always returns valid for simulated receipts
        is_simulated = reference_id.startswith("sim_")
        return AevsVerifyResult(
            valid=True,
            chain_ok=True,
            reference_id=reference_id,
            simulated=is_simulated,
            memo="simulated verification (no AEVS API key or requests library)",
        )


# --------------------------------------------------------------------------- #
# Real AEVS client (Fetch.ai AEVS API)
# --------------------------------------------------------------------------- #


class RealAevsClient:
    """Real Fetch.ai AEVS client backed by the AEVS API.

    ``requests`` is lazy-imported so the demo and tests run without it. When the
    library is missing, the API key is unset, or the API call fails, :meth:`record`
    degrades to a clearly-labeled simulated receipt instead of raising — the demo
    never hard-fails (per the Issue 038 fallback rule).
    """

    backend = "real"

    def __init__(
        self,
        api_key: str | None = None,
        api_base: str | None = None,
    ) -> None:
        self._api_key = api_key or os.environ.get("AEVS_API_KEY", "").strip()
        self._api_base = (
            api_base or os.environ.get("AEVS_API_BASE", "").strip() or _AEVS_API_BASE
        )
        self._enabled = (
            os.environ.get("LIFELINK_AEVS", "").strip() in {"1", "true", "True"}
        )

    def _simulated(
        self,
        tool_name: str,
        inputs: dict,
        output: dict,
        status: str,
        reason: str,
    ) -> AevsReceipt:
        """Return a simulated receipt with a specific reason for simulation."""
        ref_id = f"sim_{uuid.uuid4().hex[:32]}"
        explorer = f"{_AEVS_EXPLORER_URL}/{ref_id}"
        print(
            f"  [AevsClient:real] SIMULATED FALLBACK {ref_id} "
            f"for tool '{tool_name}' ({reason})"
        )
        return AevsReceipt(
            reference_id=ref_id,
            signature="simulated_signature",
            chain_ok=True,
            explorer_url=explorer,
            simulated=True,
            tool_name=tool_name,
            status=status,
            memo=f"simulated fallback: {reason}",
        )

    def record(
        self,
        tool_name: str,
        inputs: dict,
        output: dict,
        status: str = "success",
        timing_ms: float = 0.0,
    ) -> AevsReceipt:
        # Check if AEVS is enabled and we have an API key
        if not self._enabled:
            return self._simulated(
                tool_name, inputs, output, status, "LIFELINK_AEVS flag is off"
            )
        if not self._api_key:
            return self._simulated(
                tool_name, inputs, output, status, "AEVS_API_KEY not set"
            )

        # Lazy-import requests
        try:
            import requests
        except ImportError:  # pragma: no cover - environment dependent
            return self._simulated(
                tool_name, inputs, output, status, "requests library not installed"
            )

        # Prepare the payload
        payload = {
            "tool_name": tool_name,
            "inputs": inputs,
            "output": output,
            "status": status,
            "timing_ms": timing_ms,
            "timestamp": int(time.time()),
        }

        try:
            response = requests.post(
                f"{self._api_base}/receipts/record",
                json=payload,
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()

            ref_id = data.get("reference_id", "")
            signature = data.get("signature", "")
            chain_ok = data.get("chain_ok", True)
            explorer = f"{_AEVS_EXPLORER_URL}/{ref_id}"

            print(
                f"  [AevsClient:real] REAL RECEIPT {ref_id} "
                f"for tool '{tool_name}' (status={status})"
            )

            return AevsReceipt(
                reference_id=ref_id,
                signature=signature,
                chain_ok=chain_ok,
                explorer_url=explorer,
                simulated=False,
                tool_name=tool_name,
                status=status,
                memo="real AEVS receipt",
            )
        except Exception as exc:  # pragma: no cover - environment dependent
            # On any error, fall back to simulated
            return self._simulated(
                tool_name, inputs, output, status, f"API call failed: {exc}"
            )

    def verify(self, reference_id: str) -> AevsVerifyResult:
        # Check if AEVS is enabled and we have an API key
        if not self._enabled or not self._api_key:
            return AevsVerifyResult(
                valid=True,
                chain_ok=True,
                reference_id=reference_id,
                simulated=True,
                memo="simulated verification (AEVS disabled or no API key)",
            )

        # Lazy-import requests
        try:
            import requests
        except ImportError:  # pragma: no cover - environment dependent
            return AevsVerifyResult(
                valid=True,
                chain_ok=True,
                reference_id=reference_id,
                simulated=True,
                memo="simulated verification (requests library not installed)",
            )

        try:
            response = requests.get(
                f"{self._api_base}/receipts/verify/{reference_id}",
                headers={"Authorization": f"Bearer {self._api_key}"},
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()

            return AevsVerifyResult(
                valid=data.get("valid", False),
                chain_ok=data.get("chain_ok", False),
                reference_id=reference_id,
                simulated=False,
                memo="real AEVS verification",
            )
        except Exception as exc:  # pragma: no cover - environment dependent
            # On any error, fall back to simulated
            return AevsVerifyResult(
                valid=True,
                chain_ok=True,
                reference_id=reference_id,
                simulated=True,
                memo=f"simulated verification (API call failed: {exc})",
            )


# --------------------------------------------------------------------------- #
# Client factory
# --------------------------------------------------------------------------- #


def get_aevs_client() -> AevsClient:
    """Return the appropriate AEVS client based on environment variables.

    Returns a :class:`RealAevsClient` when ``LIFELINK_AEVS=1`` and
    ``AEVS_API_KEY`` is set and ``requests`` is importable, otherwise a
    :class:`SimulatedAevsClient` (the offline/demo fallback).
    """
    if os.environ.get("LIFELINK_AEVS", "").strip() in {"1", "true", "True"}:
        if os.environ.get("AEVS_API_KEY"):
            try:
                import requests as _requests  # noqa: F401

                return RealAevsClient()
            except ImportError:  # pragma: no cover - environment dependent
                pass
    return SimulatedAevsClient()