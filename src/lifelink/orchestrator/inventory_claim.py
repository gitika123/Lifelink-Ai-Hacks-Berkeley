"""Concurrency-safe inventory allocation (Issue 010).

The Orchestrator is the single authority for inventory state transitions. This
module exposes one entry point, :func:`claim_inventory_atomic`, which reserves
up to ``needed`` AVAILABLE tested units for one order using an atomic
conditional update (``find_one_and_update``). Two concurrent orders cannot both
reserve the same capacity, because the first claim flips the matching bucket to
a non-AVAILABLE state before the second claim's filter runs.

Inventory is stored as multi-unit buckets (one ``InventoryUnit`` row may carry
``units > 1``). When a bucket holds more than the remaining request, the claim
splits it: the requested portion transitions to the target state for this
order, and the remainder is released back as a fresh AVAILABLE bucket so other
orders can still see and claim it.

Two claim flavors share the same atomic primitive:

* ``reserve=True``  -> ``RESERVED`` with ``reserved_for_order_id`` set. This is
  the fresh-donation hedge: held while a donor unit is in testing, released on
  ``LAB_RESULT_RECEIVED``, taken over on ``LAB_RESULT_FAILED``.
* ``reserve=False`` -> ``COMMITTED`` with no ``reserved_for_order_id``. This is
  a confirmed stock allocation (Normal stock or Emergency QSLA). It is NOT a
  reserve hedge, so existing "emergency creates no reserve hedges" guarantees
  are preserved.
"""

from __future__ import annotations

import uuid
from dataclasses import replace as dataclass_replace

from lifelink.domain.enums import BloodType, InventoryState
from lifelink.domain.models import InventoryUnit
from lifelink.persistence.repositories import LifeLinkRepositories


def _gen_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def claim_inventory_atomic(
    repos: LifeLinkRepositories,
    center_id: str,
    blood_type: BloodType,
    needed: int,
    order_id: str,
    *,
    reserve: bool,
) -> int:
    """Atomically claim up to ``needed`` AVAILABLE tested units for ``order_id``.

    Parameters
    ----------
    reserve
        ``True`` for a fresh-donation hedge (-> ``RESERVED`` +
        ``reserved_for_order_id``); ``False`` for a confirmed stock allocation
        (-> ``COMMITTED``, no hedge marker).

    Returns
    -------
    int
        The number of units actually claimed (``0 <= returned <= needed``).
        Under contention this may be less than ``needed``; the caller is
        responsible for re-routing or escalating the shortfall.
    """
    if needed <= 0:
        return 0

    target_state = InventoryState.RESERVED if reserve else InventoryState.COMMITTED
    hedge_owner = order_id if reserve else None

    claimed = 0
    while claimed < needed:
        unit = repos.inventory.find_one_and_update(
            {
                "owner_id": center_id,
                "blood_type": blood_type.value,
                "state": InventoryState.AVAILABLE.value,
                "tested": True,
            },
            {
                "$set": {
                    "state": target_state.value,
                    "reserved_for_order_id": hedge_owner,
                }
            },
        )
        if unit is None:
            break  # No more AVAILABLE tested stock at this center.

        take = min(unit.units, needed - claimed)
        if take < unit.units:
            # Bucket has more than we need: shrink the just-claimed bucket to
            # ``take`` and release the remainder back as a new AVAILABLE bucket.
            remainder = unit.units - take
            repos.inventory.replace(
                dataclass_replace(
                    unit,
                    units=take,
                    state=target_state,
                    reserved_for_order_id=hedge_owner,
                )
            )
            repos.inventory.insert(
                InventoryUnit(
                    id=_gen_id("inv"),
                    owner_type=unit.owner_type,
                    owner_id=unit.owner_id,
                    blood_type=unit.blood_type,
                    units=remainder,
                    state=InventoryState.AVAILABLE,
                    component=unit.component,
                    tested=unit.tested,
                    reserved_for_order_id=None,
                    expiry=unit.expiry,
                )
            )
        claimed += take

    return claimed
