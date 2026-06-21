"""Geo/Maps MCP client — agent-side consumer of the Geo/Maps MCP (Issue 017).

The agent side (courier ETA, triage hook) consumes the Geo/Maps MCP via a
lazy-imported client. Two backends, mirroring the FET-ledger pattern
(``src/lifelink/adapters/fet_ledger.py``):

* :class:`SeededGeoClient` — offline, no network, no ``mcp`` SDK. Computes
  distance with the haversine formula and ETA from a seeded average speed plus
  a fixed cold-chain pickup/handover margin. Returns a clearly-labeled
  ``source="seeded"`` result. This is the fallback used by the test suite and
  by any demo environment without the ``mcp`` SDK installed.
* :class:`McpGeoClient` — spawns the real Geo/Maps MCP server
  (``mcp_servers/geo_maps/server.py``) as a subprocess and calls its ``eta`` /
  ``distance`` tools over the MCP protocol (stdio transport). Lazy-imports the
  ``mcp`` SDK; on any failure (``mcp`` missing, server spawn failure, tool call
  error, timeout) it degrades to :class:`SeededGeoClient` so the demo never
  hard-fails. This is the "REAL MCP server, not an in-process class" path.

Use :func:`get_geo_client` to pick the backend: it returns a
:class:`McpGeoClient` when the ``mcp`` SDK is importable (the live demo
environment), otherwise a :class:`SeededGeoClient` (the test suite and any
credential-free environment). The MCP server itself uses its own seeded
provider when ``MAPS_API_KEY`` is unset, so the full agent demo runs offline
with no key while still narrating the MCP path.

DEFENSIVE WIRE-IN: triage (Issue 015) is not built yet. The
:func:`triage_eta_minutes` helper consumes this client when a triage caller is
present and falls back to a static number otherwise — see the triage hook in
:mod:`lifelink.orchestrator.triage_hook`.
"""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

# Status labels (mirror mcp_servers.geo_maps.provider).
SOURCE_SEEDED = "seeded"
SOURCE_LIVE = "live"
SOURCE_MCP = "mcp"  # result came back over the MCP protocol (server-side source may differ)

# Seeded ETA parameters — kept in sync with mcp_servers/geo_maps/provider.py
# so the in-process fallback and the MCP server's seeded provider agree.
_SEEDED_AVG_SPEED_KMH = 35.0
_SEEDED_PICKUP_HANDOVER_MIN = 10.0
_EARTH_RADIUS_KM = 6371.0


# --------------------------------------------------------------------------- #
# Result type
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GeoResult:
    """Outcome of a distance/ETA lookup from the agent side.

    Fields
    ------
    distance_km
        Distance in kilometers.
    eta_minutes
        Estimated travel + cold-chain handover time in minutes.
    source
        ``"mcp"`` when the value came back over the MCP protocol,
        ``"seeded"`` for the in-process offline fallback. (The MCP server's
        own ``source`` — ``"live"`` vs ``"seeded"`` — is preserved in
        ``provider_source``.)
    provider_source
        The MCP server's reported source (``"live"`` / ``"seeded"``), or
        ``"seeded"`` for the in-process fallback.
    memo
        Free-text provenance note, surfaced in chat narration.
    """

    distance_km: float
    eta_minutes: float
    source: str
    provider_source: str
    memo: str = ""

    @property
    def is_seeded(self) -> bool:
        return self.source == SOURCE_SEEDED

    @property
    def used_mcp(self) -> bool:
        return self.source == SOURCE_MCP


