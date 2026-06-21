"""Issue 037 — PHI Vault Store (isolated MongoDB database).

This module provides an isolated store for Protected Health Information (PHI).
It uses a SEPARATE MongoDB database/connection from the operational DB, ensuring
PHI never leaks into the main operational data store.

When LIFELINK_PHI_VAULT is not set or credentials are absent, it falls back to
an in-memory store for offline/demo use.
"""

from __future__ import annotations

import copy
import json
import os
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol, runtime_checkable

DEFAULT_PHI_DB_NAME = "phi_vault"
DEFAULT_PHI_COLLECTION = "phi_records"
DEFAULT_ACCESS_LOG_COLLECTION = "phi_access_log"
DEFAULT_PHI_JSON_PATH = ".lifelink_phi.json"

# HIPAA access policy (purpose-of-use + minimum-necessary). Shared by ALL stores
# so the JSON file, in-memory, and Mongo backends enforce identical rules.
ALLOWED_PHI_ROLES = {"hospital", "center", "orchestrator", "phi_vault"}
ALLOWED_PHI_PURPOSES = {
    "treatment",
    "allocation",
    "screening",
    "audit",
    "transfusion_order",
}


def phi_access_allowed(requester_role: str, purpose: str) -> bool:
    """Return True iff an authorized role requests PHI for a permitted purpose."""
    return (
        requester_role.lower() in ALLOWED_PHI_ROLES
        and purpose.lower() in ALLOWED_PHI_PURPOSES
    )


def _phi_vault_enabled() -> bool:
    """Check if the Mongo PHI vault is enabled via LIFELINK_PHI_VAULT flag."""
    return os.environ.get("LIFELINK_PHI_VAULT", "").strip() in {"1", "true", "True", "yes", "YES"}


# --------------------------------------------------------------------------- #
# Data structures
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class PhiAccessLogEntry:
    """An entry in the append-only PHI access log."""

    requester_role: str
    patient_ref: str
    purpose: str
    timestamp: str
    decision: str  # "grant" or "deny"
    field_scope: str = "full"


@dataclass(frozen=True)
class PhiRecord:
    """A PHI record stored in the vault."""

    patient_ref: str
    order_id: str
    payload: dict  # The actual PHI data
    created_at: str


# --------------------------------------------------------------------------- #
# Store Protocol
# --------------------------------------------------------------------------- #


@runtime_checkable
class PhiVaultStore(Protocol):
    """The PHI vault store interface."""

    backend: str

    def store_phi(self, order_id: str, payload: dict) -> str: ...

    def get_phi(self, patient_ref: str, requester_role: str, purpose: str) -> dict | None: ...

    def tokenize(self, value: str) -> str: ...

    def log_access(self, entry: PhiAccessLogEntry) -> None: ...

    def get_access_log(self, patient_ref: str | None = None) -> list[PhiAccessLogEntry]: ...


# --------------------------------------------------------------------------- #
# In-memory fallback (offline/demo)
# --------------------------------------------------------------------------- #


class InMemoryVaultStore:
    """In-memory PHI vault for offline/demo use (labeled simulated)."""

    backend = "memory"

    def __init__(self) -> None:
        self._records: dict[str, PhiRecord] = {}
        self._access_log: list[PhiAccessLogEntry] = []
        self._token_map: dict[str, str] = {}

    def store_phi(self, order_id: str, payload: dict) -> str:
        """Store PHI and return an opaque patient reference token."""
        patient_ref = f"phi_{uuid.uuid4().hex[:16]}"
        record = PhiRecord(
            patient_ref=patient_ref,
            order_id=order_id,
            payload=payload,
            created_at=datetime.utcnow().isoformat(),
        )
        self._records[patient_ref] = record
        print(f"  [PhiVault:memory] STORE {patient_ref} for order {order_id}")
        return patient_ref

    def get_phi(self, patient_ref: str, requester_role: str, purpose: str) -> dict | None:
        """Retrieve PHI if access policy allows."""
        allowed = phi_access_allowed(requester_role, purpose)

        entry = PhiAccessLogEntry(
            requester_role=requester_role,
            patient_ref=patient_ref,
            purpose=purpose,
            timestamp=datetime.utcnow().isoformat(),
            decision="grant" if allowed else "deny",
        )
        self.log_access(entry)

        if not allowed:
            print(f"  [PhiVault:memory] DENY {patient_ref} to {requester_role} for {purpose}")
            return None

        record = self._records.get(patient_ref)
        if record:
            print(f"  [PhiVault:memory] GRANT {patient_ref} to {requester_role} for {purpose}")
            return record.payload
        return None

    def tokenize(self, value: str) -> str:
        """Create a token for redacting PHI values."""
        if value not in self._token_map:
            self._token_map[value] = f"tok_{uuid.uuid4().hex[:8]}"
        return self._token_map[value]

    def log_access(self, entry: PhiAccessLogEntry) -> None:
        """Append an entry to the access log."""
        self._access_log.append(entry)

    def get_access_log(self, patient_ref: str | None = None) -> list[PhiAccessLogEntry]:
        """Get access log entries, optionally filtered by patient_ref."""
        if patient_ref is None:
            return list(self._access_log)
        return [e for e in self._access_log if e.patient_ref == patient_ref]


