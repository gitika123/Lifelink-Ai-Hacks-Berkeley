"""Geo/Maps providers for the Geo/Maps MCP server (Issue 017).

This module is dependency-free (standard library only) so it can be imported and
unit-tested without the optional ``mcp`` SDK. The :mod:`server` module wires
these providers into FastMCP tools.

Two backends, mirroring the FET-ledger pattern (``src/lifelink/adapters/fet_ledger.py``):

* :class:`SeededMapsProvider` — offline, no network, no API key. Computes
  distance with the haversine formula and ETA from a seeded average speed plus a
  fixed cold-chain pickup/handover margin. Returns a clearly-labeled
  ``source="seeded"`` result so downstream code (courier ETA, triage, chat
  narration) can tell it is the fallback. This is the "runs without credentials"
  seam — the demo never hard-depends on a maps provider.
* :class:`LiveMapsProvider` — real provider calls (route distance + traffic
  ETA) when ``MAPS_API_KEY`` is configured. Uses ``urllib`` (stdlib) so no
  third-party HTTP client is required, and degrades to a labeled seeded result
  on any failure (missing key, network error, non-200, malformed JSON) so the
  server never raises out of a tool call.

Use :func:`get_maps_provider` to pick the backend from environment variables:
it returns a :class:`LiveMapsProvider` only when ``MAPS_API_KEY`` is set,
otherwise a :class:`SeededMapsProvider`. The live provider still degrades to a
seeded result per-call when the provider is unreachable, so the MCP server
never hard-fails even when a real provider is selected.
"""

from __future__ import annotations

import json
import math
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

# Status labels written to ``GeoResult.source`` and event/chat narration.
SOURCE_SEEDED = "seeded"
SOURCE_LIVE = "live"

# Seeded average speed (km/h) for the offline ETA estimate. Chosen to be a
# realistic urban cold-chain courier speed (traffic-aware-ish) so the seeded
# ETA is in the same order of magnitude as a live route ETA.
_SEEDED_AVG_SPEED_KMH = 35.0
# Fixed cold-chain pickup + handover margin (minutes) added on top of travel
# time — represents loading, chain-of-custody handoff, and hospital receiving.
_SEEDED_PICKUP_HANDOVER_MIN = 10.0

# Default OSRM demo server for the live provider. Override with MAPS_API_URL.
# OSRM is key-free, but the live path is still gated on MAPS_API_KEY being set
# (per the Issue 017 "live data only when a provider key is configured" rule)
# so the demo never makes a network call by accident.
_DEFAULT_MAPS_API_URL = "https://router.project-osrm.org"


# --------------------------------------------------------------------------- #
# Result type
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class GeoResult:
    """Outcome of a distance/ETA lookup.

    Fields
    ------
    distance_km
        Great-circle (seeded) or route (live) distance in kilometers.
    eta_minutes
        Estimated travel + handover time in minutes.
    source
        ``"seeded"`` for the labeled offline fallback, ``"live"`` for a real
        provider response.
    provider
        Backend name (``"seeded"`` / ``"osrm"`` / a configured provider label).
    memo
        Free-text note. For the seeded fallback this explains WHY live data
        was not used (e.g. ``"no MAPS_API_KEY configured"``).
    """

    distance_km: float
    eta_minutes: float
    source: str
    provider: str
    memo: str = ""

    @property
    def is_seeded(self) -> bool:
        return self.source == SOURCE_SEEDED


@dataclass(frozen=True)
class GeocodeResult:
    """Outcome of a geocode lookup."""

    lat: float
    lng: float
    label: str
    source: str
    provider: str
    memo: str = ""

    @property
    def is_seeded(self) -> bool:
        return self.source == SOURCE_SEEDED


