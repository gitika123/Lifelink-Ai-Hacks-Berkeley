"""Stripe Checkout helpers for the in-chat payment step.

Two modes, mirroring the Fetch.ai innovation-lab Stripe agent pattern:

* HOSTED (default) — :func:`create_checkout_session` returns a clickable ``url``
  the clinician opens to pay on Stripe's hosted page. The order is placed via a
  background poll once ``payment_status == "paid"``.
* EMBEDDED — :func:`create_embedded_checkout_session` uses ``ui_mode="embedded"``
  and returns a ``client_secret`` + ``publishable_key`` so a compatible UI
  (ASI:One / Agentverse) can render the Stripe card INLINE. This payload is
  delivered through ``RequestPayment.metadata["stripe"]`` (see networked_chat).

Either way ``verify_checkout_session_paid`` confirms ``payment_status == "paid"``
before the order is placed, so the flow is always gated on a real payment.

Keys come from the existing ``.env`` (``STRIPE_SECRET_KEY`` and, for embedded,
``STRIPE_PUBLISHABLE_KEY``). If Stripe or the key is unavailable, callers fall
back to a dry-run path.
"""

from __future__ import annotations

import os

# After paying, Stripe redirects here. We cannot deep-link back into the
# specific ASI:One chat, so this defaults to a real, reachable page (override
# via env). The chat completes on its own via the background payment poll, so
# the redirect target is cosmetic.
STRIPE_SUCCESS_URL = os.environ.get("STRIPE_SUCCESS_URL", "https://asi1.ai")
STRIPE_CANCEL_URL = os.environ.get("STRIPE_CANCEL_URL", "https://asi1.ai")


def _publishable_key() -> str:
    """Return the Stripe publishable key (needed for embedded checkout)."""
    return os.environ.get("STRIPE_PUBLISHABLE_KEY", "").strip()


def stripe_available() -> bool:
    """True when the ``stripe`` package and a secret key are both present."""
    if not os.environ.get("STRIPE_SECRET_KEY", "").strip():
        return False
    try:
        import stripe  # noqa: F401
    except ImportError:
        return False
    return True


def _client():
    import stripe

    stripe.api_key = os.environ["STRIPE_SECRET_KEY"].strip()
    return stripe


def create_checkout_session(
    *,
    amount_cents: int,
    order_id: str,
    description: str,
    currency: str = "usd",
    product_name: str = "LifeLink blood order",
) -> dict:
    """Create a HOSTED Stripe Checkout Session and return its clickable URL.

    ASI:One renders the returned ``url`` as a link the clinician clicks to pay on
    Stripe's hosted page. ``checkout_session_id`` is later used by
    :func:`verify_checkout_session_paid` to gate the order on a real payment.
    """
    stripe = _client()
    session = stripe.checkout.Session.create(
        mode="payment",
        success_url=STRIPE_SUCCESS_URL + "?session_id={CHECKOUT_SESSION_ID}",
        cancel_url=STRIPE_CANCEL_URL,
        line_items=[
            {
                "price_data": {
                    "currency": currency,
                    "product_data": {"name": product_name, "description": description},
                    "unit_amount": int(amount_cents),
                },
                "quantity": 1,
            }
        ],
        metadata={"order_id": order_id},
        payment_intent_data={"metadata": {"order_id": order_id}},
    )
    return {
        "url": session.url,
        "checkout_session_id": session.id,
        "currency": currency,
        "amount_cents": int(amount_cents),
    }


def create_embedded_checkout_session(
    *,
    amount_cents: int,
    order_id: str,
    description: str,
    currency: str = "usd",
    product_name: str = "LifeLink blood order",
) -> dict:
    """Create an EMBEDDED Stripe Checkout Session for inline rendering.

    Uses ``ui_mode="embedded"`` so Stripe returns a ``client_secret`` instead of a
    hosted ``url``. A compatible UI (ASI:One / Agentverse) renders the card inline
    using the ``publishable_key`` + ``client_secret``. ``checkout_session_id`` is
    used by :func:`verify_checkout_session_paid` to gate the order on real payment.
    """
    stripe = _client()
    session = stripe.checkout.Session.create(
        # Stripe renamed the ui_mode enum (changelog 2026-03-25): "embedded" was
        # removed in favour of "embedded_page". Older values now hard-fail.
        ui_mode="embedded_page",
        redirect_on_completion="if_required",
        mode="payment",
        return_url=STRIPE_SUCCESS_URL + "?session_id={CHECKOUT_SESSION_ID}",
        line_items=[
            {
                "price_data": {
                    "currency": currency,
                    "product_data": {"name": product_name, "description": description},
                    "unit_amount": int(amount_cents),
                },
                "quantity": 1,
            }
        ],
        metadata={"order_id": order_id},
        payment_intent_data={"metadata": {"order_id": order_id}},
    )
    return {
        "ui_mode": "embedded_page",
        "client_secret": session.client_secret,
        "checkout_session_id": session.id,
        "publishable_key": _publishable_key(),
        "currency": currency,
        "amount_cents": int(amount_cents),
    }


def verify_checkout_session_paid(checkout_session_id: str) -> bool:
    """Return True when Stripe reports the Checkout Session as ``paid``."""
    if not checkout_session_id:
        return False
    stripe = _client()
    session = stripe.checkout.Session.retrieve(checkout_session_id)
    return getattr(session, "payment_status", None) == "paid"
