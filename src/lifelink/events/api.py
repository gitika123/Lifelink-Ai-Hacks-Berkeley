"""Read-only HTTP event stream service (Issue 013).

A tiny standalone HTTP service, built on the Python standard library only (no
FastAPI/Starlette/uvicorn dependency), so it starts and stops independently of
the uAgents bureau. It exposes:

* ``GET /health``                       -> ``{"status":"ok"}``
* ``GET /events?order_id=&limit=``      -> JSON list of recent event envelopes
* ``GET /events/stream?order_id=``      -> SSE stream of new event envelopes

It only ever reads from the events collection via :class:`EventReader`. There
are no write/mutation endpoints. CORS is enabled on every response so a local
dashboard (Issue 014) served from another origin can consume it.

Run it with ``python scripts/run_event_stream.py``.
"""

from __future__ import annotations

import json
import os
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from lifelink.persistence import build_repositories, get_database

from .envelope import EventEnvelope, event_to_envelope
from .reader import (
    DEFAULT_LIMIT,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_STREAM_TIMEOUT,
    MAX_LIMIT,
    EventReader,
)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8088
DEFAULT_CORS_ORIGIN = "*"

# SSE keep-alive comment cadence (seconds) between event bursts.
SSE_KEEPALIVE_INTERVAL = 15.0


def _cors_headers(origin: str) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Last-Event-ID",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
    }


def _send_json(handler: BaseHTTPRequestHandler, status: int, body: object, origin: str) -> None:
    payload = json.dumps(body).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    for key, value in _cors_headers(origin).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(payload)


def _sse_envelope(envelope: EventEnvelope, event_id: str | None = None) -> bytes:
    """Format one envelope as an SSE message block."""
    eid = event_id or envelope.id
    data = json.dumps(envelope.to_dict())
    return f"id: {eid}\nevent: lifelink-event\ndata: {data}\n\n".encode()


