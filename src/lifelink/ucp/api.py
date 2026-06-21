"""UCP merchant HTTP service (Issue 025).

A standalone stdlib ``http.server`` service (no FastAPI/uvicorn), mirroring the
pattern in :mod:`lifelink.events.api`. It is independently start/stoppable and
fully decoupled from the uAgents bureau — killing it never affects the agent
critical path.

Endpoints (REST transport, base ``{base_url}/ucp`` per the OpenAPI
``Endpoint Resolution`` note):

* ``GET  /.well-known/ucp``                  -> UCP discovery profile (public)
* ``GET  /health``                           -> ``{"status":"ok"}`` (public)
* ``POST /auth/token``                       -> issue a bearer token (public)
* ``GET  /ucp/catalog``                      -> catalog items (auth)
* ``POST /ucp/checkout-sessions``            -> create checkout (auth)
* ``GET  /ucp/checkout-sessions/{id}``       -> get checkout (auth)
* ``PUT  /ucp/checkout-sessions/{id}``       -> update checkout (auth)
* ``POST /ucp/checkout-sessions/{id}/complete`` -> complete + settle FET (auth)
* ``POST /ucp/checkout-sessions/{id}/cancel``   -> cancel checkout (auth)
* ``GET  /ucp/orders/{id}``                  -> get order (auth)

CORS is enabled on every response. JSON only. Bearer-token (HS256 JWT) auth on
protected endpoints. Dependencies are injectable so tests can run the server on
an ephemeral port against a fresh dry-run store.
"""

from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlparse

from lifelink.persistence import build_repositories, get_database
from lifelink.persistence.repositories import LifeLinkRepositories

from .auth import (
    SCOPE_CHECKOUT,
    AuthError,
    issue_token,
    verify_token,
)
from .bridge import UcpBridge
from .checkout import CheckoutError, CheckoutNotFound, CheckoutStore
from .manifest import build_profile
from .payment import FetPaymentHandler

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8090
DEFAULT_CORS_ORIGIN = "*"

#: Default dev secret used when ``LIFELINK_UCP_AUTH_SECRET`` is unset. Both the
#: server and the demo client derive this same value so a two-terminal demo
#: works without sharing env. A real deployment sets ``LIFELINK_UCP_AUTH_SECRET``.
DEFAULT_DEV_SECRET = "lifelink-ucp-dev-secret-change-me"


def _auth_secret() -> str:
    return os.environ.get("LIFELINK_UCP_AUTH_SECRET", "") or DEFAULT_DEV_SECRET


def _cors_headers(origin: str) -> dict[str, str]:
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Methods": "GET, POST, PUT, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization, Idempotency-Key",
        "Access-Control-Max-Age": "86400",
        "Vary": "Origin",
    }


def _send_json(
    handler: BaseHTTPRequestHandler, status: int, body: object, origin: str
) -> None:
    payload = json.dumps(body).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    for key, value in _cors_headers(origin).items():
        handler.send_header(key, value)
    handler.end_headers()
    handler.wfile.write(payload)


