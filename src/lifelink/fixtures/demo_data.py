"""Deterministic seed data for repeatable LifeLink demos.

Builds one hospital, three centers, three donors, inventory spanning all stock
states, a guaranteed Normal B+ success order, an Emergency O- partial/escalation
order, and an optional proactive restock order. Everything is keyed off a fixed
``DEMO_NOW`` so seeding is reproducible.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from lifelink.domain.enums import (
    BloodType,
    Component,
    InventoryState,
    OrderMode,
    OrderStatus,
)
from lifelink.domain.models import (
    Center,
    Donor,
    Hospital,
    InventoryUnit,
    Order,
)
from lifelink.persistence.db import Database
from lifelink.persistence.repositories import LifeLinkRepositories

# Fixed reference time so deadlines / donor intervals are reproducible.
DEMO_NOW = datetime(2026, 6, 19, 0, 0, 0, tzinfo=timezone.utc)


@dataclass
class DemoDataset:
    hospitals: list[Hospital] = field(default_factory=list)
    centers: list[Center] = field(default_factory=list)
    donors: list[Donor] = field(default_factory=list)
    inventory: list[InventoryUnit] = field(default_factory=list)
    orders: list[Order] = field(default_factory=list)

    @property
    def hospital(self) -> Hospital:
        """Backward compatibility: return the first hospital (hosp-1)."""
        return self.hospitals[0] if self.hospitals else None


def _sla_config(
    normal_price: float, normal_eta_h: float, quick_price: float, quick_eta_m: int
) -> dict:
    return {
        "normal": {"price_per_unit": normal_price, "eta_hours": normal_eta_h},
        "quick": {"price_per_unit": quick_price, "eta_minutes": quick_eta_m},
    }


def build_demo_dataset(now: datetime | None = None) -> DemoDataset:
    now = now or DEMO_NOW

    hospitals = [
        Hospital(
            id="hosp-1",
            name="UCSF Medical Center",
            location="San Francisco, CA",
            par_levels={"B+": 10, "O-": 8},
            stock={"B+": 2, "O-": 1},
            # Issue 017 — coordinates (location {lat,lng}) so the Geo/Maps MCP can
            # compute real distance/ETA to each center. UCSF Parnassus campus.
            lat=37.7631,
            lng=-122.4586,
        ),
        # Issue 019 — Second hospital for multi-tenancy testing.
        Hospital(
            id="hosp-2",
            name="Stanford Medical Center",
            location="Stanford, CA",
            par_levels={"B+": 8, "O-": 6},
            stock={"B+": 1, "O-": 2},
            # Stanford Medical Center coordinates.
            lat=37.4275,
            lng=-122.1697,
        ),
    ]

    centers = [
        Center(
            id="center-1",
            name="Bay Area Blood Center",
            location="Oakland, CA",
            donor_ids=["donor-1"],
            merchant_config={"merchant_id": "ucp-merchant-1"},
            sla_config=_sla_config(120.0, 6.0, 320.0, 25),
            # Oakland, CA (~13 km from UCSF).
            lat=37.8044,
            lng=-122.2712,
        ),
        Center(
            id="center-2",
            name="Golden Gate Blood Bank",
            location="San Francisco, CA",
            donor_ids=["donor-2"],
            merchant_config={"merchant_id": "ucp-merchant-2"},
            sla_config=_sla_config(110.0, 8.0, 300.0, 30),
            # San Francisco, CA (~5 km from UCSF — closest center).
            lat=37.7749,
            lng=-122.4194,
        ),
        Center(
            id="center-3",
            name="Pacific Donor Center",
            location="San Jose, CA",
            donor_ids=["donor-3"],
            merchant_config={"merchant_id": "ucp-merchant-3"},
            sla_config=_sla_config(130.0, 5.0, 360.0, 20),
            # San Jose, CA (~70 km from UCSF — farthest center).
            lat=37.3382,
            lng=-121.8863,
        ),
    ]

    donors = [
        # Eligible O- donor (60 days since last donation) -> supports fresh B+ path.
        Donor(
            id="donor-1",
            blood_type=BloodType.O_NEG,
            last_donation=now - timedelta(days=60),
            deferrals=[],
            available=True,
            max_distance_miles=10.0,
            emergency_optin=True,
            auto_accept=True,
        ),
        # Too soon since last donation (30 days) -> interval-ineligible.
        Donor(
            id="donor-2",
            blood_type=BloodType.B_POS,
            last_donation=now - timedelta(days=30),
            deferrals=[],
            available=True,
            max_distance_miles=15.0,
            emergency_optin=False,
            auto_accept=True,
        ),
        # Active deferral -> ineligible.
        Donor(
            id="donor-3",
            blood_type=BloodType.O_NEG,
            last_donation=now - timedelta(days=120),
            deferrals=["recent_travel"],
            available=True,
            max_distance_miles=20.0,
            emergency_optin=True,
            auto_accept=True,
        ),
    ]

    inventory = [
        # B+ tested stock for the guaranteed Normal success scenario.
        _inv("inv-c1-bpos", "center-1", BloodType.B_POS, 6, InventoryState.AVAILABLE),
        _inv("inv-c2-bpos", "center-2", BloodType.B_POS, 4, InventoryState.AVAILABLE),
        # O- pre-tested stock for Emergency QSLA: total AVAILABLE = 3 (< order of 5)
        # so the emergency order partially fills and escalates the remainder.
        _inv("inv-c1-oneg", "center-1", BloodType.O_NEG, 2, InventoryState.AVAILABLE),
        _inv("inv-c2-oneg", "center-2", BloodType.O_NEG, 1, InventoryState.AVAILABLE),
        # Represent every inventory state for completeness.
        _inv(
            "inv-c2-bpos-reserved",
            "center-2",
            BloodType.B_POS,
            2,
            InventoryState.RESERVED,
            reserved_for_order_id="ORD-HSP01-20260619-0001",
        ),
        _inv("inv-c3-apos-committed", "center-3", BloodType.A_POS, 1, InventoryState.COMMITTED),
        # Hospital on-hand stock.
        _inv(
            "inv-hosp-bpos",
            "hosp-1",
            BloodType.B_POS,
            2,
            InventoryState.AVAILABLE,
            owner_type="hospital",
        ),
        # Issue 019 — Hospital 2 on-hand stock.
        _inv(
            "inv-hosp2-bpos",
            "hosp-2",
            BloodType.B_POS,
            1,
            InventoryState.AVAILABLE,
            owner_type="hospital",
        ),
        _inv(
            "inv-hosp2-oneg",
            "hosp-2",
            BloodType.O_NEG,
            2,
            InventoryState.AVAILABLE,
            owner_type="hospital",
        ),
    ]

    orders = [
        Order(
            id="ORD-HSP01-20260619-0001",
            hospital_id="hosp-1",
            blood_type=BloodType.B_POS,
            units_needed=5,
            deadline=now + timedelta(hours=72),
            mode=OrderMode.NORMAL,
            status=OrderStatus.CREATED,
        ),
        Order(
            id="ORD-HSP01-20260619-0002",
            hospital_id="hosp-1",
            blood_type=BloodType.O_NEG,
            units_needed=5,
            deadline=now + timedelta(minutes=30),
            mode=OrderMode.EMERGENCY,
            status=OrderStatus.CREATED,
        ),
        # Optional proactive par-level restock scenario.
        Order(
            id="ORD-HSP01-20260619-0003",
            hospital_id="hosp-1",
            blood_type=BloodType.B_POS,
            units_needed=4,
            deadline=now + timedelta(hours=96),
            mode=OrderMode.NORMAL,
            status=OrderStatus.CREATED,
        ),
    ]

    return DemoDataset(
        hospitals=hospitals,
        centers=centers,
        donors=donors,
        inventory=inventory,
        orders=orders,
    )


def build_agentic_demo_dataset(now: datetime | None = None) -> DemoDataset:
    """Engineered scenario for the agentic networked demo (Center-1 always wins).

    The flow is fully agentic (the LLM is never told which center to choose) —
    but the seed conditions are arranged so that, for a request of **8 units of
    A-negative within 72 hours**, exactly one center is a rational choice. This
    scenario also showcases ABO/Rh COMPATIBILITY SUBSTITUTION: the winner stocks
    no exact A- but fulfils with O- (the universal donor, compatible for an A-
    recipient), while the exact-match center is too slow:

    * ``center-1`` (Bay Area) — O- stock = 10 (compatible substitute), ETA 6h
      -> the ONLY feasible offer (no A- on hand, but O- serves an A- recipient).
    * ``center-2`` (Golden Gate) — only A+/B+ stock     -> eliminated on compatibility.
    * ``center-3`` (Pacific) — exact A- stock = 10, ETA 80h -> eliminated on the <72h SLA.

    This is additive and independent of :func:`build_demo_dataset` (which the test
    suite depends on), so seeding this scenario never perturbs the canonical data.
    """
    now = now or DEMO_NOW

    hospitals = [
        Hospital(
            id="hosp-1",
            name="UCSF Medical Center",
            location="San Francisco, CA",
            par_levels={"A-": 10},
            stock={"A-": 0},  # No on-hand A- -> must source externally.
            lat=37.7631,
            lng=-122.4586,
        ),
    ]

    centers = [
        # WINNER: no exact A- on hand, but stocks O- (compatible substitute) and
        # delivers well within 72h.
        Center(
            id="center-1",
            name="Bay Area Blood Center",
            location="Oakland, CA",
            donor_ids=["donor-1"],
            merchant_config={"merchant_id": "ucp-merchant-1"},
            sla_config=_sla_config(120.0, 6.0, 320.0, 25),
            lat=37.8044,
            lng=-122.2712,
        ),
        # Eliminated on compatibility: no A-/O- stock for an A- recipient.
        Center(
            id="center-2",
            name="Golden Gate Blood Bank",
            location="San Francisco, CA",
            donor_ids=["donor-2"],
            merchant_config={"merchant_id": "ucp-merchant-2"},
            sla_config=_sla_config(110.0, 8.0, 300.0, 30),
            lat=37.7749,
            lng=-122.4194,
        ),
        # Eliminated on SLA: has A- stock but normal ETA 80h misses the 72h deadline.
        Center(
            id="center-3",
            name="Pacific Donor Center",
            location="San Jose, CA",
            donor_ids=["donor-3"],
            merchant_config={"merchant_id": "ucp-merchant-3"},
            sla_config=_sla_config(105.0, 80.0, 360.0, 20),
            lat=37.3382,
            lng=-121.8863,
        ),
    ]

    donors = [
        # center-1's donor: eligible A- donor (60 days since last donation) whose
        # exact-type match for the A- request makes the replenishment invite a
        # clean accept (donor donates A- to restock the par level for A-).
        Donor(
            id="donor-1",
            blood_type=BloodType.A_NEG,
            last_donation=now - timedelta(days=60),
            deferrals=[],
            available=True,
            max_distance_miles=15.0,
            emergency_optin=True,
            auto_accept=True,
        ),
        Donor(
            id="donor-2",
            blood_type=BloodType.A_POS,
            last_donation=now - timedelta(days=30),
            deferrals=[],
            available=True,
            max_distance_miles=15.0,
            emergency_optin=False,
            auto_accept=True,
        ),
        Donor(
            id="donor-3",
            blood_type=BloodType.A_NEG,
            last_donation=now - timedelta(days=120),
            deferrals=[],
            available=True,
            max_distance_miles=20.0,
            emergency_optin=True,
            auto_accept=True,
        ),
    ]

    inventory = [
        # center-1 (WINNER) — varied UCP-style stock across several blood types and
        # unit counts so the catalogue looks like a real provider feed. For an A-
        # recipient ONLY the O- lot is ABO/Rh-compatible, so O- (the universal
        # donor) is the substitute actually offered; the O+/B+/AB+ lots are
        # realistic surrounding inventory the compatibility filter ignores and
        # therefore NEVER change the A- decision (still 10 compatible O- units,
        # well within the 72h SLA).
        _inv("inv-c1-oneg", "center-1", BloodType.O_NEG, 10, InventoryState.AVAILABLE),
        _inv("inv-c1-opos", "center-1", BloodType.O_POS, 7, InventoryState.AVAILABLE),
        _inv("inv-c1-bpos", "center-1", BloodType.B_POS, 5, InventoryState.AVAILABLE),
        _inv("inv-c1-abpos", "center-1", BloodType.AB_POS, 3, InventoryState.AVAILABLE),
        # center-2: only incompatible stock for an A- recipient (A+ / B+).
        _inv("inv-c2-apos", "center-2", BloodType.A_POS, 8, InventoryState.AVAILABLE),
        _inv("inv-c2-bpos", "center-2", BloodType.B_POS, 6, InventoryState.AVAILABLE),
        # center-3: 10 exact-match A- AVAILABLE tested, but its SLA ETA (80h) busts
        # the 72h deadline -> eliminated despite holding the exact type.
        _inv("inv-c3-aneg", "center-3", BloodType.A_NEG, 10, InventoryState.AVAILABLE),
    ]

    return DemoDataset(
        hospitals=hospitals,
        centers=centers,
        donors=donors,
        inventory=inventory,
        orders=[],
    )


def seed_agentic_demo(
    db: Database,
    repos: LifeLinkRepositories,
    now: datetime | None = None,
) -> DemoDataset:
    """Wipe operational state and (re)seed the engineered agentic scenario.

    Used by the repeatable networked demo so every run starts from the same
    Center-1-wins conditions. ``db`` is the operational store (reset wipes all
    collections); the caller is responsible for resetting the PHI vault
    separately (it lives in an isolated store).
    """
    db.reset()
    dataset = build_agentic_demo_dataset(now)
    return seed_dataset(repos, dataset)


def _inv(
    unit_id: str,
    owner_id: str,
    blood_type: BloodType,
    units: int,
    state: InventoryState,
    owner_type: str = "center",
    reserved_for_order_id: str | None = None,
) -> InventoryUnit:
    return InventoryUnit(
        id=unit_id,
        owner_type=owner_type,
        owner_id=owner_id,
        blood_type=blood_type,
        units=units,
        state=state,
        component=Component.WHOLE,
        tested=True,
        reserved_for_order_id=reserved_for_order_id,
    )


def seed_dataset(repos: LifeLinkRepositories, dataset: DemoDataset | None = None) -> DemoDataset:
    """Insert ``dataset`` (default the canonical demo set) into the repositories."""
    dataset = dataset or build_demo_dataset()
    for hospital in dataset.hospitals:
        repos.hospitals.insert(hospital)
    for center in dataset.centers:
        repos.centers.insert(center)
    for donor in dataset.donors:
        repos.donors.insert(donor)
    for unit in dataset.inventory:
        repos.inventory.insert(unit)
    for order in dataset.orders:
        repos.orders.insert(order)
    return dataset


def ensure_seeded(repos: LifeLinkRepositories, dataset: DemoDataset | None = None) -> DemoDataset:
    """Idempotent bootstrap (Issue 010): seed only when reference data is absent.

    Unlike :func:`seed_dataset`, this never wipes existing state. It seeds the
    canonical demo reference data (hospital, centers, donors, inventory) exactly
    once — when no hospital is present yet — so it is safe to call on every
    startup or before every chat session without corrupting persisted orders.

    Existing seeded orders are left in place; the canonical demo orders are only
    inserted on the first seed (when the store is empty). Returns the canonical
    dataset (whether or not it was inserted this call).
    """
    dataset = dataset or build_demo_dataset()
    if repos.hospitals.count() > 0:
        return dataset  # Reference data already present — do not reseed.
    return seed_dataset(repos, dataset)
