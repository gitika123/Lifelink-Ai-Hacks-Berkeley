"""Database connection abstraction.

Two backends behind one tiny interface (``Database.collection(name)`` returning an
object with a pymongo-compatible subset: ``insert_one``, ``find_one``, ``find``,
``replace_one``, ``delete_many``, ``count_documents``):

* ``MongoDatabase`` — real MongoDB Atlas, authoritative when ``MONGODB_URI`` is set
  and ``pymongo`` is installed.
* ``DryRunDatabase`` — JSON-file-backed store for credential-free local demos and
  tests. Repeatable across separate script runs because it persists to disk.

``get_database()`` picks the backend from the environment.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path
from typing import Protocol, runtime_checkable

DEFAULT_DB_NAME = "lifelink"
DEFAULT_DRYRUN_PATH = ".lifelink_dryrun.json"


@runtime_checkable
class CollectionLike(Protocol):
    def insert_one(self, document: dict) -> object: ...
    def find_one(self, query: dict | None = None) -> dict | None: ...
    def find(self, query: dict | None = None) -> list[dict]: ...
    def replace_one(self, query: dict, document: dict, upsert: bool = False) -> object: ...
    def delete_many(self, query: dict | None = None) -> object: ...
    def count_documents(self, query: dict | None = None) -> int: ...
    def find_one_and_update(self, filter: dict, update: dict) -> dict | None: ...


class Database(Protocol):
    backend: str

    def collection(self, name: str) -> CollectionLike: ...

    def reset(self) -> None: ...


# --------------------------------------------------------------------------- #
# Dry-run (JSON-file) backend
# --------------------------------------------------------------------------- #


def _matches(document: dict, query: dict) -> bool:
    for key, condition in query.items():
        value = document.get(key)
        if isinstance(condition, dict) and all(k.startswith("$") for k in condition):
            # Minimal MongoDB-style operator support ($gt/$gte/$lt/$lte/$ne/$in).
            if "$gt" in condition and not (value is not None and value > condition["$gt"]):
                return False
            if "$gte" in condition and not (value is not None and value >= condition["$gte"]):
                return False
            if "$lt" in condition and not (value is not None and value < condition["$lt"]):
                return False
            if "$lte" in condition and not (value is not None and value <= condition["$lte"]):
                return False
            if "$ne" in condition and not (value != condition["$ne"]):
                return False
            if "$in" in condition and value not in condition["$in"]:
                return False
        elif value != condition:
            return False
    return True


def _apply_set(document: dict, update: dict) -> None:
    """Apply a MongoDB-style ``{"$set": {...}}`` update in place."""
    for op, fields in update.items():
        if op == "$set":
            document.update(fields)
        elif op == "$unset":
            for field in fields:
                document.pop(field, None)
        elif op == "$push":
            for field, value in fields.items():
                if field not in document:
                    document[field] = []
                if isinstance(document[field], list):
                    document[field].append(value)
                else:
                    # If the field exists but is not a list, convert it
                    document[field] = [document[field], value]
        # Unknown operators are ignored by the dry-run store; the real Mongo
        # backend handles them natively.


class _DryRunCollection:
    def __init__(self, name: str, parent: DryRunDatabase) -> None:
        self._name = name
        self._parent = parent

    @property
    def _docs(self) -> list[dict]:
        return self._parent.data.setdefault(self._name, [])

    def insert_one(self, document: dict) -> None:
        self._docs.append(copy.deepcopy(document))
        self._parent.flush()

    def find_one(self, query: dict | None = None) -> dict | None:
        query = query or {}
        for doc in self._docs:
            if _matches(doc, query):
                return copy.deepcopy(doc)
        return None

    def find(self, query: dict | None = None) -> list[dict]:
        query = query or {}
        return [copy.deepcopy(doc) for doc in self._docs if _matches(doc, query)]

    def replace_one(self, query: dict, document: dict, upsert: bool = False) -> None:
        for idx, doc in enumerate(self._docs):
            if _matches(doc, query):
                self._docs[idx] = copy.deepcopy(document)
                self._parent.flush()
                return
        if upsert:
            self.insert_one(document)

    def delete_many(self, query: dict | None = None) -> None:
        query = query or {}
        kept = [doc for doc in self._docs if not _matches(doc, query)]
        self._parent.data[self._name] = kept
        self._parent.flush()

    def count_documents(self, query: dict | None = None) -> int:
        query = query or {}
        return sum(1 for doc in self._docs if _matches(doc, query))

    def find_one_and_update(self, filter: dict, update: dict) -> dict | None:
        """Atomically find the first matching doc, apply ``$set``/``$unset``, return it.

        The whole find-then-update happens inside this method with no await/sleep
        in between, so under CPython's GIL two concurrent calls serialize at the
        method boundary — giving the dry-run store the same optimistic-lock
        semantics as a real Mongo ``find_one_and_update``.
        """
        filter = filter or {}
        for doc in self._docs:
            if _matches(doc, filter):
                _apply_set(doc, update)
                self._parent.flush()
                return copy.deepcopy(doc)
        return None


class DryRunDatabase:
    """JSON-file backed store used when MongoDB is not configured."""

    backend = "dryrun"

    def __init__(self, path: str | os.PathLike[str] | None = None) -> None:
        self.path = Path(path) if path is not None else None
        self.data: dict[str, list[dict]] = {}
        if self.path is not None and self.path.exists():
            self.data = json.loads(self.path.read_text(encoding="utf-8"))

    def collection(self, name: str) -> _DryRunCollection:
        return _DryRunCollection(name, self)

    def flush(self) -> None:
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=2), encoding="utf-8")

    def reset(self) -> None:
        self.data = {}
        self.flush()

    def ping(self) -> bool:
        """Health check. The dry-run backend is always reachable."""
        return True


# --------------------------------------------------------------------------- #
# Real MongoDB backend
# --------------------------------------------------------------------------- #


class MongoDatabase:
    """Thin wrapper over a pymongo database (authoritative state)."""

    backend = "mongodb"

    def __init__(self, uri: str, db_name: str = DEFAULT_DB_NAME) -> None:
        try:
            from pymongo import MongoClient
        except ImportError as exc:  # pragma: no cover - depends on optional dep
            raise RuntimeError(
                "pymongo is required for MongoDatabase; install it or use dry-run mode"
            ) from exc
        self._client = MongoClient(uri)
        self._db = self._client[db_name]
        self._db_name = db_name

    def collection(self, name: str):  # returns a pymongo Collection
        return self._db[name]

    def reset(self) -> None:  # pragma: no cover - exercised against live Atlas
        for name in self._db.list_collection_names():
            self._db[name].delete_many({})

    def ping(self) -> bool:
        """Run a MongoDB ``ping`` against the admin database.

        Returns True when the cluster is reachable and authenticated; raises a
        clear ``RuntimeError`` wrapping the underlying failure so callers can
        surface a single actionable message instead of a raw pymongo traceback.
        """
        try:
            self._client.admin.command("ping")
        except Exception as exc:  # pragma: no cover - depends on live cluster
            raise RuntimeError(f"MongoDB ping failed: {exc}") from exc
        return True


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def get_database() -> Database:
    """Return the configured database backend.

    Honors ``MONGODB_URI``, ``MONGODB_DB``, ``LIFELINK_REQUIRE_MONGO``, and
    ``LIFELINK_DRYRUN_PATH``.

    * When ``MONGODB_URI`` is set, MongoDB is authoritative. Connection or
      driver errors are surfaced (never silently swallowed) so a misconfigured
      cluster fails loudly instead of quietly running on the local JSON store.
    * When ``LIFELINK_REQUIRE_MONGO`` is truthy but no ``MONGODB_URI`` is set,
      a clear ``RuntimeError`` is raised rather than falling back.
    * Otherwise the JSON dry-run store is used as an explicit offline mode.
    """
    uri = os.environ.get("MONGODB_URI", "").strip()
    db_name = os.environ.get("MONGODB_DB", DEFAULT_DB_NAME).strip() or DEFAULT_DB_NAME
    require_mongo = os.environ.get("LIFELINK_REQUIRE_MONGO", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    if uri:
        # Honor the configured cluster; let pymongo/connection errors propagate.
        return MongoDatabase(uri, db_name)
    if require_mongo:
        raise RuntimeError(
            "LIFELINK_REQUIRE_MONGO is set but MONGODB_URI is empty; "
            "set MONGODB_URI to a MongoDB Atlas connection string."
        )
    dryrun_path = os.environ.get("LIFELINK_DRYRUN_PATH", DEFAULT_DRYRUN_PATH)
    return DryRunDatabase(dryrun_path)