class _UcpHandler(BaseHTTPRequestHandler):
    """Request handler. Class-level deps are set by :func:`make_handler`."""

    repos: LifeLinkRepositories | None = None
    store: CheckoutStore | None = None
    bridge: UcpBridge | None = None
    profile: dict[str, Any] | None = None
    secret: str = DEFAULT_DEV_SECRET
    cors_origin: str = DEFAULT_CORS_ORIGIN
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: object) -> None:  # noqa: D401
        if os.environ.get("LIFELINK_UCP_DEBUG"):
            super().log_message(fmt, *args)

    # -- CORS preflight ------------------------------------------------------

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        for key, value in _cors_headers(self.cors_origin).items():
            self.send_header(key, value)
        self.end_headers()

    # -- GET -----------------------------------------------------------------

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/health":
            _send_json(self, 200, {"status": "ok", "service": "lifelink-ucp"}, self.cors_origin)
            return
        if path == "/.well-known/ucp":
            _send_json(self, 200, self.profile or {}, self.cors_origin)
            return
        if path == "/ucp/catalog":
            if not self._auth():  # noqa: RET503 - handled in _auth
                return
            qs = parse_qs(parsed.query)
            center_id = qs.get("center_id", [None])[0]
            blood_type = qs.get("blood_type", [None])[0]
            if blood_type:
                blood_type = blood_type.replace(" ", "+")
            if not center_id:
                _send_json(self, 400, {"error": "missing center_id"}, self.cors_origin)
                return
            items = self.store.catalog(center_id, blood_type)  # type: ignore[union-attr]
            _send_json(self, 200, {"items": items}, self.cors_origin)
            return
        if path.startswith("/ucp/orders/"):
            if not self._auth():
                return
            order_id = path.rsplit("/", 1)[-1]
            order = self.bridge.get_order(order_id)  # type: ignore[union-attr]
            if order is None:
                _send_json(
                    self, 404,
                    {"error": "order_not_found", "id": order_id},
                    self.cors_origin,
                )
                return
            _send_json(self, 200, order.to_dict(), self.cors_origin)
            return
        if path.startswith("/ucp/checkout-sessions/"):
            if not self._auth():
                return
            sid, action = _parse_session_path(path)
            if action is not None:
                _send_json(self, 405, {"error": "method_not_allowed"}, self.cors_origin)
                return
            try:
                session = self.store.get(sid)  # type: ignore[union-attr]
            except CheckoutNotFound:
                _send_json(self, 404, {"error": "checkout_not_found", "id": sid}, self.cors_origin)
                return
            _send_json(self, 200, session.to_dict(), self.cors_origin)
            return
        _send_json(self, 404, {"error": "not_found", "path": path}, self.cors_origin)

    # -- POST ----------------------------------------------------------------

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/auth/token":
            self._handle_token()
            return
        if path == "/ucp/checkout-sessions":
            if not self._auth():
                return
            body = self._read_json()
            try:
                session = self.store.create(  # type: ignore[union-attr]
                    center_id=body.get("center_id", ""),
                    line_items=body.get("line_items", []),
                    hospital_id=body.get("hospital_id"),
                    buyer=body.get("buyer"),
                )
            except CheckoutError as err:
                self._send_err(400, "checkout_error", str(err))
                return
            _send_json(self, 201, session.to_dict(), self.cors_origin)
            return
        if path.startswith("/ucp/checkout-sessions/"):
            if not self._auth():
                return
            sid, action = _parse_session_path(path)
            if action == "complete":
                self._handle_complete(sid)
                return
            if action == "cancel":
                try:
                    session = self.store.cancel(sid)  # type: ignore[union-attr]
                except CheckoutNotFound:
                    self._send_err(404, "checkout_not_found", "", id=sid)
                    return
                except CheckoutError as err:
                    self._send_err(409, "checkout_error", str(err))
                    return
                _send_json(self, 200, session.to_dict(), self.cors_origin)
                return
            _send_json(self, 404, {"error": "not_found", "path": path}, self.cors_origin)
            return
        _send_json(self, 404, {"error": "not_found", "path": path}, self.cors_origin)

    # -- PUT -----------------------------------------------------------------

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path.startswith("/ucp/checkout-sessions/"):
            if not self._auth():
                return
            sid, action = _parse_session_path(path)
            if action is not None:
                _send_json(self, 405, {"error": "method_not_allowed"}, self.cors_origin)
                return
            body = self._read_json()
            try:
                session = self.store.update(  # type: ignore[union-attr]
                    sid,
                    line_items=body.get("line_items"),
                    buyer=body.get("buyer"),
                    payment=body.get("payment"),
                )
            except CheckoutNotFound:
                self._send_err(404, "checkout_not_found", "", id=sid)
                return
            except CheckoutError as err:
                self._send_err(400, "checkout_error", str(err))
                return
            _send_json(self, 200, session.to_dict(), self.cors_origin)
            return
        _send_json(self, 404, {"error": "not_found", "path": path}, self.cors_origin)

    # -- handlers ------------------------------------------------------------

    def _handle_token(self) -> None:
        body = self._read_json()
        # client_credentials grant: the client proves knowledge of the secret.
        provided = body.get("client_secret") or ""
        grant_type = body.get("grant_type", "client_credentials")
        if grant_type != "client_credentials":
            _send_json(self, 400, {"error": "unsupported_grant_type"}, self.cors_origin)
            return
        if provided and provided != self.secret:
            _send_json(self, 401, {"error": "invalid_client"}, self.cors_origin)
            return
        subject = body.get("client_id") or "ucp-client"
        token = issue_token(self.secret, subject=str(subject), scope=SCOPE_CHECKOUT)
        _send_json(self, 200, {
            "access_token": token,
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": SCOPE_CHECKOUT,
        }, self.cors_origin)

    def _handle_complete(self, sid: str) -> None:
        self._read_json()  # body optional (payment echoed); consume it
        try:
            self.bridge.complete(sid)  # type: ignore[union-attr]
        except CheckoutNotFound:
            self._send_err(404, "checkout_not_found", "", id=sid)
            return
        except CheckoutError as err:
            self._send_err(409, "checkout_error", str(err))
            return
        session = self.store.get(sid)  # type: ignore[union-attr]
        _send_json(self, 200, session.to_dict(), self.cors_origin)

    def _send_err(
        self, status: int, error: str, message: str = "", **extra: Any
    ) -> None:
        body: dict[str, Any] = {"error": error}
        if message:
            body["message"] = message
        body.update(extra)
        _send_json(self, status, body, self.cors_origin)

    # -- helpers -------------------------------------------------------------

    def _auth(self) -> bool:
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            _send_json(self, 401, {"error": "missing_bearer_token"}, self.cors_origin)
            return False
        token = header[len("Bearer "):].strip()
        try:
            verify_token(token, self.secret)
        except AuthError as err:
            _send_json(self, 401, {"error": "invalid_token", "message": str(err)}, self.cors_origin)
            return False
        return True

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}


