"""Deterministic demo fixtures for LifeLink."""

from __future__ import annotations

from .demo_data import (
    DEMO_NOW,
    DemoDataset,
    build_agentic_demo_dataset,
    build_demo_dataset,
    ensure_seeded,
    seed_agentic_demo,
    seed_dataset,
)
from .demo_scenarios import (
    EMERGENCY_ORDER_ID,
    NORMAL_ORDER_ID,
    DemoScenarioResult,
    run_deterministic_demo,
    run_deterministic_emergency_demo,
    run_deterministic_normal_demo,
)

__all__ = [
    "DEMO_NOW",
    "DemoDataset",
    "EMERGENCY_ORDER_ID",
    "NORMAL_ORDER_ID",
    "DemoScenarioResult",
    "build_agentic_demo_dataset",
    "build_demo_dataset",
    "seed_agentic_demo",
    "seed_dataset",
    "ensure_seeded",
    "run_deterministic_demo",
    "run_deterministic_emergency_demo",
    "run_deterministic_normal_demo",
]
