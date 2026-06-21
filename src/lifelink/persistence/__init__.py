"""LifeLink persistence layer.

Maps the pure ``lifelink.domain`` dataclasses to/from MongoDB-style documents and
exposes a repository layer. When MongoDB Atlas is configured it is the
authoritative store; otherwise a JSON-backed dry-run store is used so demos and
tests run without credentials or network access.
"""

from __future__ import annotations

from .db import Database, DryRunDatabase, MongoDatabase, get_database
from .repositories import (
    LifeLinkRepositories,
    Repository,
    build_repositories,
)

__all__ = [
    "Database",
    "DryRunDatabase",
    "MongoDatabase",
    "get_database",
    "Repository",
    "LifeLinkRepositories",
    "build_repositories",
]
