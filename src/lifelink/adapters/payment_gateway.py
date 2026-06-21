"""Payment gateway adapters: dry-run (no credentials) and Stripe test mode.

One **manual-capture** PaymentIntent per center allocation:

* ``authorize`` holds funds (Stripe status ``requires_capture``),
* ``capture`` captures the verified amount once (capturing less than the held
  amount auto-releases the remainder — that is our "void undelivered remainder"),
* ``cancel`` voids an uncaptured hold entirely (zero-delivery case).

The dry-run gateway mirrors :class:`DryRunDatabase` so the full payment flow runs
without Stripe credentials. Dollars are floats everywhere in the codebase; the
conversion to integer **cents** happens only at the Stripe boundary.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class CaptureResult:
    """Outcome of a capture/cancel call."""

    payment_intent_id: str
    captured_amount: float
    voided_amount: float
    status: str


def _to_cents(amount: float) -> int:
    """Convert dollars (float) to Stripe's integer-cents representation."""
    return int(round(amount * 100))


@runtime_checkable
class PaymentGateway(Protocol):
    backend: str

    def authorize(
        self,
        amount: float,
        currency: str = "usd",
        idempotency_key: str = "",
        metadata: dict | None = None,
    ) -> str: ...

    def capture(self, payment_intent_id: str, amount: float) -> CaptureResult: ...

    def cancel(self, payment_intent_id: str) -> CaptureResult: ...

    def create_payment_link(
        self,
        amount: float,
        *,
        order_id: str = "",
        currency: str = "usd",
        description: str = "",
    ) -> str: ...


# --------------------------------------------------------------------------- #
# Dry-run gateway (no credentials)
# --------------------------------------------------------------------------- #


class DryRunPaymentGateway:
    """In-memory manual-capture gateway for credential-free demos and tests."""

    backend = "dryrun"

    def __init__(self) -> None:
        self._intents: dict[str, dict] = {}
        # idempotency_key -> payment_intent_id, so a retried authorize returns
        # the same intent instead of creating a duplicate hold (Issue 010).
        self._idempotency: dict[str, str] = {}

    def authorize(
        self,
        amount: float,
        currency: str = "usd",
        idempotency_key: str = "",
        metadata: dict | None = None,
    ) -> str:
        if amount < 0:
            raise ValueError("amount must be >= 0")
        if idempotency_key and idempotency_key in self._idempotency:
            # Replay: return the existing PaymentIntent id (no duplicate hold).
            pi_id = self._idempotency[idempotency_key]
            print(
                f"  [PaymentGateway:dryrun] AUTHORIZE (replay) {pi_id} "
                f"hold=${round(amount, 2)} {currency}"
            )
            return pi_id
        pi_id = f"pi_dryrun_{uuid.uuid4().hex[:16]}"
        self._intents[pi_id] = {
            "status": "requires_capture",
            "authorized": round(amount, 2),
            "captured": 0.0,
            "currency": currency,
            "metadata": metadata or {},
        }
        if idempotency_key:
            self._idempotency[idempotency_key] = pi_id
        print(f"  [PaymentGateway:dryrun] AUTHORIZE {pi_id} hold=${round(amount, 2)} {currency}")
        return pi_id

    def capture(self, payment_intent_id: str, amount: float) -> CaptureResult:
        intent = self._require(payment_intent_id)
        if intent["status"] != "requires_capture":
            raise RuntimeError(f"cannot capture intent in status {intent['status']}")
        if amount < 0:
            raise ValueError("amount must be >= 0")
        captured = min(round(amount, 2), intent["authorized"])
        voided = round(intent["authorized"] - captured, 2)
        intent["captured"] = captured
        intent["status"] = "succeeded"
        print(
            f"  [PaymentGateway:dryrun] CAPTURE {payment_intent_id} "
            f"captured=${captured} voided=${voided}"
        )
        return CaptureResult(payment_intent_id, captured, voided, "succeeded")

    def cancel(self, payment_intent_id: str) -> CaptureResult:
        intent = self._require(payment_intent_id)
        if intent["status"] != "requires_capture":
            raise RuntimeError(f"cannot cancel intent in status {intent['status']}")
        voided = intent["authorized"]
        intent["status"] = "canceled"
        print(f"  [PaymentGateway:dryrun] CANCEL {payment_intent_id} voided=${voided}")
        return CaptureResult(payment_intent_id, 0.0, voided, "canceled")

    def _require(self, payment_intent_id: str) -> dict:
        if payment_intent_id not in self._intents:
            raise KeyError(f"unknown payment_intent_id {payment_intent_id}")
        return self._intents[payment_intent_id]

    def create_payment_link(
        self,
        amount: float,
        *,
        order_id: str = "",
        currency: str = "usd",
        description: str = "",
    ) -> str:
        """Return a deterministic offline checkout URL for the order total.

        This is the credential-free fallback for the Issue 022 chat payment link:
        a clearly-labeled demo URL the nurse can see/click in ASI:One. The real
        authorize→capture-on-custody flow is unchanged and still runs through
        ``authorize``/``capture`` separately.
        """
        cents = _to_cents(max(amount, 0.0))
        slug = order_id or "guest"
        url = f"https://pay.lifelink.demo/checkout/{slug}?amount={cents}&cur={currency}"
        print(f"  [PaymentGateway:dryrun] PAYMENT_LINK {url}")
        return url


# --------------------------------------------------------------------------- #
# Stripe gateway (test mode)
# --------------------------------------------------------------------------- #


