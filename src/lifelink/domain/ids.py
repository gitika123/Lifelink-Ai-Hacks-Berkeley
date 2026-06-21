"""Human-readable, self-describing identifiers for orders and allocations (Issue 008).

Replaces the opaque ``order-{hex}`` / ``alloc-{hex}`` ids with structured,
self-describing ids that are visible in the ASI:One chat and orchestrator logs:

- **Order ID:** ``ORD-{HOSP}-{YYYYMMDD}-{SEQ}`` → e.g. ``ORD-HSP01-20260619-0007``.
- **Allocation ID:** ``ALC-{ORDSEQ}-{CTR}-{n}`` → e.g. ``ALC-0007-CTR01-1``.

The sequence is deterministic and collision-safe under repeated (serialized)
requests: the next value is computed as ``max(existing) + 1`` over the persisted
records that share the same prefix. The Orchestrator is the single state writer
(Issue 010), so reads-then-writes are serialized at the application boundary and
two repeated requests can never obtain the same sequence number.

Rationale: one order can split across multiple centers (emergency partials), so
the center belongs on the allocation, not the order.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from lifelink.persistence.repositories import LifeLinkRepositories

# Regexes that define the canonical formats (also used by the test suite).
ORDER_ID_RE = re.compile(r"^ORD-[A-Z]+\d{2}-\d{8}-\d{4}$")
ALLOCATION_ID_RE = re.compile(r"^ALC-\d{4}-[A-Z]+\d{2}-\d+$")
# Captures the 4-digit order sequence from a canonical order id.
_ORDER_SEQ_RE = re.compile(r"^ORD-[A-Z]+\d{2}-\d{8}-(\d{4})$")

_TRAILING_DIGITS_RE = re.compile(r"(\d+)\s*$")


def hospital_code(hospital_id: str) -> str:
    """Map a hospital id to its short code: ``hosp-1`` → ``HSP01``.

    The trailing integer is zero-padded to two digits and prefixed with ``HSP``.
    Hospitals without a trailing integer map to ``HSP00``.
    """
    match = _TRAILING_DIGITS_RE.search(hospital_id)
    num = int(match.group(1)) if match else 0
    return f"HSP{num:02d}"


def center_code(center_id: str) -> str:
    """Map a center id to its short code: ``center-1`` → ``CTR01``.

    The trailing integer is zero-padded to two digits and prefixed with ``CTR``.
    Centers without a trailing integer map to ``CTR00``.
    """
    match = _TRAILING_DIGITS_RE.search(center_id)
    num = int(match.group(1)) if match else 0
    return f"CTR{num:02d}"


def order_seq(order_id: str) -> str | None:
    """Return the 4-digit sequence component of a canonical order id, or ``None``.

    ``ORD-HSP01-20260619-0007`` → ``0007``. Non-canonical ids (e.g. legacy
    ``order-normal`` test fixtures) return ``None`` so callers can fall back to
    the opaque id scheme.
    """
    match = _ORDER_SEQ_RE.match(order_id)
    return match.group(1) if match is not None else None


def is_canonical_order_id(order_id: str) -> bool:
    """True when ``order_id`` follows the ``ORD-{HOSP}-{YYYYMMDD}-{SEQ}`` format."""
    return ORDER_ID_RE.match(order_id) is not None


class IdGenerator:
    """Deterministic, collision-safe generator for human-readable ids.

    The generator reads persisted records through the repository layer to compute
    the next sequence number. Because the Orchestrator is the single state
    authority (Issue 010) and serializes writes, the scan-then-``max+1`` approach
    is collision-safe under repeated requests: each order/allocation is persisted
    before the next one is created, so a subsequent request observes the
    incremented sequence.
    """

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._repos = repos

    # ------------------------------------------------------------------ #
    # Orders
    # ------------------------------------------------------------------ #

    def next_order_id(self, hospital_id: str, now: datetime) -> str:
        """Return the next canonical order id for ``hospital_id`` on ``now``'s date.

        Format: ``ORD-{HOSP}-{YYYYMMDD}-{SEQ}`` where ``SEQ`` is the next
        zero-padded 4-digit sequence for this hospital + day.

        Issue 019: Scoped by hospital_id to ensure multi-tenant isolation.
        """
        hosp = hospital_code(hospital_id)
        day = now.strftime("%Y%m%d")
        prefix = f"ORD-{hosp}-{day}-"
        max_seq = 0
        # Issue 019: Scope orders by hospital_id for multi-tenant isolation
        for order in self._repos.orders.list({"hospital_id": hospital_id}):
            oid = order.id
            if not oid.startswith(prefix):
                continue
            tail = oid[len(prefix):]
            try:
                seq = int(tail)
            except ValueError:
                continue
            if seq > max_seq:
                max_seq = seq
        return f"{prefix}{max_seq + 1:04d}"

    # ------------------------------------------------------------------ #
    # Allocations
    # ------------------------------------------------------------------ #

    def next_allocation_id(self, order_id: str, center_id: str) -> str:
        """Return the next canonical allocation id for ``order_id`` at ``center_id``.

        Format: ``ALC-{ORDSEQ}-{CTR}-{n}`` where ``ORDSEQ`` is the order's
        4-digit sequence, ``CTR`` is the center's short code, and ``n`` is the
        1-based per-order allocation index.

        When ``order_id`` is not canonical (e.g. a legacy ``order-normal`` test
        fixture), falls back to the opaque ``alloc-{hex}`` scheme so existing
        tests keep working unchanged.
        """
        seq = order_seq(order_id)
        if seq is None:
            return f"alloc-{uuid.uuid4().hex[:8]}"
        ctr = center_code(center_id)
        prefix = f"ALC-{seq}-"
        max_n = 0
        for allocation in self._repos.allocations.list({"order_id": order_id}):
            aid = allocation.id
            if not aid.startswith(prefix):
                continue
            tail = aid[len(prefix):]
            # tail looks like ``CTR01-1``; take the segment after the center code.
            n_part = tail.rsplit("-", 1)[-1]
            try:
                n = int(n_part)
            except ValueError:
                continue
            if n > max_n:
                max_n = n
        return f"ALC-{seq}-{ctr}-{max_n + 1}"
