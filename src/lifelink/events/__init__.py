"""LifeLink read-only event stream API (Issue 013).

Exposes the append-only event log as a READ-ONLY live stream for the dashboard
(Issue 014). This package never writes to the events collection and never
touches the agent critical path.

Submodules
----------
* ``envelope`` — pure ``Event`` -> ``EventEnvelope`` mapping (UI actor
  classification, summary, optional amount/tx_hash).
* ``reader``  — read-only accessor over the events repository with a polling
  live-stream generator.
* ``api``     — standalone stdlib HTTP service (history + SSE) with CORS.
"""

from __future__ import annotations

from .api import create_server, make_handler, serve
from .envelope import (
    ACTOR_CATEGORIES,
    EventEnvelope,
    build_summary,
    classify_actor,
    event_to_envelope,
    events_to_envelopes,
)
from .reader import EventReader

__all__ = [
    "ACTOR_CATEGORIES",
    "EventEnvelope",
    "EventReader",
    "build_summary",
    "classify_actor",
    "create_server",
    "event_to_envelope",
    "events_to_envelopes",
    "make_handler",
    "serve",
]
