"""Build CenterCandidate list from seeded centers, inventory, and donors.

The Orchestrator sends each Center Agent a current inventory snapshot and the
request. In the MVP (no live Agentverse yet) this module performs that role
locally: it reads centers, inventory, and donors from the repository layer and
produces the ``CenterCandidate`` objects consumed by ``allocate_normal``.

Fresh-donation pricing: if the center's ``sla_config`` has a ``fresh`` section,
its ``price_per_unit`` is used directly. Otherwise a default discount factor is
applied to the normal stock price — fresh donation is cheaper because the center
does not deplete tested inventory and the donor is never paid.
"""

from __future__ import annotations

from lifelink.domain.compatibility import is_compatible
from lifelink.domain.eligibility import check_eligibility
from lifelink.domain.enums import BloodType, InventoryState
from lifelink.domain.models import BloodRequest, Center, CenterCandidate, Donor
from lifelink.persistence.repositories import LifeLinkRepositories

# Default: fresh donation is 10% cheaper than tested stock.
FRESH_DISCOUNT_FACTOR: float = 0.9


def _available_stock(
    repos: LifeLinkRepositories, center_id: str, blood_type: BloodType
) -> int:
    """Sum AVAILABLE tested inventory units for a center + blood type."""
    units = repos.inventory.list({"owner_id": center_id})
    return sum(
        u.units
        for u in units
        if u.blood_type is blood_type
        and u.state is InventoryState.AVAILABLE
        and u.tested
    )


def _has_eligible_donor(
    repos: LifeLinkRepositories,
    center: Center,
    request: BloodRequest,
    now,
) -> tuple[bool, Donor | None]:
    """Check whether the center has at least one eligible donor for this request."""
    for donor_id in center.donor_ids:
        donor = repos.donors.get(donor_id)
        if donor is None:
            continue
        if not is_compatible(donor.blood_type, request.blood_type, request.component):
            continue
        result = check_eligibility(donor, request, now)
        if result.eligible:
            return True, donor
    return False, None


def _fresh_price(center: Center, normal_price: float) -> float:
    """Resolve the fresh-donation price for a center."""
    fresh_cfg = center.sla_config.get("fresh")
    if fresh_cfg and "price_per_unit" in fresh_cfg:
        return float(fresh_cfg["price_per_unit"])
    return round(normal_price * FRESH_DISCOUNT_FACTOR, 2)


def build_candidates(
    repos: LifeLinkRepositories,
    request: BloodRequest,
    now,
) -> list[CenterCandidate]:
    """Build CenterCandidate list from repository data for a given request."""
    centers = repos.centers.list()
    candidates: list[CenterCandidate] = []

    for center in centers:
        sla = center.sla_config
        normal_cfg = sla.get("normal", {})
        quick_cfg = sla.get("quick", {})

        normal_price = float(normal_cfg.get("price_per_unit", 0.0))
        normal_eta = float(normal_cfg.get("eta_hours", 0.0))
        quick_price = float(quick_cfg.get("price_per_unit", 0.0))
        quick_eta_m = int(quick_cfg.get("eta_minutes", 0))

        stock = _available_stock(repos, center.id, request.blood_type)
        quick_stock = stock  # Same pool; emergency draws from tested stock too.
        has_donor, _ = _has_eligible_donor(repos, center, request, now)

        candidates.append(
            CenterCandidate(
                center_id=center.id,
                normal_price_per_unit=normal_price,
                normal_eta_hours=normal_eta,
                normal_units_available=stock,
                quick_price_per_unit=quick_price,
                quick_eta_minutes=quick_eta_m,
                quick_units_available=quick_stock,
                has_eligible_donor=has_donor,
                fresh_price_per_unit=_fresh_price(center, normal_price),
            )
        )

    return candidates
