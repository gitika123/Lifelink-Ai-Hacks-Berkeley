"""Issue 037 — PHI Vault Agent + isolated DB (HIPAA surrogate).

This package provides an isolated PHI (Protected Health Information) store
and the PhiVaultAgent that mediates all access to it. The vault uses a separate
MongoDB database/connection from the operational DB, ensuring PHI never leaks
into the main operational data store.
"""

from __future__ import annotations

from lifelink.phi.vault_store import (
    InMemoryVaultStore,
    MongoVaultStore,
    get_phi_vault_store,
)

__all__ = [
    "InMemoryVaultStore",
    "MongoVaultStore",
    "get_phi_vault_store",
]