"""Read-only accessor over the append-only event log (Issue 013).

``EventReader`` wraps the ``events`` repository from
``lifelink.persistence`` and exposes ONLY read operations (``list`` /
``count``). It never calls ``insert`` / ``replace`` / ``delete`` on the events
collection, so killing or restarting the event stream API cannot affect the
agent critical path.

The live stream is implemented as a polling generator rather than MongoDB
change streams so it works identically against the dry-run JSON store and a
real Atlas cluster. Polling cadence is configurable (default ~0.5s) which keeps
the "new events appear within ~1s" requirement satisfied without coupling to a
specific backend.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Protocol

from lifelink.domain.models import Event
from lifelink.persistence.repositories import LifeLinkRepositories

from .envelope import EventEnvelope, event_to_envelope, events_to_envelopes

DEFAULT_LIMIT = 100
MAX_LIMIT = 1000
DEFAULT_POLL_INTERVAL = 0.5
DEFAULT_STREAM_TIMEOUT = 60.0


class _EventsRepoLike(Protocol):
    """The subset of ``Repository[Event]`` this reader is allowed to call.

    Restricted to read-only methods on purpose: if someone passes a full
    repository, this protocol documents that we only rely on the read side.
    """

    def list(self, query: dict | None = None) -> list[Event]: ...
    def count(self, query: dict | None = None) -> int: ...


class EventReader:
    """Read-only view over the events collection.

    Parameters
    ----------
    repos
        The full repository bundle. Only ``repos.events`` is used, and only its
        read methods. Pass the bundle (not the bare events repo) so this class
        stays decoupled from the repository construction details.
    """

    def __init__(self, repos: LifeLinkRepositories) -> None:
        self._events: _EventsRepoLike = repos.events

    # -- read-only invariants ------------------------------------------------

    @property
    def events_repo(self) -> _EventsRepoLike:
        """The read-only events repo handle (exposed for diagnostics only)."""
        return self._events

    def count(self, order_id: str | None = None) -> int:
        query = {"order_id": order_id} if order_id else None
        return self._events.count(query)

    # -- history --------------------------------------------------------------

    def list_recent(self, limit: int = DEFAULT_LIMIT) -> list[EventEnvelope]:
        """Return the most recent events across all orders, oldest-first.

        ``limit`` is clamped to ``[1, MAX_LIMIT]``. The repository returns docs
        in insertion order; we sort client-side by timestamp (then id) so the
        output is stable regardless of backend ordering quirks.
        """
        limit = max(1, min(limit, MAX_LIMIT))
        docs = self._events.list()
        ordered = _sort_events(docs)
        return events_to_envelopes(ordered[-limit:])

    def list_for_order(self, order_id: str, limit: int = DEFAULT_LIMIT) -> list[EventEnvelope]:
        """Return events for one order, oldest-first."""
        limit = max(1, min(limit, MAX_LIMIT))
        docs = self._events.list({"order_id": order_id})
        ordered = _sort_events(docs)
        return events_to_envelopes(ordered[-limit:])

    # -- live stream ----------------------------------------------------------

    def stream(
        self,
        order_id: str | None = None,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        timeout: float = DEFAULT_STREAM_TIMEOUT,
        since_event_id: str | None = None,
    ) -> Iterator[EventEnvelope]:
        """Yield new event envelopes as they are written to the log.

        This is a blocking generator intended to back an SSE response. It polls
        the events collection every ``poll_interval`` seconds and yields any
        envelopes newer than the last one it returned. It stops after ``timeout``
        seconds of inactivity so a misbehaving client does not hold a thread
        forever (the SSE handler can reconnect).

        Parameters
        ----------
        order_id
            If set, only events for this order are streamed.
        since_event_id
            If set, streaming starts *after* this event id (used by clients
            reconnecting with a Last-Event-ID header).
        """
        seen_ids: set[str] = set()
        query = {"order_id": order_id} if order_id else None

        # On (re)connect, seed ``seen_ids`` with everything currently in the log
        # up to and including ``since_event_id`` so we only stream *new* events.
        if since_event_id is not None:
            existing = _sort_events(self._events.list(query))
            for evt in existing:
                seen_ids.add(evt.id)
                if evt.id == since_event_id:
                    break
        else:
            for evt in self._events.list(query):
                seen_ids.add(evt.id)

        deadline = time.monotonic() + timeout
        while True:
            current = _sort_events(self._events.list(query))
            new_events = [e for e in current if e.id not in seen_ids]
            for evt in new_events:
                seen_ids.add(evt.id)
                yield event_to_envelope(evt)
                # A client is actively listening; reset the inactivity deadline.
                deadline = time.monotonic() + timeout
            if time.monotonic() >= deadline:
                return
            time.sleep(poll_interval)


def _sort_events(events: list[Event]) -> list[Event]:
    """Stable oldest-first sort: timestamp (None last), then id as tiebreaker."""
    return sorted(events, key=lambda e: (e.timestamp or "", e.id))
