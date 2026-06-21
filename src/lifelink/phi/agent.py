"""Issue 037 — PHI Vault Agent implementation.

The PhiVaultAgent is the sole guardian of Protected Health Information (PHI).
It mediates all access to the isolated PHI vault through a narrow protocol.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from lifelink.phi.vault_store import (
    PhiAccessLogEntry,
    PhiVaultStore,
    get_phi_vault_store,
)

logger = logging.getLogger(__name__)


@dataclass
class PhiStoreResult:
    """Result of a PHI store operation."""

    patient_ref: str
    success: bool
    message: str = ""


@dataclass
class PhiGetResult:
    """Result of a PHI get operation."""

    payload: dict | None
    patient_ref: str
    granted: bool
    message: str = ""


class PhiVaultAgent:
    """The PHI Vault Agent — sole guardian of Protected Health Information.

    This agent enforces strict access control and audits every PHI access.
    It uses an isolated vault store (MongoDB or in-memory) separate from
    the operational database.
    """

    def __init__(self, vault_store: PhiVaultStore | None = None) -> None:
        self._vault = vault_store or get_phi_vault_store()
        logger.info(
            f"PhiVaultAgent initialized with backend={self._vault.backend}"
        )

    def store_phi(self, order_id: str, payload: dict) -> PhiStoreResult:
        """Store PHI and return an opaque patient reference token.

        Args:
            order_id: The order ID this PHI is associated with.
            payload: The PHI data to store (e.g., patient name, MRN, donor details).

        Returns:
            PhiStoreResult with the opaque patient_ref token.
        """
        try:
            patient_ref = self._vault.store_phi(order_id, payload)
            return PhiStoreResult(
                patient_ref=patient_ref,
                success=True,
                message=f"PHI stored successfully (ref: {patient_ref})",
            )
        except Exception as exc:
            logger.error(f"Failed to store PHI: {exc}")
            return PhiStoreResult(
                patient_ref="",
                success=False,
                message=f"Failed to store PHI: {exc}",
            )

    def get_phi(
        self,
        patient_ref: str,
        requester_role: str,
        purpose: str,
    ) -> PhiGetResult:
        """Retrieve PHI if access policy allows.

        Args:
            patient_ref: The opaque patient reference token.
            requester_role: The role of the requester (e.g., "hospital", "center").
            purpose: The purpose of the access (e.g., "treatment", "allocation").

        Returns:
            PhiGetResult with the PHI payload if granted, None if denied.
        """
        try:
            payload = self._vault.get_phi(patient_ref, requester_role, purpose)
            if payload is not None:
                return PhiGetResult(
                    payload=payload,
                    patient_ref=patient_ref,
                    granted=True,
                    message=f"PHI access granted for {purpose}",
                )
            else:
                return PhiGetResult(
                    payload=None,
                    patient_ref=patient_ref,
                    granted=False,
                    message=f"PHI access denied for {purpose}",
                )
        except Exception as exc:
            logger.error(f"Failed to retrieve PHI: {exc}")
            return PhiGetResult(
                payload=None,
                patient_ref=patient_ref,
                granted=False,
                message=f"Failed to retrieve PHI: {exc}",
            )

    def tokenize(self, value: str) -> str:
        """Create an opaque token for redacting PHI values.

        Args:
            value: The sensitive value to tokenize (e.g., patient name).

        Returns:
            An opaque token that can be used in place of the real value.
        """
        try:
            return self._vault.tokenize(value)
        except Exception as exc:
            logger.error(f"Failed to tokenize value: {exc}")
            # Fallback: return a simple placeholder
            return f"[REDACTED_{hash(value) % 10000:04d}]"

    def get_access_log(
        self,
        patient_ref: str | None = None,
    ) -> list[PhiAccessLogEntry]:
        """Get the access log, optionally filtered by patient_ref.

        Args:
            patient_ref: Optional patient reference to filter by.

        Returns:
            List of PhiAccessLogEntry objects.
        """
        try:
            return self._vault.get_access_log(patient_ref)
        except Exception as exc:
            logger.error(f"Failed to get access log: {exc}")
            return []

    @property
    def backend(self) -> str:
        """Return the backend type (memory or mongodb)."""
        return self._vault.backend


def get_phi_vault_agent() -> PhiVaultAgent:
    """Factory function to get the PHI Vault Agent."""
    return PhiVaultAgent()