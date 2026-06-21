"""LifeLink UCP commerce binding (Issue 025).

Exposes blood-unit procurement as a real, spec-compliant Universal Commerce
Protocol (UCP — https://ucp.dev) merchant, so any UCP/A2A/MCP-capable agent can
discover a Blood Center's capabilities, run a checkout session, and settle in
FET. Completion drives the existing orchestrator/negotiation/allocation flow
and writes the same events the ASI:One chat path writes.

Submodules
----------
* ``models``    — spec-conformant dataclasses (CheckoutSession, LineItem, Order, ...).
* ``auth``      — HS256 JWT bearer tokens (stdlib only).
* ``manifest``  — the ``/.well-known/ucp`` discovery profile.
* ``checkout``  — session store + state machine + ``next_actions``.
* ``payment``   — FET payment handler wrapping ``get_fet_ledger()``.
* ``bridge``    — drives the real orchestrator flow on completion.
* ``api``       — standalone stdlib HTTP service (discovery + checkout CRUD + orders).
"""

from __future__ import annotations

from .api import create_server, make_handler, serve
from .auth import issue_token, verify_token
from .bridge import UcpBridge
from .checkout import CheckoutStore
from .manifest import build_profile
from .models import CheckoutSession, Order
from .payment import FetPaymentHandler

__all__ = [
    "CheckoutSession",
    "CheckoutStore",
    "FetPaymentHandler",
    "Order",
    "UcpBridge",
    "build_profile",
    "create_server",
    "issue_token",
    "make_handler",
    "serve",
    "verify_token",
]
