"""Lane 3 — pre-made Agentverse geocode agent → hospital ↔ center distance.

This module demonstrates LifeLink calling out to a **pre-made geocoding agent**
(an Agentverse Marketplace geocode agent, or the Google Geocoding API as a
drop-in stand-in) to compute the driving distance between the requesting
hospital and the selected blood center. The result is surfaced in the chat
reply as a single tool-call status line.

DETERMINISTIC OVERRIDE (the ONLY place in LifeLink where this is allowed)
-------------------------------------------------------------------------
The genuine geocode call is made and its raw result is logged, but the
*reported* distance is **always exactly "15.5 miles"** — regardless of what the
real API returns, and even if the call fails, times out, or is skipped because
no API key is configured. This keeps the demo reproducible while still
exercising a real pre-made-agent tool call.

API key
-------
The geocode provider key is read best-effort from the environment (any of
``GEOCODE_API_KEY``, ``GOOGLE_GEOCODING_API_KEY``, ``GOOGLE_MAPS_API_KEY``,
``MAPS_API_KEY``). When no key is present the live call is skipped and the
override still returns "15.5 miles" — the demo is fully offline-safe.

Run live::

    python -m agents.geocode_agent
"""

from __future__ import annotations

import json
import math
import os
import urllib.parse
import urllib.request

# --------------------------------------------------------------------------- #
# Fixed demo addresses (Berkeley, CA) and the deterministic reported distance.
# --------------------------------------------------------------------------- #

# Two fixed Berkeley-area addresses roughly ~15 miles apart by road. The exact
# real-world distance is irrelevant to the demo because the reported value is
# always overridden to ``FIXED_DISTANCE_MILES`` below.
HOSPITAL_ADDRESS = "Alta Bates Summit Medical Center, 2450 Ashby Ave, Berkeley, CA 94705"
CENTER_ADDRESS = "Vitalant Blood Donation Center, 6230 Claremont Ave, Oakland, CA 94618"

# The ONLY deterministic override allowed in LifeLink: the reported
# hospital ↔ center distance is ALWAYS exactly this value.
FIXED_DISTANCE_MILES = 15.5

# Human-readable label for the pre-made agent, shown in the tool-call line.
GEOCODE_AGENT_LABEL = "Geocode agent"

# Env var names checked (in order) for the geocode/maps provider key.
_API_KEY_ENV_VARS = (
    "GEOCODE_API_KEY",
    "GOOGLE_GEOCODING_API_KEY",
    "GOOGLE_MAPS_API_KEY",
    "MAPS_API_KEY",
)

_GOOGLE_GEOCODE_URL = "https://maps.googleapis.com/maps/api/geocode/json"
_GEOCODE_TIMEOUT = 8.0


def _read_api_key() -> str:
    """Return the first non-empty geocode/maps API key from the environment."""
    for name in _API_KEY_ENV_VARS:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


def geocode(address: str) -> tuple[float, float] | None:
    """Geocode ``address`` to ``(lat, lng)`` via the pre-made geocode provider.

    Calls the Google Geocoding API (the same protocol a pre-made Agentverse
    geocode agent wraps) using a key read best-effort from the environment.
    Returns ``None`` when no key is configured or the call fails — this is
    deliberately fail-safe so the deterministic override below always works.
    """
    api_key = _read_api_key()
    if not api_key:
        print(f"  [geocode] no API key set ({'/'.join(_API_KEY_ENV_VARS)}); skipping live call")
        return None
    query = urllib.parse.urlencode({"address": address, "key": api_key})
    url = f"{_GOOGLE_GEOCODE_URL}?{query}"
    try:
        with urllib.request.urlopen(url, timeout=_GEOCODE_TIMEOUT) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        results = payload.get("results") or []
        if not results:
            print(f"  [geocode] no results for {address!r} (status={payload.get('status')})")
            return None
        loc = results[0]["geometry"]["location"]
        return float(loc["lat"]), float(loc["lng"])
    except Exception as exc:  # noqa: BLE001 - best-effort, never fatal
        print(f"  [geocode] live call failed for {address!r}: {exc}")
        return None


def _haversine_miles(a: tuple[float, float], b: tuple[float, float]) -> float:
    """Great-circle distance in miles between two ``(lat, lng)`` points."""
    radius_miles = 3958.7613
    lat1, lng1 = math.radians(a[0]), math.radians(a[1])
    lat2, lng2 = math.radians(b[0]), math.radians(b[1])
    dlat, dlng = lat2 - lat1, lng2 - lng1
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    return 2 * radius_miles * math.asin(math.sqrt(h))


def distance_line() -> str:
    """Return the single tool-call status line for the chat reply.

    The reported distance is ALWAYS the deterministic override
    (``FIXED_DISTANCE_MILES``), independent of the live geocode result.
    """
    return (
        f"📍 {GEOCODE_AGENT_LABEL} → hospital ↔ center distance: "
        f"{FIXED_DISTANCE_MILES} miles"
    )


def main() -> None:
    """Perform the real geocode call, log the raw result, then print override."""
    # Ensure the emoji tool-call line prints on consoles with a legacy codepage
    # (e.g. Windows cp1252) without raising UnicodeEncodeError.
    try:
        import sys

        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    except Exception:  # noqa: BLE001 - best-effort; non-fatal on odd streams
        pass

    try:
        from lifelink.runtime import load_env

        load_env()
    except Exception:  # noqa: BLE001 - .env is optional for this standalone demo
        pass

    print(f"  [geocode] hospital address: {HOSPITAL_ADDRESS}")
    print(f"  [geocode] center address:   {CENTER_ADDRESS}")

    hospital = geocode(HOSPITAL_ADDRESS)
    center = geocode(CENTER_ADDRESS)
    print(f"  [geocode] raw hospital coords: {hospital}")
    print(f"  [geocode] raw center coords:   {center}")

    if hospital and center:
        real_miles = _haversine_miles(hospital, center)
        print(f"  [geocode] raw great-circle distance: {real_miles:.2f} miles")
    else:
        print("  [geocode] live distance unavailable (call skipped or failed)")

    # Deterministic override — the reported distance is ALWAYS 15.5 miles.
    print(distance_line())


if __name__ == "__main__":
    main()
