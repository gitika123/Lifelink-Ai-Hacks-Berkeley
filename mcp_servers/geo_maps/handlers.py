"""Geo/Maps MCP tool handlers (Issue 017).

Pure, dependency-free functions that take a :class:`MapsProvider` and return
JSON-serializable dicts. Kept separate from :mod:`server` (which imports the
optional ``mcp`` SDK) so the handlers can be unit-tested without ``mcp``
installed — the test suite only depends on the stdlib + the provider.

Each handler returns a dict with the computed value plus provenance fields
(``source``, ``provider``, ``memo``) so downstream consumers (courier ETA,
triage, chat narration) can tell whether the value came from a live provider
or the labeled seeded fallback.
"""

from __future__ import annotations

from .provider import (
    SOURCE_LIVE,
    SOURCE_SEEDED,
    GeocodeResult,
    GeoResult,
    MapsProvider,
    haversine_km,
)


def distance_handler(
    provider: MapsProvider,
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
) -> dict:
    """Compute the distance (km) between two lat/lng points.

    Returns ``{"distance_km", "eta_minutes", "source", "provider", "memo"}``.
    ``source`` is ``"live"`` for a real provider response or ``"seeded"`` for
    the labeled offline fallback.
    """
    _validate_coords(origin_lat, origin_lng, "origin")
    _validate_coords(dest_lat, dest_lng, "destination")
    result: GeoResult = provider.distance(origin_lat, origin_lng, dest_lat, dest_lng)
    return {
        "distance_km": result.distance_km,
        "eta_minutes": result.eta_minutes,
        "source": result.source,
        "provider": result.provider,
        "memo": result.memo,
    }


def eta_handler(
    provider: MapsProvider,
    origin_lat: float,
    origin_lng: float,
    dest_lat: float,
    dest_lng: float,
) -> dict:
    """Compute the ETA (minutes) between two lat/lng points.

    The ETA includes the cold-chain pickup/handover margin in addition to
    travel time. Returns the same provenance fields as :func:`distance_handler`.
    """
    _validate_coords(origin_lat, origin_lng, "origin")
    _validate_coords(dest_lat, dest_lng, "destination")
    result: GeoResult = provider.eta(origin_lat, origin_lng, dest_lat, dest_lng)
    return {
        "distance_km": result.distance_km,
        "eta_minutes": result.eta_minutes,
        "source": result.source,
        "provider": result.provider,
        "memo": result.memo,
    }


def geocode_handler(provider: MapsProvider, query: str) -> dict:
    """Geocode a free-text place query to ``{lat, lng}``.

    Returns ``{"lat", "lng", "label", "source", "provider", "memo"}``. The
    seeded provider returns a labeled placeholder at ``(0, 0)`` since it cannot
    geocode without a network call; live geocoding requires ``MAPS_API_KEY``.
    """
    if not query or not query.strip():
        raise ValueError("query must be a non-empty place name or address")
    result: GeocodeResult = provider.geocode(query)
    return {
        "lat": result.lat,
        "lng": result.lng,
        "label": result.label,
        "source": result.source,
        "provider": result.provider,
        "memo": result.memo,
    }


def _validate_coords(lat: float, lng: float, label: str) -> None:
    if not isinstance(lat, (int, float)) or not isinstance(lng, (int, float)):
        raise TypeError(f"{label} lat/lng must be numbers")
    if not -90.0 <= float(lat) <= 90.0:
        raise ValueError(f"{label} latitude must be between -90 and 90")
    if not -180.0 <= float(lng) <= 180.0:
        raise ValueError(f"{label} longitude must be between -180 and 180")


# Re-exported for convenience so callers can compare sources without importing
# the provider module separately.
__all__ = [
    "SOURCE_LIVE",
    "SOURCE_SEEDED",
    "distance_handler",
    "eta_handler",
    "geocode_handler",
    "haversine_km",
]