def _parse_session_path(path: str) -> tuple[str, str | None]:
    """Split ``/ucp/checkout-sessions/{id}[/{action}]`` into (id, action|None)."""
    rest = path[len("/ucp/checkout-sessions/"):]
    parts = rest.split("/", 1)
    sid = parts[0]
    action = parts[1] if len(parts) > 1 and parts[1] else None
    return sid, action


def make_handler(
    *,
    repos: LifeLinkRepositories,
    store: CheckoutStore,
    bridge: UcpBridge,
    profile: dict[str, Any],
    secret: str,
    cors_origin: str = DEFAULT_CORS_ORIGIN,
) -> type[_UcpHandler]:
    """Build a request handler class bound to the given dependencies."""
    return type(
        "_BoundUcpHandler",
        (_UcpHandler,),
        {
            "repos": repos,
            "store": store,
            "bridge": bridge,
            "profile": profile,
            "secret": secret,
            "cors_origin": cors_origin,
        },
    )


def create_server(
    *,
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    cors_origin: str | None = None,
    repos: LifeLinkRepositories | None = None,
    payment_handler: FetPaymentHandler | None = None,
    secret: str | None = None,
    merchant_id: str = "ucp-merchant-lifelink",
    center_id: str | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer for the UCP merchant service.

    If ``repos`` is omitted, one is built from the current environment
    (``get_database()`` + ``build_repositories``), so the service reads/writes
    the same store the agents use. If ``payment_handler`` is omitted, one is
    resolved via :func:`lifelink.adapters.fet_ledger.get_fet_ledger`.
    """
    if repos is None:
        repos = build_repositories(get_database())
    base_url = f"http://{host}:{port}"
    store = CheckoutStore(repos, base_url=base_url)
    handler_pay = payment_handler if payment_handler is not None else FetPaymentHandler()
    bridge = UcpBridge(repos, store, handler_pay, base_url=base_url)
    profile = build_profile(base_url, merchant_id)
    origin = cors_origin or os.environ.get("LIFELINK_UCP_CORS_ORIGIN", DEFAULT_CORS_ORIGIN)
    auth_secret = secret or _auth_secret()
    handler = make_handler(
        repos=repos,
        store=store,
        bridge=bridge,
        profile=profile,
        secret=auth_secret,
        cors_origin=origin,
    )
    return ThreadingHTTPServer((host, port), handler)


def serve(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    cors_origin: str | None = None,
) -> None:
    """Start the UCP merchant service and block until interrupted."""
    server = create_server(host=host, port=port, cors_origin=cors_origin)
    secret = _auth_secret()
    print(f"[ucp] merchant service on http://{host}:{port} (CORS enabled)")
    print(f"[ucp] discovery:    GET http://{host}:{port}/.well-known/ucp")
    print(f"[ucp] checkout:     POST http://{host}:{port}/ucp/checkout-sessions")
    print(f"[ucp] orders:       GET http://{host}:{port}/ucp/orders/{{id}}")
    if secret == DEFAULT_DEV_SECRET:
        token = issue_token(secret, "demo-client", scope=SCOPE_CHECKOUT)
        print(f"[ucp] dev secret:   {secret} (set LIFELINK_UCP_AUTH_SECRET to override)")
        print(f"[ucp] demo token:   {token}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[ucp] shutting down")
    finally:
        server.shutdown()
        server.server_close()


__all__ = [
    "DEFAULT_CORS_ORIGIN",
    "DEFAULT_DEV_SECRET",
    "DEFAULT_HOST",
    "DEFAULT_PORT",
    "create_server",
    "make_handler",
    "serve",
]
