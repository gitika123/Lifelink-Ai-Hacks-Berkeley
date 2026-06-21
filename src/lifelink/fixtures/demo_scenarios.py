"""Deterministic demo-mode harness (Issue 023).

Reproducible Normal + Emergency rehearsal scenarios built on the seeded
:mod:`lifelink.fixtures.demo_data` dataset. Each scenario runs the real
orchestration flow against a fresh dry-run store with a fixed reference time and
fixed order ids, so a Normal and an Emergency run rehearse identically every
time despite the real networking the live demo layers on top.

The harness is the offline fallback / rehearsal rail: it uses
``DryRunDatabase`` + ``DryRunPaymentGateway`` (no Stripe, no MongoDB, no
uAgents, no network). The live demo scripts layer the real networked agent
messaging on top; when a hosted agent is silent the flow degrades to this same
deterministic in-process path (see Issue 023 resilience notes).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from lifelink.adapters.payment_gateway import DryRunPaymentGateway
from lifelink.fixtures import DEMO_NOW, seed_dataset
from lifelink.orchestrator.flow import (
    EmergencyOrderResult,
    NormalOrderResult,
    run_emergency_order,
    run_normal_order,
)
from lifelink.persistence import build_repositories
from lifelink.persistence.db import DryRunDatabase
from lifelink.persistence.repositories import LifeLinkRepositories

# Fixed order ids so two rehearsal runs produce identical persisted state.
NORMAL_ORDER_ID = "ORD-DEMO-NORMAL-REHEARSAL"
EMERGENCY_ORDER_ID = "ORD-DEMO-EMERGENCY-REHEARSAL"


@dataclass(frozen=True)
class DemoScenarioResult:
    """Outcome of a deterministic demo scenario run."""

    scenario: str
    order_id: str
    result: NormalOrderResult | EmergencyOrderResult
    repos: LifeLinkRepositories


def _fresh_seeded_repos() -> LifeLinkRepositories:
    db = DryRunDatabase()
    repos = build_repositories(db)
    seed_dataset(repos)
    return repos


def run_deterministic_normal_demo(
    now: datetime | None = None,
) -> DemoScenarioResult:
    """Run the canned Normal SLA B+ scenario deterministically.

    The seeded dataset guarantees a feasible B+ allocation from the tested
    center stock, so this scenario completes with a chosen allocation every
    run. Uses a ``DryRunPaymentGateway`` so the authorize->capture-on-custody
    path runs without Stripe.
    """
    now = now or DEMO_NOW
    repos = _fresh_seeded_repos()
    gateway = DryRunPaymentGateway()
    result = run_normal_order(
        repos,
        raw_request="Need 5 units B+ whole blood within 72 hours",
        now=now,
        hospital_id="hosp-1",
        order_id=NORMAL_ORDER_ID,
        gateway=gateway,
    )
    return DemoScenarioResult(
        scenario="normal",
        order_id=NORMAL_ORDER_ID,
        result=result,
        repos=repos,
    )


def run_deterministic_emergency_demo(
    now: datetime | None = None,
) -> DemoScenarioResult:
    """Run the canned Emergency QSLA O- scenario deterministically.

    The seeded dataset has only 3 tested O- units available against a 5-unit
    emergency order, so this scenario partially fills and escalates the
    remainder — rehearsing the partial-fulfillment + escalation path every run.
    """
    now = now or DEMO_NOW
    repos = _fresh_seeded_repos()
    gateway = DryRunPaymentGateway()
    result = run_emergency_order(
        repos,
        raw_request="EMERGENCY need 5 units O- within 30 minutes",
        now=now,
        hospital_id="hosp-1",
        order_id=EMERGENCY_ORDER_ID,
        gateway=gateway,
    )
    return DemoScenarioResult(
        scenario="emergency",
        order_id=EMERGENCY_ORDER_ID,
        result=result,
        repos=repos,
    )


def run_deterministic_demo(
    now: datetime | None = None,
) -> list[DemoScenarioResult]:
    """Run both the Normal and Emergency rehearsal scenarios in order.

    Convenience entrypoint for a full deterministic rehearsal pass.
    """
    return [
        run_deterministic_normal_demo(now),
        run_deterministic_emergency_demo(now),
    ]
