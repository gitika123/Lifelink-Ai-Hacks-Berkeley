"""Discovery/Search Agent — local stub.

Discovers candidate centers for a blood request. In the MVP this reads all
centers from the repository layer. A real Agentverse discovery agent would
search the Agentverse registry.

In uAgents mode, this runs as a standalone agent. In direct mode, the
Orchestrator calls the same methods directly.
"""

from __future__ import annotations

from lifelink.agent_messages import DiscoverCentersMessage, DiscoverCentersResponse
from lifelink.persistence.repositories import LifeLinkRepositories

from .shared import agent_log


class DiscoveryAgent:
    """Local discovery stub — returns all center IDs from the repository."""

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos

    @property
    def name(self) -> str:
        return "DiscoveryAgent"

    def handle_discover(self, msg: DiscoverCentersMessage) -> DiscoverCentersResponse:
        """Return all center IDs that might have stock for this blood type."""
        centers = self._repos.centers.list()
        center_ids = [c.id for c in centers]
        agent_log(self.name, f"Discovered {len(center_ids)} centers: {center_ids}")
        return DiscoverCentersResponse(
            order_id=msg.order_id,
            center_ids=center_ids,
        )
