"""Triage hook — center ranking by live Geo/Maps ETA (Issue 017).

Issue 015 (Donor Personal Agent + triage) is NOT built yet. This module is the
defensive consumption hook: it ranks candidate centers by ETA from the
requesting hospital using the Geo/Maps MCP client when available, with a
clearly-labeled seeded fallback when coordinates or the MCP are unavailable.

When Issue 015 lands, its triage step can call :func:`rank_centers_by_eta` to
get a deterministic, explained ranking (center id, ETA minutes, source) without
re-implementing the geo lookup. The function never raises and never depends on
the MCP being installed — it degrades to a static fallback ETA so a missing
client or missing coordinates do not break the donor onboarding flow.
"""

from __future__ import annotations

from dataclasses import dataclass

from lifelink.adapters.geo_maps_client import (
    GeoClient,
    GeoResult,
    SeededGeoClient,
    center_coordinates,
    get_geo_client,
    hospital_coordinates,
)

# Static fallback ETA (minutes) used when a center or the hospital has no
# coordinates. Large enough that coordinate-bearing centers rank ahead of
# unknown-location centers in a fastest-first triage.
_STATIC_FALLBACK_ETA_MIN = 999.0


@dataclass(frozen=True)
class TriageEntry:
    """One center's triage ranking entry."""

    center_id: str
    eta_minutes: float
    distance_km: float
    source: str  # "mcp" | "seeded" | "static"
    provider_source: str  # MCP server's source ("live" | "seeded") or "static"
    memo: str = ""


def rank_centers_by_eta(
    repos,
    hospital_id: str,
    center_ids: list[str],
    geo_client: GeoClient | None = None,
) -> list[TriageEntry]:
    """Rank ``center_ids`` by ETA from ``hospital_id`` (fastest-first).

    Uses ``geo_client`` (default :func:`get_geo_client`) to compute ETA from
    the hospital's coordinates to each center's coordinates. Centers without
    coordinates (or when the hospital has no coordinates) get a static
    fallback ETA so they sort last in a fastest-first triage — the function
    never raises.

    Returns one :class:`TriageEntry` per center id, sorted by ``eta_minutes``
    ascending, then by ``center_id`` for deterministic ties. Issue 015's triage
    step can render these as an explained ranking in the donor chat.
    """
    client = geo_client or get_geo_client()
    hospital = repos.hospitals.get(hospital_id)
    hospital_coords = hospital_coordinates(hospital) if hospital is not None else None

    entries: list[TriageEntry] = []
    for center_id in center_ids:
        center = repos.centers.get(center_id)
        center_coords = center_coordinates(center) if center is not None else None

        if hospital_coords is None or center_coords is None:
            entries.append(TriageEntry(
                center_id=center_id,
                eta_minutes=_STATIC_FALLBACK_ETA_MIN,
                distance_km=0.0,
                source="static",
                provider_source="static",
                memo=(
                    "static fallback ETA — hospital or center coordinates "
                    "missing (Geo/Maps MCP not consulted)"
                ),
            ))
            continue

        result: GeoResult = client.eta(
            hospital_coords[0], hospital_coords[1],
            center_coords[0], center_coords[1],
        )
        entries.append(TriageEntry(
            center_id=center_id,
            eta_minutes=result.eta_minutes,
            distance_km=result.distance_km,
            source=result.source,
            provider_source=result.provider_source,
            memo=result.memo,
        ))

    entries.sort(key=lambda e: (e.eta_minutes, e.center_id))
    return entries


def triage_narration(entries: list[TriageEntry]) -> list[str]:
    """Render a :class:`TriageEntry` ranking as narrated chat lines.

    Issue 015's donor chat can append these to the ASI:One transcript so the
    triage ranking is explained to the user (center, ETA, distance, source).
    """
    lines = ["Triage ranking (fastest-first):"]
    for i, e in enumerate(entries, start=1):
        if e.source == "static":
            lines.append(
                f"  {i}. {e.center_id}: ETA unknown (no coordinates) — "
                f"ranked last."
            )
        else:
            tag = "via Geo/Maps MCP" if e.source == "mcp" else "seeded fallback"
            lines.append(
                f"  {i}. {e.center_id}: ETA {e.eta_minutes:.0f}min "
                f"({e.distance_km:.1f}km, {tag})."
            )
    return lines


def rank_centers_by_origin(
    repos,
    origin_coords: tuple[float, float] | None,
    center_ids: list[str],
    geo_client: GeoClient | None = None,
) -> list[TriageEntry]:
    """Rank ``center_ids`` by ETA from an origin coordinate pair (fastest-first).

    Uses ``geo_client`` (default :func:`get_geo_client`) to compute ETA from
    the origin coordinates to each center's coordinates. Centers without
    coordinates (or when the origin is ``None``) get a static fallback ETA so
    they sort last in a fastest-first triage — the function never raises.

    This is the additive sibling of :func:`rank_centers_by_eta` for donor
    onboarding (Issue 015), where the triage origin is a donor's location
    instead of a hospital.

    Returns one :class:`TriageEntry` per center id, sorted by ``eta_minutes``
    ascending, then by ``center_id`` for deterministic ties.
    """
    client = geo_client or get_geo_client()

    entries: list[TriageEntry] = []
    for center_id in center_ids:
        center = repos.centers.get(center_id)
        center_coords = center_coordinates(center) if center is not None else None

        if origin_coords is None or center_coords is None:
            entries.append(TriageEntry(
                center_id=center_id,
                eta_minutes=_STATIC_FALLBACK_ETA_MIN,
                distance_km=0.0,
                source="static",
                provider_source="static",
                memo=(
                    "static fallback ETA — origin or center coordinates "
                    "missing (Geo/Maps MCP not consulted)"
                ),
            ))
            continue

        result: GeoResult = client.eta(
            origin_coords[0], origin_coords[1],
            center_coords[0], center_coords[1],
        )
        entries.append(TriageEntry(
            center_id=center_id,
            eta_minutes=result.eta_minutes,
            distance_km=result.distance_km,
            source=result.source,
            provider_source=result.provider_source,
            memo=result.memo,
        ))

    entries.sort(key=lambda e: (e.eta_minutes, e.center_id))
    return entries


__all__ = [
    "TriageEntry",
    "rank_centers_by_eta",
    "rank_centers_by_origin",
    "triage_narration",
    "SeededGeoClient",
]
