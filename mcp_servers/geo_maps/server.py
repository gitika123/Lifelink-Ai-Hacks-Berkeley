"""Geo/Maps MCP server (Issue 017) — a genuine MCP server process.

Exposes three tools over the MCP protocol via the official MCP Python SDK
(``mcp`` — the ``FastMCP`` high-level server):

* ``distance`` — great-circle (seeded) or route (live) distance in km.
* ``eta`` — estimated travel + cold-chain handover time in minutes.
* ``geocode`` — free-text place -> ``{lat, lng}`` (live only; seeded returns a
  labeled placeholder).

This is a REAL MCP server, not an in-process class. Run it as a standalone
process over the stdio transport::

    python -m mcp_servers.geo_maps.server

or, when the ``mcp`` SDK is installed in the demo environment, the agent-side
client (``src/lifelink/adapters/geo_maps_client.py``) spawns this module as a
subprocess and calls its tools over the MCP protocol.

DEPENDENCY ISOLATION: ``mcp`` is an OPTIONAL dependency for ``mcp_servers/``
ONLY. It is NOT declared in the core lifelink runtime
(``pyproject.toml`` ``dependencies = []`` stays empty). This module lazy-imports
``mcp`` and raises a clear ``ImportError`` when it is missing, so importing the
``mcp_servers`` package never breaks the core runtime or the test suite.

OFFLINE-SAFE: the server uses :func:`get_maps_provider`, which returns the
seeded offline provider unless ``MAPS_API_KEY`` is set. So the server runs with
no API key and no network, returning clearly-labeled seeded results — the same
spirit as the FET ledger's simulated fallback.
"""

from __future__ import annotations

from .handlers import distance_handler, eta_handler, geocode_handler
from .provider import get_maps_provider


def _build_server():  # type: ignore[no-untyped-def]
    """Build and return the FastMCP server with the geo/maps tools registered.

    Lazy-imports ``mcp`` so this module is importable (for the provider/handler
    re-exports) even when the SDK is not installed; only calling
    :func:`_build_server` / :func:`main` requires it.
    """
    from mcp.server.fastmcp import FastMCP

    provider = get_maps_provider()

    mcp = FastMCP("LifeLink Geo/Maps")

    @mcp.tool()
    def distance(
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> dict:
        """Distance (km) between two lat/lng points.

        Returns the great-circle distance (seeded fallback) or the route
        distance (live provider when MAPS_API_KEY is set), plus provenance
        fields (source/provider/memo). ``source="seeded"`` marks the offline
        fallback; ``source="live"`` marks a real provider response.
        """
        return distance_handler(
            provider, origin_lat, origin_lng, dest_lat, dest_lng
        )

    @mcp.tool()
    def eta(
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> dict:
        """ETA (minutes) between two lat/lng points, incl. cold-chain handover.

        Returns the estimated travel + pickup/handover time, plus provenance
        fields. ``source="seeded"`` marks the offline fallback;
        ``source="live"`` marks a real provider response.
        """
        return eta_handler(provider, origin_lat, origin_lng, dest_lat, dest_lng)

    @mcp.tool()
    def geocode(query: str) -> dict:
        """Geocode a free-text place name/address to ``{lat, lng}``.

        Live geocoding requires ``MAPS_API_KEY``; the seeded provider returns a
        labeled placeholder at ``(0, 0)`` with ``source="seeded"``.
        """
        return geocode_handler(provider, query)

    return mcp


def main() -> None:
    """Run the Geo/Maps MCP server over the stdio transport."""
    mcp = _build_server()
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
