"""Reserve / inventory state lifecycle transitions.

A tested-stock unit moves through ``AVAILABLE -> RESERVED -> ...`` as the
fresh-donation hedge resolves:

* ``reserve``: AVAILABLE -> RESERVED  (hedge a pending fresh-donation order)
* ``commit``:  AVAILABLE/RESERVED -> COMMITTED (allocate to a confirmed order)
* ``LAB_RESULT_RECEIVED`` on RESERVED -> AVAILABLE (donor succeeded, release hedge)
* ``LAB_RESULT_FAILED``   on RESERVED -> COMMITTED (reserve takes over the order)

Invalid transitions raise ``InvalidTransition`` rather than silently passing.
"""

from __future__ import annotations

from .enums import InventoryState, ReserveEvent


class InvalidTransition(ValueError):
    """Raised when a requested inventory-state transition is not allowed."""


def reserve(state: InventoryState) -> InventoryState:
    if state is not InventoryState.AVAILABLE:
        raise InvalidTransition(f"Cannot reserve from {state.value}; must be AVAILABLE")
    return InventoryState.RESERVED


def commit(state: InventoryState) -> InventoryState:
    if state not in (InventoryState.AVAILABLE, InventoryState.RESERVED):
        raise InvalidTransition(f"Cannot commit from {state.value}")
    return InventoryState.COMMITTED


def apply_reserve_event(state: InventoryState, event: ReserveEvent) -> InventoryState:
    """Resolve a RESERVED hedge in response to a lab-result event.

    * ``LAB_RESULT_RECEIVED`` (donor success): RESERVED -> AVAILABLE.
    * ``LAB_RESULT_FAILED`` (no-show / failed test): RESERVED -> COMMITTED.
    """
    if state is not InventoryState.RESERVED:
        raise InvalidTransition(
            f"Reserve event {event.value} requires RESERVED state, got {state.value}"
        )
    if event is ReserveEvent.LAB_RESULT_RECEIVED:
        return InventoryState.AVAILABLE
    if event is ReserveEvent.LAB_RESULT_FAILED:
        return InventoryState.COMMITTED
    raise InvalidTransition(f"Unknown reserve event: {event!r}")
