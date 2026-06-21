"""Shared utilities for LifeLink agents.

Provides a visible logging function and a shared repository factory so all
agents in the same process use the same database instance.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Ensure src/ is on the path for agent scripts.
_SRC = str(Path(__file__).resolve().parent.parent / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

try:
    sys.stdout.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

from lifelink.persistence import build_repositories, get_database  # noqa: E402
from lifelink.persistence.db import Database  # noqa: E402
from lifelink.persistence.repositories import LifeLinkRepositories  # noqa: E402


def agent_log(agent_name: str, message: str) -> None:
    """Print a visible handoff log line for the multi-agent demo."""
    print(f"  [{agent_name}] {message}")


def get_shared_repos() -> LifeLinkRepositories:
    """Build a repository bundle from the configured database backend."""
    return build_repositories(get_database())


def get_shared_db_and_repos() -> tuple[Database, LifeLinkRepositories]:
    """Return the configured database AND a repository bundle over it.

    The caller keeps the ``Database`` handle so it can ``reset()`` the SAME
    instance the repositories read/write (needed for the live chat front door,
    which reseeds a clean deterministic scenario per request).
    """
    db = get_database()
    return db, build_repositories(db)