@runtime_checkable
class MapsProvider(Protocol):
    """Geo/Maps boundary used by the MCP tool handlers."""

    backend: str

    def distance(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult: ...

    def eta(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult: ...

    def geocode(self, query: str) -> GeocodeResult: ...


# --------------------------------------------------------------------------- #
# Geometry helpers
# --------------------------------------------------------------------------- #

_EARTH_RADIUS_KM = 6371.0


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
    """Seeded ETA = travel time at a fixed urban speed + pickup/handover."""
    if distance_km < 0:
        distance_km = 0.0
    travel_min = (distance_km / _SEEDED_AVG_SPEED_KMH) * 60.0
    return round(travel_min + _SEEDED_PICKUP_HANDOVER_MIN, 2)


# --------------------------------------------------------------------------- #
# Seeded provider (offline, no network, no key)
# --------------------------------------------------------------------------- #


class SeededMapsProvider:
    """Offline geo/maps provider — haversine distance + seeded ETA.

    Always returns a labeled seeded result (``source="seeded"``) so downstream
    code (courier ETA, triage, chat narration) can tell it is the fallback and
    the demo never makes a network call or requires an API key.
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
            provider=self.backend,
            memo="seeded great-circle distance (no API key, offline fallback)",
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
            provider=self.backend,
            memo=(
                f"seeded ETA: {km}km / {_SEEDED_AVG_SPEED_KMH}km/h "
                f"+ {_SEEDED_PICKUP_HANDOVER_MIN}min pickup/handover "
                f"(no API key, offline fallback)"
            ),
        )

    def geocode(self, query: str) -> GeocodeResult:
        # The seeded provider cannot geocode free text without a network call.
        # Return a labeled seeded placeholder at (0,0) so callers can detect the
        # fallback; live geocoding requires MAPS_API_KEY (LiveMapsProvider).
        return GeocodeResult(
            lat=0.0,
            lng=0.0,
            label=query,
            source=SOURCE_SEEDED,
            provider=self.backend,
            memo="seeded geocode placeholder (no API key, offline fallback)",
        )


# --------------------------------------------------------------------------- #
# Live provider (real route distance + ETA via OSRM, gated on MAPS_API_KEY)
# --------------------------------------------------------------------------- #


class LiveMapsProvider:
    """Real geo/maps provider backed by an OSRM-compatible routing API.

    Uses ``urllib`` (stdlib) so no third-party HTTP client is required. The
    live path is gated on ``MAPS_API_KEY`` being set (per the Issue 017 "live
    data only when a provider key is configured" rule) — even though OSRM
    itself is key-free, we require the operator to opt in explicitly so the
    demo never makes a network call by accident.

    On any failure (network error, non-200, malformed JSON, missing route) the
    provider degrades to a clearly-labeled seeded result instead of raising,
    so the MCP server never raises out of a tool call.
    """

    backend = "osrm"

    def __init__(self, api_url: str | None = None) -> None:
        self._api_url = (
            api_url or os.environ.get("MAPS_API_URL", "").strip()
            or _DEFAULT_MAPS_API_URL
        )

    def _seeded(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
        reason: str,
    ) -> GeoResult:
        km = haversine_km(origin_lat, origin_lng, dest_lat, dest_lng)
        return GeoResult(
            distance_km=km,
            eta_minutes=_seeded_eta_minutes(km),
            source=SOURCE_SEEDED,
            provider=self.backend,
            memo=f"live provider unavailable, seeded fallback: {reason}",
        )

    def _route(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> dict | None:
        """Call the OSRM route service. Returns the parsed JSON or ``None``."""
        coords = (
            f"{origin_lng},{origin_lat};{dest_lng},{dest_lat}"
        )
        url = (
            f"{self._api_url}/route/v1/driving/{urllib.parse.quote(coords)}"
            f"?overview=false&annotations=false"
        )
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "LifeLink/0.1"})
            with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
                if resp.status != 200:
                    return None
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return None
        if not isinstance(data, dict) or data.get("code") != "Ok":
            return None
        routes = data.get("routes")
        if not isinstance(routes, list) or not routes:
            return None
        return routes[0]

    def distance(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        route = self._route(origin_lat, origin_lng, dest_lat, dest_lng)
        if route is None:
            return self._seeded(
                origin_lat, origin_lng, dest_lat, dest_lng,
                "OSRM route request failed or unreachable",
            )
        # OSRM returns distance in meters.
        km = round(float(route.get("distance", 0.0)) / 1000.0, 4)
        return GeoResult(
            distance_km=km,
            eta_minutes=_seeded_eta_minutes(km),
            source=SOURCE_LIVE,
            provider=self.backend,
            memo="live route distance via OSRM",
        )

    def eta(
        self,
        origin_lat: float,
        origin_lng: float,
        dest_lat: float,
        dest_lng: float,
    ) -> GeoResult:
        route = self._route(origin_lat, origin_lng, dest_lat, dest_lng)
        if route is None:
            return self._seeded(
                origin_lat, origin_lng, dest_lat, dest_lng,
                "OSRM route request failed or unreachable",
            )
        # OSRM returns duration in seconds. Add the cold-chain pickup/handover
        # margin so the ETA reflects the full transport window, not just drive
        # time.
        duration_s = float(route.get("duration", 0.0))
        km = round(float(route.get("distance", 0.0)) / 1000.0, 4)
        eta_min = round((duration_s / 60.0) + _SEEDED_PICKUP_HANDOVER_MIN, 2)
        return GeoResult(
            distance_km=km,
            eta_minutes=eta_min,
            source=SOURCE_LIVE,
            provider=self.backend,
            memo=f"live route ETA via OSRM ({km}km, {duration_s/60:.1f}min drive)",
        )

    def geocode(self, query: str) -> GeocodeResult:
        # Geocoding uses Nominatim-style ?q= lookup. Gated on MAPS_API_KEY by
        # the factory; degrade to seeded on any failure.
        url = (
            f"https://nominatim.openstreetmap.org/search?"
            f"{urllib.parse.urlencode({'q': query, 'format': 'json', 'limit': 1})}"
        )
        try:
            req = urllib.request.Request(
                url, headers={"User-Agent": "LifeLink/0.1"}
            )
            with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
                if resp.status != 200:
                    raise OSError("non-200")
                results = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            return GeocodeResult(
                lat=0.0,
                lng=0.0,
                label=query,
                source=SOURCE_SEEDED,
                provider=self.backend,
                memo="live geocode unavailable, seeded fallback",
            )
        if not isinstance(results, list) or not results:
            return GeocodeResult(
                lat=0.0,
                lng=0.0,
                label=query,
                source=SOURCE_SEEDED,
                provider=self.backend,
                memo="live geocode returned no results, seeded fallback",
            )
        hit = results[0]
        return GeocodeResult(
            lat=float(hit.get("lat", 0.0)),
            lng=float(hit.get("lon", 0.0)),
            label=str(hit.get("display_name", query)),
            source=SOURCE_LIVE,
            provider=self.backend,
            memo="live geocode via Nominatim",
        )


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def get_maps_provider() -> MapsProvider:
    """Return a :class:`LiveMapsProvider` when ``MAPS_API_KEY`` is set,
    otherwise a :class:`SeededMapsProvider` so the MCP server and the demo run
    without credentials or network access.

    The live provider still degrades to a labeled seeded result per-call when
    the provider is unreachable, so the MCP server never hard-fails even when
    a real provider is selected.
    """
    api_key = os.environ.get("MAPS_API_KEY", "").strip()
    if api_key:
        return LiveMapsProvider()
    return SeededMapsProvider()