class _EventHandler(BaseHTTPRequestHandler):
    # Class-level config set by ``make_handler``. Using class attributes keeps
    # the handler factory simple while still allowing per-instance dependency
    # injection for tests.
    reader: EventReader | None = None
    cors_origin: str = DEFAULT_CORS_ORIGIN

    # HTTP/1.1 enables keep-alive streaming so SSE clients can read events
    # incrementally (HTTP/1.0 forces read-until-close, which blocks incremental
    # reads on the client side).
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:  # noqa: D401 - silence default logging
        # Keep the agent terminal clean; the entrypoint prints its own startup line.
        import os as _os

        if _os.environ.get("LIFELINK_EVENT_STREAM_DEBUG"):
            super().log_message(fmt, *args)

    # -- OPTIONS (CORS preflight) --------------------------------------------

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for key, value in _cors_headers(self.cors_origin).items():
            self.send_header(key, value)
        self.end_headers()

    # -- GET ------------------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            _send_json(
                self,
                200,
                {"status": "ok", "service": "lifelink-event-stream"},
                self.cors_origin,
            )
            return
        if path == "/events":
            self._handle_history(parse_qs(parsed.query))
            return
        if path == "/events/stream":
            self._handle_stream(parse_qs(parsed.query))
            return
        _send_json(self, 404, {"error": "not_found", "path": path}, self.cors_origin)

    # -- handlers -------------------------------------------------------------

    def _handle_history(self, qs: dict[str, list[str]]) -> None:
        if self.reader is None:
            _send_json(self, 503, {"error": "reader_not_initialized"}, self.cors_origin)
            return
        order_id = qs.get("order_id", [None])[0]
        limit_raw = qs.get("limit", [str(DEFAULT_LIMIT)])[0]
        try:
            limit = int(limit_raw)
        except ValueError:
            limit = DEFAULT_LIMIT
        if order_id:
            envelopes = self.reader.list_for_order(order_id, limit=limit)
        else:
            envelopes = self.reader.list_recent(limit=limit)
        _send_json(self, 200, [e.to_dict() for e in envelopes], self.cors_origin)

    def _handle_stream(self, qs: dict[str, list[str]]) -> None:
        if self.reader is None:
            _send_json(self, 503, {"error": "reader_not_initialized"}, self.cors_origin)
            return
        order_id = qs.get("order_id", [None])[0]
        poll_raw = qs.get("poll_interval", [str(DEFAULT_POLL_INTERVAL)])[0]
        timeout_raw = qs.get("timeout", [str(DEFAULT_STREAM_TIMEOUT)])[0]
        try:
            poll_interval = float(poll_raw)
        except ValueError:
            poll_interval = DEFAULT_POLL_INTERVAL
        try:
            timeout = float(timeout_raw)
        except ValueError:
            timeout = DEFAULT_STREAM_TIMEOUT
        # Last-Event-ID is the standard SSE reconnect cursor.
        since_event_id = self.headers.get("Last-Event-ID")

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.send_header("X-Accel-Buffering", "no")  # disable proxy buffering
        for key, value in _cors_headers(self.cors_origin).items():
            self.send_header(key, value)
        self.end_headers()

        stream = self.reader.stream(
            order_id=order_id,
            poll_interval=poll_interval,
            timeout=timeout,
            since_event_id=since_event_id,
        )
        last_keepalive = time.monotonic()
        try:
            for envelope in stream:
                self.wfile.write(_sse_envelope(envelope))
                self.wfile.flush()
                last_keepalive = time.monotonic()
            # Stream generator ended (inactivity timeout). Send a final retry hint.
            self.wfile.write(b"event: lifelink-end\ndata: {\"reason\":\"inactivity_timeout\"}\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            # Client disconnected — clean exit, no traceback.
            return
        except Exception as exc:  # pragma: no cover - defensive
            err = json.dumps({"error": str(exc)}).encode("utf-8")
            try:
                self.wfile.write(b"event: lifelink-error\ndata: ")
                self.wfile.write(err)
                self.wfile.write(b"\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return
        finally:
            # Periodic keep-alive is handled inside the loop via the generator;
            # if the loop is starved we still want to emit a comment now and then
            # so intermediaries do not drop the connection. This is best-effort.
            if time.monotonic() - last_keepalive > SSE_KEEPALIVE_INTERVAL:
                try:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    pass


def make_handler(
    reader: EventReader, cors_origin: str = DEFAULT_CORS_ORIGIN
) -> type[_EventHandler]:
    """Build a request handler class bound to ``reader`` and ``cors_origin``."""
    return type(
        "_BoundEventHandler",
        (_EventHandler,),
        {"reader": reader, "cors_origin": cors_origin},
    )


def create_server(
    reader: EventReader | None = None,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    cors_origin: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer for the event stream service.

    If ``reader`` is omitted, one is built from the current environment's
    database (``get_database()`` + ``build_repositories``), which means the
    service reads from the same store the agents write to — read-only.
    """
    if reader is None:
        repos = build_repositories(get_database())
        reader = EventReader(repos)
    origin = cors_origin or os.environ.get("LIFELINK_EVENT_STREAM_CORS_ORIGIN", DEFAULT_CORS_ORIGIN)
    handler = make_handler(reader, origin)
    return ThreadingHTTPServer((host, port), handler)


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    cors_origin: str | None = None,
) -> None:
    """Start the event stream service and block until interrupted."""
    server = create_server(reader=None, host=host, port=port, cors_origin=cors_origin)
    print(f"[event-stream] read-only service on http://{host}:{port} (CORS enabled)")
    print("[event-stream] endpoints: GET /health, GET /events, GET /events/stream")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[event-stream] shutting down")
    finally:
        server.shutdown()
        server.server_close()


__all__ = [
    "EventReader",
    "create_server",
    "make_handler",
    "serve",
    "event_to_envelope",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "DEFAULT_CORS_ORIGIN",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
]