@runtime_checkable
class GeoClient(Protocol):
    """Geo/Maps boundary used by courier ETA + the triage hook."""

    backend: str

    def eta(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult: ...

    def distance(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult: ...


# --------------------------------------------------------------------------- #
# Geometry helpers (duplicated from mcp_servers/geo_maps/provider.py to keep
# src/lifelink free of any dependency on the optional mcp_servers package)
# --------------------------------------------------------------------------- #


def haversine_km(
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
) -> float:
    """Great-circle distance between two lat/lng points in kilometers."""
    lat1 = math.radians(origin_lat)
    lat2 = math.radians(dest_lat)
    dlat = math.radians(dest_lat - origin_lat)
    dlng = math.radians(dest_lng - origin_lng)
    a = (
        math.sin(dlat / 2.0) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return round(_EARTH_RADIUS_KM * c, 4)


def _seeded_eta_minutes(distance_km: float) -> float:
    if distance_km < 0:
        distance_km = 0.0
    travel_min = (distance_km / _SEEDED_AVG_SPEED_KMH) * 60.0
    return round(travel_min + _SEEDED_PICKUP_HANDOVER_MIN, 2)


# --------------------------------------------------------------------------- #
# Seeded client (offline, no mcp SDK, no network)
# --------------------------------------------------------------------------- #


class SeededGeoClient:
    """In-process offline geo client — haversine distance + seeded ETA.

    Always returns a labeled seeded result (``source="seeded"``) so callers
    can tell the value is the fallback and the demo runs without the ``mcp``
    SDK, an API key, or network access.
    """

    backend = "seeded"

    def distance(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        km = haversine_km(origin_lat, origin_lng, dest_lat, dest_lng)
        return GeoResult(
            distance_km=km,
            eta_minutes=_seeded_eta_minutes(km),
            source=SOURCE_SEEDED,
            provider_source=SOURCE_SEEDED,
            memo="seeded great-circle distance (in-process offline fallback)",
        )

    def eta(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        km = haversine_km(origin_lat, origin_lng, dest_lat, dest_lng)
        return GeoResult(
            distance_km=km,
            eta_minutes=_seeded_eta_minutes(km),
            source=SOURCE_SEEDED,
            provider_source=SOURCE_SEEDED,
            memo=(
                f"seeded ETA: {km}km / {_SEEDED_AVG_SPEED_KMH}km/h "
                f"+ {_SEEDED_PICKUP_HANDOVER_MIN}min pickup/handover "
                f"(in-process offline fallback)"
            ),
        )


# --------------------------------------------------------------------------- #
# MCP client (spawns the real Geo/Maps MCP server over stdio)
# --------------------------------------------------------------------------- #


def _repo_root() -> Path:
    """Repo root from this file: src/lifelink/adapters/geo_maps_client.py."""
    return Path(__file__).resolve().parents[4]


class McpGeoClient:
    """Real Geo/Maps MCP client — spawns the server and calls its tools.

    Spawns ``python -m mcp_servers.geo_maps.server`` as a subprocess, opens an
    MCP stdio session, and calls the ``eta`` / ``distance`` tools. Lazy-imports
    the ``mcp`` SDK; on any failure (``mcp`` missing, spawn failure, tool call
    error, timeout, malformed response) it degrades to :class:`SeededGeoClient`
    so the demo never hard-fails.

    Each call opens a fresh server process + session. This is intentionally
    simple and robust (no persistent event loop across sync calls); the courier
    phase calls ETA once per dispatch, so the per-call spawn cost is fine for
    the demo.
    """

    backend = "mcp"

    def __init__(self, server_command: list[str] | None = None) -> None:
        # Default command: spawn the geo_maps MCP server module with the same
        # interpreter. The repo root is added to PYTHONPATH so the subprocess
        # can import ``mcp_servers.geo_maps.server``.
        if server_command is None:
            server_command = [sys.executable, "-m", "mcp_servers.geo_maps.server"]
        self._command = server_command
        self._fallback = SeededGeoClient()

    def _server_params(self):  # type: ignore[no-untyped-def]
        from mcp import StdioServerParameters

        env = dict(os.environ)
        # Ensure the subprocess can import the mcp_servers package.
        root = str(_repo_root())
        existing = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
        return StdioServerParameters(
            command=self._command[0],
            args=self._command[1:],
            env=env,
        )

    def _call_tool(self, tool: str, arguments: dict) -> dict | None:
        """Call one MCP tool. Returns the parsed result dict or ``None``."""
        try:
            from mcp import ClientSession
            from mcp.client.stdio import stdio_client
        except ImportError:
            return None

        async def _run() -> dict | None:
            params = self._server_params()
            try:
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(tool, arguments=arguments)
            except Exception:  # pragma: no cover - depends on optional dep + subprocess
                return None
            # The tool returns a JSON dict as text content (FastMCP default for
            # a dict return type uses structured content; fall back to text).
            structured = getattr(result, "structuredContent", None)
            if isinstance(structured, dict):
                return structured
            content = getattr(result, "content", None)
            if not content:
                return None
            first = content[0]
            text = getattr(first, "text", None)
            if not text:
                return None
            try:
                return json.loads(text)
            except (ValueError, TypeError):
                return None

        try:
            return asyncio.run(_run())
        except Exception:  # pragma: no cover - defensive boundary
            return None

    @staticmethod
    def _from_mcp_dict(tool: str, payload: dict) -> GeoResult:
        provider_source = str(payload.get("source", SOURCE_SEEDED))
        return GeoResult(
            distance_km=float(payload.get("distance_km", 0.0)),
            eta_minutes=float(payload.get("eta_minutes", 0.0)),
            source=SOURCE_MCP,
            provider_source=provider_source,
            memo=str(payload.get("memo", f"via Geo/Maps MCP tool {tool!r}")),
        )

    def distance(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        payload = self._call_tool(
            "distance",
            {
                "origin_lat": origin_lat,
                "origin_lng": origin_lng,
                "dest_lat": dest_lat,
                "dest_lng": dest_lng,
            },
        )
        if payload is None:
            return self._fallback.distance(origin_lat, origin_lng, dest_lat, dest_lng)
        return self._from_mcp_dict("distance", payload)

    def eta(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        payload = self._call_tool(
            "eta",
            {
                "origin_lat": origin_lat,
                "origin_lng": origin_lng,
                "dest_lat": dest_lat,
                "dest_lng": dest_lng,
            },
        )
        if payload is None:
            return self._fallback.eta(origin_lat, origin_lng, dest_lat, dest_lng)
        return self._from_mcp_dict("eta", payload)


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def _mcp_available() -> bool:
    """True when the ``mcp`` SDK is importable (the live demo environment)."""
    # Allow an explicit opt-out so the test suite can force the seeded client
    # even when ``mcp`` happens to be installed in the dev environment.
    if os.environ.get("LIFELINK_GEO_MCP", "1").strip() in {"0", "false", "False", "no"}:
        return False
    try:
        import mcp  # noqa: F401
    except ImportError:
        return False
    return True


def get_geo_client() -> GeoClient:
    """Return a :class:`McpGeoClient` when the ``mcp`` SDK is importable,
    otherwise a :class:`SeededGeoClient` so the demo and tests run without the
    SDK, an API key, or network access.

    Set ``LIFELINK_GEO_MCP=0`` to force the seeded client even when ``mcp`` is
    installed (used by the test suite to stay deterministic and subprocess-free).
    The MCP client still degrades to the seeded client per-call when the server
    spawn or tool call fails, so the demo never hard-fails.
    """
    if _mcp_available():
        return McpGeoClient()
    return SeededGeoClient()


# --------------------------------------------------------------------------- #
# Coordinate lookup helpers (center/hospital -> lat/lng)
# --------------------------------------------------------------------------- #


def center_coordinates(center) -> tuple[float, float] | None:  # type: ignore[no-untyped-def]
    """Return ``(lat, lng)`` for a :class:`Center` or ``None`` when unset."""
    lat = getattr(center, "lat", None)
    lng = getattr(center, "lng", None)
    if lat is None or lng is None:
        return None
    return float(lat), float(lng)


def hospital_coordinates(hospital) -> tuple[float, float] | None:  # type: ignore[no-untyped-def]
    """Return ``(lat, lng)`` for a :class:`Hospital` or ``None`` when unset."""
    lat = getattr(hospital, "lat", None)
    lng = getattr(hospital, "lng", None)
    if lat is None or lng is None:
        return None
    return float(lat), float(lng)


__all__ = [
    "GeoClient",
    "GeoResult",
    "McpGeoClient",
    "SOURCE_LIVE",
    "SOURCE_MCP",
    "SOURCE_SEEDED",
    "SeededGeoClient",
    "center_coordinates",
    "get_geo_client",
    "haversine_km",
    "hospital_coordinates",
]