class StripePaymentGateway:
    """Real Stripe test-mode gateway. Lazy-imports ``stripe`` like MongoDatabase."""

    backend = "stripe"

    def __init__(self, api_key: str | None = None) -> None:
        try:
            import stripe
        except ImportError as exc:  # pragma: no cover - depends on optional dep
            raise RuntimeError(
                "stripe is required for StripePaymentGateway; install it or use dry-run mode"
            ) from exc
        key = api_key or os.environ.get("STRIPE_SECRET_KEY", "").strip()
        if not key:
            raise RuntimeError("STRIPE_SECRET_KEY is not set")
        self._stripe = stripe
        self._stripe.api_key = key

    def authorize(
        self,
        amount: float,
        currency: str = "usd",
        idempotency_key: str = "",
        metadata: dict | None = None,
    ) -> str:
        intent = self._stripe.PaymentIntent.create(
            amount=_to_cents(amount),
            currency=currency,
            capture_method="manual",  # hold funds now, capture after custody proof
            confirm=True,
            payment_method="pm_card_visa",  # Stripe's test payment method token
            # Accounts with automatic payment methods enabled require an explicit
            # redirect policy; we never redirect (card-only test flow), so disable it.
            automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
            metadata=metadata or {},
            idempotency_key=idempotency_key or None,
        )
        print(
            f"  [PaymentGateway:stripe] AUTHORIZE {intent.id} "
            f"hold=${round(amount, 2)} status={intent.status}"
        )
        return intent.id

    def capture(self, payment_intent_id: str, amount: float) -> CaptureResult:
        # Capturing less than the authorized amount auto-releases the remainder.
        #
        # Issue 023 — IDEMPOTENT capture: a network timeout after the capture
        # succeeded server-side (but before the client received the response)
        # causes a retry to hit an already-captured PaymentIntent, which Stripe
        # rejects with ``InvalidRequestError: ... already been captured``. Treat
        # an already-captured/succeeded intent as success instead of raising, so
        # a retried finalization never crashes the flow.
        try:
            intent = self._stripe.PaymentIntent.capture(
                payment_intent_id, amount_to_capture=_to_cents(amount)
            )
        except Exception as exc:  # noqa: BLE001 — Stripe raises a dynamic error type
            if not self._is_already_captured_error(exc):
                raise
            intent = self._stripe.PaymentIntent.retrieve(payment_intent_id)
            print(
                f"  [PaymentGateway:stripe] CAPTURE (idempotent replay) "
                f"{payment_intent_id} already {intent.status}"
            )
        captured = round(intent.amount_received / 100.0, 2)
        voided = round((intent.amount - intent.amount_received) / 100.0, 2)
        print(
            f"  [PaymentGateway:stripe] CAPTURE {payment_intent_id} "
            f"captured=${captured} voided=${voided} status={intent.status}"
        )
        return CaptureResult(payment_intent_id, captured, voided, intent.status)

    @staticmethod
    def _is_already_captured_error(exc: Exception) -> bool:
        """True when ``exc`` is Stripe's "already captured" InvalidRequestError.

        Stripe's error class is not importable without the ``stripe`` package, so
        we match by class name + message text to stay import-light.
        """
        name = type(exc).__name__
        msg = str(exc).lower()
        if name != "InvalidRequestError":
            return False
        return "already been captured" in msg or "already captured" in msg

    def cancel(self, payment_intent_id: str) -> CaptureResult:
        intent = self._stripe.PaymentIntent.cancel(payment_intent_id)
        voided = round(intent.amount / 100.0, 2)
        print(f"  [PaymentGateway:stripe] CANCEL {payment_intent_id} voided=${voided}")
        return CaptureResult(payment_intent_id, 0.0, voided, intent.status)

    def create_payment_link(
        self,
        amount: float,
        *,
        order_id: str = "",
        currency: str = "usd",
        description: str = "",
    ) -> str:
        """Create a Stripe Checkout Session and return its hosted URL.

        Issue 022 — posts a clickable Stripe payment link into the order chat so
        the nurse can authorize the held funds. The session uses
        ``capture_method=manual`` so the existing authorize→capture-on-custody
        logic is preserved: Stripe holds the funds on checkout, and capture still
        runs after custody verification via :meth:`capture`.
        """
        session = self._stripe.checkout.Session.create(
            payment_method_types=["card"],
            line_items=[
                {
                    "quantity": 1,
                    "price_data": {
                        "currency": currency,
                        "unit_amount": _to_cents(max(amount, 0.0)),
                        "product_data": {
                            "name": description or f"LifeLink order {order_id}".strip(),
                        },
                    },
                }
            ],
            mode="payment",
            payment_intent_data={
                "capture_method": "manual",  # hold funds; capture after custody
                "metadata": {"order_id": order_id},
            },
            metadata={"order_id": order_id},
            success_url=f"https://pay.lifelink.demo/return?order={order_id}&status=success",
            cancel_url=f"https://pay.lifelink.demo/return?order={order_id}&status=cancel",
        )
        url = getattr(session, "url", "") or ""
        print(f"  [PaymentGateway:stripe] PAYMENT_LINK {order_id} -> {url}")
        return url


# --------------------------------------------------------------------------- #
# Factory
# --------------------------------------------------------------------------- #


def get_payment_gateway() -> PaymentGateway:
    """Return a Stripe gateway when ``STRIPE_SECRET_KEY`` is set and ``stripe`` is
    importable, otherwise a dry-run gateway so demos/tests run without credentials.
    """
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if key:
        try:
            return StripePaymentGateway(key)
        except RuntimeError:
            # stripe missing or key rejected — fall back to dry-run.
            pass
    return DryRunPaymentGateway()
