"""UCP demo client — a full happy-path round-trip (Issue 025).

A generic UCP client (stdlib only) that drives the complete flow against a
running LifeLink UCP merchant:

1. ``GET  /.well-known/ucp``           — discover capabilities + REST endpoint.
2. ``POST /auth/token``                — obtain a bearer token.
3. ``GET  /ucp/catalog``               — list available blood-unit SKUs.
4. ``POST /ucp/checkout-sessions``     — create a checkout (incomplete).
5. ``PUT  /ucp/checkout-sessions/{id}`` — add buyer + payment (ready_for_complete).
6. ``POST /ucp/checkout-sessions/{id}/complete`` — settle FET + place the order.
7. ``GET  /ucp/orders/{id}``           — retrieve the created order.

It prints each step's status + key fields (state transitions, FET total, tx
hash, order id) so the demo shows the real UCP state machine + on-chain
settlement end-to-end.

Usage:
    python scripts/ucp_demo_client.py [--base http://127.0.0.1:8090]
                                      [--center-id center-1] [--blood-type B+]
                                      [--units 2] [--token <bearer>]
                                      [--client-secret <secret>]

If ``--token`` is omitted, the client fetches one from ``/auth/token`` using
``--client-secret`` (default: the same dev secret the server prints).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lifelink.ucp.api import DEFAULT_DEV_SECRET  # noqa: E402


def _request(
    method: str,
    url: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8")) if raw else {}
    except urllib.error.HTTPError as err:  # noqa: S310
        raw = err.read()
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except json.JSONDecodeError:
            payload = {"raw": raw.decode("utf-8", errors="replace")}
        return err.code, payload


def _step(label: str, status: int, payload: dict[str, Any], fields: list[str]) -> None:
    print(f"\n=== {label} -> HTTP {status} ===")
    for f in fields:
        if f in payload:
            print(f"  {f}: {payload[f]}")
    if status >= 400:
        print(f"  full: {json.dumps(payload)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="LifeLink UCP demo client")
    parser.add_argument("--base", default="http://127.0.0.1:8090", help="merchant base URL")
    parser.add_argument("--center-id", default="center-1", help="blood center id")
    parser.add_argument("--blood-type", default="B+", help="blood type to procure")
    parser.add_argument("--units", type=int, default=2, help="units to order")
    parser.add_argument("--token", default=None, help="pre-issued bearer token")
    parser.add_argument(
        "--client-secret",
        default=os.environ.get("LIFELINK_UCP_AUTH_SECRET", DEFAULT_DEV_SECRET),
        help="client secret for /auth/token (default: dev secret)",
    )
    args = parser.parse_args()
    base = args.base.rstrip("/")

    # 1) Discovery
    status, profile = _request("GET", f"{base}/.well-known/ucp")
    ucp = profile.get("ucp", {})
    services = ucp.get("services", {})
    endpoint = (
        services.get("dev.ucp.shopping", [{}])[0].get("endpoint", f"{base}/ucp")
        if services else f"{base}/ucp"
    )
    print(f"\n[1] discovery -> HTTP {status}")
    print(f"    protocol version: {ucp.get('version')}")
    print(f"    REST endpoint:    {endpoint}")
    print(f"    capabilities:     {list(ucp.get('capabilities', {}).keys())}")
    print(f"    payment handlers: {list(ucp.get('payment_handlers', {}).keys())}")
    if status >= 400:
        print(f"    ERROR: {profile}")
        return

    # 2) Token
    token = args.token
    if not token:
        status, tok = _request(
            "POST", f"{base}/auth/token",
            body={"grant_type": "client_credentials", "client_id": "demo-client",
                  "client_secret": args.client_secret},
        )
        token = tok.get("access_token", "")
        print(f"\n[2] auth/token -> HTTP {status} scope={tok.get('scope')}")
        if not token:
            print(f"    ERROR: {tok}")
            return
    else:
        print("\n[2] using provided bearer token")

    # 3) Catalog
    query = urllib.parse.urlencode({"center_id": args.center_id, "blood_type": args.blood_type})
    status, catalog = _request(
        "GET", f"{base}/ucp/catalog?{query}",
        token=token,
    )
    items = catalog.get("items", [])
    print(f"\n[3] catalog -> HTTP {status} ({len(items)} item(s))")
    for it in items:
        print(f"    sku={it.get('id')} price={it.get('price')} avail={it.get('units_available')}")
    if not items:
        print("    no available tested stock — nothing to buy.")
        return
    sku = items[0]["id"]

    # 4) Create checkout
    status, session = _request(
        "POST", f"{base}/ucp/checkout-sessions", token=token,
        body={
            "center_id": args.center_id,
            "hospital_id": "hosp-1",
            "line_items": [{"item": {"id": sku}, "quantity": args.units}],
        },
    )
    _step("[4] create checkout", status, session,
          ["id", "status", "currency", "next_actions"])
    if status >= 400:
        return
    sid = session["id"]

    # 5) Update (buyer + payment) -> ready_for_complete
    status, session = _request(
        "PUT", f"{base}/ucp/checkout-sessions/{sid}", token=token,
        body={
            "buyer": {"first_name": "Mercy", "last_name": "General",
                      "email": "procurement@mercy.example"},
            "payment": {"instruments": [
                {"id": "pi-1", "handler_id": "dev.lifelink.fet",
                 "type": "fet", "selected": True},
            ]},
        },
    )
    _step("[5] update (buyer+payment)", status, session, ["status", "next_actions"])
    if status >= 400 or session.get("status") != "ready_for_complete":
        print(f"    expected ready_for_complete, got {session.get('status')}")
        return

    # 6) Complete -> settle FET + place order
    status, session = _request(
        "POST", f"{base}/ucp/checkout-sessions/{sid}/complete", token=token, body={},
    )
    print(f"\n[6] complete -> HTTP {status} status={session.get('status')}")
    order = session.get("order") or {}
    print(f"    order id:     {order.get('id')}")
    print(f"    order url:    {order.get('permalink_url')}")
    # tx hash is on the persisted FetFee + FET_FEE_PAID event; surface via totals
    totals = session.get("totals", [])
    for t in totals:
        print(f"    total[{t.get('type')}] = {t.get('amount')} (atestfet)")
    if session.get("status") != "completed":
        print(f"    ERROR: not completed — {json.dumps(session)}")
        return
    order_id = order.get("id")
    if not order_id:
        return

    # 7) Get order
    status, order_doc = _request("GET", f"{base}/ucp/orders/{order_id}", token=token)
    print(f"\n[7] get order -> HTTP {status}")
    print(f"    id:          {order_doc.get('id')}")
    print(f"    checkout_id: {order_doc.get('checkout_id')}")
    print(f"    currency:    {order_doc.get('currency')}")
    print(f"    line_items:  {len(order_doc.get('line_items', []))}")
    print("\n[done] UCP happy-path round-trip complete.")


if __name__ == "__main__":
    main()