# --------------------------------------------------------------------------- #
# JSON-file vault (isolated PHI file, default offline backend)
# --------------------------------------------------------------------------- #


class JsonVaultStore:
    """JSON-file backed PHI vault, isolated from the operational data store.

    PHI records and the append-only access log live in a SEPARATE file (default
    ``.lifelink_phi.json``) from the operational JSON store, so Protected Health
    Information never co-mingles with order/inventory data. Enforces the same
    role + purpose-of-use policy and writes an access-log entry on every read.
    """

    backend = "json"

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        env_path = os.environ.get("LIFELINK_PHI_JSON_PATH", "").strip()
        self.path = Path(path) if path is not None else Path(env_path or DEFAULT_PHI_JSON_PATH)
        self.data: dict[str, list[dict]] = {"phi_records": [], "access_log": []}
        if self.path.exists():
            loaded = json.loads(self.path.read_text(encoding="utf-8"))
            self.data["phi_records"] = loaded.get("phi_records", [])
            self.data["access_log"] = loaded.get("access_log", [])
        self._token_map: dict[str, str] = {}

    def _flush(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def store_phi(self, order_id: str, payload: dict) -> str:
        """Store PHI in the isolated JSON file and return an opaque patient_ref."""
        patient_ref = f"phi_{uuid.uuid4().hex[:16]}"
        record = {
            "patient_ref": patient_ref,
            "order_id": order_id,
            "payload": copy.deepcopy(payload),
            "created_at": datetime.utcnow().isoformat(),
        }
        self.data["phi_records"].append(record)
        self._flush()
        print(f"  [PhiVault:json] STORE {patient_ref} for order {order_id}")
        return patient_ref

    def get_phi(self, patient_ref: str, requester_role: str, purpose: str) -> dict | None:
        """Retrieve PHI from the JSON file if access policy allows."""
        allowed = phi_access_allowed(requester_role, purpose)
        self.log_access(
            PhiAccessLogEntry(
                requester_role=requester_role,
                patient_ref=patient_ref,
                purpose=purpose,
                timestamp=datetime.utcnow().isoformat(),
                decision="grant" if allowed else "deny",
            )
        )
        if not allowed:
            print(f"  [PhiVault:json] DENY {patient_ref} to {requester_role} for {purpose}")
            return None
        for record in self.data["phi_records"]:
            if record.get("patient_ref") == patient_ref:
                print(f"  [PhiVault:json] GRANT {patient_ref} to {requester_role} for {purpose}")
                return copy.deepcopy(record.get("payload"))
        return None

    def tokenize(self, value: str) -> str:
        """Create a stable token for redacting a PHI value within this process."""
        if value not in self._token_map:
            self._token_map[value] = f"tok_{uuid.uuid4().hex[:8]}"
        return self._token_map[value]

    def log_access(self, entry: PhiAccessLogEntry) -> None:
        """Append an entry to the persisted, append-only access log."""
        self.data["access_log"].append(
            {
                "requester_role": entry.requester_role,
                "patient_ref": entry.patient_ref,
                "purpose": entry.purpose,
                "timestamp": entry.timestamp,
                "decision": entry.decision,
                "field_scope": entry.field_scope,
            }
        )
        self._flush()

    def get_access_log(self, patient_ref: str | None = None) -> list[PhiAccessLogEntry]:
        """Get access log entries, optionally filtered by patient_ref."""
        entries = [
            PhiAccessLogEntry(
                requester_role=doc["requester_role"],
                patient_ref=doc["patient_ref"],
                purpose=doc["purpose"],
                timestamp=doc["timestamp"],
                decision=doc["decision"],
                field_scope=doc.get("field_scope", "full"),
            )
            for doc in self.data["access_log"]
        ]
        if patient_ref is None:
            return entries
        return [e for e in entries if e.patient_ref == patient_ref]

    def reset(self) -> None:
        """Wipe all PHI + access-log entries (used by the repeatable demo reseed)."""
        self.data = {"phi_records": [], "access_log": []}
        self._token_map = {}
        self._flush()


# --------------------------------------------------------------------------- #
# MongoDB vault (isolated database)
# --------------------------------------------------------------------------- #


class MongoVaultStore:
    """MongoDB-backed PHI vault using a separate database from operational data."""

    backend = "mongodb"

    def __init__(
        self,
        uri: str | None = None,
        db_name: str = DEFAULT_PHI_DB_NAME,
    ) -> None:
        try:
            from pymongo import MongoClient
        except ImportError as exc:  # pragma: no cover - depends on optional dep
            raise RuntimeError(
                "pymongo is required for MongoVaultStore; install with `pip install -e .[mongo]`",
            ) from exc

        self._uri = uri or os.environ.get("LIFELINK_PHI_MONGO_URI", "").strip()
        if not self._uri:
            raise RuntimeError("LIFELINK_PHI_MONGO_URI is not set")

        self._db_name = db_name or os.environ.get("LIFELINK_PHI_DB", DEFAULT_PHI_DB_NAME)
        self._client = MongoClient(self._uri)
        self._db = self._client[self._db_name]
        self._phi_collection = self._db[DEFAULT_PHI_COLLECTION]
        self._log_collection = self._db[DEFAULT_ACCESS_LOG_COLLECTION]

    def store_phi(self, order_id: str, payload: dict) -> str:
        """Store PHI in MongoDB and return an opaque patient reference token."""
        patient_ref = f"phi_{uuid.uuid4().hex[:16]}"
        record = {
            "patient_ref": patient_ref,
            "order_id": order_id,
            "payload": payload,
            "created_at": datetime.utcnow().isoformat(),
        }
        self._phi_collection.insert_one(record)
        print(f"  [PhiVault:mongo] STORE {patient_ref} for order {order_id}")
        return patient_ref

    def get_phi(self, patient_ref: str, requester_role: str, purpose: str) -> dict | None:
        """Retrieve PHI from MongoDB if access policy allows."""
        allowed = phi_access_allowed(requester_role, purpose)

        entry = PhiAccessLogEntry(
            requester_role=requester_role,
            patient_ref=patient_ref,
            purpose=purpose,
            timestamp=datetime.utcnow().isoformat(),
            decision="grant" if allowed else "deny",
        )
        self.log_access(entry)

        if not allowed:
            print(f"  [PhiVault:mongo] DENY {patient_ref} to {requester_role} for {purpose}")
            return None

        record = self._phi_collection.find_one({"patient_ref": patient_ref})
        if record:
            print(f"  [PhiVault:mongo] GRANT {patient_ref} to {requester_role} for {purpose}")
            return record.get("payload")
        return None

    def tokenize(self, value: str) -> str:
        """Create a token for redacting PHI values (in-memory cache for demo)."""
        # In a real implementation, this could use a deterministic hash or
        # store the mapping in MongoDB. For now, use in-memory for simplicity.
        if not hasattr(self, "_token_map"):
            self._token_map = {}
        if value not in self._token_map:
            self._token_map[value] = f"tok_{uuid.uuid4().hex[:8]}"
        return self._token_map[value]

    def log_access(self, entry: PhiAccessLogEntry) -> None:
        """Append an entry to the MongoDB access log."""
        self._log_collection.insert_one({
            "requester_role": entry.requester_role,
            "patient_ref": entry.patient_ref,
            "purpose": entry.purpose,
            "timestamp": entry.timestamp,
            "decision": entry.decision,
            "field_scope": entry.field_scope,
        })

    def get_access_log(self, patient_ref: str | None = None) -> list[PhiAccessLogEntry]:
        """Get access log entries from MongoDB, optionally filtered by patient_ref."""
        query = {"patient_ref": patient_ref} if patient_ref else {}
        cursor = self._log_collection.find(query).sort("timestamp", -1)
        return [
            PhiAccessLogEntry(
                requester_role=doc["requester_role"],
                patient_ref=doc["patient_ref"],
                purpose=doc["purpose"],
                timestamp=doc["timestamp"],
                decision=doc["decision"],
                field_scope=doc.get("field_scope", "full"),
            )
            for doc in cursor
        ]


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def get_phi_vault_store() -> PhiVaultStore:
    """Return the best available PHI vault store.

    Order of preference:
    1. ``MongoVaultStore`` when ``LIFELINK_PHI_VAULT`` is enabled AND
       ``LIFELINK_PHI_MONGO_URI`` is set (re-enable on a hotspot/VPN).
    2. ``JsonVaultStore`` otherwise — the default offline backend, persisting
       PHI to an isolated ``.lifelink_phi.json`` separate from operational data.
    """
    if _phi_vault_enabled():
        try:
            return MongoVaultStore()
        except RuntimeError:
            # Mongo unavailable — fall through to the isolated JSON vault.
            pass
    return JsonVaultStore()